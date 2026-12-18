"""Draw the profile status sheet from the GitHub API.

It writes assets/panel-light.svg and assets/panel-dark.svg and rewrites the one marked
block in README.md (the image tag and its alt text). Nothing in the sheet is typed by
hand: the name, bio, location, numbers, curve, dots, repo names, languages and pinned repos all come from
the API. Pin or unpin a repo on the profile and the next run follows.

Usage:
    GITHUB_TOKEN=<token> python build.py <login>

Standard library only.
"""
import datetime as dt
import html
import json
import math
import os
import pathlib
import re
import sys
import urllib.error
import urllib.request

ROOT = pathlib.Path(__file__).parent
API = "https://api.github.com/graphql"
UTC = dt.timezone.utc
KST = dt.timezone(dt.timedelta(hours=9))
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
LATEST = 5                                     # rows under "latest uploads"; one more when six repos are pinned
LANGS = 6                                      # language rows without pins; with pins the block is one column of LATEST
PINS = 6                                       # GitHub allows six pinned items
FRESH, RECENT = dt.timedelta(days=2), dt.timedelta(days=7)

MONO = 'ui-monospace,SFMono-Regular,"SF Mono",Menlo,Consolas,"Liberation Mono",monospace'
THEMES = {
    "light": {"ink": "#1F2328", "muted": "#59636E", "accent": "#B5471B"},
    "dark": {"ink": "#F0F6FC", "muted": "#9198A1", "accent": "#F0883E"},
}
# Sheet geometry, in viewBox units. Text is 15 units tall; one monospace character is set to 9 units wide.
W, H = 720, 372                                # H is the height before the language rows are added
SIZE, CHAR = 15, 9
COLS = 38                                      # characters in one key ..... value row
LEFT, RIGHT = 2, W - 2 - COLS * CHAR           # x of the two columns
BAR_AT, BAR_CELLS = 14, 20                     # language rows: the share bar starts at this character, this many wide
SKY_TOP, SKY_BASE = 44, 110                    # repo dots stack upward from SKY_BASE
RIDGE_TOP, BASE = 120, 200                     # the curve rises from BASE up to RIDGE_TOP
DOT = 5                                        # pitch of the repo dots

QUERY = """query($login:String!, $after:String){
  user(login:$login){
    login bio location websiteUrl
    contributionsCollection{ contributionCalendar{
      totalContributions
      weeks{ contributionDays{ date contributionCount } }
    } }
    pinnedItems(first:6, types:REPOSITORY){
      nodes{ ... on Repository{ name owner{ login } primaryLanguage{ name } } }
    }
    repositories(first:100, after:$after, ownerAffiliations:OWNER, isFork:false, privacy:PUBLIC,
                 orderBy:{field:PUSHED_AT, direction:DESC}){
      pageInfo{ hasNextPage endCursor }
      nodes{ name createdAt pushedAt primaryLanguage{ name } }
    }
  }
}"""


def call(token, variables):
    request = urllib.request.Request(
        API,
        data=json.dumps({"query": QUERY, "variables": variables}).encode(),
        headers={"Authorization": f"Bearer {token}", "User-Agent": "profile-readme-build"},
    )
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            body = json.load(response)
    except urllib.error.HTTPError as error:
        raise SystemExit(f"GitHub API answered {error.code} {error.reason}; nothing written") from error
    if body.get("errors") or not (body.get("data") or {}).get("user"):
        raise SystemExit(f"GitHub API returned no user data: {body.get('errors')}; nothing written")
    return body["data"]["user"]


def fetch(login, token):
    user = call(token, {"login": login, "after": None})
    repos = list(user["repositories"]["nodes"])
    page = user["repositories"]["pageInfo"]
    while page["hasNextPage"]:
        more = call(token, {"login": login, "after": page["endCursor"]})["repositories"]
        repos += more["nodes"]
        page = more["pageInfo"]
    return user, repos


def when(stamp):
    return dt.datetime.fromisoformat(stamp.replace("Z", "+00:00"))


def summarize(user, repos, now):
    calendar = user["contributionsCollection"]["contributionCalendar"]
    days = [(dt.date.fromisoformat(d["date"]), d["contributionCount"])
            for w in calendar["weeks"] for d in w["contributionDays"]]
    days = [d for d in days if d[0] <= now.date()]      # the API's own window: the past year
    if not days:
        raise SystemExit("the contribution calendar came back empty; nothing written")
    repos = [r for r in repos if r["name"].lower() != user["login"].lower()]  # the profile repo is not an upload
    first = days[0][0]
    pins = [r for r in user["pinnedItems"]["nodes"] if r][:PINS]
    mine = {r["name"].lower() for r in pins if r["owner"]["login"].lower() == user["login"].lower()}
    week = now - RECENT
    return {
        "login": user["login"],
        "bio": (user["bio"] or "").strip().lstrip("-•* ").strip(),
        "location": (user["location"] or "").strip(),
        "site": (user["websiteUrl"] or "").strip(),
        "asof": now.astimezone(KST).date(),
        "repos": len(repos),
        "new30": sum(1 for r in repos if now - when(r["createdAt"]) <= dt.timedelta(days=30)),
        "fresh": sum(1 for r in repos if now - when(r["pushedAt"]) <= FRESH),
        "contributions": calendar["totalContributions"],
        "active": sum(1 for _, n in days if n),
        "days": days,
        # (day created, tier): 2 pinned on the profile, 1 pushed in the last week, 0 older
        "dots": sorted((when(r["createdAt"]).date(),
                        2 if r["name"].lower() in mine else int(when(r["pushedAt"]) >= week))
                       for r in repos if when(r["createdAt"]).date() >= first),
        "latest": [(r["name"], when(r["pushedAt"]).astimezone(KST).date()) for r in repos[:PINS]],
        "languages": languages(repos),
        # (name as shown, primary language): the owner's own pins by name, anyone else's as owner/name
        "pinned": [(r["name"] if r["name"].lower() in mine else f'{r["owner"]["login"]}/{r["name"]}',
                    (r.get("primaryLanguage") or {}).get("name", "")) for r in pins],
    }


def languages(repos):
    """Repos counted by the primary language GitHub detects, largest first."""
    counts = {}
    for r in repos:
        if r.get("primaryLanguage"):
            counts[r["primaryLanguage"]["name"]] = counts.get(r["primaryLanguage"]["name"], 0) + 1
    return sorted(counts.items(), key=lambda kv: (-kv[1], kv[0].lower()))


def top_rows(ranked, limit):
    """The first `limit` rows of a ranked list; when it is longer, the tail is summed into a last 'other' row."""
    if len(ranked) <= limit:
        return ranked
    return ranked[:limit - 1] + [("other", sum(n for _, n in ranked[limit - 1:]))]


def esc(text):
    return html.escape(str(text), quote=True)


def date_text(day):
    return f"{MONTHS[day.month - 1]} {day.day:02d}"


def curve_path(points):
    """A smooth curve through the daily points (Catmull-Rom as cubic Beziers), never dipping below BASE."""
    d = f"M{points[0][0]:.1f},{points[0][1]:.1f}"
    for i in range(len(points) - 1):
        p0, p1, p2, p3 = points[max(i - 1, 0)], points[i], points[i + 1], points[min(i + 2, len(points) - 1)]
        c1 = (p1[0] + (p2[0] - p0[0]) / 6, min(p1[1] + (p2[1] - p0[1]) / 6, BASE))
        c2 = (p2[0] - (p3[0] - p1[0]) / 6, min(p2[1] - (p3[1] - p1[1]) / 6, BASE))
        d += f"C{c1[0]:.1f},{c1[1]:.1f} {c2[0]:.1f},{c2[1]:.1f} {p2[0]:.1f},{p2[1]:.1f}"
    return d


def row(x, y, key, value, value_class="v", key_class="k"):
    """One 'key ....... value' line, COLS characters wide whatever monospace font the reader has."""
    key, value = str(key), str(value)
    room = COLS - len(value) - 3                 # leave at least one leader dot between two spaces
    if len(key) > room:
        key = key[:room - 1] + "…"
    if not value:                                # nothing to lead to: the key stands alone
        return f'<text class="{key_class}" x="{x}" y="{y}">{esc(key)}</text>'
    dots = "." * (COLS - len(key) - len(value) - 2)
    return (f'<text x="{x}" y="{y}" textLength="{COLS * CHAR}" lengthAdjust="spacing" xml:space="preserve">'
            f'<tspan class="{key_class}">{esc(key)}</tspan><tspan class="d"> {dots} </tspan>'
            f'<tspan class="{value_class}">{esc(value)}</tspan></text>')


def share_row(x, y, name, count, share, t):
    """A language row: name, a bar as long as its share of the counted repos, the rest of the track as dots, count."""
    name = name if len(name) <= BAR_AT - 1 else name[:BAR_AT - 2] + "…"
    x0, track = x + BAR_AT * CHAR, BAR_CELLS * CHAR
    width = max(3, round(track * share))
    dots = max(0, (track - width - 3) // CHAR)          # whole character cells left after the bar
    out = [f'<text class="k" x="{x}" y="{y}">{esc(name)}</text>',
           f'<rect x="{x0}" y="{y - 5}" width="{width}" height="5" fill="{t["muted"]}"/>']
    if dots:
        out.append(f'<text class="d" x="{x0 + track - dots * CHAR}" y="{y}" textLength="{dots * CHAR}" '
                   f'lengthAdjust="spacing">{"." * dots}</text>')
    out.append(f'<text class="v" x="{x + COLS * CHAR}" y="{y}" text-anchor="end">{count:,}</text>')
    return "".join(out)


def panel(s, t):
    days = s["days"]
    step = (W - 4) / (len(days) - 1)
    first = days[0][0]

    def x_of(day):
        return 2 + (day - first).days * step

    counts = [n for _, n in days]
    top = max(counts) or 1

    def curve(values):
        return [(x_of(day), BASE - (BASE - RIDGE_TOP) * v / top) for (day, _), v in zip(days, values)]

    points = curve(counts)
    line = curve_path(points)
    # The pale curve behind is the same series as a 7-day mean (each day with the six before it), same scale.
    mean = [sum(counts[max(i - 6, 0):i + 1]) / len(counts[max(i - 6, 0):i + 1]) for i in range(len(counts))]
    close = f"L{points[-1][0]:.1f},{BASE}L{points[0][0]:.1f},{BASE}Z"

    # With pins the sheet is a 2 x 2 grid: status | languages, then pinned | latest uploads.
    # Without pins: status | latest uploads, then the languages over both columns.
    pinned = s["pinned"]
    langs = top_rows(s["languages"], LATEST if pinned else LANGS)
    latest = s["latest"][:max(LATEST, len(pinned))]
    lower_rows = max(len(pinned), len(latest)) if pinned else math.ceil(len(langs) / 2)
    height = H + (39 + lower_rows * 21 if lower_rows else 0)
    out = [
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {W} {height}" width="{W}" height="{height}" role="img">',
        f"<style>text{{font-family:{MONO};font-size:{SIZE}px;fill:{t['muted']}}}"
        f".h,.v{{fill:{t['ink']}}}.h{{font-weight:600}}.a{{fill:{t['accent']}}}"
        f".d{{fill-opacity:.45}}.m{{font-size:11px}}</style>",
        f'<text x="{LEFT}" y="20" xml:space="preserve"><tspan class="h">{esc(s["login"])}</tspan>'
        + (f'<tspan>  {esc(s["bio"])}</tspan>' if s["bio"] else "") + "</text>",
        f'<path d="{curve_path(curve(mean))}{close}" fill="{t["muted"]}" fill-opacity="0.14"/>',
        f'<path d="{line}{close}" fill="{t["muted"]}" fill-opacity="0.2"/>',
        f'<path d="{line}" fill="none" stroke="{t["muted"]}" stroke-width="1.2" stroke-linejoin="round"/>',
        f'<path d="M2,{BASE}H{W - 2}" stroke="{t["muted"]}"/>',
    ]
    for day, _ in days:
        if day.day == 1 and x_of(day) < W - 26:
            out.append(f'<path d="M{x_of(day):.1f},{BASE}v4" stroke="{t["muted"]}"/>')
            out.append(f'<text class="m" x="{x_of(day):.1f}" y="{BASE + 17}">{MONTHS[day.month - 1]}</text>')

    # One dot per repo, stacked in the week it was created. No dot is drawn larger than another for emphasis.
    weeks = {}
    for day, tier in s["dots"]:
        weeks.setdefault((day - first).days // 7, []).append(tier)
    rows_max = (SKY_BASE - SKY_TOP) // DOT
    across = max(2, math.ceil(max((len(v) for v in weeks.values()), default=0) / rows_max))
    for week, tiers in sorted(weeks.items()):
        centre = 2 + (week * 7 + 3) * step
        for j, tier in enumerate(tiers):
            cx = centre + (j % across - (across - 1) / 2) * DOT
            cy = SKY_BASE - DOT / 2 - (j // across) * DOT
            fill = (t["muted"], t["ink"], t["accent"])[tier]
            out.append(f'<circle cx="{cx:.1f}" cy="{cy:.1f}" r="{1.6 if tier == 0 else 1.9}" fill="{fill}"/>')

    y0 = 252
    y1 = y0 + 24 + 4 * 21 + 36
    counted = sum(count for _, count in langs)

    def block(x, y, title, lines):
        if lines:
            out.append(f'<text class="h" x="{x}" y="{y}">{title}</text>')
            out.extend(draw(x, y + 24 + i * 21) for i, draw in enumerate(lines))

    status = (
        ("public repos", s["repos"]),
        ("new, 30 days", s["new30"]),
        ("pushed, 2 days", s["fresh"]),
        ("contributions, 1 yr", s["contributions"]),
        ("active days, 1 yr", s["active"]),
    )
    uploads = [lambda x, y, n=name, d=day: row(x, y, n, date_text(d)) for name, day in latest]
    shares = [lambda x, y, n=name, c=count: share_row(x, y, n, c, c / counted, t) for name, count in langs]
    block(LEFT, y0, "status", [lambda x, y, k=key, v=value: row(x, y, k, f"{v:,}") for key, value in status])
    if pinned:
        block(RIGHT, y0, "languages, by repo", shares)
        # Pinned names carry the accent; so do their dots in the chart above.
        block(LEFT, y1, "pinned", [lambda x, y, n=name, g=lang: row(x, y, n, g, "k", "a") for name, lang in pinned])
        block(RIGHT, y1, "latest uploads", uploads)
    else:
        block(RIGHT, y0, "latest uploads", uploads)
        half = math.ceil(len(shares) / 2)        # two columns of equal height, left one first
        block(LEFT, y1, "languages, by repo", shares[:half])
        out.extend(draw(RIGHT, y1 + 24 + i * 21) for i, draw in enumerate(shares[half:]))

    foot = " · ".join(x for x in (s["location"], f"as of {date_text(s['asof'])}, {s['asof'].year}") if x)
    out.append(f'<text class="m" x="{W - 2}" y="20" text-anchor="end">{esc(foot)}</text>')
    out.append("</svg>")
    return "\n".join(out) + "\n"


def panel_block(s):
    alt = (
        f"{s['login']}: {s['repos']} public repos, {s['new30']} new in the last 30 days, {s['fresh']} pushed in the "
        f"last two days, {s['contributions']:,} contributions and {s['active']} active days in the past year. "
        + (f"Pinned: {', '.join(name + (f' ({lang})' if lang else '') for name, lang in s['pinned'])}. "
           if s["pinned"] else "")
        + f"Latest uploads: {', '.join(f'{name} ({date_text(day)})' for name, day in s['latest'][:LATEST])}. "
        + (f"Repos by primary language: {', '.join(f'{name} {count}' for name, count in top_rows(s['languages'], LANGS))}. "
           if s["languages"] else "") +
        "The chart shows contributions per day over the past year, with one dot per repo in the week it was created"
        + (", pinned repos in the accent colour." if s["pinned"] else ".")
    )
    image = ('<picture><source media="(prefers-color-scheme: dark)" srcset="assets/panel-dark.svg">'
             f'<img src="assets/panel-light.svg" width="100%" alt="{esc(alt)}"></picture>')
    site = s["site"]
    return f'<a href="{esc(site)}">{image}</a>' if re.match(r"https?://", site) else image


def replace_block(readme, name, content):
    pattern = re.compile(rf"(<!-- {name}:start -->\n)(?:.*?\n)??(<!-- {name}:end -->)", re.S)
    if not pattern.search(readme):
        raise SystemExit(f"README.md has no '{name}' markers; nothing written")
    return pattern.sub(lambda m: m.group(1) + content + "\n" + m.group(2), readme)


def main():
    if len(sys.argv) != 2:
        raise SystemExit("usage: GITHUB_TOKEN=<token> python build.py <login>")
    login, token = sys.argv[1], os.environ.get("GITHUB_TOKEN", "")
    if not token:
        raise SystemExit("GITHUB_TOKEN is not set; nothing written")
    user, repos = fetch(login, token)
    s = summarize(user, repos, dt.datetime.now(UTC))

    files = {ROOT / "assets" / f"panel-{theme}.svg": panel(s, t) for theme, t in THEMES.items()}
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    files[ROOT / "README.md"] = replace_block(readme, "panel", panel_block(s))
    for path, text in files.items():  # write only after every step above has succeeded
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    print(f"{s['repos']} repos, {s['new30']} new in 30 days, {s['fresh']} pushed in two days, "
          f"{s['contributions']} contributions, {s['active']} active days, {len(s['days'])} days, {len(s['dots'])} dots, "
          f"languages {top_rows(s['languages'], LANGS)}, pinned {[name for name, _ in s['pinned']]}")


if __name__ == "__main__":
    main()
