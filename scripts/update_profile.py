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


def compute_rank(
    *,
    commits: int,
    prs: int,
    issues: int,
    stars: int,
    followers: int,
) -> tuple[str, float]:
    """Compute a clean GitHub rank grade and ring fill ratio [0.2, 0.96]."""
    score = (
        min(commits, 2000) * 0.4
        + min(prs, 200) * 3.0
        + min(issues, 200) * 1.5
        + min(stars, 500) * 2.0
        + min(followers, 500) * 1.2
    )
    if score >= 1200:
        return "S+", 0.96
    if score >= 700:
        return "S", 0.88
    if score >= 350:
        return "A+", 0.78
    if score >= 150:
        return "A", 0.68
    if score >= 50:
        return "B+", 0.54
    return "B", 0.42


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
    rank_grade, rank_ratio = compute_rank(
        commits=calendar_total,
        prs=total_prs,
        issues=total_issues,
        stars=total_stars,
        followers=followers,
    )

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
        "rank_grade": rank_grade,
        "rank_ratio": rank_ratio,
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


def render_github_stats_svg(metrics: dict[str, Any]) -> str:
    """Render a self-hosted GitHub Stats card (430x195)."""
    login = _esc(metrics["login"])
    rows = [
        ("Total Stars Earned", str(metrics["total_stars"]), "#ffbe0b"),
        ("Total Commits (1y)", str(metrics["year_contributions"]), "#00f5d4"),
        ("Total PRs", str(metrics["total_prs"]), "#c77dff"),
        ("Total Issues", str(metrics["total_issues"]), "#ff6b6b"),
        ("Contributed Repos", str(metrics["contributed_repos"]), "#39d353"),
    ]

    row_parts = []
    for idx, (label, val, color) in enumerate(rows):
        y = 66 + idx * 25
        row_parts.append(
            f"""
    <circle cx="30" cy="{y - 4}" r="3.5" fill="{color}"/>
    <text x="44" y="{y}" font-size="12.5" font-weight="500" fill="#cbd5e1">{_esc(label)}:</text>
    <text x="255" y="{y}" text-anchor="end" font-size="13" font-weight="700" fill="#f8fafc">{_esc(val)}</text>"""
        )

    radius = 38.0
    circumference = 2 * 3.14159265 * radius
    dash = circumference * float(metrics["rank_ratio"])

    return f"""<svg width="430" height="195" viewBox="0 0 430 195" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="{login} GitHub Stats">
  <defs>
    <linearGradient id="statsBg" x1="0" y1="0" x2="430" y2="195" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0b101d"/>
      <stop offset="100%" stop-color="#151b31"/>
    </linearGradient>
    <linearGradient id="ringGrad" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#00f5d4"/>
      <stop offset="100%" stop-color="#c77dff"/>
    </linearGradient>
  </defs>
  <rect x="1" y="1" width="428" height="193" rx="14" fill="url(#statsBg)" stroke="#24314d" stroke-width="1.5"/>
  <g font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif">
    <text x="24" y="34" font-size="15.5" font-weight="700" fill="#00f5d4">{login}&apos;s GitHub Stats</text>
    <line x1="24" y1="44" x2="406" y2="44" stroke="#1e293b" stroke-width="1"/>
    {"".join(row_parts)}
    <g transform="translate(344, 114)">
      <circle cx="0" cy="0" r="{radius}" stroke="#1e293b" stroke-width="7" fill="#0d1322"/>
      <circle cx="0" cy="0" r="{radius}" stroke="url(#ringGrad)" stroke-width="7" stroke-linecap="round"
        stroke-dasharray="{dash:.1f} {circumference:.1f}" transform="rotate(-90)" fill="none"/>
      <text x="0" y="7" text-anchor="middle" font-size="22" font-weight="800" fill="#f8fafc">{_esc(metrics['rank_grade'])}</text>
      <text x="0" y="54" text-anchor="middle" font-size="10" fill="#64748b">RANK</text>
    </g>
  </g>
</svg>
"""


def render_top_langs_svg(metrics: dict[str, Any]) -> str:
    """Render a self-hosted Top Languages card (430x195)."""
    langs = metrics["top_langs"][:8]
    if not langs:
        langs = [{"name": "Markdown", "color": "#00f5d4", "size": 1, "pct": 100.0}]

    bar_parts = []
    legend_parts = []
    cursor_x = 0.0
    bar_w = 382.0
    total_pct = sum(item["pct"] for item in langs) or 100.0
    for idx, item in enumerate(langs):
        seg_w = (item["pct"] / total_pct) * bar_w
        if idx == len(langs) - 1:
            seg_w = max(0.0, bar_w - cursor_x)
        bar_parts.append(
            f'<rect x="{cursor_x:.1f}" y="0" width="{seg_w:.1f}" height="11" fill="{_esc(item["color"])}"/>'
        )
        cursor_x += seg_w

        col = idx % 2
        row = idx // 2
        lx = 28 + col * 195
        ly = 95 + row * 24
        legend_parts.append(
            f"""
    <circle cx="{lx}" cy="{ly - 4}" r="4.5" fill="{_esc(item['color'])}"/>
    <text x="{lx + 11}" y="{ly}" font-size="12" fill="#e2e8f0">{_esc(_truncate(item['name'], 14))}</text>
    <text x="{lx + 172}" y="{ly}" text-anchor="end" font-size="11.5" fill="#7d8da6">{item['pct']}%</text>"""
        )

    return f"""<svg width="430" height="195" viewBox="0 0 430 195" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="Most Used Languages">
  <defs>
    <linearGradient id="langBg" x1="0" y1="0" x2="430" y2="195" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0b101d"/>
      <stop offset="100%" stop-color="#151b31"/>
    </linearGradient>
    <clipPath id="topLangBarClip">
      <rect x="0" y="0" width="382" height="11" rx="5.5"/>
    </clipPath>
  </defs>
  <rect x="1" y="1" width="428" height="193" rx="14" fill="url(#langBg)" stroke="#24314d" stroke-width="1.5"/>
  <g font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif">
    <text x="24" y="34" font-size="15.5" font-weight="700" fill="#00f5d4">Most Used Languages</text>
    <text x="406" y="34" text-anchor="end" font-size="11" fill="#7d8da6">{metrics['public_repos']} public repos</text>
    <g transform="translate(24, 54)" clip-path="url(#topLangBarClip)">
      <rect x="0" y="0" width="382" height="11" fill="#1e293b"/>
      {"".join(bar_parts)}
    </g>
    {"".join(legend_parts)}
  </g>
</svg>
"""


def render_activity_graph_svg(metrics: dict[str, Any]) -> str:
    """Render a self-hosted 31-day daily contribution curve (880x260)."""
    days_31 = metrics["last_31_days"]
    total_31 = sum(c for _, c in days_31)
    peak_31 = max((c for _, c in days_31), default=0)
    y_max = max(peak_31, 4)

    left_x = 58.0
    right_x = 846.0
    top_y = 66.0
    bottom_y = 212.0
    plot_w = right_x - left_x
    plot_h = bottom_y - top_y

    grid_parts = []
    for step in range(5):
        ratio = step / 4
        gy = bottom_y - ratio * plot_h
        val = round(ratio * y_max)
        grid_parts.append(
            f"""
    <line x1="{left_x}" y1="{gy:.1f}" x2="{right_x}" y2="{gy:.1f}" stroke="#1e293b" stroke-dasharray="4 4" stroke-width="1"/>
    <text x="{left_x - 10}" y="{gy + 4:.1f}" text-anchor="end" font-size="10.5" fill="#64748b">{val}</text>"""
        )

    points: list[tuple[float, float, str, int]] = []
    n = max(len(days_31) - 1, 1)
    for idx, (date_str, count) in enumerate(days_31):
        px = left_x + (idx / n) * plot_w
        py = bottom_y - (count / y_max) * plot_h
        points.append((px, py, date_str, count))

    line_coords = " ".join(f"{px:.1f},{py:.1f}" for px, py, _, _ in points)
    area_coords = (
        f"{left_x:.1f},{bottom_y:.1f} "
        + line_coords
        + f" {right_x:.1f},{bottom_y:.1f}"
    )

    dot_parts = []
    x_label_parts = []
    for idx, (px, py, date_str, count) in enumerate(points):
        is_last = idx == len(points) - 1
        is_peak = count == peak_31 and peak_31 > 0
        if is_last:
            dot_parts.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="5" fill="#00f5d4" stroke="#0b101d" stroke-width="2"/>'
            )
        elif is_peak:
            dot_parts.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="4.5" fill="#ff9e64" stroke="#0b101d" stroke-width="1.5"/>'
            )
        elif count > 0:
            dot_parts.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="3.2" fill="#c77dff" stroke="#0b101d" stroke-width="1.2"/>'
            )
        else:
            dot_parts.append(
                f'<circle cx="{px:.1f}" cy="{py:.1f}" r="2.2" fill="#334155"/>'
            )

        if idx % 5 == 0 or is_last:
            x_label_parts.append(
                f'<text x="{px:.1f}" y="234" text-anchor="middle" font-size="10" fill="{"#00f5d4" if is_last else "#64748b"}">{_esc(date_str[5:].replace("-", "/"))}</text>'
            )

    return f"""<svg width="880" height="260" viewBox="0 0 880 260" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="31-Day Contribution Activity Graph">
  <defs>
    <linearGradient id="actBg" x1="0" y1="0" x2="880" y2="260" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0b101d"/>
      <stop offset="100%" stop-color="#141930"/>
    </linearGradient>
    <linearGradient id="areaGrad" x1="0" y1="66" x2="0" y2="212" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#7b2cbf" stop-opacity="0.5"/>
      <stop offset="100%" stop-color="#00f5d4" stop-opacity="0.02"/>
    </linearGradient>
    <linearGradient id="strokeGrad" x1="58" y1="0" x2="846" y2="0" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#7b2cbf"/>
      <stop offset="50%" stop-color="#c77dff"/>
      <stop offset="100%" stop-color="#00f5d4"/>
    </linearGradient>
  </defs>
  <rect x="1" y="1" width="878" height="258" rx="16" fill="url(#actBg)" stroke="#24314d" stroke-width="1.5"/>
  <g font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif">
    <text x="28" y="34" font-size="15.5" font-weight="700" fill="#00f5d4">{_esc(metrics['login'])}&apos;s 31-Day Contribution Activity</text>
    <text x="846" y="34" text-anchor="end" font-size="11.5" fill="#94a3b8">31d Total: <tspan font-weight="700" fill="#f8fafc">{total_31}</tspan> · Peak: <tspan font-weight="700" fill="#ff9e64">{peak_31}/day</tspan></text>
    {"".join(grid_parts)}
    <polygon points="{area_coords}" fill="url(#areaGrad)"/>
    <polyline points="{line_coords}" fill="none" stroke="url(#strokeGrad)" stroke-width="2.6" stroke-linejoin="round" stroke-linecap="round"/>
    {"".join(dot_parts)}
    {"".join(x_label_parts)}
  </g>
</svg>
"""


def _tier_for_value(value: int, thresholds: tuple[int, int, int, int]) -> tuple[str, str]:
    """Return (rank_label, accent_color) based on ascending thresholds."""
    t_b, t_a, t_s, t_ss = thresholds
    if value >= t_ss:
        return "SS", "#ffbe0b"
    if value >= t_s:
        return "S", "#00f5d4"
    if value >= t_a:
        return "A", "#c77dff"
    if value >= t_b:
        return "B", "#38bdf8"
    return "C", "#64748b"


def render_trophies_svg(metrics: dict[str, Any]) -> str:
    """Render a self-hosted GitHub achievement trophy row (880x155)."""
    items = [
        ("Commits", f"{metrics['year_contributions']}", metrics["year_contributions"], (10, 50, 200, 800)),
        ("Streak", f"{metrics['longest_streak']}d", metrics["longest_streak"], (2, 7, 30, 100)),
        ("Repos", f"{metrics['public_repos']}", metrics["public_repos"], (2, 8, 20, 40)),
        ("Stars", f"{metrics['total_stars']}", metrics["total_stars"], (5, 25, 100, 500)),
        ("Followers", f"{metrics['followers']}", metrics["followers"], (5, 25, 100, 300)),
        ("Pull Reqs", f"{metrics['total_prs']}", metrics["total_prs"], (2, 10, 40, 120)),
    ]

    card_parts = []
    for idx, (title, val_text, raw_val, thresholds) in enumerate(items):
        cx = 20 + idx * 141
        tier, color = _tier_for_value(int(raw_val), thresholds)
        card_parts.append(
            f"""
    <g transform="translate({cx}, 18)">
      <rect width="129" height="119" rx="12" fill="#0f1526" stroke="#24314d" stroke-width="1"/>
      <rect x="0" y="0" width="129" height="4" rx="2" fill="{color}"/>
      <text x="64.5" y="26" text-anchor="middle" font-size="11.5" font-weight="700" fill="#e2e8f0">{_esc(title)}</text>
      <!-- Trophy Cup Icon -->
      <path d="M51 37 H78 V48 C78 55 72 60 64.5 60 C57 60 51 55 51 48 Z" fill="none" stroke="{color}" stroke-width="2.2"/>
      <path d="M51 40 H45 C45 48 48 51 51 51 M78 40 H84 C84 48 81 51 78 51" fill="none" stroke="{color}" stroke-width="2"/>
      <line x1="64.5" y1="60" x2="64.5" y2="69" stroke="{color}" stroke-width="2.2"/>
      <line x1="56" y1="69" x2="73" y2="69" stroke="{color}" stroke-width="2.2" stroke-linecap="round"/>
      <rect x="46" y="77" width="37" height="18" rx="9" fill="#172036" stroke="{color}" stroke-opacity="0.7" stroke-width="1"/>
      <text x="64.5" y="90" text-anchor="middle" font-size="10.5" font-weight="800" fill="{color}">{tier}</text>
      <text x="64.5" y="110" text-anchor="middle" font-size="11" fill="#94a3b8">{_esc(val_text)}</text>
    </g>"""
        )

    return f"""<svg width="880" height="155" viewBox="0 0 880 155" fill="none" xmlns="http://www.w3.org/2000/svg" role="img" aria-label="GitHub Trophies">
  <defs>
    <linearGradient id="trophyBg" x1="0" y1="0" x2="880" y2="155" gradientUnits="userSpaceOnUse">
      <stop offset="0%" stop-color="#0b101d"/>
      <stop offset="100%" stop-color="#141930"/>
    </linearGradient>
  </defs>
  <rect x="1" y="1" width="878" height="153" rx="16" fill="url(#trophyBg)" stroke="#24314d" stroke-width="1.5"/>
  <g font-family="-apple-system, BlinkMacSystemFont, 'Segoe UI', Helvetica, Arial, sans-serif">
    {"".join(card_parts)}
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
        assets_dir / "github-stats.svg": render_github_stats_svg(metrics),
        assets_dir / "top-langs.svg": render_top_langs_svg(metrics),
        assets_dir / "activity-graph.svg": render_activity_graph_svg(metrics),
        assets_dir / "trophies.svg": render_trophies_svg(metrics),
    }
    for out_path, content in outputs.items():
        out_path.write_text(content, encoding="utf-8")
        print(f"Wrote {out_path}")

    if args.update_readme:
        readme_path = Path(args.readme)
        readme_text = readme_path.read_text(encoding="utf-8")
        new_block = render_profile_markdown(metrics)
        updated = update_readme_section(readme_text, new_block)
        readme_path.write_text(updated, encoding="utf-8")
        print(f"Updated {readme_path}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
