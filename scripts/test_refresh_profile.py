"""Exercise the profile calendar, landscape and refresh behavior offline."""

import importlib.util
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError


spec = importlib.util.spec_from_file_location("refresh_profile", Path(__file__).with_name("refresh-profile.py"))
profile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(profile)

NOW = datetime(2026, 11, 29, 4, 23, tzinfo=timezone.utc)
README = f"# Profile\n\n{profile.START}\n\nprevious snapshot\n\n{profile.END}\n\nA footnote.\n"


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


class ProfileTests(unittest.TestCase):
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

    def test_activity_shapes_each_ridge_in_chronological_order(self):
        calendar = profile.calendar_window(calendar_html(), NOW.date())
        for index, day in enumerate((0, 28, 56)):
            with self.subTest(day=day):
                busier = calendar.copy()
                busier[day] = (calendar[day][0], 4, 12)
                original = ET.fromstring(profile.render_chart(calendar))
                updated = ET.fromstring(profile.render_chart(busier))
                for ridge in range(3):
                    path = f".//*[@id='ridge{ridge}']"
                    before = original.find(path).get("d")
                    after = updated.find(path).get("d")
                    self.assertEqual(before != after, index == ridge)

    def test_train_windows_represent_weeks_across_carriages_without_tooltips(self):
        calendar = profile.calendar_window(calendar_html(tip=False), NOW.date())
        for index in (0, 27, 28, 55):
            calendar[index] = (calendar[index][0], 1, None)
        landscape = ET.fromstring(profile.render_chart(calendar))
        windows = landscape.find(".//*[@id='windows']")
        self.assertEqual(len(windows), 12)
        lit = [index for index, window in enumerate(windows) if window.get("fill") == "#ffcc60"]
        self.assertEqual(lit, [0, 3, 4, 7, 11])

    def test_partial_counts_do_not_imply_a_total(self):
        calendar = profile.calendar_window(calendar_html(tip=False), NOW.date())
        snapshot = profile.render_snapshot(calendar)
        self.assertIn("**1 active day**", snapshot)
        self.assertNotIn("contribution", snapshot)

    def test_success_only_replaces_the_marked_readme_region_and_validates_svg(self):
        calendar = profile.calendar_window(calendar_html(), NOW.date())
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            readme, chart = self.make_files(root)
            with patch.object(profile, "public_calendar", return_value=calendar):
                profile.refresh(root, NOW)
                first = (readme.read_bytes(), chart.read_bytes())
                profile.refresh(root, NOW)
                self.assertEqual(first, (readme.read_bytes(), chart.read_bytes()))
            result = readme.read_text(encoding="utf-8")
            self.assertTrue(result.startswith("# Profile\n\n" + profile.START))
            self.assertTrue(result.endswith(profile.END + "\n\nA footnote.\n"))
            self.assertIn("**12 contributions**", result)
            self.assertIn("**1 active day**", result)
            self.assertIn("28 Nov 2026 UTC", result)
            root_svg = ET.parse(chart).getroot()
            self.assertEqual(root_svg.get("viewBox"), "0 0 1080 246")
            self.assertIn("prefers-reduced-motion", chart.read_text(encoding="utf-8"))

    def test_fetch_failure_does_not_modify_either_file(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            readme, chart = self.make_files(root)
            prior = (readme.read_bytes(), chart.read_bytes())
            with patch.object(profile, "public_calendar", side_effect=URLError("unavailable")):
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
