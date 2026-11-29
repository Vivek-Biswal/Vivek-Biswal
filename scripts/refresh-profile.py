"""Refresh the Signal Room from visitor-visible GitHub data."""

import json
import os
import re
from datetime import date, datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen


LOGIN = "Vivek-Biswal"
API = "https://api.github.com"
GITHUB = "https://github.com"
DAYS = 84
START = "<!-- telemetry:start -->"
END = "<!-- telemetry:end -->"
PALETTE = ("#162134", "#1f534f", "#24877b", "#36c8af", "#52f4d1")
REPO_NAME = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")


def read_url(url, accept, authenticate=False):
    request = Request(
        url,
        headers={
            "Accept": accept,
            "Accept-Language": "en-US",
            "User-Agent": "Vivek-Biswal-Signal-Room/1.0",
        },
    )
    if url.startswith(f"{API}/"):
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        if authenticate and (token := os.environ.get("GH_TOKEN")):
            request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=20) as response:
        return response.read().decode("utf-8")


def read_api(path, object_type):
    url = f"{API}{path}"
    accept = "application/vnd.github+json"
    authenticate = bool(os.environ.get("GH_TOKEN"))
    try:
        response = read_url(url, accept, authenticate)
    except HTTPError as error:
        if not authenticate or error.code not in (401, 403, 404):
            raise
        response = read_url(url, accept)
    data = json.loads(response)
    if not isinstance(data, object_type):
        raise ValueError(f"Unexpected GitHub API response for {path}")
    return data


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


def repository_totals():
    repositories = {}
    page = 1
    while True:
        batch = read_api(f"/users/{LOGIN}/repos?type=owner&per_page=100&page={page}", list)
        for repo in batch:
            owner = repo.get("owner", {}).get("login", "")
            if repo.get("private") is not False or owner.lower() != LOGIN.lower():
                raise ValueError("GitHub returned a repository outside the public owner scope")
            stars = repo.get("stargazers_count")
            if not isinstance(repo.get("fork"), bool) or type(stars) is not int or stars < 0:
                raise ValueError("GitHub returned incomplete repository statistics")
            repositories[repo["id"]] = repo
        if len(batch) < 100:
            break
        page += 1
    if not repositories:
        raise ValueError("The public repository list unexpectedly returned empty")
    source_stars = sum(repo["stargazers_count"] for repo in repositories.values() if not repo["fork"])
    return len(repositories), source_stars


def event_target(event, repo):
    kind = event.get("type")
    payload = event.get("payload") or {}
    action = payload.get("action")
    if kind == "PushEvent":
        head = payload.get("head") or ""
        if re.fullmatch(r"[0-9a-f]{40}", head) and head != "0" * 40:
            return f"Pushed `{head[:7]}` to `{repo}`", f"/{repo}/commit/{head}"
    if kind == "PullRequestEvent":
        pull = payload.get("pull_request") or {}
        number = pull.get("number", payload.get("number"))
        if type(number) is int and number > 0 and action in ("opened", "reopened", "closed"):
            verb = "Merged" if action == "closed" and pull.get("merged") is True else action.capitalize()
            return f"{verb} PR `{repo}#{number}`", f"/{repo}/pull/{number}"
    if kind == "IssuesEvent":
        number = (payload.get("issue") or {}).get("number")
        if type(number) is int and number > 0 and action in ("opened", "reopened", "closed"):
            return f"{action.capitalize()} issue `{repo}#{number}`", f"/{repo}/issues/{number}"
    return None


def public_activity(now):
    events = read_api(f"/users/{LOGIN}/events/public?per_page=100", list)
    choices = []
    for event in events:
        repo = (event.get("repo") or {}).get("name") or ""
        if event.get("public") is not True or not REPO_NAME.fullmatch(repo):
            continue
        if repo.lower() == f"{LOGIN}/{LOGIN}".lower() or repo.rsplit("/", 1)[1] in (".", ".."):
            continue
        if not (target := event_target(event, repo)):
            continue
        happened = datetime.fromisoformat(event["created_at"].replace("Z", "+00:00"))
        if now - timedelta(days=30) <= happened <= now:
            choices.append((happened, *target))
    choices.sort(reverse=True)
    entries = []
    seen = set()
    for happened, label, path in choices:
        if path in seen:
            continue
        seen.add(path)
        entries.append(f"- **{happened.date().isoformat()}** · [{label}]({GITHUB}{path})")
        if len(entries) == 5:
            break
    return entries


def render_chart(calendar):
    first, last = calendar[0][0], calendar[-1][0]
    active = sum(level > 0 for _, level, _ in calendar)
    start = first - timedelta(days=(first.weekday() + 1) % 7)
    cells = []
    months = []
    last_month_column = -2
    for day, level, count in calendar:
        column, row = divmod((day - start).days, 7)
        x, y = 66 + column * 44, 133 + row * 27
        if (day == first or day.day == 1) and column > last_month_column + 1:
            months.append(f'<text x="{x}" y="119">{day.strftime("%b").upper()}</text>')
            last_month_column = column
        detail = f"activity level {level} of 4"
        if count is not None:
            detail = f"{count} {'contribution' if count == 1 else 'contributions'}"
        cells.append(
            f'<rect x="{x}" y="{y}" width="36" height="20" rx="3" fill="{PALETTE[level]}">'
            f"<title>{day.isoformat()} · {detail}</title></rect>"
        )
    legend = "\n  ".join(
        f'<rect x="{696 + index * 38}" y="267" width="28" height="13" rx="2" fill="{color}"/>'
        for index, color in enumerate(PALETTE)
    )
    chart_cells = "\n    ".join(cells)
    return f"""<svg xmlns="http://www.w3.org/2000/svg" width="960" height="358" viewBox="0 0 960 358" role="img" aria-labelledby="title desc">
  <title id="title">Contribution scan</title>
  <desc id="desc">GitHub's visitor-visible graph from {first} through {last}, with {active} active days out of {DAYS}. Brighter cells mean a higher activity level.</desc>
  <style>
    .label {{ font: 700 17px ui-monospace, monospace; letter-spacing: 2px }}
    .mono {{ font: 16px ui-monospace, monospace }}
    .sweep {{ opacity: 0; animation: sweep 4.8s ease-in-out }}
    @keyframes sweep {{
      0% {{ transform: translateX(0); opacity: 0 }}
      13%, 85% {{ opacity: .65 }}
      100% {{ transform: translateX(582px); opacity: 0 }}
    }}
    @media (prefers-reduced-motion: reduce) {{ .sweep {{ animation: none }} }}
  </style>
  <rect x="1" y="1" width="958" height="356" rx="18" fill="#0c111c" stroke="#2b364c" stroke-width="2"/>
  <path d="M41 56h12m-6-6v12" stroke="#ffbc6b" stroke-width="2"/>
  <text x="66" y="62" fill="#eef5fa" font-family="system-ui, sans-serif" font-size="32" font-weight="800">Contribution scan</text>
  <text x="66" y="88" class="mono" fill="#a2b1ca">{first} / {last} UTC</text>
  <path d="M660 98v223m-625-224h890" fill="none" stroke="#2b364c"/>
  <g class="mono" fill="#a2b1ca">{"".join(months)}</g>
  <g class="mono" fill="#a2b1ca"><text x="34" y="175">M</text><text x="34" y="229">W</text><text x="34" y="283">F</text></g>
  <g>
    {chart_cells}
  </g>
  <path class="sweep" d="M60 128v191" fill="none" stroke="#eef5fa" stroke-width="2"/>
  <text x="696" y="138" fill="#ffbc6b" class="label">ACTIVE DAYS</text>
  <text x="690" y="215" fill="#52f4d1" font-family="system-ui, sans-serif" font-size="76" font-weight="800">{active}</text>
  <text x="696" y="242" fill="#a2b1ca" class="mono">OF {DAYS} COMPLETE DAYS</text>
  {legend}
  <text x="696" y="307" fill="#a2b1ca" class="mono">LOWER</text>
  <text x="820" y="307" fill="#a2b1ca" class="mono">HIGHER</text>
</svg>
"""


def render_snapshot(as_of, calendar, totals, events):
    count, stars = totals
    active = sum(level > 0 for _, level, _ in calendar)
    counts = [value for _, _, value in calendar if value is not None]
    activity_count = ""
    if len(counts) == DAYS:
        total = sum(counts)
        activity_count = f" · **{total} {'contribution' if total == 1 else 'contributions'}**"
    activity = "\n".join(events) or "No matching events in the recent public feed."
    star_label = "star" if stars == 1 else "stars"
    repository_label = "repository" if count == 1 else "repositories"
    active_label = "day" if active == 1 else "days"
    metrics = (
        f"**{active} active {active_label}** of {DAYS} on the visitor-visible contribution graph{activity_count}"
        f"  \n**{count} owned public {repository_label}**"
        f" · **{stars} {star_label} across owned non-fork repositories**"
    )
    return f"""{metrics}

*Daily snapshot refreshed {as_of} UTC. [GitHub contribution calendar]({GITHUB}/users/{LOGIN}/contributions)*

<details>
<summary>Recent public activity</summary>

{activity}

The public feed covers up to 30 days and can lag behind GitHub activity.

</details>"""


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
    totals = repository_totals()
    events = public_activity(now)
    chart = render_chart(calendar)
    snapshot = render_snapshot(as_of, calendar, totals, events)
    updated = readme[: start + len(START) + 1] + f"\n{snapshot}\n" + readme[end:]
    readme_path.write_text(updated, encoding="utf-8", newline="\n")
    chart_path.write_text(chart, encoding="utf-8", newline="\n")


if __name__ == "__main__":
    try:
        refresh(Path(__file__).resolve().parents[1], datetime.now(timezone.utc))
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        raise SystemExit(f"Signal Room refresh stopped: {error}") from None
