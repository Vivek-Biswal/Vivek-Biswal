"""Draw a mountain landscape from the last 12 weeks of public GitHub activity."""

import re
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from string import Template
from urllib.request import Request, urlopen


LOGIN = "Vivek-Biswal"
GITHUB = "https://github.com"
DAYS = 84
START = "<!-- telemetry:start -->"
END = "<!-- telemetry:end -->"
TEMPLATE = Path(__file__).with_name("landscape.svg.tmpl")


def read_url(url, accept):
    request = Request(url, headers={
        "Accept": accept,
        "Accept-Language": "en-US",
        "User-Agent": "Vivek-Biswal-Profile/2.0",
    })
    with urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8")


class CalendarParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.levels = {}
        self.counts = {}
        self.tooltip_for = None
        self.tooltip_parts = []

    def handle_starttag(self, tag, attrs):
        fields = dict(attrs)
        if tag == "tool-tip":
            self.tooltip_for = fields.get("for")
            self.tooltip_parts = []
        if tag != "td" or "ContributionCalendar-day" not in (fields.get("class") or "").split():
            return
        raw_date = fields.get("data-date")
        raw_level = fields.get("data-level")
        if raw_date is None:
            return
        if raw_level not in ("0", "1", "2", "3", "4"):
            raise ValueError("GitHub returned an unsupported contribution level")
        day = date.fromisoformat(raw_date)
        level = int(raw_level)
        if day in self.levels and self.levels[day][0] != level:
            raise ValueError("GitHub returned conflicting contribution data")
        self.levels[day] = (level, fields.get("id"))

    def handle_data(self, data):
        if self.tooltip_for:
            self.tooltip_parts.append(data)

    def handle_endtag(self, tag):
        if tag != "tool-tip" or not self.tooltip_for:
            return
        tooltip = "".join(self.tooltip_parts).strip()
        match = re.match(r"(No|[0-9,]+) contributions? on\b", tooltip, re.IGNORECASE)
        if match:
            value = match.group(1).lower().replace(",", "")
            self.counts[self.tooltip_for] = 0 if value == "no" else int(value)
        self.tooltip_for = None
        self.tooltip_parts = []


def intensity(count):
    return sum(count >= limit for limit in (1, 3, 6, 10))


def calendar_window(html, as_of):
    parser = CalendarParser()
    parser.feed(html)
    parser.close()
    days = [as_of - timedelta(days=offset) for offset in range(DAYS, 0, -1)]
    if any(day not in parser.levels for day in days):
        raise ValueError("GitHub's contribution calendar did not cover all 84 complete UTC days")
    calendar = []
    for day in days:
        level, cell_id = parser.levels[day]
        count = parser.counts.get(cell_id, 0 if level == 0 else None)
        if count is not None and (count > 0) != (level > 0):
            raise ValueError("GitHub's contribution tooltip disagreed with its heatmap cell")
        calendar.append((day, intensity(count) if count is not None else level, count))
    if any(count is None for _, _, count in calendar):
        return [(day, parser.levels[day][0], None) for day in days]
    return calendar


def public_calendar(as_of):
    sources = (
        f"{GITHUB}/users/{LOGIN}/contributions",
        f"{GITHUB}/{LOGIN}",
    )
    for url in sources:
        try:
            return calendar_window(read_url(url, "text/html"), as_of)
        except (OSError, ValueError) as error:
            print(f"Contribution calendar source unavailable: {url} ({error})")
    raise ValueError("Could not validate the visitor-visible contribution calendar")


# The terrain keeps its silhouette in quiet weeks. Each of the 28 offsets
# along a ridge rises by up to 24 pixels according to that day's activity.
RIDGES = (
    (167, 160, 152, 147, 145, 128, 117, 123, 109, 97, 105, 95, 87, 99,
     108, 113, 108, 91, 82, 70, 74, 60, 55, 68, 83, 79, 67, 60),
    (169, 163, 161, 163, 154, 141, 135, 130, 138, 129, 124, 116, 121, 132,
     135, 127, 116, 105, 99, 103, 89, 95, 85, 77, 87, 94, 94, 85),
    (185, 177, 168, 159, 158, 157, 163, 165, 156, 149, 146, 152, 157, 161,
     158, 149, 143, 132, 128, 133, 120, 116, 108, 114, 101, 104, 96, 89),
)


def ridge_path(heights, days):
    points = []
    for index, (base, (_, level, _)) in enumerate(zip(heights, days, strict=True)):
        x = 432 + 24 * index
        y = base - 6 * level
        if points:
            # Break up the straight slopes between daily samples.
            middle = (previous + y) // 2
            points.append(f"{x - 15},{middle + index % 5 - 2} {x - 9},{middle - index % 3}")
        points.append(f"{x},{y}")
        previous = y
    return " ".join(points)


def train_windows(calendar):
    """Light one window per active week, from the rear carriage to the front."""
    windows = []
    for week in range(DAYS // 7):
        start = week * 7
        active = any(level for _, level, _ in calendar[start:start + 7])
        carriage, window = divmod(week, 4)
        x = 44 * carriage + 4 + 9 * window
        color = "#ffcc60" if active else "#192c41"
        windows.append(f'<rect x="{x}" y="2" width="7" height="5" rx="1" fill="{color}"/>')
    return "\n              ".join(windows)


def render_chart(calendar):
    ridges = {}
    for index, heights in enumerate(RIDGES):
        start = index * len(heights)
        days = calendar[start:start + len(heights)]
        ridges[f"ridge{index}"] = ridge_path(heights, days)
    return Template(TEMPLATE.read_text(encoding="utf-8")).substitute(
        first=calendar[0][0], last=calendar[-1][0], windows=train_windows(calendar), **ridges
    )


def render_snapshot(calendar):
    first, last = calendar[0][0], calendar[-1][0]
    active = sum(level > 0 for _, level, _ in calendar)
    day_label = "day" if active == 1 else "days"
    counts = [count for _, _, count in calendar if count is not None]
    summary = f"**{active} active {day_label}**"
    if len(counts) == DAYS:
        total = sum(counts)
        label = "contribution" if total == 1 else "contributions"
        summary = f"**{total:,} {label}** · {summary}"
    return f"{first:%d %b %Y} – {last:%d %b %Y} UTC · {summary}"


def refresh(root, now):
    readme_path = root / "README.md"
    chart_path = root / "assets" / "telemetry.svg"
    readme = readme_path.read_text(encoding="utf-8")
    start = readme.find(f"\n{START}\n")
    end = readme.find(f"\n{END}\n")
    if start == -1 or end <= start or readme.count(START) != 1 or readme.count(END) != 1:
        raise ValueError("README.md must contain one telemetry marker pair on separate lines")
    if not chart_path.is_file():
        raise ValueError("The starter telemetry asset is missing")

    as_of = now.date()
    calendar = public_calendar(as_of)
    chart = render_chart(calendar)
    snapshot = render_snapshot(calendar)
    updated = readme[: start + len(START) + 1] + f"\n{snapshot}\n" + readme[end:]
    readme_path.write_text(updated, encoding="utf-8", newline="\n")
    chart_path.write_text(chart, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    try:
        refresh(Path(__file__).resolve().parents[1], datetime.now(timezone.utc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise SystemExit(f"Profile refresh stopped: {error}") from None
