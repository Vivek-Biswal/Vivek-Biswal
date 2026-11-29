"""Exercise the profile's parser, feed filtering and failure behavior offline."""

import importlib.util
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError, URLError


spec = importlib.util.spec_from_file_location("refresh_profile", Path(__file__).with_name("refresh-profile.py"))
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)

NOW = datetime(2026, 11, 29, 4, 23, tzinfo=timezone.utc)
README = f"# Signal Room\n\n{profile.START}\n\nprevious snapshot\n\n{profile.END}\n\nA footnote.\n"


def calendar_html(tip=True):
    cells = []
    for offset in range(profile.DAYS, 0, -1):
        day = NOW.date() - timedelta(days=offset)
        level = 2 if offset == 2 else 0
        cells.append(
            f'<td data-level="{level}" id="d{offset}" data-date="{day}" '
            f'class="ContributionCalendar-day additional-class"></td>'
        )
        if tip and level:
            cells.append(f'<tool-tip for="d{offset}"><span>12 contributions</span> on November 27th.</tool-tip>')
    return "".join(cells)


def pull_event(repo, number, age, public=True):
    return {
        "type": "PullRequestEvent",
        "public": public,
        "created_at": (NOW - timedelta(days=age)).isoformat(),
        "repo": {"name": repo},
        "payload": {"action": "opened", "pull_request": {"number": number, "title": "</details>"}},
    }


class SignalRoomTests(unittest.TestCase):
    def test_calendar_drops_partial_current_day_and_preserves_exact_counts(self):
        today = f'<td class="ContributionCalendar-day" data-date="{NOW.date()}" data-level="4"></td>'
        calendar = profile.calendar_window(calendar_html() + today, NOW.date())
        self.assertEqual(len(calendar), 84)
        self.assertEqual(calendar[-2], (NOW.date() - timedelta(days=2), 4, 12))
        self.assertEqual(calendar[-1], (NOW.date() - timedelta(days=1), 0, 0))

    def test_missing_positive_tooltip_keeps_the_source_levels(self):
        calendar = profile.calendar_window(calendar_html(tip=False), NOW.date())
        self.assertEqual(calendar[-2][1:], (2, None))
        self.assertEqual(calendar[-1][1:], (0, None))

    def test_calendars_require_full_coverage_and_fall_back_to_the_public_profile(self):
        with self.assertRaisesRegex(ValueError, "all 84 complete UTC days"):
            profile.calendar_window('<td data-date="2026-11-28"></td>', NOW.date())
        with patch.object(profile, "read_url", side_effect=[URLError("unavailable"), calendar_html()]) as fetch:
            with patch("builtins.print"):
                self.assertEqual(len(profile.public_calendar(NOW.date())), 84)
            for call in fetch.call_args_list:
                self.assertTrue(call.args[0].startswith("https://github.com/"))

    def test_public_api_can_retry_without_workflow_token(self):
        unavailable = HTTPError("https://api.github.com", 403, "Forbidden", None, None)
        with (
            patch.dict(profile.os.environ, {"GH_TOKEN": "test-token"}),
            patch.object(profile, "read_url", side_effect=[unavailable, "[]"]) as fetch,
        ):
            self.assertEqual(profile.read_api("/public", list), [])
            self.assertIs(fetch.call_args_list[0].args[2], True)
            self.assertEqual(len(fetch.call_args_list[1].args), 2)

    def test_public_feed_filters_and_deduplicates(self):
        events = [
            pull_event("safe/project", 7, 4),
            pull_event("safe/project", 7, 1),
            pull_event("safe/project", 8, 31),
            pull_event("safe/hidden", 4, 1, public=False),
            pull_event("safe/project) [bad", 4, 1),
            pull_event("safe/..", 4, 1),
            pull_event(f"{profile.LOGIN}/{profile.LOGIN}", 2, 1),
        ]
        with patch.object(profile, "read_api", return_value=events):
            self.assertEqual(
                profile.public_activity(NOW),
                ["- **2026-11-28** · [Opened PR `safe/project#7`](https://github.com/safe/project/pull/7)"],
            )

    def test_stars_exclude_forks_and_private_responses_are_rejected(self):
        public = {
            "owner": {"login": profile.LOGIN},
            "private": False,
            "fork": False,
            "stargazers_count": 3,
            "id": 1,
        }
        fork = {**public, "id": 2, "fork": True, "stargazers_count": 99}
        with patch.object(profile, "read_api", return_value=[public, fork]):
            self.assertEqual(profile.repository_totals(), (2, 3))
        with patch.object(profile, "read_api", return_value=[{**public, "private": True}]):
            with self.assertRaisesRegex(ValueError, "outside the public owner"):
                profile.repository_totals()

    def test_success_only_replaces_the_marked_readme_region_and_validates_svg(self):
        calendar = profile.calendar_window(calendar_html(), NOW.date())
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            readme, chart = self.make_files(root)
            with (
                patch.object(profile, "public_calendar", return_value=calendar),
                patch.object(profile, "repository_totals", return_value=(14, 1)),
                patch.object(profile, "public_activity", return_value=[]),
            ):
                profile.refresh(root, NOW)
                first = (readme.read_bytes(), chart.read_bytes())
                profile.refresh(root, NOW)
                self.assertEqual(first, (readme.read_bytes(), chart.read_bytes()))
            result = readme.read_text(encoding="utf-8")
            self.assertTrue(result.startswith("# Signal Room\n\n" + profile.START))
            self.assertTrue(result.endswith(profile.END + "\n\nA footnote.\n"))
            self.assertIn("**12 contributions**", result)
            self.assertIn("**1 star across owned non-fork repositories**", result)
            self.assertIn("2026-11-29 UTC", result)
            root_svg = ET.parse(chart).getroot()
            self.assertEqual(root_svg.get("viewBox"), "0 0 960 358")
            self.assertIn("prefers-reduced-motion", chart.read_text(encoding="utf-8"))

    def test_fetch_failure_does_not_modify_either_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            readme, chart = self.make_files(root)
            prior = (readme.read_bytes(), chart.read_bytes())
            with (
                patch.object(profile, "public_calendar", return_value=profile.calendar_window(calendar_html(), NOW.date())),
                patch.object(profile, "repository_totals", side_effect=URLError("unavailable")),
            ):
                with self.assertRaises(URLError):
                    profile.refresh(root, NOW)
            self.assertEqual(prior, (readme.read_bytes(), chart.read_bytes()))

    @staticmethod
    def make_files(root):
        readme = root / "README.md"
        chart = root / "assets" / "telemetry.svg"
        chart.parent.mkdir()
        readme.write_text(README, encoding="utf-8")
        chart.write_text("<svg/>", encoding="utf-8")
        return readme, chart


if __name__ == "__main__":
    unittest.main()
