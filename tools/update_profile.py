#!/usr/bin/env python3
"""Fetch real GitHub profile data and generate self-contained animated SVGs.

Python standard library only. GITHUB_TOKEN is provided automatically by Actions.
Never publishes repository names, private code, or API credentials.
"""
from __future__ import annotations
import argparse
import datetime as dt
import html
import json
import math
import os
from pathlib import Path
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
OWNER = 'deeayygoo'
QUERY = '''query Profile($login: String!, $cursor: String) {
  user(login: $login) {
    login followers { totalCount }
    repositories(first: 100, after: $cursor, privacy: PUBLIC, ownerAffiliations: OWNER, isFork: false) {
      totalCount nodes { stargazerCount } pageInfo { hasNextPage endCursor }
    }
    contributionsCollection {
      totalCommitContributions totalPullRequestContributions
      totalIssueContributions totalPullRequestReviewContributions
      contributionCalendar {
        totalContributions
        weeks { contributionDays { date weekday contributionCount contributionLevel } }
      }
    }
  }
}'''
LEVELS = ['NONE', 'FIRST_QUARTILE', 'SECOND_QUARTILE', 'THIRD_QUARTILE', 'FOURTH_QUARTILE']
PALETTE = ['#1b222b', '#3d4b27', '#62743a', '#8fa055', '#b9c67c']
OLIVE, BLUE, MUTED = '#b9c67c', '#3e7dff', '#8b949e'

# OLIVE's canonical Pip (Olive, Quiet face), element for element from olive-pip.svg.
# The same file ships in OLIVE Pocket and OLIVE Canopy. Do not redraw it here.
PIP = (
    '<path d="M32 15C45 15 53 27.5 53 42C53 55 44 64 32 64C20 64 11 55 11 42C11 27.5 19 15 32 15Z" fill="#6f7e2e"/>'
    '<path d="M32 15C45 15 53 27.5 53 42C53 55 44 64 32 64C40 60 46 52 46 41C46 28 40 18 32 15Z" fill="#000" opacity="0.09"/>'
    '<ellipse cx="22.5" cy="30" rx="4.2" ry="7.5" transform="rotate(24 22.5 30)" fill="#fff" opacity="0.12"/>'
    '<ellipse cx="38.5" cy="18" rx="7.4" ry="5.4" transform="rotate(-24 38.5 18)" fill="#d9492f"/>'
    '<ellipse cx="38" cy="17.3" rx="3.6" ry="2.2" transform="rotate(-24 38 17.3)" fill="#f07a5c" opacity="0.45"/>'
    '<rect x="23.2" y="35.2" width="3.6" height="7.6" rx="1.8" fill="#15180f"/>'
    '<rect x="37.2" y="35.2" width="3.6" height="7.6" rx="1.8" fill="#15180f"/>')
HOP_SECONDS = 0.5   # one hop carries Pip over two weeks

def graphql(token, login, cursor=None):
    payload = json.dumps({'query': QUERY, 'variables': {'login': login, 'cursor': cursor}}).encode()
    req = urllib.request.Request('https://api.github.com/graphql', data=payload, headers={
        'Authorization': f'Bearer {token}', 'Content-Type': 'application/json',
        'User-Agent': 'diego-github-profile', 'Accept': 'application/vnd.github+json'})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=45) as response:
                result = json.load(response)
            if result.get('errors'):
                raise RuntimeError('GitHub GraphQL returned errors: ' + '; '.join(e['message'] for e in result['errors']))
            user = result['data']['user']
            if not user:
                raise RuntimeError('GitHub user not found')
            return user
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 502, 503, 504) or attempt == 2:
                raise RuntimeError(f'GitHub API request failed (HTTP {exc.code}); existing assets were not changed.') from None
        except (urllib.error.URLError, TimeoutError):
            if attempt == 2:
                raise RuntimeError('GitHub API request timed out; existing assets were not changed.') from None
        time.sleep(2 ** attempt)
    raise RuntimeError('GitHub API unavailable')

def fetch_profile(token, login):
    user = graphql(token, login)
    repos = user['repositories']
    stars = sum(r['stargazerCount'] for r in repos['nodes'])
    page = repos['pageInfo']
    seen = set()
    while page['hasNextPage']:
        cursor = page['endCursor']
        if not cursor or cursor in seen:
            raise RuntimeError('Invalid repository pagination cursor')
        seen.add(cursor)
        next_page = graphql(token, login, cursor)['repositories']
        stars += sum(r['stargazerCount'] for r in next_page['nodes'])
        page = next_page['pageInfo']
    collection = user['contributionsCollection']
    return {'login': user['login'], 'followers': user['followers']['totalCount'],
            'public_repos': repos['totalCount'], 'stars': stars,
            'commits': collection['totalCommitContributions'],
            'pull_requests': collection['totalPullRequestContributions'],
            'issues': collection['totalIssueContributions'],
            'reviews': collection['totalPullRequestReviewContributions'],
            'calendar': collection['contributionCalendar']}

def validate_profile(data):
    for name in ('followers', 'public_repos', 'stars', 'commits', 'pull_requests', 'issues', 'reviews'):
        if not isinstance(data[name], int) or data[name] < 0:
            raise ValueError(f'Invalid {name}')
    calendar = data['calendar']
    if type(calendar['totalContributions']) is not int or calendar['totalContributions'] < 0:
        raise ValueError('Invalid calendar total')
    weeks = calendar['weeks']
    if not 1 <= len(weeks) <= 54:
        raise ValueError('Unexpected calendar length')
    days = [day for week in weeks for day in week['contributionDays']]
    if not days:
        raise ValueError('Empty contribution calendar')
    previous = None
    for day in days:
        date = dt.date.fromisoformat(day['date'])
        if previous is not None and date <= previous:
            raise ValueError('Calendar dates must be unique and increasing')
        if (date.weekday() + 1) % 7 != day['weekday']:
            raise ValueError('Calendar weekday mismatch')
        if day['contributionLevel'] not in LEVELS or not isinstance(day['contributionCount'], int) or day['contributionCount'] < 0:
            raise ValueError('Invalid contribution day')
        previous = date
    # The API's summary and daily values can disagree. Keep both as returned
    # instead of aborting, inventing contributions or silently changing a total.
    daily_total = sum(day['contributionCount'] for day in days)
    reported_total = calendar['totalContributions']
    if daily_total != reported_total:
        print(f'::warning::Contribution summary differs from daily counts: '
              f'GitHub total={reported_total}, daily sum={daily_total}, '
              f'range={days[0]["date"]} to {days[-1]["date"]}. '
              'Preserving the GitHub summary and all daily counts unchanged.')

def text(x, y, value, size=14, colour='#c9d1d9', extra=''):
    return f'<text x="{x}" y="{y}" font-size="{size}" fill="{colour}" {extra}>{html.escape(str(value))}</text>'

def svg_start(height, title, desc):
    return [f'<svg xmlns="http://www.w3.org/2000/svg" width="1080" height="{height}" viewBox="0 0 1080 {height}" role="img" aria-labelledby="title desc">',
            f'<title id="title">{html.escape(title)}</title><desc id="desc">{html.escape(desc)}</desc>',
            f'<rect x=".5" y=".5" width="1079" height="{height-1}" rx="16" fill="#0d1117" stroke="#30363d"/>',
            '<g font-family="DejaVu Sans Mono,Consolas,monospace">']

def stats_svg(data):
    s = svg_start(208, 'Diego’s live GitHub statistics', 'Real GitHub activity. Contribution, commit and pull request counts cover the last year. Repository and star counts cover owned public repositories excluding forks.')
    s += [text(26, 34, 'GITHUB / LIVE STATS', 14, '#3e7dff')]
    values = [('CONTRIBUTIONS', data['calendar']['totalContributions']), ('COMMITS', data['commits']),
              ('PULL REQUESTS', data['pull_requests']), ('PUBLIC REPOS', data['public_repos']),
              ('STARS', data['stars']), ('FOLLOWERS', data['followers'])]
    for i, (label, value) in enumerate(values):
        x = 26 + i * 176
        s += [text(x, 92, f'{value:,}', 30, '#b6d8ef'), text(x, 122, label, 12, '#8b949e')]
    s += [text(26, 160, 'Activity: last year  /  Repos & stars: owned public, excluding forks', 12, '#8b949e'),
          text(26, 185, 'Refreshes regularly from GitHub', 12, '#8b949e'), '</g></svg>']
    return '\n'.join(s)

def day_level(count, busiest):
    """0 to 4, from the real daily count compared with the busiest day.

    GitHub's own contributionLevel puts every active day of a quiet year in the
    same group, so a day with 2 contributions would look like a day with 15.
    The square root keeps ordinary days visible beside one very busy day.
    """
    return 0 if count <= 0 else max(1, math.ceil(4 * math.sqrt(count / busiest) - 1e-9))

def hop_frames(height, samples=20):
    """One hop in place as CSS keyframes, with the moves of Pip's own hop in OLIVE Canopy:
    a small crouch, a stretch in the air, and a landing squash that dies away
    into the next hop. Returns the keyframes for Pip, its trail and its shadow.
    Every hop ends on the ground where the next begins, so hops can repeat freely.
    """
    pip, trail, shadow = [], [], []
    for i in range(samples + 1):
        p0 = i / samples
        sx = sy = 1.0
        if p0 < .16:
            q = math.sin(math.pi * p0 / .16)
            sx, sy, p = 1 + .07 * q, 1 - .09 * q, 0.0
        else:
            p = (p0 - .16) / .84
            q = math.sin(math.pi * min(1, p * 1.2))
            sx, sy = 1 - .08 * q, 1 + .1 * q
        ms = p0 * HOP_SECONDS * 1000
        squash = .1 * math.exp(-ms / 110) * math.cos(ms / 55) * (1 - p0)
        sx, sy = sx * (1 + squash), sy * (1 - squash)
        y = -height * math.sin(math.pi * p)
        at = f'{100 * p0:g}%'
        pip.append(f'{at}{{transform:translateY({y:.2f}px) scale({sx:.3f},{sy:.3f})}}')
        trail.append(f'{at}{{transform:translateY({y:.2f}px)}}')
        shadow.append(f'{at}{{transform:scale({1 + .03 * y:.3f},1)}}')
    return tuple(''.join(frames) for frames in (pip, trail, shadow))

def pip_run(count, pitch, wall_left, wall_right):
    """Pip's way across and back, as (hop, x) points joined by straight lines.

    x is measured from the first week's centre. Pip waits out each crouch, then
    glides to the next landing. Beside each wall one hop goes to the wall, touches
    it at the top of the jump and comes back, so Pip bounces off and turns round.
    Returns the points and the two moments of contact, all counted in hops.
    """
    first, last = (1, count - 2) if count > 3 else (0, count - 1)
    between = max(0, round((last - first) / 2))
    stops = [(first + (last - first) * i / between if between else first) * pitch for i in range(between + 1)]
    points, touches, hop = [(0, stops[0])], [], 0
    for way, wall in ((stops, wall_right), (stops[::-1], wall_left)):
        for here, there in zip(way, way[1:]):
            points += [(hop + .16, here), (hop + 1, there)]
            hop += 1
        points += [(hop + .16, way[-1]), (hop + .56, wall), (hop + .60, wall), (hop + 1, way[-1])]
        touches.append(hop + .58)
        hop += 1
    return points, touches

def passes(points, x):
    """The moments, in hops, when Pip is over x: once on the way there and once on the way back."""
    total = points[-1][0]
    found = []
    for (t0, x0), (t1, x1) in zip(points, points[1:]):
        if x0 != x1 and min(x0, x1) <= x <= max(x0, x1):
            found.append(t0 + (t1 - t0) * (x - x0) / (x1 - x0))
    kept = []
    for moment in found:  # touching the wall and turning round counts as one visit
        if not kept or moment - kept[-1] > 2.2:
            kept.append(moment)
    if len(kept) > 1 and kept[0] + total - kept[-1] <= 2.2:
        kept.pop()
    return [moment % total for moment in kept]

def calendar_svg(data):
    """The contribution calendar, with Pip hopping along the top of the weeks and
    bouncing off the blue wall at each end.

    Plain CSS animation, so it runs inside a README image without JavaScript.
    The unanimated drawing is complete on its own: Pip rests on the latest week.
    """
    cal = data['calendar']
    weeks = cal['weeks']
    days = [day for week in weeks for day in week['contributionDays']]
    daily_total = sum(day['contributionCount'] for day in days)
    busiest = max(day['contributionCount'] for day in days)
    calendar_note = f"{data.get('login', OWNER)}  /  contribution arcade"
    if daily_total != cal['totalContributions']:
        calendar_note = (f'Daily squares: {daily_total:,} contributions / '
                         f'GitHub-reported total: {cal["totalContributions"]:,}')
    left, lane, top, pitch, cell = 63, 118, 127, 18, 13
    count = len(weeks)
    centre, body = left + cell / 2, 15.3  # the first week's middle, and half of Pip's width
    wall_left, wall_right = left - 17, left + count * pitch + 12
    touch_left, touch_right = wall_left + 1 + body - centre, wall_right - 1 - body - centre
    points, touches = pip_run(count, pitch, touch_left, touch_right)
    hops = points[-1][0]
    loop = hops * HOP_SECONDS
    at = lambda moment: f'{100 * moment / hops:.4f}%'
    part = lambda seconds: f'{100 * seconds / loop:.3f}%'
    pip_frames, trail_frames, shadow_frames = hop_frames(13)
    walk_frames = ''.join(f'{at(moment)}{{transform:translateX({x:g}px)}}' for moment, x in points)
    # Pip leans the way it is going, and squashes flat against a wall as it turns round.
    lean_frames = ''
    for touch, side in zip(touches, (1, -1)):
        lean_frames += (f'{at(touch - .14)}{{transform:rotate({4 * side}deg)}}'
                        f'{at(touch)}{{transform:translateX({3.4 * side}px) rotate(0deg) scale(.78,1.1)}}'
                        f'{at(touch + .14)}{{transform:translateX(0) rotate({-5 * side}deg) scale(1.06,.97)}}'
                        f'{at(touch + .34)}{{transform:rotate({-4 * side}deg)}}')
    lean_frames = f'0%{{transform:rotate(4deg)}}{lean_frames}100%{{transform:rotate(4deg)}}'
    style = (
        f'.w{{transform:translateX({(count - 1) * pitch}px);animation:w {loop:.2f}s linear infinite}}'
        f'.h,.t,.s{{animation:h {HOP_SECONDS}s linear infinite}}.t{{animation-name:t}}.s{{animation-name:s}}'
        f'.l{{animation:l {loop:.2f}s linear infinite}}'
        f'.p,.g,.i,.r{{opacity:0;animation:p {loop:.2f}s linear infinite both}}.g{{animation-name:g}}.i{{animation-name:i}}.r{{animation-name:r}}'
        f'.k{{animation:k {loop:.2f}s linear infinite both}}'
        f'@keyframes w{{{walk_frames}}}@keyframes l{{{lean_frames}}}'
        f'@keyframes h{{{pip_frames}}}@keyframes t{{{trail_frames}}}@keyframes s{{{shadow_frames}}}'
        f'@keyframes p{{0%{{opacity:0}}{part(.04)}{{opacity:1}}{part(.3)}{{opacity:.75}}{part(1.4)},100%{{opacity:0}}}}'
        f'@keyframes g{{0%{{opacity:0}}{part(.1)},{part(.35)}{{opacity:var(--o)}}{part(1.4)},100%{{opacity:0}}}}'
        # the wall: it lights up, gives a little, and throws off a ring
        f'@keyframes i{{0%{{opacity:0}}{part(.03)},{part(.12)}{{opacity:1}}{part(.8)},100%{{opacity:0}}}}'
        f'@keyframes k{{0%{{transform:translateX(0)}}{part(.05)}{{transform:translateX(calc(var(--d)*4px))}}{part(.14)}{{transform:translateX(calc(var(--d)*-2px))}}{part(.24)}{{transform:translateX(calc(var(--d)*1px))}}{part(.34)},100%{{transform:translateX(0)}}}}'
        f'@keyframes r{{0%{{opacity:0;transform:scale(.2)}}{part(.03)}{{opacity:.9;transform:scale(.35)}}{part(.5)},100%{{opacity:0;transform:scale(1)}}}}'
        '@media(prefers-reduced-motion:reduce){*{animation:none!important}.trail{display:none}}')
    s = svg_start(321, 'Diego’s animated contribution calendar', f"{cal['totalContributions']:,} contributions in the last year. Pip, the OLIVE mascot, hops across the weeks of the real contribution calendar with a blue trail, bounces off the wall at each end and hops back. Active days glow as Pip passes. Brighter squares are busier days; the animation repeats.")
    s += [f'<style>{style}</style>',
          f'<defs><radialGradient id="halo"><stop offset=".3" stop-color="{OLIVE}"/><stop offset="1" stop-color="{OLIVE}" stop-opacity="0"/></radialGradient>'
          f'<linearGradient id="beam" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="{BLUE}" stop-opacity=".3"/><stop offset="1" stop-color="{BLUE}" stop-opacity=".03"/></linearGradient>'
          f'<clipPath id="weeks"><rect x="{left - 2.5}" y="{lane}" width="{count * pitch}" height="{7 * pitch + 12}"/></clipPath>'
          f'<g id="pip">{PIP}</g></defs>',
          text(26, 35, f"{cal['totalContributions']:,} contributions in the last year", 17, '#c9d1d9'),
          text(26, 59, calendar_note, 12, MUTED)]
    # A soft beam marks the week Pip is on. It sits behind the squares.
    s.append(f'<g clip-path="url(#weeks)"><g class="w"><rect x="{left - 2.5}" y="{lane + 4}" width="{pitch}" height="{7 * pitch + 4}" rx="4" fill="url(#beam)"/></g></g>')
    halos, squares, flashes, pads = [], [], [], []
    for column, week in enumerate(weeks):
        x = left + column * pitch
        visits = [moment * HOP_SECONDS for moment in passes(points, column * pitch)]
        pads.append(f'<rect x="{x}" y="{lane}" width="{cell}" height="3" rx="1.5" fill="#25304a"/>')
        # The four latest pads stay lit in the still picture, as a resting trail.
        rest = {1: .9, 2: .55, 3: .3, 4: .12}.get(count - column, 0)
        for visit in visits:
            pads.append(f'<rect class="p" x="{x}" y="{lane}" width="{cell}" height="3" rx="1.5" fill="{BLUE}" style="opacity:{rest:g};animation-delay:{visit:.2f}s"/>')
            rest = 0
        for day in week['contributionDays']:
            y = top + day['weekday'] * pitch
            level = day_level(day['contributionCount'], busiest)
            tooltip = html.escape(f"{day['date']}: {day['contributionCount']} contributions")
            squares.append(f'<rect x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="{PALETTE[level]}"><title>{tooltip}</title></rect>')
            for visit in visits if level else ():
                # The light runs down the week from Pip's feet; busier days glow more.
                delay = f'animation-delay:{visit + day["weekday"] * .04:.2f}s'
                halos.append(f'<rect class="g" x="{x - 9}" y="{y - 9}" width="{cell + 18}" height="{cell + 18}" fill="url(#halo)" style="--o:{(0, .35, .5, .7, .95)[level]};{delay}"/>')
                flashes.append(f'<rect class="g" x="{x}" y="{y}" width="{cell}" height="{cell}" rx="3" fill="{("", "#8fa055", "#b9c67c", "#d3dfa0", "#f1f7cf")[level]}" style="--o:1;{delay}"/>')
    s += halos + squares + flashes + pads
    # Month names sit under the weeks, so Pip never passes in front of them.
    labels, months = [], set()
    for column, week in enumerate(weeks):
        if week['contributionDays']:
            date = dt.date.fromisoformat(week['contributionDays'][0]['date'])
            if (date.year, date.month) not in months:
                months.add((date.year, date.month))
                labels.append((column, date.strftime('%b')))
    if len(labels) > 1 and labels[1][0] - labels[0][0] < 2:
        labels.pop(0)  # the first month is only a sliver; two names would collide
    s += [text(left + column * pitch, top + 7 * pitch + 11, month, 11, MUTED) for column, month in labels]
    for weekday, label in [(1, 'Mon'), (3, 'Wed'), (5, 'Fri')]:
        s.append(text(22, top + weekday * pitch + 10, label, 10, MUTED))
    # The walls, one at each end. Pip never goes past them.
    for x, touch, side in ((wall_right, touches[0], 1), (wall_left, touches[1], -1)):
        hit = f'animation-delay:{touch * HOP_SECONDS - .03:.3f}s'
        line = f'd="M{x},{lane - 47}V{lane + 3}" stroke="{BLUE}" stroke-linecap="round"'
        s.append(f'<g class="k" style="--d:{side};{hit}"><path {line} stroke-width="7" opacity=".16"/><path {line} stroke-width="2"/>'
                 f'<g class="i" style="{hit}"><path {line} stroke-width="14" opacity=".35"/><path {line} stroke-width="4"/><path d="M{x},{lane - 42}V{lane - 6}" stroke="#dbe7ff" stroke-width="2" stroke-linecap="round"/></g></g>'
                 f'<g transform="translate({x},{lane - 32})"><circle class="r" r="20" fill="none" stroke="{BLUE}" stroke-width="2.5" style="{hit}"/></g>')
    # The trail is a row of sparks doing the same hops a moment later.
    sparks = []
    for i in range(40, 0, -1):
        late = f'animation-delay:{i * .022 - loop:.3f}s'
        strength = (1 - i / 41) ** 1.5
        glow = f'<circle cy="-15" r="{7.5 * strength + 1.5:.2f}" fill="{BLUE}" opacity=".1"/>' if i % 2 else ''
        sparks.append(f'<g class="w" style="{late}"><g class="t" style="{late}">{glow}<circle cy="-15" r="{2.6 * strength + .5:.2f}" fill="{BLUE}" opacity="{.15 + .85 * strength:.3f}"/></g></g>')
    s.append(f'<g transform="translate({centre:g},{lane})"><g class="trail">{"".join(sparks)}</g>'
             '<g class="w"><g class="s"><ellipse cy="1.5" rx="11" ry="1.8" fill="#000" opacity=".45"/></g>'
             '<g class="h"><g class="l"><use href="#pip" transform="scale(.73) translate(-32,-64)"/></g></g></g></g>')
    for x in (19, 43, 67):
        s.append(f'<use href="#pip" transform="translate({x},281) scale(.3)"/>')
    s += [text(108, 296, 'Every square is a real day. Keep building.', 12, MUTED), text(875, 296, 'Less', 11, MUTED)]
    for i, col in enumerate(PALETTE):
        s.append(f'<rect x="{913+i*18}" y="285" width="13" height="13" rx="3" fill="{col}"/>')
    s += [text(1007, 296, 'More', 11, MUTED), '</g></svg>']
    return '\n'.join(s)

def validate_svg(svg):
    root = ET.fromstring(svg)
    for node in root.iter():
        if 'keyTimes' not in node.attrib:
            continue
        times = [float(v) for v in node.attrib['keyTimes'].split(';')]
        values = node.get('values', node.get('keyPoints', '')).split(';')
        if len(times) != len(values) or times[0] != 0 or times[-1] != 1 or any(a > b for a,b in zip(times,times[1:])):
            raise ValueError('Invalid SVG animation timing')

def write_assets(data, output):
    validate_profile(data)
    generated = {'github-stats.svg': stats_svg(data), 'contributions.svg': calendar_svg(data)}
    for svg in generated.values():
        validate_svg(svg)
    output.mkdir(parents=True, exist_ok=True)
    for name, svg in generated.items():
        target = output/name
        temporary = output/(name+'.tmp')
        temporary.write_text(svg, encoding='utf-8')
        temporary.replace(target)
    print(f"Generated profile: {data['calendar']['totalContributions']} contributions, {data['public_repos']} public repositories.")

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', type=Path, help='Read a local fixture instead of making API calls (testing only)')
    parser.add_argument('--output', type=Path, default=ROOT/'assets')
    args = parser.parse_args()
    if args.input:
        data = json.loads(args.input.read_text())
    else:
        token = os.environ.get('GITHUB_TOKEN', '')
        if not token:
            raise SystemExit('GITHUB_TOKEN is required. Run this through GitHub Actions.')
        data = fetch_profile(token, os.environ.get('PROFILE_USERNAME', OWNER))
    write_assets(data, args.output)

if __name__ == '__main__':
    main()

