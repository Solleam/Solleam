"""Unit tests for scripts/update_profile.py."""

from __future__ import annotations

import datetime as dt
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import update_profile as up  # noqa: E402


class UpdateProfileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = dt.datetime(2026, 12, 8, 20, 30, tzinfo=dt.timezone(dt.timedelta(hours=8)))

    def test_compute_streaks_when_today_is_zero(self) -> None:
        days = [
            ("2026-12-03", 1),
            ("2026-12-04", 0),
            ("2026-12-05", 2),
            ("2026-12-06", 3),
            ("2026-12-07", 4),
            ("2026-12-08", 0),
        ]
        current, longest = up.compute_streaks(days, self.now.date())
        self.assertEqual(current, 3)
        self.assertEqual(longest, 3)

    def test_compute_streaks_when_today_is_active(self) -> None:
        days = [
            ("2026-12-01", 2),
            ("2026-12-02", 2),
            ("2026-12-03", 2),
            ("2026-12-04", 2),
            ("2026-12-05", 0),
            ("2026-12-06", 1),
            ("2026-12-07", 2),
            ("2026-12-08", 5),
        ]
        current, longest = up.compute_streaks(days, self.now.date())
        self.assertEqual(current, 3)
        self.assertEqual(longest, 4)

    def test_render_all_svgs_valid_xml_and_byte_weighted_langs(self) -> None:
        user = up.default_seed_user("Solleam", self.now)
        user["bio"] = "AI & Full-Stack <Dev> \"2026\""
        user["pullRequests"] = {"totalCount": 12}
        user["issues"] = {"totalCount": 4}
        user["repositories"]["nodes"] = [
            {
                "name": "awesome-app",
                "url": "https://github.com/Solleam/awesome-app",
                "description": "Fast <tool> & runner | v2",
                "stargazerCount": 42,
                "forkCount": 5,
                "pushedAt": "2026-12-08T10:00:00Z",
                "isPrivate": False,
                "primaryLanguage": {"name": "TypeScript", "color": "#3178c6"},
                "languages": {
                    "edges": [
                        {"size": 7500, "node": {"name": "TypeScript", "color": "#3178c6"}},
                        {"size": 2500, "node": {"name": "Python", "color": "#3572A5"}},
                    ]
                },
            },
            {
                "name": "secret-repo",
                "url": "https://github.com/Solleam/secret-repo",
                "description": "Private",
                "stargazerCount": 999,
                "forkCount": 0,
                "pushedAt": "2026-12-08T10:00:00Z",
                "isPrivate": True,
                "primaryLanguage": {"name": "Go", "color": "#00ADD8"},
                "languages": {"edges": []},
            },
        ]
        metrics = up.compute_metrics(user, self.now)
        self.assertEqual(metrics["total_stars"], 42)
        self.assertEqual(len(metrics["recent_repos"]), 1)
        self.assertEqual(metrics["top_langs"][0]["name"], "TypeScript")
        self.assertEqual(metrics["top_langs"][0]["pct"], 75.0)
        self.assertEqual(len(metrics["last_31_days"]), 31)

        svg = up.render_daily_status_svg(metrics)
        root = ET.fromstring(svg)
        self.assertEqual(root.tag, "{http://www.w3.org/2000/svg}svg")

    def test_update_readme_section_replaces_only_marked_block(self) -> None:
        original = (
            "# Header\n\n"
            f"{up.START_MARKER}\nold stuff\n{up.END_MARKER}\n\n"
            "## Footer\n"
        )
        updated = up.update_readme_section(original, "new synced content")
        self.assertIn("# Header", updated)
        self.assertIn("## Footer", updated)
        self.assertIn("new synced content", updated)
        self.assertNotIn("old stuff", updated)

    def test_main_skips_readme_when_markers_absent(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            readme = tmp / "README.md"
            readme.write_text("# Simple Profile\n", encoding="utf-8")
            svg_out = tmp / "daily-status.svg"

            rc = up.main(
                [
                    "--username",
                    "Solleam",
                    "--readme",
                    str(readme),
                    "--svg-out",
                    str(svg_out),
                    "--seed-only",
                    "--update-readme",
                ]
            )
            self.assertEqual(rc, 0)
            self.assertEqual(readme.read_text(encoding="utf-8"), "# Simple Profile\n")
            self.assertTrue(svg_out.exists())


if __name__ == "__main__":
    unittest.main()
