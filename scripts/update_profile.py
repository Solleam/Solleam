#!/usr/bin/env python3
"""Sync GitHub profile metadata and daily commit status into README.md and SVG assets."""

from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

GITHUB_GRAPHQL_URL = "https://api.github.com/graphql"
GITHUB_REST_URL = "https://api.github.com"

GRAPHQL_QUERY = """
query($login: String!) {
  user(login: $login) {
    login
    name
    bio
    company
    location
    websiteUrl
    twitterUsername
    createdAt
    followers {
      totalCount
    }
    following {
      totalCount
    }
    pullRequests {
      totalCount
    }
    issues {
      totalCount
    }
    repositoriesContributedTo(
      contributionTypes: [COMMIT, ISSUE, PULL_REQUEST, REPOSITORY]
    ) {
      totalCount
    }
    repositories(
      first: 100
      ownerAffiliations: OWNER
      isFork: false
      orderBy: { field: PUSHED_AT, direction: DESC }
    ) {
      totalCount
      nodes {
        name
        url
        description
        stargazerCount
        forkCount
        pushedAt
        isPrivate
        primaryLanguage {
          name
          color
        }
        languages(first: 10, orderBy: { field: SIZE, direction: DESC }) {
          edges {
            size
            node {
              name
              color
            }
          }
        }
      }
    }
    contributionsCollection {
      totalCommitContributions
      restrictedContributionsCount
      contributionCalendar {
        totalContributions
        weeks {
          contributionDays {
            date
            contributionCount
            weekday
            color
          }
        }
      }
    }
  }
}
"""

START_MARKER = "<!-- PROFILE_STATUS:START -->"
END_MARKER = "<!-- PROFILE_STATUS:END -->"

DEFAULT_LANG_COLORS = {
    "Python": "#3572A5",
    "TypeScript": "#3178c6",
    "JavaScript": "#f1e05a",
    "Go": "#00ADD8",
    "Rust": "#dea584",
    "Java": "#b07219",
    "C++": "#f34b7d",
    "C": "#555555",
    "Swift": "#F05138",
    "Kotlin": "#A97BFF",
    "Vue": "#41b883",
    "HTML": "#e34c26",
    "CSS": "#563d7c",
    "Shell": "#89e051",
}


def http_json(
    url: str,
    *,
    method: str = "GET",
    payload: dict[str, Any] | None = None,
    token: str | None = None,
) -> dict[str, Any] | list[Any]:
    """Perform a JSON HTTP request against GitHub APIs."""
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "Solleam-Profile-Sync/1.0",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = None
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    with urllib.request.urlopen(req, timeout=20) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_profile_graphql(username: str, token: str) -> dict[str, Any]:
    """Fetch user profile, repositories, and contribution calendar via GraphQL."""
    res = http_json(
        GITHUB_GRAPHQL_URL,
        method="POST",
        payload={"query": GRAPHQL_QUERY, "variables": {"login": username}},
        token=token,
    )
    if not isinstance(res, dict) or res.get("errors"):
        raise RuntimeError(f"GraphQL error: {res}")
    user = res.get("data", {}).get("user")
    if not user:
        raise RuntimeError(f"User {username!r} not found in GraphQL response")
    return user


def fetch_profile_rest_fallback(username: str, token: str | None) -> dict[str, Any]:
    """Fallback to GitHub REST API when GraphQL token is unavailable."""
    user = http_json(f"{GITHUB_REST_URL}/users/{username}", token=token)
    repos = http_json(
        f"{GITHUB_REST_URL}/users/{username}/repos?sort=pushed&per_page=100&type=owner",
        token=token,
    )
    if not isinstance(user, dict) or not isinstance(repos, list):
        raise RuntimeError("Unexpected REST response format")

    repo_nodes = []
    for repo in repos:
        if repo.get("fork"):
            continue
        lang = repo.get("language")
        repo_nodes.append(
            {
                "name": repo.get("name", ""),
                "url": repo.get("html_url", ""),
                "description": repo.get("description") or "",
                "stargazerCount": int(repo.get("stargazers_count", 0)),
                "forkCount": int(repo.get("forks_count", 0)),
                "pushedAt": repo.get("pushed_at") or "",
                "isPrivate": bool(repo.get("private", False)),
                "primaryLanguage": (
                    {"name": lang, "color": DEFAULT_LANG_COLORS.get(lang, "#00f5d4")}
                    if lang
                    else None
                ),
                "languages": {"edges": []},
            }
        )

    return {
        "login": user.get("login", username),
        "name": user.get("name") or username,
        "bio": user.get("bio") or "",
        "company": user.get("company") or "",
        "location": user.get("location") or "",
        "websiteUrl": user.get("blog") or "",
        "twitterUsername": user.get("twitter_username") or "",
        "createdAt": user.get("created_at") or "",
        "followers": {"totalCount": int(user.get("followers", 0))},
        "following": {"totalCount": int(user.get("following", 0))},
        "pullRequests": {"totalCount": 0},
        "issues": {"totalCount": 0},
        "repositoriesContributedTo": {"totalCount": len(repo_nodes)},
        "repositories": {
            "totalCount": int(user.get("public_repos", len(repo_nodes))),
            "nodes": repo_nodes,
        },
        "contributionsCollection": {
            "totalCommitContributions": 0,
            "restrictedContributionsCount": 0,
            "contributionCalendar": {"totalContributions": 0, "weeks": []},
        },
    }


def flatten_calendar_days(user: dict[str, Any]) -> list[tuple[str, int]]:
    """Extract sorted (YYYY-MM-DD, count) entries from GraphQL contributionCalendar."""
    weeks = (
        user.get("contributionsCollection", {})
        .get("contributionCalendar", {})
        .get("weeks", [])
    )
    days: dict[str, int] = {}
    for week in weeks:
        for day in week.get("contributionDays", []):
            date_str = day.get("date")
            if date_str:
                days[date_str] = int(day.get("contributionCount", 0))
    return sorted(days.items(), key=lambda item: item[0])


def compute_streaks(
    days: list[tuple[str, int]], today_date: dt.date
) -> tuple[int, int]:
    """Return (current_streak, longest_streak) from sorted contribution days."""
    if not days:
        return 0, 0

    day_map = dict(days)

    longest = 0
    running = 0
    prev_date: dt.date | None = None
    for date_str, count in days:
        cur_date = dt.date.fromisoformat(date_str)
        if count > 0:
            if prev_date is not None and (cur_date - prev_date).days == 1:
                running += 1
            else:
                running = 1
            longest = max(longest, running)
        else:
            running = 0
        prev_date = cur_date

    today_str = today_date.isoformat()
    anchor = (
        today_date
        if day_map.get(today_str, 0) > 0
        else today_date - dt.timedelta(days=1)
    )

    current = 0
    cursor = anchor
    while day_map.get(cursor.isoformat(), 0) > 0:
        current += 1
        cursor -= dt.timedelta(days=1)

    return current, longest


def compute_metrics(user: dict[str, Any], now_local: dt.datetime) -> dict[str, Any]:
    """Compute profile, streak, daily commit, repo, and language metrics."""
    days = flatten_calendar_days(user)
    day_map = dict(days)
    today_date = now_local.date()
    today_str = today_date.isoformat()

    today_commits = day_map.get(today_str, 0)
    last_7_days = [
        ((today_date - dt.timedelta(days=offset)).isoformat(), day_map.get((today_date - dt.timedelta(days=offset)).isoformat(), 0))
        for offset in range(6, -1, -1)
    ]
    last_14_days = [
        ((today_date - dt.timedelta(days=offset)).isoformat(), day_map.get((today_date - dt.timedelta(days=offset)).isoformat(), 0))
        for offset in range(13, -1, -1)
    ]
    last_31_days = [
        ((today_date - dt.timedelta(days=offset)).isoformat(), day_map.get((today_date - dt.timedelta(days=offset)).isoformat(), 0))
        for offset in range(30, -1, -1)
    ]

    last_30_commits = sum(count for _, count in last_31_days[1:])
    last_7_commits = sum(count for _, count in last_7_days)
    current_streak, longest_streak = compute_streaks(days, today_date)

    calendar_total = int(
        user.get("contributionsCollection", {})
        .get("contributionCalendar", {})
        .get("totalContributions", 0)
    )

    repos = [
        r for r in user.get("repositories", {}).get("nodes", []) if not r.get("isPrivate")
    ]
    total_stars = sum(int(r.get("stargazerCount", 0)) for r in repos)

    # Aggregate byte-level language sizes when available, else fallback to repo counts
    lang_sizes: dict[str, dict[str, Any]] = {}
    has_byte_edges = False
    for repo in repos:
        edges = (repo.get("languages") or {}).get("edges") or []
        if edges:
            has_byte_edges = True
            for edge in edges:
                node = edge.get("node") or {}
                name = node.get("name")
                if not name:
                    continue
                size = int(edge.get("size", 0))
                color = node.get("color") or DEFAULT_LANG_COLORS.get(name, "#00f5d4")
                if name not in lang_sizes:
                    lang_sizes[name] = {"name": name, "color": color, "size": 0}
                lang_sizes[name]["size"] += size

    if not has_byte_edges:
        for repo in repos:
            lang = repo.get("primaryLanguage")
            if not lang or not lang.get("name"):
                continue
            name = lang["name"]
            color = lang.get("color") or DEFAULT_LANG_COLORS.get(name, "#00f5d4")
            if name not in lang_sizes:
                lang_sizes[name] = {"name": name, "color": color, "size": 0}
            lang_sizes[name]["size"] += 1

    sorted_langs = sorted(
        lang_sizes.values(), key=lambda item: (-item["size"], item["name"])
    )
    total_lang_size = sum(item["size"] for item in sorted_langs) or 1
    for item in sorted_langs:
        item["pct"] = round(item["size"] * 100 / total_lang_size, 1)

    followers = int(user.get("followers", {}).get("totalCount", 0))
    total_prs = int(user.get("pullRequests", {}).get("totalCount", 0))
    total_issues = int(user.get("issues", {}).get("totalCount", 0))
    contributed_repos = int(
        user.get("repositoriesContributedTo", {}).get("totalCount", len(repos))
    )
    public_repos = int(user.get("repositories", {}).get("totalCount", len(repos)))

    return {
        "login": user.get("login") or "Solleam",
        "name": user.get("name") or user.get("login") or "Solleam",
        "bio": (user.get("bio") or "").strip(),
        "company": (user.get("company") or "").strip(),
        "location": (user.get("location") or "").strip(),
        "website": (user.get("websiteUrl") or "").strip(),
        "twitter": (user.get("twitterUsername") or "").strip(),
        "followers": followers,
        "following": int(user.get("following", {}).get("totalCount", 0)),
        "public_repos": public_repos,
        "contributed_repos": contributed_repos,
        "total_prs": total_prs,
        "total_issues": total_issues,
        "total_stars": total_stars,
        "today_date": today_str,
        "today_commits": today_commits,
        "last_7_commits": last_7_commits,
        "last_30_commits": last_30_commits,
        "current_streak": current_streak,
        "longest_streak": longest_streak,
        "year_contributions": calendar_total,
        "last_14_days": last_14_days,
        "last_31_days": last_31_days,
        "top_langs": sorted_langs[:8],
        "recent_repos": repos[:5],
        "synced_at": now_local.strftime("%Y-%m-%d %H:%M UTC+8"),
    }


def _esc(value: str) -> str:
    """Escape text for safe XML/SVG embedding."""
    return html.escape(str(value), quote=True)


def _truncate(text: str, max_len: int) -> str:
    """Truncate text neatly with ellipsis."""
    if len(text) <= max_len:
        return text
    return text[: max_len - 1].rstrip() + "…"


def render_daily_status_svg(metrics: dict[str, Any]) -> str:
    """Render a sleek cyber-dark SVG card showing profile & daily commit status."""
    login = _esc(metrics["login"])
    name = _esc(_truncate(metrics["name"], 24))
    bio_raw = metrics["bio"] or "Code • Create • Evolve — Synced automatically via GitHub Actions"
    bio = _esc(_truncate(bio_raw, 62))

    today_commits = int(metrics["today_commits"])
    is_active = today_commits > 0
    pill_bg = "#0f2e24" if is_active else "#172136"
    pill_border = "#39d353" if is_active else "#00f5d4"
    pill_color = "#56f070" if is_active else "#7ee8fa"
    commit_unit = "commit" if today_commits == 1 else "commits"
    pill_text = (
        f"ACTIVE TODAY · {today_commits} {commit_unit}"
        if is_active
        else "STANDBY · 0 commits today"
    )

    tiles = [
        ("TODAY'S COMMITS", str(today_commits), metrics["today_date"], "#00f5d4"),
        ("CURRENT STREAK", f"{metrics['current_streak']}d", "Consecutive days", "#39d353"),
        ("BEST STREAK", f"{metrics['longest_streak']}d", "365-day record", "#c77dff"),
        (
            "YEAR ACTIVITY",
            f"{metrics['year_contributions']:,}",
            f"{metrics['followers']} followers · {metrics['total_stars']}★",
            "#ff9e64",
        ),
    ]

    tile_svg_parts = []
    for idx, (label, val, sub, accent) in enumerate(tiles):
        x = 28 + idx * 208
        tile_svg_parts.append(
            f"""
    <g transform="translate({x}, 92)">
      <rect width="196" height="78" rx="12" fill="#111827" stroke="#24314d" stroke-width="1"/>
      <rect x="12" y="14" width="3" height="50" rx="1.5" fill="{accent}"/>
      <text x="25" y="25" font-size="10" font-weight="600" letter-spacing="0.8" fill="#8b9bb4">{_esc(label)}</text>
      <text x="25" y="51" font-size="23" font-weight="700" fill="#f8fafc">{_esc(val)}</text>
      <text x="25" y="67" font-size="10.5" fill="#7d8da6">{_esc(sub)}</text>
    </g>"""
        )

    days_14 = metrics["last_14_days"]
    max_count = max((c for _, c in days_14), default=1)
    max_count = max(max_count, 1)
    bar_svg_parts = []
    for i, (date_str, count) in enumerate(days_14):
        bx = 16 + i * 33
        max_h = 62
        bar_h = max(6, round(count / max_count * max_h)) if count > 0 else 4
        by = 96 - bar_h
        is_today = i == len(days_14) - 1
        fill = "url(#barActiveGrad)" if count > 0 else "#1e293b"
        stroke_attr = ' stroke="#00f5d4" stroke-width="1"' if is_today else ""
        day_label = date_str[5:].replace("-", "/")
        show_label = is_today or i % 2 == 0
        count_label = (
            f'<text x="{bx + 9}" y="{by - 5}" text-anchor="middle" font-size="9" font-weight="600" fill="#cbd5e1">{count}</text>'
            if count > 0
            else ""
        )
        date_label = (
            f'<text x="{bx + 9}" y="112" text-anchor="middle" font-size="8.5" fill="{"#00f5d4" if is_today else "#64748b"}">{_esc(day_label)}</text>'
            if show_label
            else ""
        )
        bar_svg_parts.append(
            f"""
      <rect x="{bx}" y="34" width="18" height="62" rx="4" fill="#0d1322"/>
      <rect x="{bx}" y="{by}" width="18" height="{bar_h}" rx="4" fill="{fill}"{stroke_attr}/>
      {count_label}
      {date_label}"""
        )

    top_langs = metrics["top_langs"][:4]
    if not top_langs:
        top_langs = [{"name": "GitHub", "color": "#00f5d4", "size": 1, "pct": 100.0}]

    lang_bar_parts = []
    lang_legend_parts = []
    cursor_x = 0.0
    total_bar_w = 272.0
    total_pct = sum(item["pct"] for item in top_langs) or 100.0
    for idx, item in enumerate(top_langs):
        seg_w = (item["pct"] / total_pct) * total_bar_w
        if idx == len(top_langs) - 1:
            seg_w = max(0.0, total_bar_w - cursor_x)
        lang_bar_parts.append(
            f'<rect x="{cursor_x:.1f}" y="0" width="{seg_w:.1f}" height="10" fill="{_esc(item["color"])}"/>'
        )
        cursor_x += seg_w

        col = idx % 2
        row = idx // 2
        lx = 16 + col * 140
        ly = 74 + row * 22
        lang_legend_parts.append(
            f"""
      <circle cx="{lx}" cy="{ly - 4}" r="4" fill="{_esc(item['color'])}"/>
      <text x="{lx + 10}" y="{ly}" font-size="11" fill="#cbd5e1">{_esc(_truncate(item['name'], 12))} <tspan fill="#64748b">{item['pct']}%</tspan></text>"""
        )

    return f"""<svg width="880" height="350" viewBox="0 0 880 350" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{login} Daily GitHub Status">
  <defs>
    <linearGradient id="bgGrad" x1="0" y1="0" x2="880" y2="350" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0b101d"/>
      <stop offset="55%" stop-color="#11182c"/>
      <stop offset="100%" stop-color="#171630"/>
    </linearGradient>
    <linearGradient id="borderGlow" x1="0" y1="0" x2="880" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#00f5d4" stop-opacity="0.55"/>
      <stop offset="50%" stop-color="#7b2cbf" stop-opacity="0.45"/>
      <stop offset="100%" stop-color="#00b4d8" stop-opacity="0.55"/>
    </linearGradient>
    <linearGradient id="barActiveGrad" x1="0" y1="0" x2="0" y2="1">
      <stop offset="0%" stop-color="#00f5d4"/>
      <stop offset="100%" stop-color="#7b2cbf"/>
    </linearGradient>
    <clipPath id="langClip">
      <rect x="0" y="0" width="272" height="10" rx="5"/>
    </clipPath>
  </defs>

  <rect x="1" y="1" width="878" height="348" rx="16" fill="url(#bgGrad)" stroke="url(#borderGlow)" stroke-width="1.5"/>

  <g font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif">
    <circle cx="48" cy="48" r="20" fill="#131e36" stroke="#00f5d4" stroke-width="1.5"/>
    <text x="48" y="54" text-anchor="middle" font-size="16" font-weight="700" fill="#00f5d4">{_esc(metrics['login'][:1].upper())}</text>

    <text x="80" y="42" font-size="19" font-weight="700" fill="#f8fafc">{name} <tspan font-size="13" font-weight="500" fill="#64748b">@{login}</tspan></text>
    <text x="80" y="63" font-size="12" fill="#94a3b8">{bio}</text>

    <g transform="translate(612, 29)">
      <rect width="240" height="34" rx="17" fill="{pill_bg}" stroke="{pill_border}" stroke-opacity="0.65" stroke-width="1"/>
      <circle cx="20" cy="17" r="4.5" fill="{pill_border}">
        <animate attributeName="opacity" values="1;0.3;1" dur="1.8s" repeatCount="indefinite"/>
      </circle>
      <text x="33" y="21" font-size="11.5" font-weight="600" fill="{pill_color}">{_esc(pill_text)}</text>
    </g>

    {"".join(tile_svg_parts)}

    <g transform="translate(28, 186)">
      <rect width="484" height="136" rx="12" fill="#0e1424" stroke="#24314d" stroke-width="1"/>
      <text x="16" y="22" font-size="11" font-weight="700" letter-spacing="0.7" fill="#e2e8f0">14-DAY COMMIT PULSE</text>
      <text x="468" y="22" text-anchor="end" font-size="10.5" fill="#7d8da6">7d: {metrics['last_7_commits']} · 30d: {metrics['last_30_commits']}</text>
      {"".join(bar_svg_parts)}
    </g>

    <g transform="translate(528, 186)">
      <rect width="324" height="136" rx="12" fill="#0e1424" stroke="#24314d" stroke-width="1"/>
      <text x="16" y="22" font-size="11" font-weight="700" letter-spacing="0.7" fill="#e2e8f0">TOP LANGUAGES &amp; SYNC</text>
      <text x="308" y="22" text-anchor="end" font-size="10.5" fill="#00f5d4">{metrics['public_repos']} repos</text>

      <g transform="translate(16, 38)" clip-path="url(#langClip)">
        <rect x="0" y="0" width="272" height="10" fill="#1e293b"/>
        {"".join(lang_bar_parts)}
      </g>

      {"".join(lang_legend_parts)}

      <text x="16" y="122" font-size="10" fill="#64748b">Last synced: {_esc(metrics['synced_at'])}</text>
    </g>
  </g>
</svg>
"""


def render_profile_markdown(metrics: dict[str, Any]) -> str:
    """Render the dynamic markdown block synced with GitHub profile & recent repos."""
    status_emoji = "🟢 Active Today" if metrics["today_commits"] > 0 else "🌙 Standby Today"
    bio_line = metrics["bio"] if metrics["bio"] else "Building, learning, and shipping code every day."

    meta_items = []
    if metrics["location"]:
        meta_items.append(f"📍 {metrics['location']}")
    if metrics["company"]:
        meta_items.append(f"🏢 {metrics['company']}")
    if metrics["website"]:
        url = metrics["website"]
        if not url.startswith(("http://", "https://")):
            url = f"https://{url}"
        meta_items.append(f"🌐 [{metrics['website']}]({url})")
    if metrics["twitter"]:
        meta_items.append(f"𝕏 [@{metrics['twitter']}](https://x.com/{metrics['twitter']})")
    meta_str = " · ".join(meta_items) if meta_items else f"🐙 [@{metrics['login']}](https://github.com/{metrics['login']})"

    lines = [
        f"> **Synced Profile**: {bio_line}",
        ">",
        f"> {meta_str}",
        "",
        "| 📅 今日状态 (`Today`) | 🔥 当前连击 (`Streak`) | 📊 近 7 天提交 (`7d`) | 🗓️ 近 30 天提交 (`30d`) | ⭐ 累计获星 (`Stars`) |",
        "|:---:|:---:|:---:|:---:|:---:|",
        f"| {status_emoji} (**{metrics['today_commits']}** commits) | **{metrics['current_streak']}** 天 (最长 {metrics['longest_streak']} 天) | **{metrics['last_7_commits']}** commits | **{metrics['last_30_commits']}** commits | **{metrics['total_stars']}** ★ |",
        "",
    ]

    recent_repos = metrics.get("recent_repos", [])
    if recent_repos:
        lines.extend(
            [
                "<details>",
                "<summary><b>🚀 最近活跃仓库（点击展开自动同步列表）</b></summary>",
                "",
                "| Repository | Language | Stars | Last Pushed | Description |",
                "|:---|:---:|:---:|:---:|:---|",
            ]
        )
        for repo in recent_repos:
            name = repo.get("name", "")
            url = repo.get("url", f"https://github.com/{metrics['login']}/{name}")
            lang = (repo.get("primaryLanguage") or {}).get("name") or "—"
            stars = int(repo.get("stargazerCount", 0))
            pushed = (repo.get("pushedAt") or "")[:10] or "—"
            desc = (repo.get("description") or "No description").replace("|", "\\|").replace("\n", " ")
            desc = _truncate(desc, 60)
            lines.append(f"| [{name}]({url}) | `{lang}` | ⭐ {stars} | `{pushed}` | {desc} |")
        lines.extend(["", "</details>"])

    lines.append("")
    lines.append(f"<sub>⏱️ Auto-synced at `{metrics['synced_at']}` via GitHub Actions</sub>")
    return "\n".join(lines)


def update_readme_section(readme_text: str, new_block: str) -> str:
    """Replace content between PROFILE_STATUS markers in README.md."""
    pattern = re.compile(
        re.escape(START_MARKER) + r".*?" + re.escape(END_MARKER),
        re.DOTALL,
    )
    replacement = f"{START_MARKER}\n{new_block}\n{END_MARKER}"
    if not pattern.search(readme_text):
        raise ValueError(f"Markers {START_MARKER} / {END_MARKER} not found in README.md")
    return pattern.sub(lambda _: replacement, readme_text, count=1)


def default_seed_user(username: str, now_local: dt.datetime) -> dict[str, Any]:
    """Build deterministic placeholder user data for initial local SVG generation."""
    today = now_local.date()
    sample_counts = [
        1, 0, 2, 3, 1, 0, 2, 4, 2, 1,
        0, 3, 2, 5, 1, 0, 2, 2, 4, 1,
        0, 5, 3, 6, 2, 4, 7, 3, 5, 4, 3,
    ]
    days = []
    for offset, count in zip(range(30, -1, -1), sample_counts):
        d = (today - dt.timedelta(days=offset)).isoformat()
        days.append({"date": d, "contributionCount": count, "weekday": 0, "color": "#39d353"})

    return {
        "login": username,
        "name": username,
        "bio": "Waiting for GitHub Actions sync to pull live profile & commits",
        "company": "",
        "location": "",
        "websiteUrl": "",
        "twitterUsername": "",
        "followers": {"totalCount": 0},
        "following": {"totalCount": 0},
        "pullRequests": {"totalCount": 0},
        "issues": {"totalCount": 0},
        "repositoriesContributedTo": {"totalCount": 1},
        "repositories": {"totalCount": 1, "nodes": []},
        "contributionsCollection": {
            "totalCommitContributions": sum(sample_counts),
            "restrictedContributionsCount": 0,
            "contributionCalendar": {
                "totalContributions": sum(sample_counts),
                "weeks": [{"contributionDays": days}],
            },
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Update GitHub Profile README & status SVGs.")
    parser.add_argument("--username", default=os.environ.get("GITHUB_REPOSITORY_OWNER", "Solleam"))
    parser.add_argument("--readme", default="README.md")
    parser.add_argument("--svg-out", default="assets/daily-status.svg")
    parser.add_argument("--assets-dir", default="")
    parser.add_argument("--tz-offset", type=int, default=int(os.environ.get("PROFILE_TZ_OFFSET", "8")))
    parser.add_argument("--seed-only", action="store_true", help="Generate initial SVGs without network")
    parser.add_argument("--update-readme", action="store_true", help="Also update README markers")
    args = parser.parse_args(argv)

    tz = dt.timezone(dt.timedelta(hours=args.tz_offset))
    now_local = dt.datetime.now(tz)

    if args.seed_only:
        user_data = default_seed_user(args.username, now_local)
    else:
        token = os.environ.get("GH_PROFILE_TOKEN") or os.environ.get("GITHUB_TOKEN") or ""
        try:
            if token:
                user_data = fetch_profile_graphql(args.username, token)
            else:
                user_data = fetch_profile_rest_fallback(args.username, None)
        except (urllib.error.URLError, RuntimeError, ValueError) as exc:
            print(f"GraphQL fetch failed ({exc}), trying REST fallback...", file=sys.stderr)
            user_data = fetch_profile_rest_fallback(args.username, token or None)

    metrics = compute_metrics(user_data, now_local)

    svg_path = Path(args.svg_out)
    assets_dir = Path(args.assets_dir) if args.assets_dir else svg_path.parent
    assets_dir.mkdir(parents=True, exist_ok=True)
    svg_path.parent.mkdir(parents=True, exist_ok=True)

    outputs = {
        svg_path: render_daily_status_svg(metrics),
    }
    for out_path, content in outputs.items():
        out_path.write_text(content, encoding="utf-8")
        print(f"Wrote {out_path}")

    if args.update_readme:
        readme_path = Path(args.readme)
        readme_text = readme_path.read_text(encoding="utf-8")
        if START_MARKER in readme_text and END_MARKER in readme_text:
            new_block = render_profile_markdown(metrics)
            updated = update_readme_section(readme_text, new_block)
            readme_path.write_text(updated, encoding="utf-8")
            print(f"Updated {readme_path}")
        else:
            print(f"Skipping {readme_path} update (profile status markers not present)")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
