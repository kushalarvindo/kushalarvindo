"""Generate metrics.svg from live GitHub data (stdlib only).

Uses GraphQL when GITHUB_TOKEN is set (exact commits, PRs, and language bytes).
Falls back to public REST API when run locally without a token.
"""

from __future__ import annotations

import html
import http.client
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

USERNAME = os.environ.get("GITHUB_USERNAME") or os.environ.get("GITHUB_REPOSITORY_OWNER") or "kushalarvindo"
TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
OUTPUT_PATH = Path(os.environ.get("METRICS_OUTPUT", "metrics.svg"))

RING_CIRCUMFERENCE = 276.5  # 2 * pi * 44
BAR_MAX_WIDTH = 350


def _request_json(url: str, *, method: str = "GET", payload: dict | None = None) -> dict | list:
    headers = {
        "User-Agent": "kushalarvindo-metrics-generator",
        "Accept": "application/vnd.github+json",
        "Connection": "close",
    }
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    if data is not None:
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError:
            raise
        except (http.client.RemoteDisconnected, urllib.error.URLError):
            if attempt == 2:
                raise
            time.sleep(0.5 * (attempt + 1))


def fetch_graphql(username: str) -> dict:
    query = """
    query($login: String!) {
      user(login: $login) {
        repositories(ownerAffiliations: OWNER, isFork: false, first: 100) {
          totalCount
          nodes {
            stargazerCount
            languages(first: 10, orderBy: {field: SIZE, direction: DESC}) {
              edges {
                size
                node { name }
              }
            }
          }
        }
        pullRequests(first: 1) {
          totalCount
        }
        contributionsCollection {
          totalCommitContributions
          restrictedContributionsCount
        }
      }
    }
    """
    res = _request_json(
        "https://api.github.com/graphql",
        method="POST",
        payload={"query": query, "variables": {"login": username}},
    )
    if "errors" in res:
        raise RuntimeError(f"GraphQL error: {res['errors']}")
    user = res["data"]["user"]
    repos = user["repositories"]["nodes"]
    contrib = user["contributionsCollection"]

    lang_bytes: dict[str, int] = {}
    stars = 0
    for repo in repos:
        stars += repo["stargazerCount"]
        for edge in repo["languages"]["edges"]:
            name = edge["node"]["name"]
            lang_bytes[name] = lang_bytes.get(name, 0) + edge["size"]

    return {
        "commits": contrib["totalCommitContributions"] + contrib["restrictedContributionsCount"],
        "repositories": user["repositories"]["totalCount"],
        "pull_requests": user["pullRequests"]["totalCount"],
        "stars": stars,
        "languages": _top_languages(lang_bytes),
    }


def fetch_rest(username: str) -> dict:
    repos = _request_json(f"https://api.github.com/users/{username}/repos?per_page=100&type=owner")
    owned = [r for r in repos if not r.get("fork")]
    stars = sum(r.get("stargazers_count", 0) for r in owned)

    lang_bytes: dict[str, int] = {}
    for repo in owned:
        langs = _request_json(repo["languages_url"])
        for name, size in langs.items():
            lang_bytes[name] = lang_bytes.get(name, 0) + int(size)

    prs_res = _request_json(f"https://api.github.com/search/issues?q=author:{username}+type:pr&per_page=1")
    commits_res = _request_json(f"https://api.github.com/search/commits?q=author:{username}&per_page=1")

    return {
        "commits": int(commits_res.get("total_count", 0)),
        "repositories": len(owned),
        "pull_requests": int(prs_res.get("total_count", 0)),
        "stars": stars,
        "languages": _top_languages(lang_bytes),
    }


def _top_languages(lang_bytes: dict[str, int], limit: int = 4) -> list[tuple[str, float, int]]:
    total = sum(lang_bytes.values())
    if total <= 0:
        return [("No data", 0.0, 0)]

    ranked = sorted(lang_bytes.items(), key=lambda item: item[1], reverse=True)
    top = ranked[: limit - 1]
    rest = ranked[limit - 1 :]

    items: list[tuple[str, int]] = list(top)
    if rest:
        other_bytes = sum(size for _, size in rest)
        label = rest[0][0] if len(rest) == 1 else "Other"
        items.append((label, other_bytes))

    result = []
    for name, size in items:
        pct = (size / total) * 100.0
        width = int(round((pct / 100.0) * BAR_MAX_WIDTH))
        result.append((name, pct, max(0, min(BAR_MAX_WIDTH, width))))
    return result


def compute_rank(stats: dict) -> tuple[str, float]:
    # Lightweight heuristic score in [0, 100] mapped to ring fill + letter grade.
    score = (
        min(stats["commits"], 1000) / 1000 * 50
        + min(stats["pull_requests"], 50) / 50 * 20
        + min(stats["stars"], 50) / 50 * 15
        + min(stats["repositories"], 30) / 30 * 15
    )
    score = max(5.0, min(100.0, score))
    if score >= 85:
        grade = "S"
    elif score >= 70:
        grade = "A+"
    elif score >= 55:
        grade = "A"
    elif score >= 40:
        grade = "B+"
    elif score >= 25:
        grade = "B"
    else:
        grade = "C"
    dashoffset = round(RING_CIRCUMFERENCE * (1.0 - score / 100.0), 1)
    return grade, dashoffset


def render_svg(stats: dict) -> str:
    grade, dashoffset = compute_rank(stats)
    lang_rows = []
    for idx, (name, pct, width) in enumerate(stats["languages"]):
        y_offset = 28 + idx * 34
        delay = round(0.05 + idx * 0.07, 2)
        safe_name = html.escape(name)
        lang_rows.append(
            f"""    <!-- {safe_name} ({pct:.1f}% -> {width}px) -->
    <g transform="translate(0, {y_offset})">
      <text x="0" y="0" fill="#9FA9DA" font-size="13.5" font-weight="600">{safe_name}</text>
      <text x="350" y="0" fill="#8F96BF" font-size="12.5" font-weight="600" text-anchor="end">{pct:.1f}%</text>
      <rect x="0" y="8" width="{BAR_MAX_WIDTH}" height="6" rx="3" fill="#8F96BF" fill-opacity="0.16" />
      <rect x="0" y="8" width="0" height="6" rx="3" fill="#9FA9DA">
        <animate attributeName="width" from="0" to="{width}" dur="0.9s" begin="{delay}s" fill="freeze" calcMode="spline" keySplines="0.2, 0, 0, 1" />
      </rect>
    </g>"""
        )

    rendered_langs = "\n".join(lang_rows)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 850 195" width="100%" height="100%" font-family="'Segoe UI', Ubuntu, -apple-system, BlinkMacSystemFont, Roboto, sans-serif">
  <!-- ================= LEFT: OVERVIEW ================= -->
  <g transform="translate(28, 28)">
    <text x="0" y="0" fill="#9FA9DA" font-size="15" font-weight="700" letter-spacing="0.3">Overview</text>
    <g transform="translate(0, 38)">
      <!-- Commits -->
      <text x="0" y="0" fill="#9FA9DA" font-size="26" font-weight="700">{stats["commits"]}</text>
      <text x="0" y="21" fill="#8F96BF" font-size="13" font-weight="400">Commits</text>
      <!-- Repositories -->
      <text x="125" y="0" fill="#9FA9DA" font-size="26" font-weight="700">{stats["repositories"]}</text>
      <text x="125" y="21" fill="#8F96BF" font-size="13" font-weight="400">Repositories</text>
      <!-- Pull Requests -->
      <text x="0" y="72" fill="#9FA9DA" font-size="26" font-weight="700">{stats["pull_requests"]}</text>
      <text x="0" y="93" fill="#8F96BF" font-size="13" font-weight="400">Pull Requests</text>
      <!-- Stars Earned -->
      <text x="125" y="72" fill="#9FA9DA" font-size="26" font-weight="700">{stats["stars"]}</text>
      <text x="125" y="93" fill="#8F96BF" font-size="13" font-weight="400">Stars Earned</text>
    </g>
    <!-- Bold Solid Ring -->
    <g transform="translate(312, 75)">
      <circle cx="0" cy="0" r="44" fill="none" stroke="#8F96BF" stroke-opacity="0.18" stroke-width="5" />
      <circle cx="0" cy="0" r="44" fill="none" stroke="#9FA9DA" stroke-width="5" stroke-linecap="round" stroke-dasharray="{RING_CIRCUMFERENCE}" stroke-dashoffset="{RING_CIRCUMFERENCE}" transform="rotate(-90)">
        <animate attributeName="stroke-dashoffset" from="{RING_CIRCUMFERENCE}" to="{dashoffset}" dur="1s" fill="freeze" calcMode="spline" keySplines="0.2, 0, 0, 1" />
      </circle>
      <text x="0" y="6" fill="#9FA9DA" font-size="24" font-weight="700" text-anchor="middle">{grade}</text>
      <text x="0" y="24" fill="#8F96BF" font-size="11" font-weight="600" letter-spacing="0.8" text-anchor="middle">RANK</text>
    </g>
  </g>
  <!-- ================= CENTER DOTTED RAIN DIVIDER ================= -->
  <line x1="425" y1="18" x2="425" y2="178" stroke="#9FA9DA" stroke-opacity="0.55" stroke-width="2.5" stroke-linecap="round" stroke-dasharray="2 10">
    <animate attributeName="stroke-dashoffset" from="12" to="0" dur="0.75s" repeatCount="indefinite" />
  </line>
  <!-- ================= RIGHT: TOP LANGUAGES ================= -->
  <g transform="translate(465, 28)">
    <text x="0" y="0" fill="#9FA9DA" font-size="15" font-weight="700" letter-spacing="0.3">Top Languages</text>
{rendered_langs}
  </g>
</svg>
"""


def main() -> int:
    try:
        stats = fetch_graphql(USERNAME) if TOKEN else fetch_rest(USERNAME)
    except urllib.error.HTTPError as exc:
        print(f"GitHub API error ({exc.code}): {exc.reason}", file=sys.stderr)
        return 1

    svg = render_svg(stats)
    OUTPUT_PATH.write_text(svg, encoding="utf-8")
    print(f"Updated {OUTPUT_PATH} for {USERNAME}: {stats}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
