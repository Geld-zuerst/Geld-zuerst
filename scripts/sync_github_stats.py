#!/usr/bin/env python3
"""Generate unified, animated, auto-syncing GitHub profile SVGs (dark + light).

Outputs:
  - assets/harsh-profile.svg       (dark nocturne editorial theme — default)
  - assets/harsh-profile-light.svg (warm cotton-paper editorial theme)
  - assets/stats-data.json         (persisted last-known synced stats snapshot)

Uses ONLY the Python standard library so GitHub Actions never depends on pip.

Data sources (in priority order):
  1. GitHub GraphQL API when GITHUB_TOKEN or GH_TOKEN is set (full calendar,
     streaks, commits, PRs, issues, repos with pagination, stars, forks,
     followers, and byte-weighted top languages).
  2. Public GitHub REST API + public GitHub contributions calendar HTML
     (no token required — still gets real repos, stars, followers, heatmap,
     and streaks).
  3. Existing assets/stats-data.json snapshot (offline fallback so design
     regenerations or transient network blips never wipe real stats).

Flags:
  --offline     Render directly from assets/stats-data.json (skip network).
  --strict      Exit non-zero if live fetch fails (used in GitHub Actions).
  --placeholder Render an empty waiting-for-first-sync card if no cache exists.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DARK = os.path.join(ROOT, "assets", "harsh-profile.svg")
OUT_LIGHT = os.path.join(ROOT, "assets", "harsh-profile-light.svg")
CACHE_PATH = os.path.join(ROOT, "assets", "stats-data.json")
DEFAULT_USER = "Geld-zuerst"

USER_AGENT = "harsh-profile-sync/2.0"

MONTH_ABBR = [
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
]

THEMES: dict[str, dict] = {
    "dark": {
        "bg": "#0f0b08",
        "bg_glow": "#231911",
        "card_tint": "#17110c",
        "frame_outer": "#30271f",
        "frame_inner": "#201913",
        "rule": "#4a3f34",
        "rule_soft": "#2d251d",
        "ink": "#e6dcc7",
        "ink_soft": "#b6aa94",
        "ink_muted": "#8a7d6c",
        "accent": "#b8645b",
        "accent_soft": "#2a1916",
        "gold": "#c99d56",
        "leaf_1": "#74795f",
        "leaf_2": "#596047",
        "leaf_3": "#8b9072",
        "leaf_stroke": "#9da184",
        "trunk": "#6c5f50",
        "blossom": "#e2d8c3",
        "bird_body": "#dbd4c4",
        "bird_tail": "#b8b09e",
        "bird_wing": "#9c9689",
        "bird_eye": "#0f0b08",
        "pill_bg": "#1a140f",
        "pill_border": "#3a3026",
        "heat": ["#1c1510", "#4b2c27", "#7c423a", "#b06158", "#e6dcc7"],
        "langs": ["#b8645b", "#e6dcc7", "#c99d56", "#74795f", "#8f8576", "#66574b"],
    },
    "light": {
        "bg": "#f5efe4",
        "bg_glow": "#e9dfd0",
        "card_tint": "#ede5d7",
        "frame_outer": "#cec2ae",
        "frame_inner": "#dfd5c4",
        "rule": "#bfb29c",
        "rule_soft": "#d7ccb8",
        "ink": "#211b15",
        "ink_soft": "#54493d",
        "ink_muted": "#7a6d5e",
        "accent": "#a6453c",
        "accent_soft": "#efe0dc",
        "gold": "#a87b32",
        "leaf_1": "#657051",
        "leaf_2": "#4d563c",
        "leaf_3": "#7f8969",
        "leaf_stroke": "#444c36",
        "trunk": "#6a5948",
        "blossom": "#fffaf0",
        "bird_body": "#352e27",
        "bird_tail": "#52483e",
        "bird_wing": "#6b5f52",
        "bird_eye": "#f5efe4",
        "pill_bg": "#ece4d6",
        "pill_border": "#cec2ae",
        "heat": ["#e6dccb", "#d8b4ad", "#c27f76", "#a6453c", "#2d231b"],
        "langs": ["#a6453c", "#2d231b", "#a87b32", "#657051", "#827768", "#5f5246"],
    },
}

GRAPHQL_USER_QUERY = """
query($login: String!) {
  user(login: $login) {
    login
    followers { totalCount }
    repositories(first: 100, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) {
      totalCount
      pageInfo { hasNextPage endCursor }
      nodes {
        stargazerCount
        forkCount
        languages(first: 10, orderBy: { field: SIZE, direction: DESC }) {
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
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          firstDay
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

GRAPHQL_REPOS_PAGE_QUERY = """
query($login: String!, $cursor: String!) {
  user(login: $login) {
    repositories(first: 100, after: $cursor, ownerAffiliations: OWNER, isFork: false, privacy: PUBLIC) {
      pageInfo { hasNextPage endCursor }
      nodes {
        stargazerCount
        forkCount
        languages(first: 10, orderBy: { field: SIZE, direction: DESC }) {
          edges {
            size
            node { name }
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


def plural(n: int | None, singular: str, plural_form: str | None = None) -> str:
    if n is None:
        return singular
    word = singular if n == 1 else (plural_form or f"{singular}s")
    return f"{n:,} {word}"


def fmt_num(val: int | None, suffix: str = "") -> str:
    if val is None:
        return "—"
    return f"{val:,}{suffix}"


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
        # Allow today (final entry) to be 0 without breaking yesterday's active streak.
        if count > 0:
            current += 1
        elif i == len(days) - 1:
            continue
        else:
            break
    return current, longest


def graphql_request(query: str, variables: dict, token: str) -> dict:
    payload = json.dumps({"query": query, "variables": variables}).encode()
    req = urllib.request.Request(
        "https://api.github.com/graphql",
        data=payload,
        headers={
            "Authorization": f"bearer {token}",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
        },
    )
    with urllib.request.urlopen(req, timeout=25) as resp:
        data = json.loads(resp.read().decode())
    if data.get("errors"):
        raise RuntimeError(str(data["errors"]))
    return data["data"]


def fetch_graphql(username: str, token: str) -> dict:
    data = graphql_request(GRAPHQL_USER_QUERY, {"login": username}, token)
    user = data["user"]
    if not user:
        raise RuntimeError(f"GitHub user '{username}' not found")

    repo_conn = user["repositories"]
    repos = list(repo_conn["nodes"])
    page_info = repo_conn.get("pageInfo") or {}
    while page_info.get("hasNextPage") and page_info.get("endCursor"):
        extra = graphql_request(
            GRAPHQL_REPOS_PAGE_QUERY,
            {"login": username, "cursor": page_info["endCursor"]},
            token,
        )
        extra_conn = extra["user"]["repositories"]
        repos.extend(extra_conn["nodes"])
        page_info = extra_conn.get("pageInfo") or {}

    cc = user["contributionsCollection"]
    cal = cc["contributionCalendar"]
    weeks = cal["weeks"][-53:]
    flat_days = [d for w in cal["weeks"] for d in w["contributionDays"]]
    cur_streak, long_streak = compute_streaks(flat_days)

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
            top_langs.append([name, round(size * 100.0 / total_bytes, 1)])

    restricted = cc.get("restrictedContributionsCount") or 0
    total_commits = (cc.get("totalCommitContributions") or 0) + restricted

    week_starts = []
    for w in weeks:
        fd = w.get("firstDay")
        if not fd and w.get("contributionDays"):
            fd = w["contributionDays"][0].get("date")
        week_starts.append(fd or "")

    return {
        "username": user["login"],
        "synced": True,
        "contributions": cal["totalContributions"],
        "commits": total_commits,
        "prs": cc.get("totalPullRequestContributions", 0),
        "issues": cc.get("totalIssueContributions", 0),
        "repos": repo_conn["totalCount"],
        "stars": stars,
        "forks": forks,
        "followers": user["followers"]["totalCount"],
        "current_streak": cur_streak,
        "longest_streak": long_streak,
        "weeks": [
            [LEVEL_MAP.get(d["contributionLevel"], 0) for d in w["contributionDays"]]
            for w in weeks
        ],
        "week_starts": week_starts,
        "langs": top_langs,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "source": "GITHUB GRAPHQL API",
    }


def fetch_contributions_html(username: str) -> dict | None:
    """Parse GitHub's public contributions calendar fragment without a token."""
    url = f"https://github.com/users/{username}/contributions"
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read().decode("utf-8", errors="replace")

    day_pattern = re.compile(
        r'data-date="(\d{4}-\d{2}-\d{2})"[^>]*data-level="([0-4])"',
        re.IGNORECASE,
    )
    cells = day_pattern.findall(body)
    if not cells:
        return None

    # Attempt to read exact tooltip counts (e.g., "3 contributions on December 20th." or "No contributions on ...")
    count_map: dict[str, int] = {}
    for m in re.finditer(
        r'id="([^"]+)"[^>]*data-date="(\d{4}-\d{2}-\d{2})"[^>]*data-level="([0-4])"',
        body,
    ):
        cell_id, date_str, lvl = m.group(1), m.group(2), int(m.group(3))
        tip = re.search(rf'for="{re.escape(cell_id)}"[^>]*>([^<]+)</tool-tip>', body)
        if tip:
            txt = tip.group(1).strip()
            if txt.lower().startswith("no "):
                count_map[date_str] = 0
            else:
                num = re.search(r"(\d[\d,]*)", txt)
                count_map[date_str] = int(num.group(1).replace(",", "")) if num else (1 if lvl > 0 else 0)
        else:
            count_map[date_str] = 1 if lvl > 0 else 0

    unique_days: dict[str, int] = {}
    for date_str, lvl in cells:
        unique_days[date_str] = int(lvl)

    sorted_dates = sorted(unique_days.keys())
    flat_days = [
        {"date": d, "contributionCount": count_map.get(d, 1 if unique_days[d] > 0 else 0), "level": unique_days[d]}
        for d in sorted_dates
    ]

    total_match = re.search(r"([\d,]+)\s+contributions?\s+in\s+the\s+last\s+year", body, re.IGNORECASE)
    total_contrib = int(total_match.group(1).replace(",", "")) if total_match else sum(d["contributionCount"] for d in flat_days)
    cur_streak, long_streak = compute_streaks(flat_days)

    # Group days into Sunday-starting weeks
    weeks: list[list[int]] = []
    week_starts: list[str] = []
    cur_week: list[int] = []
    cur_start = ""
    for item in flat_days:
        d_obj = dt.date.fromisoformat(item["date"])
        # GitHub grid rows are Sun=0..Sat=6
        gh_weekday = (d_obj.weekday() + 1) % 7
        if gh_weekday == 0 and cur_week:
            weeks.append(cur_week)
            week_starts.append(cur_start)
            cur_week = []
            cur_start = ""
        if not cur_week:
            cur_start = item["date"]
        cur_week.append(item["level"])
    if cur_week:
        weeks.append(cur_week)
        week_starts.append(cur_start)

    weeks = weeks[-53:]
    week_starts = week_starts[-53:]

    return {
        "contributions": total_contrib,
        "current_streak": cur_streak,
        "longest_streak": long_streak,
        "weeks": weeks,
        "week_starts": week_starts,
    }


def fetch_rest(username: str) -> dict:
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    req = urllib.request.Request(f"https://api.github.com/users/{username}", headers=headers)
    with urllib.request.urlopen(req, timeout=20) as resp:
        profile = json.loads(resp.read().decode())

    repos: list[dict] = []
    page = 1
    while page <= 5:
        repos_req = urllib.request.Request(
            f"https://api.github.com/users/{username}/repos?per_page=100&type=owner&page={page}",
            headers=headers,
        )
        with urllib.request.urlopen(repos_req, timeout=20) as resp:
            batch = json.loads(resp.read().decode())
        if not batch:
            break
        repos.extend(batch)
        if len(batch) < 100:
            break
        page += 1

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
            top_langs.append([name, round(count * 100.0 / total_lang, 1)])

    cal_data = None
    try:
        cal_data = fetch_contributions_html(username)
    except (urllib.error.URLError, TimeoutError, ValueError):
        cal_data = None

    return {
        "username": profile.get("login", username),
        "synced": True,
        "contributions": cal_data["contributions"] if cal_data else None,
        "commits": None,
        "prs": None,
        "issues": None,
        "repos": profile.get("public_repos", 0),
        "stars": stars,
        "forks": forks,
        "followers": profile.get("followers", 0),
        "current_streak": cal_data["current_streak"] if cal_data else None,
        "longest_streak": cal_data["longest_streak"] if cal_data else None,
        "weeks": cal_data["weeks"] if cal_data else [],
        "week_starts": cal_data["week_starts"] if cal_data else [],
        "langs": top_langs,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "source": "GITHUB REST + CALENDAR" if cal_data else "GITHUB REST API",
    }


def load_cache() -> dict | None:
    if not os.path.exists(CACHE_PATH):
        return None
    try:
        with open(CACHE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict) and data.get("username"):
            return data
    except (OSError, json.JSONDecodeError):
        return None
    return None


def save_cache(stats: dict) -> None:
    os.makedirs(os.path.dirname(CACHE_PATH), exist_ok=True)
    with open(CACHE_PATH, "w", encoding="utf-8") as f:
        json.dump(stats, f, indent=2)
        f.write("\n")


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
        "week_starts": [],
        "langs": [],
        "updated_at": "PENDING FIRST SYNC",
        "source": "GITHUB ACTIONS",
    }


def render_leaf(x: float, y: float, rot: float, rx: float, ry: float, fill: str, stroke: str, begin: float) -> str:
    return (
        f'    <g transform="translate({x:.1f} {y:.1f}) rotate({rot:.1f})" fill="{fill}">'
        f'<ellipse cx="0" cy="0" rx="{rx:.1f}" ry="{ry:.1f}" stroke="{stroke}" stroke-width="0.7" opacity="0">'
        f'<animate attributeName="opacity" from="0" to="0.96" dur="0.55s" begin="{begin:.2f}s" fill="freeze"/>'
        f'<animateTransform attributeName="transform" type="scale" from="0.08" to="1" dur="0.72s" begin="{begin:.2f}s" '
        f'calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>'
        f'</ellipse></g>'
    )


def render_blossom(x: float, y: float, r: float, fill: str, center: str, begin: float) -> str:
    # 5 delicate rounded petals
    petals = "".join(
        f'<ellipse cx="0" cy="{-r * 0.95:.2f}" rx="{r * 0.62:.2f}" ry="{r * 0.85:.2f}" '
        f'transform="rotate({deg})"/>'
        for deg in (0, 72, 144, 216, 288)
    )
    return (
        f'    <g transform="translate({x:.1f} {y:.1f})">'
        f'<g opacity="0">'
        f'<animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="{begin:.2f}s" fill="freeze"/>'
        f'<animateTransform attributeName="transform" type="scale" from="0.1" to="1" dur="0.85s" begin="{begin:.2f}s" '
        f'calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>'
        f'<g fill="{fill}">{petals}</g>'
        f'<circle cx="0" cy="0" r="{r * 0.48:.2f}" fill="{center}"/>'
        f'</g></g>'
    )


def render_pills(items: list[str], x0: float, y0: float, max_w: float, t: dict) -> str:
    """Wrap rounded skill pills cleanly inside a column width."""
    parts = []
    cx = x0
    cy = y0
    pill_h = 26
    row_gap = 10
    col_gap = 8
    for label in items:
        est_w = max(56.0, len(label) * 7.1 + 26.0)
        if cx > x0 and (cx + est_w) > (x0 + max_w):
            cx = x0
            cy += pill_h + row_gap
        parts.append(
            f'      <rect x="{cx:.1f}" y="{cy:.1f}" width="{est_w:.1f}" height="{pill_h}" rx="13" '
            f'fill="{t["pill_bg"]}" stroke="{t["pill_border"]}" stroke-width="1"/>'
            f'<text x="{cx + est_w / 2:.1f}" y="{cy + 17.5:.1f}" fill="{t["ink_soft"]}" '
            f'font-family="-apple-system,BlinkMacSystemFont,\'Helvetica Neue\',Arial,sans-serif" '
            f'font-size="11.5" text-anchor="middle">{html.escape(label)}</text>'
        )
        cx += est_w + col_gap
    return "\n".join(parts)


def render_svg(stats: dict, theme_name: str = "dark") -> str:
    t = THEMES[theme_name]
    w, h = 1200, 2170
    mx = 64
    rx = 1136
    cw = rx - mx  # 1072
    user = html.escape(stats["username"])
    user_upper = user.upper()

    serif = "Georgia,'Palatino Linotype','Book Antiqua',serif"
    sans = "-apple-system,BlinkMacSystemFont,'Helvetica Neue',Arial,sans-serif"
    mono = "ui-monospace,'SFMono-Regular',Menlo,Consolas,monospace"

    # ---- Botanical tree elements (right side of hero, grounded on y=456 divider) ----
    leaf_specs = [
        # Left upper branch
        (940, 250, -32, 18, 7, t["leaf_1"], 1.95),
        (910, 218, 16, 17, 6.8, t["leaf_2"], 2.08),
        (886, 190, -40, 15, 6, t["leaf_1"], 2.20),
        (868, 172, 24, 13, 5.2, t["leaf_3"], 2.30),
        # Lower-left sweeping branch
        (916, 318, -20, 17, 6.5, t["leaf_1"], 2.12),
        (884, 294, -36, 15, 5.8, t["leaf_2"], 2.25),
        (856, 272, 18, 14, 5.5, t["leaf_3"], 2.36),
        # Right middle spray (second end) — lush extended foliage
        (1042, 254, 42, 17, 6.4, t["leaf_1"], 2.15),
        (1056, 270, -18, 15, 5.8, t["leaf_3"], 2.21),
        (1062, 238, -26, 16, 6, t["leaf_2"], 2.26),
        (1078, 250, 32, 16, 6, t["leaf_1"], 2.31),
        (1082, 224, 30, 15, 5.8, t["leaf_3"], 2.36),
        (1098, 238, -24, 15, 5.6, t["leaf_2"], 2.41),
        (1100, 206, -38, 14, 5.4, t["leaf_1"], 2.46),
        (1118, 218, 26, 15, 5.7, t["leaf_3"], 2.50),
        (1122, 194, -22, 14, 5.4, t["leaf_2"], 2.55),
        (1138, 202, 34, 13.5, 5.2, t["leaf_1"], 2.60),
        (1144, 180, -32, 12.5, 4.8, t["leaf_3"], 2.64),
        # Lower-right secondary twig (second end)
        (1038, 308, 28, 16, 6, t["leaf_2"], 2.28),
        (1060, 298, -32, 15.5, 5.8, t["leaf_1"], 2.35),
        (1082, 286, 22, 15, 5.6, t["leaf_3"], 2.42),
        (1104, 274, -28, 14, 5.4, t["leaf_2"], 2.49),
        (1122, 260, 36, 13, 5, t["leaf_1"], 2.56),
        # Upper trunk / crown spine (fuller second-end tip)
        (1038, 198, -50, 16, 6, t["leaf_2"], 2.32),
        (1058, 184, 28, 16, 6.2, t["leaf_1"], 2.42),
        (1076, 166, -30, 17, 6.5, t["leaf_3"], 2.50),
        (1092, 152, 24, 16, 6, t["leaf_2"], 2.58),
        (1104, 136, -42, 15, 5.8, t["leaf_1"], 2.66),
        (1118, 122, 34, 15, 5.6, t["leaf_3"], 2.74),
        (1130, 110, -28, 14, 5.4, t["leaf_2"], 2.82),
        (1136, 130, 44, 15, 5.6, t["leaf_1"], 2.85),
        (1144, 100, 20, 13, 5, t["leaf_1"], 2.90),
        (1154, 114, -36, 13.5, 5.2, t["leaf_3"], 2.94),
        (1162, 96, 30, 13, 4.8, t["leaf_2"], 2.98),
        (1170, 86, -24, 12, 4.6, t["leaf_1"], 3.02),
        # Upper-left delicate twig off crown
        (1018, 162, -24, 15, 5.8, t["leaf_1"], 2.52),
        (1002, 146, 32, 14, 5.4, t["leaf_3"], 2.62),
        (986, 136, -38, 13, 5, t["leaf_2"], 2.72),
    ]
    leaves_svg = "\n".join(
        render_leaf(lx, ly, rot, lrx, lry, fill, t["leaf_stroke"], begin)
        for lx, ly, rot, lrx, lry, fill, begin in leaf_specs
    )

    blossoms_svg = "\n".join([
        render_blossom(1046, 206, 5.2, t["blossom"], t["gold"], 2.85),
        render_blossom(948, 268, 4.6, t["blossom"], t["gold"], 3.05),
        render_blossom(1102, 144, 4.4, t["blossom"], t["gold"], 3.18),
        render_blossom(882, 186, 3.8, t["blossom"], t["gold"], 3.30),
        render_blossom(1078, 226, 4.0, t["blossom"], t["gold"], 3.42),
        render_blossom(1126, 198, 4.1, t["blossom"], t["gold"], 3.50),
        render_blossom(1096, 278, 3.9, t["blossom"], t["gold"], 3.58),
    ])

    # ---- Selected projects (2x3 open editorial grid) ----
    projects = [
        (
            "Flowlytics",
            "LIVE",
            True,
            "All-in-one productivity & data tracker for",
            "habits, metrics, and solo or shared work.",
            "PRODUCTIVITY  ·  HABITS  ·  BASE44",
        ),
        (
            "InfluenceOrbit",
            "LIVE",
            True,
            "Strategic influencer marketing agency connecting",
            "brands with vetted creators for ROI campaigns.",
            "MARKETING  ·  INDIA  ·  LOVABLE",
        ),
        (
            "Creonex Command Hub",
            "LIVE",
            True,
            "Centralized command hub dashboard to manage",
            "workflows, operations, and daily tasks.",
            "DASHBOARD  ·  OPS  ·  BASE44",
        ),
        (
            "Monoline",
            "IN BUILD",
            False,
            "Premium performance footwear brand & storefront",
            "for running, lifestyle, and trail shoes.",
            "E-COMMERCE  ·  BRAND  ·  LOVABLE",
        ),
        (
            "Daily Learning Companion",
            "CODE",
            False,
            "Zero-dependency Python CLI with streaks,",
            "category stats, history, and 1,050 topics.",
            "PYTHON  ·  CLI  ·  HABIT TRACKING",
        ),
        (
            "Inventory Management System",
            "CODE",
            False,
            "Object-oriented Python CLI keeping stock counts,",
            "purchases, and product records in sync.",
            "PYTHON  ·  CLI  ·  CRUD",
        ),
    ]

    projects_svg_parts = []
    for i, (title, badge, is_live, line1, line2, tags) in enumerate(projects):
        col = i % 2
        row = i // 2
        px = 64 if col == 0 else 632
        p_right = 568 if col == 0 else 1136
        py = 900 + row * 122
        begin = 0.55 + i * 0.1
        badge_color = t["accent"] if is_live else t["gold"] if badge == "IN BUILD" else t["ink_muted"]
        badge_w = max(62.0, len(badge) * 7.6 + 30.0)
        bx = p_right - badge_w
        projects_svg_parts.append(
            f'''    <g opacity="0">
      <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="{begin:.2f}s" fill="freeze"/>
      <animateTransform attributeName="transform" type="translate" from="0 10" to="0 0" dur="0.6s" begin="{begin:.2f}s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
      <text x="{px}" y="{py + 38}" fill="{t["ink"]}" font-family="{serif}" font-size="23.5">{html.escape(title)}</text>
      <rect x="{bx:.1f}" y="{py + 21}" width="{badge_w:.1f}" height="20" rx="10" fill="{t["pill_bg"]}" stroke="{t["pill_border"]}" stroke-width="0.9"/>
      <circle cx="{bx + 12:.1f}" cy="{py + 31}" r="2.7" fill="{badge_color}"/>
      <text x="{bx + 21:.1f}" y="{py + 34.4}" fill="{t["ink_soft"]}" font-family="{sans}" font-size="9.2" letter-spacing="1.2" text-anchor="start">{html.escape(badge)}</text>
      <text x="{px}" y="{py + 66}" fill="{t["ink_soft"]}" font-family="{serif}" font-size="14">{html.escape(line1)}</text>
      <text x="{px}" y="{py + 86}" fill="{t["ink_soft"]}" font-family="{serif}" font-size="14">{html.escape(line2)}</text>
      <text x="{px}" y="{py + 109}" fill="{t["accent"]}" font-family="{sans}" font-size="10" letter-spacing="1.8">{html.escape(tags)}</text>
    </g>'''
        )

    # ---- Stack pills (3 balanced columns) ----
    pills_frontend = render_pills(["Python", "HTML", "CSS", "JavaScript", "React"], 64, 1450, 324, t)
    pills_data = render_pills(["SQL", "Data Analysis", "Dashboards", "Spreadsheets"], 440, 1450, 324, t)
    pills_tools = render_pills(["Git", "GitHub", "VS Code", "Docker", "Lovable", "Base44"], 816, 1450, 320, t)

    # ---- GitHub KPI row ----
    contrib_sub = (
        f'{fmt_num(stats["commits"])} commits · {fmt_num(stats["prs"])} PRs'
        if stats.get("commits") is not None
        else "Last 52 weeks"
    )
    if stats.get("issues"):
        contrib_sub += f' · {fmt_num(stats["issues"])} issues'

    kpis = [
        (
            "CONTRIBUTIONS (1Y)",
            fmt_num(stats.get("contributions")),
            contrib_sub,
        ),
        (
            "PUBLIC REPOS",
            fmt_num(stats.get("repos")),
            plural(stats.get("followers"), "follower") if stats.get("followers") is not None else "Owned repositories",
        ),
        (
            "STARS EARNED",
            fmt_num(stats.get("stars")),
            plural(stats.get("forks"), "fork") if stats.get("forks") is not None else "Across public repos",
        ),
        (
            "CURRENT STREAK",
            fmt_num(stats.get("current_streak"), "d") if stats.get("current_streak") is not None else "—",
            f'Longest: {fmt_num(stats.get("longest_streak"), "d")}'
            if stats.get("longest_streak") is not None
            else "Daily contribution run",
        ),
    ]

    kpi_svg_parts = []
    col_w = cw / 4
    for idx, (label, value, sub) in enumerate(kpis):
        x = mx + idx * col_w
        tx = x + (24 if idx > 0 else 0)
        delay = 0.75 + idx * 0.1
        if idx > 0:
            kpi_svg_parts.append(
                f'    <line x1="{x:.1f}" y1="1624" x2="{x:.1f}" y2="1692" stroke="{t["rule_soft"]}" stroke-width="1"/>'
            )
        val_color = t["gold"] if idx == 3 and stats.get("current_streak") else t["ink"]
        kpi_svg_parts.append(
            f'''    <g opacity="0">
      <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="{delay:.2f}s" fill="freeze"/>
      <animateTransform attributeName="transform" type="translate" from="0 8" to="0 0" dur="0.6s" begin="{delay:.2f}s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
      <text x="{tx:.1f}" y="1639" fill="{t["accent"]}" font-family="{sans}" font-size="10" letter-spacing="2">{html.escape(label)}</text>
      <text x="{tx:.1f}" y="1675" fill="{val_color}" font-family="{serif}" font-size="34">{html.escape(value)}</text>
      <text x="{tx:.1f}" y="1694" fill="{t["ink_muted"]}" font-family="{sans}" font-size="11">{html.escape(sub)}</text>
    </g>'''
        )

    # ---- 53-week contribution heatmap grid with month & weekday labels ----
    cell = 13.8
    pitch_x = 19.85
    pitch_y = 18.2
    grid_x0 = 88.0
    grid_y0 = 1766.0
    weeks = stats.get("weeks") or []
    week_starts = stats.get("week_starts") or []
    has_cal = bool(weeks)
    num_cols = 53

    # Month labels derived from week_starts
    month_labels_svg = []
    if week_starts:
        last_month = None
        last_label_x = -999.0
        for col, ds in enumerate(week_starts[:num_cols]):
            if not ds:
                continue
            try:
                m_idx = int(ds[5:7]) - 1
            except (ValueError, IndexError):
                continue
            cx = grid_x0 + col * pitch_x
            if m_idx != last_month and (cx - last_label_x) >= 48:
                month_labels_svg.append(
                    f'      <text x="{cx:.1f}" y="1757" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10">{MONTH_ABBR[m_idx]}</text>'
                )
                last_label_x = cx
            last_month = m_idx

    weekday_labels_svg = "".join(
        f'      <text x="64" y="{grid_y0 + r * pitch_y + 10.5:.1f}" fill="{t["ink_muted"]}" font-family="{sans}" font-size="9.5">{lbl}</text>'
        for r, lbl in ((1, "M"), (3, "W"), (5, "F"))
    )

    heat = t["heat"]
    cells_svg_parts = []
    for col in range(num_cols):
        cx = grid_x0 + col * pitch_x
        delay = 0.9 + col * 0.014
        week_data = weeks[col] if has_cal and col < len(weeks) else None
        col_rects = []
        for row in range(7):
            cy = grid_y0 + row * pitch_y
            if week_data is not None and row < len(week_data):
                lvl = max(0, min(4, int(week_data[row])))
                color = heat[lvl]
            else:
                color = heat[0]
            col_rects.append(
                f'<rect x="{cx:.1f}" y="{cy:.1f}" width="{cell:.1f}" height="{cell:.1f}" rx="2.8" fill="{color}"/>'
            )
        if has_cal:
            cells_svg_parts.append(
                f'    <g opacity="0"><animate attributeName="opacity" from="0" to="1" dur="0.32s" begin="{delay:.2f}s" fill="freeze"/>{"".join(col_rects)}</g>'
            )
        else:
            wave_begin = 1.0 + col * 0.06
            cells_svg_parts.append(
                f'    <g opacity="0.45"><animate attributeName="opacity" values="0.35;0.9;0.35" dur="4s" begin="{wave_begin:.2f}s" repeatCount="indefinite"/>{"".join(col_rects)}</g>'
            )

    # ---- Top languages segmented bar ----
    bar_x = 64.0
    bar_y = 1924.0
    bar_w = 1072.0
    bar_h = 9.0
    langs = stats.get("langs") or []
    lang_palette = t["langs"]
    lang_bar_parts = []
    lang_legend_parts = []

    if langs:
        total_pct = sum(float(p) for _, p in langs) or 100.0
        cur_x = bar_x
        legend_x = bar_x
        for i, (name, pct) in enumerate(langs):
            pct_f = float(pct)
            seg_w = max(5.0, bar_w * (pct_f / total_pct))
            if i == len(langs) - 1:
                seg_w = max(5.0, (bar_x + bar_w) - cur_x)
            color = lang_palette[i % len(lang_palette)]
            lang_bar_parts.append(
                f'      <rect x="{cur_x:.1f}" y="{bar_y:.1f}" width="{seg_w:.1f}" height="{bar_h:.1f}" fill="{color}"/>'
            )
            cur_x += seg_w

            label_text = f"{name}  {pct_f:.1f}%"
            lang_legend_parts.append(
                f'      <circle cx="{legend_x + 4:.1f}" cy="1951" r="3.8" fill="{color}"/>'
                f'<text x="{legend_x + 14:.1f}" y="1955" fill="{t["ink_soft"]}" font-family="{sans}" font-size="11.5">{html.escape(label_text)}</text>'
            )
            legend_x += max(118.0, len(label_text) * 7.2 + 34.0)
    else:
        lang_bar_parts.append(
            f'      <rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="{bar_w:.1f}" height="{bar_h:.1f}" rx="4.5" fill="{heat[0]}"/>'
        )
        lang_legend_parts.append(
            f'      <text x="{bar_x:.1f}" y="1955" fill="{t["ink_muted"]}" font-family="{sans}" font-size="11.5">'
            f'Language breakdown updates automatically on each GitHub Actions sync.</text>'
        )

    legend_swatches = "".join(
        f'<rect x="{1016 + i * 16}" y="1726" width="11" height="11" rx="2.2" fill="{c}"/>'
        for i, c in enumerate(heat)
    )

    updated_label = html.escape(stats.get("updated_at", "PENDING"))
    source_label = html.escape(stats.get("source", "GITHUB ACTIONS"))
    footer_sync = f"SYNCED {updated_label} · {source_label}"

    # ---- Quick links & directory strip (moved from README into SVG) ----
    directory_links = [
        ("Flowlytics", "https://flowlytics.base44.app/", t["accent"]),
        ("InfluenceOrbit", "https://influenceorbit-org.lovable.app", t["accent"]),
        ("Creonex", "https://creonex-command-hub.base44.app", t["accent"]),
        ("Monoline", "https://monoline-1.lovable.app", t["gold"]),
        ("Daily Learning", "https://github.com/Geld-zuerst/Daily-learning-companion", t["ink_muted"]),
        ("Inventory CLI", "https://github.com/Geld-zuerst/Inventory-Management-System", t["ink_muted"]),
        ("Email", "mailto:harsh.tiwari7112@gmail.com", t["accent"]),
        ("GitHub", f"https://github.com/{user}", t["ink_soft"]),
    ]
    link_gap = 12.0
    pill_h = 30.0
    pill_widths = [max(72.0, len(lbl) * 6.5 + 38.0) for lbl, _, _ in directory_links]
    total_links_w = sum(pill_widths) + link_gap * (len(directory_links) - 1)
    link_x = mx + (cw - total_links_w) / 2.0
    link_y = 2040.0
    directory_svg_parts = []
    for (lbl, href, dot_color), pw in zip(directory_links, pill_widths):
        safe_href = html.escape(href, quote=True)
        safe_lbl = html.escape(lbl)
        directory_svg_parts.append(
            f'    <a href="{safe_href}" target="_blank">'
            f'<rect x="{link_x:.1f}" y="{link_y:.1f}" width="{pw:.1f}" height="{pill_h:.1f}" rx="15" '
            f'fill="{t["pill_bg"]}" stroke="{t["pill_border"]}" stroke-width="1"/>'
            f'<circle cx="{link_x + 14.0:.1f}" cy="{link_y + pill_h / 2:.1f}" r="2.8" fill="{dot_color}"/>'
            f'<text x="{link_x + 24.0:.1f}" y="{link_y + 19.0:.1f}" fill="{t["ink_soft"]}" '
            f'font-family="{sans}" font-size="11.5">{safe_lbl}</text>'
            f'</a>'
        )
        link_x += pw + link_gap
    directory_svg = "\n".join(directory_svg_parts)

    # Corner registration ticks for editorial print finish
    ticks_svg = (
        f'<g stroke="{t["accent"]}" stroke-width="1.2" opacity="0.55">'
        f'<path d="M18 32 L18 18 L32 18" fill="none"/>'
        f'<path d="M1168 18 L1182 18 L1182 32" fill="none"/>'
        f'<path d="M18 {h - 32} L18 {h - 18} L32 {h - 18}" fill="none"/>'
        f'<path d="M1168 {h - 18} L1182 {h - 18} L1182 {h - 32}" fill="none"/>'
        f'</g>'
    )

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}" viewBox="0 0 {w} {h}" role="img" aria-label="Harsh Tiwari — Portfolio and live GitHub stats for {user}">
  <title>Harsh Tiwari — Python Developer, Product Builder &amp; Live GitHub Stats</title>
  <defs>
    <radialGradient id="hero-glow" cx="84%" cy="12%" r="36%">
      <stop offset="0%" stop-color="{t["bg_glow"]}" stop-opacity="0.95"/>
      <stop offset="100%" stop-color="{t["bg"]}" stop-opacity="0"/>
    </radialGradient>
    <radialGradient id="stats-glow" cx="50%" cy="79%" r="45%">
      <stop offset="0%" stop-color="{t["bg_glow"]}" stop-opacity="0.55"/>
      <stop offset="100%" stop-color="{t["bg"]}" stop-opacity="0"/>
    </radialGradient>
    <clipPath id="lang-bar-clip">
      <rect x="{bar_x:.1f}" y="{bar_y:.1f}" width="0" height="{bar_h:.1f}" rx="4.5">
        <animate attributeName="width" from="0" to="{bar_w:.1f}" dur="1.1s" begin="1.35s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
      </rect>
    </clipPath>
    <clipPath id="hero-clip">
      <rect x="0" y="66" width="1200" height="390"/>
    </clipPath>
  </defs>

  <!-- Unified continuous editorial canvas -->
  <rect width="{w}" height="{h}" fill="{t["bg"]}"/>
  <rect width="{w}" height="{h}" fill="url(#hero-glow)"/>
  <rect width="{w}" height="{h}" fill="url(#stats-glow)"/>
  <rect x="0.75" y="0.75" width="{w - 1.5}" height="{h - 1.5}" fill="none" stroke="{t["frame_outer"]}" stroke-width="1.5"/>
  <rect x="18" y="18" width="{w - 36}" height="{h - 36}" fill="none" stroke="{t["frame_inner"]}" stroke-width="1"/>
  {ticks_svg}

  <!-- ================= MASTHEAD BAR ================= -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="0.05s" fill="freeze"/>
    <circle cx="69" cy="43.5" r="3.5" fill="{t["accent"]}">
      <animate attributeName="opacity" values="1;0.35;1" dur="3.2s" repeatCount="indefinite"/>
    </circle>
    <text x="82" y="47" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.6">PORTFOLIO  ·  EDITION 2026</text>
    <text x="1136" y="47" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.2" text-anchor="end">{user_upper}  ·  INDIA  ·  OPEN TO COLLABORATE</text>
  </g>
  <line x1="64" y1="66" x2="1136" y2="66" stroke="{t["rule"]}" stroke-width="1" stroke-dasharray="1072" stroke-dashoffset="1072">
    <animate attributeName="stroke-dashoffset" from="1072" to="0" dur="0.9s" begin="0.05s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
  </line>

  <!-- ================= HERO ================= -->
  <g clip-path="url(#hero-clip)">
    <!-- Ambient drifting ink motes -->
    <g fill="{t["gold"]}">
      <circle cx="1142" cy="112" r="1.7" opacity="0">
        <animate attributeName="opacity" values="0;0.42;0.42;0" keyTimes="0;0.15;0.82;1" dur="13s" begin="3.6s" repeatCount="indefinite"/>
        <animateTransform attributeName="transform" type="translate" from="0 0" to="-220 155" dur="13s" begin="3.6s" repeatCount="indefinite"/>
      </circle>
      <circle cx="1078" cy="168" r="1.4" opacity="0">
        <animate attributeName="opacity" values="0;0.34;0.34;0" keyTimes="0;0.18;0.8;1" dur="15s" begin="5.0s" repeatCount="indefinite"/>
        <animateTransform attributeName="transform" type="translate" from="0 0" to="-260 120" dur="15s" begin="5.0s" repeatCount="indefinite"/>
      </circle>
      <circle cx="980" cy="212" r="1.3" opacity="0">
        <animate attributeName="opacity" values="0;0.28;0.28;0" keyTimes="0;0.2;0.78;1" dur="12s" begin="6.2s" repeatCount="indefinite"/>
        <animateTransform attributeName="transform" type="translate" from="0 0" to="-190 95" dur="12s" begin="6.2s" repeatCount="indefinite"/>
      </circle>
    </g>

    <!-- Drifting falling blossoms -->
    <g fill="{t["blossom"]}">
      <ellipse cx="1064" cy="196" rx="4.2" ry="2.2" opacity="0">
        <animate attributeName="opacity" values="0;0.75;0.7;0" keyTimes="0;0.12;0.8;1" dur="11s" begin="4.2s" repeatCount="indefinite"/>
        <animateTransform attributeName="transform" type="translate" values="0 0;-85 92;-175 186;-235 255" dur="11s" begin="4.2s" repeatCount="indefinite"/>
      </ellipse>
      <ellipse cx="1116" cy="146" rx="3.8" ry="2" opacity="0">
        <animate attributeName="opacity" values="0;0.65;0.6;0" keyTimes="0;0.14;0.82;1" dur="14s" begin="7.4s" repeatCount="indefinite"/>
        <animateTransform attributeName="transform" type="translate" values="0 0;-70 110;-165 210;-215 305" dur="14s" begin="7.4s" repeatCount="indefinite"/>
      </ellipse>
    </g>

    <!-- Organic ink branch & twigs -->
    <g stroke="{t["trunk"]}" stroke-linecap="round" fill="none" opacity="0.88">
      <g stroke-width="4.2" stroke-dasharray="460" stroke-dashoffset="460">
        <path d="M976 458 C954 385 984 344 1002 292 C1020 240 1054 206 1094 142 C1114 114 1134 102 1152 94"/>
        <animate attributeName="stroke-dashoffset" from="460" to="0" dur="2.1s" begin="0.15s" calcMode="spline" keyTimes="0;1" keySplines="0.25 0.1 0.25 1" fill="freeze"/>
      </g>
      <g stroke-width="2.8" stroke-dasharray="200" stroke-dashoffset="200">
        <path d="M1002 292 C956 270 924 236 878 186"/>
        <path d="M1023 248 C1064 236 1106 216 1144 184"/>
        <path d="M990 322 C1040 310 1082 288 1122 260"/>
        <path d="M982 344 C938 332 904 308 860 274"/>
        <path d="M1050 198 C1024 176 1006 154 982 134"/>
        <animate attributeName="stroke-dashoffset" from="200" to="0" dur="1.45s" begin="0.95s" calcMode="spline" keyTimes="0;1" keySplines="0.25 0.1 0.25 1" fill="freeze"/>
      </g>
    </g>

    <!-- Multi-toned sage foliage -->
{leaves_svg}

    <!-- Blossoms -->
{blossoms_svg}

    <!-- Flying bird enters from the left edge and settles delicately onto the upper fork -->
    <g fill="{t["bird_body"]}" opacity="0">
      <animate attributeName="opacity" from="0" to="1" dur="0.25s" begin="0.55s" fill="freeze"/>
      <animateMotion dur="3.6s" begin="0.55s" calcMode="spline" keyTimes="0;1" keySplines="0.22 0.61 0.36 1" fill="freeze" path="M-40,104 C190,78 460,84 710,108 C840,122 938,172 1028,224"/>
      <g>
        <animateTransform attributeName="transform" type="translate" values="0 0;0 -1.6;0 0" dur="3.4s" begin="4.3s" repeatCount="indefinite"/>
        <ellipse cx="0" cy="0" rx="14.5" ry="8.5"/>
        <path d="M-13 0 L-25 -7.5 L-17 5 Z" fill="{t["bird_tail"]}"/>
        <circle cx="9.5" cy="-3" r="5.6"/>
        <path d="M14 -4 L22 -1.2 L14 1 Z" fill="{t["gold"]}"/>
        <circle cx="11.5" cy="-4" r="1.2" fill="{t["bird_eye"]}"/>
        <g transform="translate(-2 0)" fill="{t["bird_wing"]}">
          <path d="M-4 -3 C-19 -21 -36 -9 -19 3 Z">
            <animateTransform attributeName="transform" type="rotate" values="-12 0 0;18 0 0;-12 0 0" dur="0.34s" begin="0.55s" repeatCount="11"/>
          </path>
        </g>
      </g>
    </g>
  </g>

  <!-- Hero typography -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.65s" begin="0.15s" fill="freeze"/>
    <animateTransform attributeName="transform" type="translate" from="0 10" to="0 0" dur="0.7s" begin="0.15s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
    <text x="64" y="136" fill="{t["accent"]}" font-family="{sans}" font-size="11.5" letter-spacing="3.6">PYTHON DEVELOPER  ·  PRODUCT BUILDER  ·  INDIA</text>
  </g>
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.75s" begin="0.3s" fill="freeze"/>
    <animateTransform attributeName="transform" type="translate" from="0 14" to="0 0" dur="0.8s" begin="0.3s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
    <text x="64" y="218" fill="{t["ink"]}" font-family="{serif}" font-size="76">Harsh Tiwari</text>
  </g>
  <line x1="64" y1="240" x2="148" y2="240" stroke="{t["accent"]}" stroke-width="2" stroke-dasharray="84" stroke-dashoffset="84">
    <animate attributeName="stroke-dashoffset" from="84" to="0" dur="0.65s" begin="0.55s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
  </line>
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.7s" begin="0.62s" fill="freeze"/>
    <animateTransform attributeName="transform" type="translate" from="0 8" to="0 0" dur="0.7s" begin="0.62s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
    <text x="64" y="280" fill="{t["ink"]}" font-family="{serif}" font-size="21.5" font-style="italic">I create useful digital products and data tools.</text>
    <text x="64" y="313" fill="{t["ink_soft"]}" font-family="{serif}" font-size="14.5">Combining AI-assisted workflows with hands-on Python, SQL &amp; automation.</text>
  </g>

  <!-- Hero metadata strip -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.65s" begin="0.85s" fill="freeze"/>
    <line x1="64" y1="348" x2="720" y2="348" stroke="{t["rule_soft"]}" stroke-width="1"/>
    <text x="64" y="374" fill="{t["ink_muted"]}" font-family="{sans}" font-size="9.5" letter-spacing="2">PROFILE</text>
    <text x="64" y="396" fill="{t["ink"]}" font-family="{serif}" font-size="16">Developer &amp; Builder</text>
    <line x1="258" y1="364" x2="258" y2="402" stroke="{t["rule_soft"]}" stroke-width="1"/>
    <text x="282" y="374" fill="{t["ink_muted"]}" font-family="{sans}" font-size="9.5" letter-spacing="2">SHIPPED</text>
    <text x="282" y="396" fill="{t["ink"]}" font-family="{serif}" font-size="16">66 projects</text>
    <line x1="428" y1="364" x2="428" y2="402" stroke="{t["rule_soft"]}" stroke-width="1"/>
    <text x="452" y="374" fill="{t["ink_muted"]}" font-family="{sans}" font-size="9.5" letter-spacing="2">FOCUS</text>
    <text x="452" y="396" fill="{t["ink"]}" font-family="{serif}" font-size="16">Data, automation &amp; products</text>
  </g>

  <!-- Divider into Practice & Journey -->
  <line x1="64" y1="456" x2="1136" y2="456" stroke="{t["rule"]}" stroke-width="1.2" stroke-dasharray="1072" stroke-dashoffset="1072">
    <animate attributeName="stroke-dashoffset" from="1072" to="0" dur="0.95s" begin="0.35s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
  </line>

  <!-- ================= PRACTICE & JOURNEY ================= -->
  <g stroke="{t["rule_soft"]}" stroke-width="1" fill="none">
    <line x1="418" y1="490" x2="418" y2="800"/>
    <line x1="786" y1="490" x2="786" y2="800"/>
  </g>

  <!-- Column headers -->
  <g font-family="{sans}" font-size="10.5" fill="{t["accent"]}" letter-spacing="2.8" opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="0.45s" fill="freeze"/>
    <text x="64" y="502">01 · SERVICES</text>
    <line x1="64" y1="513" x2="94" y2="513" stroke="{t["accent"]}" stroke-width="1.4"/>
    <text x="444" y="502">02 · AI-ASSISTED BUILDING</text>
    <line x1="444" y1="513" x2="474" y2="513" stroke="{t["accent"]}" stroke-width="1.4"/>
    <text x="814" y="502">03 · CODING JOURNEY</text>
    <line x1="814" y1="513" x2="844" y2="513" stroke="{t["accent"]}" stroke-width="1.4"/>
  </g>

  <!-- Column 1: Services -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="0.55s" fill="freeze"/>
    <text x="64" y="556" fill="{t["ink"]}" font-family="{serif}" font-size="25.5">Websites &amp; applications</text>
    <text x="64" y="592" fill="{t["ink_soft"]}" font-family="{serif}" font-size="14.5">
      <tspan x="64" dy="0">Complete digital products, from</tspan>
      <tspan x="64" dy="23">intuitive interfaces to reliable</tspan>
      <tspan x="64" dy="23">data workflows &amp; clean structure.</tspan>
    </text>
    <g font-family="{sans}" font-size="12" fill="{t["ink_muted"]}">
      <text x="64" y="694"><tspan fill="{t["accent"]}">—</tspan>  Maintainable Python &amp; web apps</text>
      <text x="64" y="724"><tspan fill="{t["accent"]}">—</tspan>  Dashboards &amp; automated pipelines</text>
      <text x="64" y="754"><tspan fill="{t["accent"]}">—</tspan>  Thoughtful UX &amp; clear architecture</text>
    </g>
  </g>

  <!-- Column 2: AI-assisted building -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="0.68s" fill="freeze"/>
    <text x="444" y="556" fill="{t["ink"]}" font-family="{serif}" font-size="25.5">Prototype &amp; improve</text>
    <text x="444" y="592" fill="{t["ink_soft"]}" font-family="{serif}" font-size="14.5">
      <tspan x="444" dy="0">Modern AI-accelerated workflows</tspan>
      <tspan x="444" dy="23">to prototype faster while keeping</tspan>
      <tspan x="444" dy="23">quality &amp; usefulness in focus.</tspan>
    </text>
    <g font-family="{sans}" font-size="12" fill="{t["ink_muted"]}">
      <text x="444" y="694"><tspan fill="{t["accent"]}">—</tspan>  Plan first, learn fast, ship daily</text>
      <text x="444" y="724"><tspan fill="{t["accent"]}">—</tspan>  Engineering judgment &amp; review</text>
      <text x="444" y="754"><tspan fill="{t["accent"]}">—</tspan>  Iterative, real-world execution</text>
    </g>
  </g>

  <!-- Column 3: Coding journey timeline -->
  <line x1="822" y1="548" x2="822" y2="752" stroke="{t["rule"]}" stroke-width="1.3" stroke-dasharray="204" stroke-dashoffset="204">
    <animate attributeName="stroke-dashoffset" from="204" to="0" dur="1.0s" begin="0.72s" calcMode="spline" keyTimes="0;1" keySplines="0.22 1 0.36 1" fill="freeze"/>
  </line>
  <g font-family="{serif}">
    <g opacity="0">
      <animate attributeName="opacity" from="0" to="1" dur="0.5s" begin="0.75s" fill="freeze"/>
      <circle cx="822" cy="548" r="3.8" fill="{t["accent"]}"/>
      <text x="840" y="553" fill="{t["ink"]}" font-size="15.5">First steps</text>
      <text x="840" y="574" fill="{t["ink_muted"]}" font-family="{sans}" font-size="12">Programming &amp; problem-solving</text>
    </g>
    <g opacity="0">
      <animate attributeName="opacity" from="0" to="1" dur="0.5s" begin="0.9s" fill="freeze"/>
      <circle cx="822" cy="616" r="3.8" fill="{t["accent"]}"/>
      <text x="840" y="621" fill="{t["ink"]}" font-size="15.5">Python &amp; data</text>
      <text x="840" y="642" fill="{t["ink_muted"]}" font-family="{sans}" font-size="12">CLI tools, SQL &amp; analysis</text>
    </g>
    <g opacity="0">
      <animate attributeName="opacity" from="0" to="1" dur="0.5s" begin="1.05s" fill="freeze"/>
      <circle cx="822" cy="684" r="3.8" fill="{t["accent"]}"/>
      <text x="840" y="689" fill="{t["ink"]}" font-size="15.5">AI-assisted builds</text>
      <text x="840" y="710" fill="{t["ink_muted"]}" font-family="{sans}" font-size="12">Shipped with Lovable &amp; Base44</text>
    </g>
    <g opacity="0">
      <animate attributeName="opacity" from="0" to="1" dur="0.5s" begin="1.2s" fill="freeze"/>
      <circle cx="822" cy="752" r="5" fill="none" stroke="{t["accent"]}" stroke-width="1.4" opacity="0">
        <animate attributeName="r" values="4;11;4" dur="2.8s" begin="1.5s" repeatCount="indefinite"/>
        <animate attributeName="opacity" values="0.8;0;0.8" dur="2.8s" begin="1.5s" repeatCount="indefinite"/>
      </circle>
      <circle cx="822" cy="752" r="4.2" fill="{t["accent"]}"/>
      <text x="840" y="757" fill="{t["ink"]}" font-size="15.5">Now</text>
      <text x="840" y="778" fill="{t["ink_muted"]}" font-family="{sans}" font-size="12">Building, automating &amp; improving</text>
    </g>
  </g>

  <!-- Divider into Selected Work -->
  <line x1="64" y1="836" x2="1136" y2="836" stroke="{t["rule"]}" stroke-width="1.2"/>

  <!-- ================= SELECTED WORK ================= -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="0.45s" fill="freeze"/>
    <text x="64" y="882" fill="{t["accent"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.8">04 · SELECTED WORK</text>
    <text x="1136" y="882" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.2" text-anchor="end">06 FEATURED  ·  66 TOTAL PROJECTS</text>
  </g>
  <line x1="64" y1="900" x2="1136" y2="900" stroke="{t["rule_soft"]}" stroke-width="1"/>
  <line x1="600" y1="900" x2="600" y2="1266" stroke="{t["rule_soft"]}" stroke-width="1"/>
  <line x1="64" y1="1022" x2="568" y2="1022" stroke="{t["rule_soft"]}" stroke-width="1"/>
  <line x1="632" y1="1022" x2="1136" y2="1022" stroke="{t["rule_soft"]}" stroke-width="1"/>
  <line x1="64" y1="1144" x2="568" y2="1144" stroke="{t["rule_soft"]}" stroke-width="1"/>
  <line x1="632" y1="1144" x2="1136" y2="1144" stroke="{t["rule_soft"]}" stroke-width="1"/>
  <line x1="64" y1="1266" x2="1136" y2="1266" stroke="{t["rule_soft"]}" stroke-width="1"/>

  <g>
{chr(10).join(projects_svg_parts)}
  </g>

  <!-- Centered editorial pull-quote -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.7s" begin="1.1s" fill="freeze"/>
    <text x="600" y="1312" fill="{t["ink_soft"]}" font-family="{serif}" font-size="17.5" font-style="italic" text-anchor="middle">“Plan first, learn fast, then ship step by step.”</text>
  </g>

  <!-- Divider into Stack & Craft -->
  <line x1="64" y1="1344" x2="1136" y2="1344" stroke="{t["rule"]}" stroke-width="1.2"/>

  <!-- ================= STACK & CRAFT ================= -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="0.5s" fill="freeze"/>
    <text x="64" y="1388" fill="{t["accent"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.8">05 · STACK &amp; CRAFT</text>
    <text x="1136" y="1388" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.2" text-anchor="end">TOOLS &amp; TECHNOLOGIES</text>
  </g>
  <line x1="64" y1="1404" x2="1136" y2="1404" stroke="{t["rule_soft"]}" stroke-width="1"/>
  <line x1="414" y1="1426" x2="414" y2="1520" stroke="{t["rule_soft"]}" stroke-width="1"/>
  <line x1="790" y1="1426" x2="790" y2="1520" stroke="{t["rule_soft"]}" stroke-width="1"/>

  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="0.65s" fill="freeze"/>
    <text x="64" y="1436" fill="{t["ink"]}" font-family="{serif}" font-size="16">Frontend &amp; Code</text>
{pills_frontend}
    <text x="440" y="1436" fill="{t["ink"]}" font-family="{serif}" font-size="16">Data &amp; Automation</text>
{pills_data}
    <text x="816" y="1436" fill="{t["ink"]}" font-family="{serif}" font-size="16">Workflow &amp; Tools</text>
{pills_tools}
  </g>

  <!-- Divider into GitHub Activity -->
  <line x1="64" y1="1548" x2="1136" y2="1548" stroke="{t["rule"]}" stroke-width="1.2"/>

  <!-- ================= LIVE GITHUB ACTIVITY ================= -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="0.65s" fill="freeze"/>
    <text x="64" y="1592" fill="{t["accent"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.8">06 · GITHUB ACTIVITY</text>
    <circle cx="242" cy="1588.5" r="3.4" fill="{t["accent"]}">
      <animate attributeName="opacity" values="1;0.25;1" dur="2.5s" repeatCount="indefinite"/>
    </circle>
    <text x="1136" y="1592" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.2" text-anchor="end">{user_upper}  ·  AUTO-SYNCED EVERY 6H</text>
  </g>
  <line x1="64" y1="1608" x2="1136" y2="1608" stroke="{t["rule_soft"]}" stroke-width="1"/>

  <!-- KPI strip -->
  <g>
{chr(10).join(kpi_svg_parts)}
  </g>
  <line x1="64" y1="1708" x2="1136" y2="1708" stroke="{t["rule_soft"]}" stroke-width="1"/>

  <!-- Contribution calendar -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="0.85s" fill="freeze"/>
    <text x="64" y="1736" fill="{t["ink_soft"]}" font-family="{sans}" font-size="10.5" letter-spacing="2">CONTRIBUTION CALENDAR</text>
    <text x="1008" y="1736" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10" text-anchor="end">Less</text>
    {legend_swatches}
    <text x="1104" y="1736" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10">More</text>
{chr(10).join(month_labels_svg)}
{weekday_labels_svg}
  </g>
  <g>
{chr(10).join(cells_svg_parts)}
  </g>

  <!-- Top languages segmented bar -->
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="1.2s" fill="freeze"/>
    <text x="64" y="1912" fill="{t["ink_muted"]}" font-family="{sans}" font-size="9.5" letter-spacing="2">TOP LANGUAGES BY REPOSITORY WEIGHT</text>
    <g clip-path="url(#lang-bar-clip)">
{chr(10).join(lang_bar_parts)}
    </g>
{chr(10).join(lang_legend_parts)}
  </g>

  <!-- ================= LINKS & DIRECTORY ================= -->
  <line x1="64" y1="1982" x2="1136" y2="1982" stroke="{t["rule"]}" stroke-width="1.2"/>
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.55s" begin="1.35s" fill="freeze"/>
    <text x="64" y="2020" fill="{t["accent"]}" font-family="{sans}" font-size="10.5" letter-spacing="2.8">07 · LINKS &amp; DIRECTORY</text>
    <text x="1136" y="2020" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10" letter-spacing="2.1" text-anchor="end">LIVE BUILDS  ·  SOURCE CODE  ·  CONTACT</text>
{directory_svg}
  </g>

  <!-- ================= FOOTER / COLOPHON ================= -->
  <line x1="64" y1="2104" x2="1136" y2="2104" stroke="{t["rule"]}" stroke-width="1"/>
  <g opacity="0">
    <animate attributeName="opacity" from="0" to="1" dur="0.6s" begin="1.45s" fill="freeze"/>
    <text x="64" y="2134" fill="{t["ink_muted"]}" font-family="{sans}" font-size="10.5" letter-spacing="1.2">Harsh Tiwari · 19 · Product Builder · India</text>
    <text x="600" y="2134" fill="{t["ink_soft"]}" font-family="{mono}" font-size="10.5" text-anchor="middle">harsh.tiwari7112@gmail.com</text>
    <text x="1136" y="2134" fill="{t["ink_muted"]}" font-family="{mono}" font-size="10" text-anchor="end">{footer_sync}</text>
  </g>
</svg>
'''


def main() -> int:
    username = (
        os.environ.get("GITHUB_STATS_USER")
        or os.environ.get("GITHUB_REPOSITORY_OWNER")
        or DEFAULT_USER
    )
    offline = "--offline" in sys.argv
    strict = "--strict" in sys.argv
    force_placeholder = "--placeholder" in sys.argv

    stats: dict | None = None

    if force_placeholder:
        stats = placeholder_stats(username)
    elif offline:
        stats = load_cache() or placeholder_stats(username)
    else:
        token = os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")
        try:
            if token:
                stats = fetch_graphql(username, token)
            else:
                stats = fetch_rest(username)
            save_cache(stats)
        except (urllib.error.URLError, TimeoutError, RuntimeError, KeyError, json.JSONDecodeError) as exc:
            print(f"Warning: live GitHub stats fetch failed ({exc}).", file=sys.stderr)
            if strict:
                return 1
            stats = load_cache() or placeholder_stats(username)
            print("Using cached snapshot from assets/stats-data.json.", file=sys.stderr)

    os.makedirs(os.path.dirname(OUT_DARK), exist_ok=True)

    with open(OUT_DARK, "w", encoding="utf-8") as f:
        f.write(render_svg(stats, "dark"))
    with open(OUT_LIGHT, "w", encoding="utf-8") as f:
        f.write(render_svg(stats, "light"))

    print(
        f"Wrote {OUT_DARK} & {OUT_LIGHT} for {stats['username']} "
        f"(synced={stats['synced']}, contribs={stats.get('contributions')}, source={stats['source']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
