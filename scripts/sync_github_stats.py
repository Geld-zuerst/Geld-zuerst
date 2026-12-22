#!/usr/bin/env python3
"""Generate an animated, self-syncing GitHub stats SVG (assets/harsh-stats.svg).

Uses only the Python standard library.
When GITHUB_TOKEN or GH_TOKEN is present, fetches full contribution calendar,
streaks, repos, stars, followers, and top languages via GitHub GraphQL API.
Without a token, falls back to the public GitHub REST API for profile/repo stats.
Pass --placeholder to render the empty waiting-for-first-sync card offline.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets", "harsh-stats.svg")
DEFAULT_USER = "Geld-zuerst"

HEAT_COLORS = ["#1b1510", "#4a2c27", "#754038", "#9d5a54", "#d8cdb7"]
LANG_PALETTE = [
    "#9d5a54",
    "#d8cdb7",
    "#c79a50",
    "#72745e",
    "#8e8577",
    "#6b5b4e",
]

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    login
    followers { totalCount }
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) {
      totalCount
      nodes {
        stargazerCount
        forkCount
        primaryLanguage { name }
        languages(first: 8, orderBy: { field: SIZE, direction: DESC }) {
          edges {
            size
            node { name }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      totalPullRequestContributions
      totalIssueContributions
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
            contributionLevel
            weekday
          }
        }
      }
    }
  }
}
"""

LEVEL_MAP = {
    "NONE": 0,
    "FIRST_QUARTILE": 1,
    "SECOND_QUARTILE": 2,
    "THIRD_QUARTILE": 3,
    "FOURTH_QUARTILE": 4,
}


def compute_streaks(days: list[dict]) -> tuple[int, int]:
    """Compute (current_streak, longest_streak) from chronological contribution days."""
    if not days:
        return 0, 0
    longest = 0
    run = 0
    for d in days:
        if d.get("contributionCount", 0) > 0:
            run += 1
            if run > longest:
                longest = run
        else:
            run = 0

    current = 0
    for i in range(len(days) - 1, -1, -1):
        count = days[i].get("contributionCount", 0)
        # Allow today (the final entry) to be 0 without breaking yesterday's streak.
        if count > 0:
            current += 1
        elif i == len(days) - 1:
            continue
        else:
            break
    return current, longest


def fetch_graphql(username: str, token: str) -> dict:
    payload = json.dumps({"query": GRAPHQL_QUERY, "variables": {"login": username}}).encode()
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": "harsh-readme-stats-sync",
        },
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode())
    if data.get("errors"):
        raise RuntimeError(str(data["errors"]))
    user = data["data"]["user"]
    cal = user["contributionsCollection"]["contributionCalendar"]
    weeks = cal["weeks"][-53:]
    flat_days = [d for w in cal["weeks"] for d in w["contributionDays"]]
    cur_streak, long_streak = compute_streaks(flat_days)

    repos = user["repositories"]["nodes"]
    stars = sum(r.get("stargazerCount", 0) for r in repos)
    forks = sum(r.get("forkCount", 0) for r in repos)

    lang_sizes: dict[str, int] = {}
    for repo in repos:
        edges = (repo.get("languages") or {}).get("edges") or []
        for edge in edges:
            name = edge["node"]["name"]
            lang_sizes[name] = lang_sizes.get(name, 0) + edge["size"]

    total_bytes = sum(lang_sizes.values())
    top_langs = []
    if total_bytes > 0:
        for name, size in sorted(lang_sizes.items(), key=lambda x: x[1], reverse=True)[:5]:
            top_langs.append((name, round(size * 100.0 / total_bytes, 1)))

    return {
        "username": user["login"],
        "synced": True,
        "contributions": cal["totalContributions"],
        "commits": user["contributionsCollection"]["totalCommitContributions"],
        "prs": user["contributionsCollection"]["totalPullRequestContributions"],
        "issues": user["contributionsCollection"]["totalIssueContributions"],
        "repos": user["repositories"]["totalCount"],
        "stars": stars,
        "forks": forks,
        "followers": user["followers"]["totalCount"],
        "current_streak": cur_streak,
        "longest_streak": long_streak,
        "weeks": [
            [LEVEL_MAP.get(d["contributionLevel"], 0) for d in w["contributionDays"]]
            for w in weeks
        ],
        "langs": top_langs,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d UTC"),
        "source": "GITHUB GRAPHQL API",
    }


def fetch_rest(username: str) -> dict:
    headers = {"User-Agent": "harsh-readme-stats-sync", "Accept": "application/vnd.github+json"}
    req = urllib.request.Request(f"https://api.github.com/users/{username}", headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        profile = json.loads(resp.read().decode())

    repos_req = urllib.request.Request(
        f"https://api.github.com/users/{username}/repos?per_page=100&type=owner",
        headers=headers,
    )
    with urllib.request.urlopen(repos_req, timeout=20) as resp:
        repos = json.loads(resp.read().decode())

    non_forks = [r for r in repos if not r.get("fork")]
    stars = sum(r.get("stargazers_count", 0) for r in non_forks)
    forks = sum(r.get("forks_count", 0) for r in non_forks)

    lang_counts: dict[str, int] = {}
    for r in non_forks:
        lang = r.get("language")
        if lang:
            lang_counts[lang] = lang_counts.get(lang, 0) + 1
    total_lang = sum(lang_counts.values())
    top_langs = []
    if total_lang > 0:
        for name, count in sorted(lang_counts.items(), key=lambda x: x[1], reverse=True)[:5]:
            top_langs.append((name, round(count * 100.0 / total_lang, 1)))

    return {
        "username": profile.get("login", username),
        "synced": True,
        "contributions": None,
        "commits": None,
        "prs": None,
        "issues": None,
        "repos": profile.get("public_repos", 0),
        "stars": stars,
        "forks": forks,
        "followers": profile.get("followers", 0),
        "current_streak": None,
        "longest_streak": None,
        "weeks": [],
        "langs": top_langs,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d UTC"),
        "source": "GITHUB REST API",
    }


def placeholder_stats(username: str) -> dict:
    return {
        "username": username,
        "synced": False,
        "contributions": None,
        "commits": None,
        "prs": None,
        "issues": None,
        "repos": None,
        "stars": None,
        "forks": None,
        "followers": None,
        "current_streak": None,
        "longest_streak": None,
        "weeks": [],
        "langs": [],
        "updated_at": "PENDING FIRST SYNC",
        "source": "AUTO-SYNCED DAILY BY GITHUB ACTIONS",
    }


def fmt_num(val: int | None, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:,}{suffix}"


def render_svg(stats: dict) -> str:
    user = html.escape(stats["username"])
    user_upper = user.upper()

    kpis = [
        (
            "CONTRIBUTIONS (1Y)",
            fmt_num(stats["contributions"]),
            f'{fmt_num(stats["commits"])} commits · {fmt_num(stats["prs"])} PRs'
            if stats["commits"] is not None
            else "Last 52 weeks",
        ),
        (
            "PUBLIC REPOS",
            fmt_num(stats["repos"]),
            f'{fmt_num(stats["followers"])} followers'
            if stats["followers"] is not None
            else "Owned repositories",
        ),
        (
            "STARS EARNED",
            fmt_num(stats["stars"]),
            f'{fmt_num(stats["forks"])} forks'
            if stats["forks"] is not None
            else "Across public repos",
        ),
        (
            "CURRENT STREAK",
            fmt_num(stats["current_streak"], "d") if stats["current_streak"] is not None else "—",
            f'Longest: {fmt_num(stats["longest_streak"], "d")}'
            if stats["longest_streak"] is not None
            else "Daily contribution run",
        ),
    ]

    kpi_svg = []
    col_w = 1072 / 4
    for idx, (label, value, sub) in enumerate(kpis):
        x = 64 + idx * col_w
        tx = x + (22 if idx > 0 else 0)
        delay = 0.3 + idx * 0.12
        if idx > 0:
            kpi_svg.append(
                f'    <line x1="{x:.1f}" y1="90" x2="{x:.1f}" y2="164" stroke="#51483d" stroke-width="1" opacity="0.65"/>'
            )
        kpi_svg.append(
            f'''    <g opacity="0">
      <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="{delay:.2f}s" fill="freeze"/>
      <animateTransform attributeName="transform" type="translate" from="0 8" to="0 0" dur="0.65s" begin="{delay:.2f}s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
      <text x="{tx:.1f}" y="106" fill="#9d5a54" font-family="Arial,sans-serif" font-size="10.5" letter-spacing="2">{html.escape(label)}</text>
      <text x="{tx:.1f}" y="143" fill="#d8cdb7" font-family="Georgia,serif" font-size="33">{html.escape(value)}</text>
      <text x="{tx:.1f}" y="162" fill="#9f927d" font-family="Arial,sans-serif" font-size="11">{html.escape(sub)}</text>
    </g>'''
        )

    # 53-week contribution heatmap grid (x=64..1136 -> pitch 20.3? Use 53*14 + 52*6 = 1054, start x=73)
    cell = 14
    gap = 6
    grid_x0 = 73
    grid_y0 = 228
    weeks = stats["weeks"]
    has_cal = bool(weeks)
    num_cols = 53
    cells_svg = []
    for col in range(num_cols):
        cx = grid_x0 + col * (cell + gap)
        delay = 0.55 + col * 0.018
        week_data = weeks[col] if has_cal and col < len(weeks) else None
        col_rects = []
        for row in range(7):
            cy = grid_y0 + row * (cell + 5)
            if week_data is not None and row < len(week_data):
                lvl = max(0, min(4, int(week_data[row])))
                color = HEAT_COLORS[lvl]
                col_rects.append(
                    f'<rect x="{cx}" y="{cy}" width="{cell}" height="{cell}" rx="2.5" fill="{color}"/>'
                )
            else:
                # Subtle empty waiting tile with gentle wave shimmer when calendar not yet synced
                col_rects.append(
                    f'<rect x="{cx}" y="{cy}" width="{cell}" height="{cell}" rx="2.5" fill="#1b1510"/>'
                )
        if has_cal:
            cells_svg.append(
                f'    <g opacity="0"><animate attributeName="opacity" from="0" to="1" dur="0.35s" begin="{delay:.2f}s" fill="freeze"/>{"".join(col_rects)}</g>'
            )
        else:
            wave_begin = 0.9 + col * 0.07
            cells_svg.append(
                f'    <g opacity="0.45"><animate attributeName="opacity" values="0.35;0.95;0.35" dur="4.2s" begin="{wave_begin:.2f}s" repeatCount="indefinite"/>{"".join(col_rects)}</g>'
            )

    # Top languages segmented bar
    bar_x = 64
    bar_y = 400
    bar_w = 1072
    bar_h = 8
    langs = stats["langs"]
    lang_bar_svg = []
    lang_legend_svg = []
    if langs:
        total_pct = sum(p for _, p in langs) or 100.0
        cur_x = float(bar_x)
        legend_x = float(bar_x)
        for i, (name, pct) in enumerate(langs):
            seg_w = max(4.0, bar_w * (pct / total_pct))
            if i == len(langs) - 1:
                seg_w = max(4.0, (bar_x + bar_w) - cur_x)
            color = LANG_PALETTE[i % len(LANG_PALETTE)]
            lang_bar_svg.append(
                f'      <rect x="{cur_x:.1f}" y="{bar_y}" width="{seg_w:.1f}" height="{bar_h}" fill="{color}"/>'
            )
            cur_x += seg_w

            label_text = f"{name} {pct:.1f}%"
            lang_legend_svg.append(
                f'      <circle cx="{legend_x + 4:.1f}" cy="428" r="3.5" fill="{color}"/>'
                f'<text x="{legend_x + 14:.1f}" y="432" fill="#aa9e89" font-family="Arial,sans-serif" font-size="11.5">{html.escape(label_text)}</text>'
            )
            legend_x += max(125.0, len(label_text) * 7.8 + 32.0)
    else:
        lang_bar_svg.append(
            f'      <rect x="{bar_x}" y="{bar_y}" width="{bar_w}" height="{bar_h}" rx="4" fill="#1b1510"/>'
        )
        lang_legend_svg.append(
            f'      <text x="{bar_x}" y="432" fill="#9f927d" font-family="Arial,sans-serif" font-size="11.5">Language breakdown populates automatically on the first GitHub Actions sync.</text>'
        )

    # Heatmap legend swatches
    legend_swatches = "".join(
        f'<rect x="{1016 + i * 16}" y="201" width="11" height="11" rx="2" fill="{c}"/>'
        for i, c in enumerate(HEAT_COLORS)
    )

    footer_text = f'LAST SYNCED: {html.escape(stats["updated_at"])}   ·   {html.escape(stats["source"])}'

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="1200" height="482" viewBox="0 0 1200 482" role="img" aria-label="GitHub stats and contributions for {user}">
  <title>GitHub stats and contributions for {user}</title>
  <defs>
    <clipPath id="lang-bar-clip">
      <rect x="{bar_x}" y="{bar_y}" width="0" height="{bar_h}" rx="4">
        <animate attributeName="width" from="0" to="{bar_w}" dur="1.15s" begin="1.1s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
      </rect>
    </clipPath>
  </defs>

  <rect width="1200" height="482" fill="#100c08"/>
  <rect x="0" y="0" width="1200" height="482" fill="none" stroke="#3a3026" stroke-width="2"/>

  <!-- Header -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="0.12s" fill="freeze"/>
    <text x="64" y="48" fill="#9d5a54" font-family="Arial,sans-serif" font-size="12" letter-spacing="4">GITHUB STATS</text>
    <circle cx="218" cy="44" r="3.5" fill="#9d5a54">
      <animate attributeName="opacity" values="1;0.25;1" dur="2.6s" repeatCount="indefinite"/>
    </circle>
    <text x="1136" y="48" fill="#9f927d" font-family="Arial,sans-serif" font-size="11" letter-spacing="2" text-anchor="end">{user_upper} · AUTO-SYNCED</text>
  </g>

  <!-- Structural ink rules -->
  <g stroke="#51483d" fill="none">
    <line x1="64" y1="68" x2="1136" y2="68" stroke-width="2" stroke-dasharray="1072" stroke-dashoffset="1072">
      <animate attributeName="stroke-dashoffset" from="1072" to="0" dur="1.0s" begin="0.1s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
    </line>
    <line x1="64" y1="184" x2="1136" y2="184" stroke-width="1" stroke-dasharray="1072" stroke-dashoffset="1072" opacity="0.7">
      <animate attributeName="stroke-dashoffset" from="1072" to="0" dur="0.95s" begin="0.45s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
    </line>
    <line x1="64" y1="376" x2="1136" y2="376" stroke-width="1" stroke-dasharray="1072" stroke-dashoffset="1072" opacity="0.7">
      <animate attributeName="stroke-dashoffset" from="1072" to="0" dur="0.95s" begin="0.95s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
    </line>
  </g>

  <!-- KPI metrics row -->
  <g>
{chr(10).join(kpi_svg)}
  </g>

  <!-- Contribution heatmap header and legend -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="0.5s" fill="freeze"/>
    <text x="64" y="211" fill="#aa9e89" font-family="Arial,sans-serif" font-size="11" letter-spacing="2">CONTRIBUTION CALENDAR</text>
    <text x="1008" y="211" fill="#9f927d" font-family="Arial,sans-serif" font-size="10" text-anchor="end">Less</text>
    {legend_swatches}
    <text x="1102" y="211" fill="#9f927d" font-family="Arial,sans-serif" font-size="10">More</text>
  </g>

  <!-- 53-week contribution grid -->
  <g>
{chr(10).join(cells_svg)}
  </g>

  <!-- Top languages segmented bar -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="1.0s" fill="freeze"/>
    <g clip-path="url(#lang-bar-clip)">
{chr(10).join(lang_bar_svg)}
    </g>
{chr(10).join(lang_legend_svg)}
  </g>

  <!-- Footer -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="1.3s" fill="freeze"/>
    <text x="64" y="462" fill="#756858" font-family="Arial,sans-serif" font-size="10" letter-spacing="1.5" xml:space="preserve">{footer_text}</text>
  </g>
</svg>
'''


def main() -> int:
    username = os.environ.get("GITHUB_STATS_USER") or os.environ.get("GITHUB_REPOSITORY_OWNER") or DEFAULT_USER
    if "--placeholder" in sys.argv:
        stats = placeholder_stats(username)
    else:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        try:
            if token:
                stats = fetch_graphql(username, token)
            else:
                stats = fetch_rest(username)
        except (urllib.error.URLError, TimeoutError, RuntimeError, KeyError) as exc:
            print(f"Warning: failed to fetch live GitHub stats ({exc}); writing placeholder card.", file=sys.stderr)
            if "--strict" in sys.argv:
                return 1
            stats = placeholder_stats(username)

    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    svg = render_svg(stats)
    with open(OUT, "w", encoding="utf-8") as f:
        f.write(svg)
    print(f"Wrote {OUT} for {stats['username']} (synced={stats['synced']}, source={stats['source']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
