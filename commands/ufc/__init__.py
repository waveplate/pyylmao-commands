import llm

import re
import ast
import sys
import argparse
import requests
import logging
import json
import time
import os
import shutil
import tempfile
from pathlib import Path
from datetime import datetime, timezone, timedelta
from pyylmao.config import BASE_DIR
from pyylmao.commands.img2irc import img2irc

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text
from rich.align import Align
from rich.console import Group
from rich.style import Style
from rich import box

# -------- Adjustable layout parameters --------
STATS_HEADINGS_WIDTH = 17
STATS_VALUES_WIDTH = 13

default_args = {
    'filter': [],
    'fighter': [],
    'prev': 7,
    'next': 999,
    'tw': 100,
    'width': 25,
    'contrast': 40,
    'blocks': 'smooth',
    'figlet': True,
    'refresh': False,
    'irc': True,
    'numbered': False,
    'ufc': True,
    'fightnight': False,
    'contender': False,
    'main': False,
    'font': 'phm-minecraft'
}

logger = logging.getLogger(__name__)

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!ufc\s?(.*)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        if len(args) != 1:
            print("argument should be sent as a single string")
            return

        # Split the argument string into a list for argparse
        arg_list = args[0].split()
    
        parser = argparse.ArgumentParser(description="Past and upcoming UFC cards with stats and headshots using (full colour) ANSI or IRC colors")
        parser.add_argument('--filter', nargs='*', help="Only show event names containing filter string (can be specified multiple times, case insensitive)")
        parser.add_argument('--fighter', nargs='*', help="Only show fighter names containing filter string (can be specified multiple times, case insensitive)")
        parser.add_argument('--prev', type=int, default=default_args['prev'], help='Include events from the past N days (default: 7)')
        parser.add_argument('--next', type=int, default=default_args['next'], help='Include events from the next N days (default: 999)')
        parser.add_argument('--tw', type=int, default=default_args['tw'], help='Terminal width for layout (default: 80)')
        parser.add_argument('--width', type=int, default=default_args['width'], help='Width of the ANSI headshots (default: 24)')
        parser.add_argument('--contrast', type=int, default=default_args['contrast'], help='img2irc contrast (default: 40)')
        parser.add_argument('--blocks', type=str, default=default_args['blocks'], help='comma-delimited of unicode block glyph sets to use, set to "all" to use all available (default: eighth,quarter,half,full)')
        parser.add_argument('--font', default=default_args['font'], help='Font for headings (default: future)')
        parser.add_argument('--figlet', action=argparse.BooleanOptionalAction, default=default_args['figlet'], help='Render figlet headings (default: on)')
        parser.add_argument('--refresh', action=argparse.BooleanOptionalAction, default=default_args['refresh'], help='Refresh event data and ANSI headshot cache (default: off)')
        parser.add_argument('--irc', action=argparse.BooleanOptionalAction, default=default_args['irc'], help='Render using IRC formatting (default: on)')
        parser.add_argument('--numbered', action=argparse.BooleanOptionalAction, default=default_args['numbered'], help='Numbered events only (default: off)')
        parser.add_argument('--ufc', action=argparse.BooleanOptionalAction, default=default_args['ufc'], help='Show UFC events only (default: on)')
        parser.add_argument('--fightnight', action=argparse.BooleanOptionalAction, default=default_args['fightnight'], help='Show Fight Night events only (default: off)')    
        parser.add_argument('--contender', action=argparse.BooleanOptionalAction, default=default_args['contender'], help='Show Contender events only (default: off)')    
        parser.add_argument('--main', action=argparse.BooleanOptionalAction, default=default_args['main'], help='Show main event only (default: off)')
    
        args_obj = parser.parse_args(arg_list)
        _entrypoint(args_obj, channel, nickname, username, hostname)


def _entrypoint(args, channel=None, nickname=None, username=None, hostname=None):
    def _print(self, obj, **kwargs):
        if args.irc:
            irc = self.render_irc(obj, **kwargs)
            print(irc)
        else:
            self.print(obj, **kwargs)
            self.print()

    if args.filter:
        args.prev = 3650

    Console._print = _print

    headers = {
#        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/147.0.0.0 Safari/537.36'
    }

    # Always render pictures by default now
    use_pics = True

    # Cache paths using tempfile instead of assets dir
    cache_dir = Path(tempfile.gettempdir()) / 'ufc_cache'
    headshot_dir = cache_dir / 'headshots'
    ansi_dir = cache_dir / 'ansi'
    cache_file = cache_dir / 'ufc_cache.json'
    cache_dir.mkdir(parents=True, exist_ok=True)
    headshot_dir.mkdir(parents=True, exist_ok=True)
    ansi_dir.mkdir(parents=True, exist_ok=True)

    # Load schedule cache (TTL 24h)
    data = None
    TTL = 24 * 60 * 60
    now_ts = int(time.time())
    if not args.refresh and cache_file.exists():
        try:
            mtime = int(cache_file.stat().st_mtime)
            if (now_ts - mtime) < TTL:
                data = json.loads(cache_file.read_text())
        except Exception:
            data = None

    # Fetch schedule if no valid cache
    if not data or args.refresh:
        schedule_url = 'https://site.api.espn.com/apis/site/v2/sports/mma/ufc/scoreboard'
        try:
            response = requests.get(schedule_url, headers=headers)
            response.raise_for_status()
        except Exception as e:
            print(f"Failed to fetch {schedule_url}: {e}")
            return
        html = response.text
        
        event_ids = set(re.findall(r'/leagues/ufc/events/(\d+)', html))
        if not event_ids:
            print("no event IDs... does the regexp need to be updated?")
            return
        events_data = []
        for event_id in event_ids:
            api_url = f"https://site.web.api.espn.com/apis/common/v3/sports/mma/ufc/fightcenter/{event_id}"
            try:
                r = requests.get(api_url, headers=headers)
                r.raise_for_status()
                events_data.append(r.json())
            except Exception as e:
                print(f"error getting data for event {event_id}: {str(e)}")
                continue
        data = events_data
        try:
            cache_file.write_text(json.dumps(data))
        except Exception:
            pass

    # Prepare events
    now = datetime.now(timezone.utc)

    prev_days = args.prev
    next_days = args.next

    earliest = now - timedelta(days=prev_days)
    latest = now - timedelta(days=-next_days)

    events = []
    for item in (data or []):
        event_info = item.get('event', {}) or {}
        event_name = event_info.get('name')
        event_date_str = event_info.get('date')

        if not event_name or not event_date_str:
            continue
        if args.numbered:
            if not re.match(r'^UFC \d+', event_name):
                continue
        if args.fightnight:
            if 'Fight Night' not in event_name:
                continue
        if args.ufc:
            if 'UFC' not in event_name:
                continue
        if args.contender:
            if 'Contender' not in event_name:
                continue

        can_proceed = not bool(args.filter)
        if isinstance(args.filter, list):
            for filter_str in args.filter:
                filter_str = str(filter_str)
                if filter_str.lower() in event_name.lower():
                    can_proceed = True
                    break
        if not can_proceed:
            continue

        try:
            event_date = datetime.fromisoformat(event_date_str)
        except Exception:
            continue
        if event_date.tzinfo is None:
            event_date = event_date.replace(tzinfo=timezone.utc)
        if event_date < earliest:
            continue
        if event_date > latest:
            continue

        competitions = item.get('cards', {}).get('main', {}).get('competitions', [])
        events.append((event_date, event_date_str, event_name, competitions))
    events.sort(key=lambda t: t[0])

    console = Console(color_system="truecolor", force_terminal=True, width=args.tw)

    def g(obj, path, default=""):
        cur = obj
        try:
            for p in path.split('.'):
                if isinstance(cur, list):
                    cur = cur[int(p)]
                else:
                    cur = cur.get(p, {})
            if isinstance(cur, dict):
                return default
            return cur
        except Exception:
            return default

    def country_name(c):
        athlete = (c or {}).get('athlete') or {}
        return athlete.get('country') or athlete.get('flag', {}).get('alt') or ''

    def ensure_headshot(c, refresh=True):
        athlete = (c or {}).get('athlete') or {}
        aid = athlete.get('id') or athlete.get('uid') or None
        tba_path = cache_dir / 'tba.png'

        if not aid:
            return None, str(tba_path) if tba_path.exists() else None

        src = (athlete.get('headshot') or {}).get('href')
        if not src:
            return None, str(tba_path) if tba_path.exists() else None

        raw_path = headshot_dir / f"{aid}.png"
        crop_path = headshot_dir / f"{aid}_cropped.png"

        if not raw_path.exists():
            try:
                r = requests.get(src, headers=headers, timeout=20)
                r.raise_for_status()
                raw_path.write_bytes(r.content)
            except Exception as e:
                print(f"warning: failed download headshot {src}: {e}")
                return None, str(tba_path) if tba_path.exists() else None

        if not crop_path.exists() or refresh:
            magick = shutil.which('magick') or shutil.which('convert')
            if not magick:
                print("warning: ImageMagick not found; skipping crop")
            else:
                cmd = [magick, str(raw_path), '-crop', '220x310+190+40', '-background', 'black', '-alpha', 'remove', '-alpha', 'off', str(crop_path)]
                try:
                    import subprocess
                    subprocess.run(cmd, check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
                except Exception as e:
                    print(f"warning: headshot crop failed: {e}")
                    return None, str(tba_path) if tba_path.exists() else None
        
        return str(raw_path) if raw_path.exists() else None, str(crop_path) if crop_path and Path(crop_path).exists() else (str(tba_path) if tba_path.exists() else None)

    def img2ansi(img_path):
        try:
            render_type = "irc" if args.irc else "ansi"
            return img2irc(
                img_path,
                contrast=args.contrast,
                scale='1:1',
                render=render_type,
                fix=True,
                passes=1,
                grayscale_tolerance=32,
                width=args.width,
                blocks=args.blocks,
            )
        except Exception as e:
            print(f"warning: img2irc failed: {e}")
            return None

    def pic_block(c, width, refresh=False):
        if not use_pics:
            return Text("")
        _, crop = ensure_headshot(c, refresh=refresh)
        
        # Per-width ANSI cache (no expiry)
        athlete = (c or {}).get('athlete') or {}
        aid = athlete.get('id') or athlete.get('uid') or "tba"
        cached = None
        cache_path = None
        if aid:
            ext = "irc" if args.irc else "ansi"
            cache_path = ansi_dir / f"{aid}_w{width}.{ext}"
            if not refresh and cache_path.exists():
                try:
                    cached = cache_path.read_text()
                except Exception:
                    cached = None

        ansi = cached
        if not ansi:
            if not crop:
                return Text("")
            ansi_raw = img2ansi(crop)
            if not ansi_raw:
                return Text("")
            # Trim trailing empty lines.
            imglines = ansi_raw.split("\n")
            while imglines and imglines[-1].strip() == "":
                imglines.pop()
            ansi = "\n".join(imglines)
            if not refresh and cache_path:
                try:
                    cache_path.write_text(ansi)
                except Exception:
                    pass
        
        # Image spaces are pixels. Inheriting the table's center justification
        # strips trailing spaces and shifts each image row independently.
        if args.irc:
            pic = Text.from_irc(ansi, justify="left", no_wrap=True, overflow="crop")
        else:
            pic = Text.from_ansi(ansi, justify="left", no_wrap=True, overflow="crop")
        # Force a fixed visible width so each line aligns perfectly
        return Align.left(pic, width=width)

    def stats_block(c):
        # Only the values; headings are centered in their own column
        lines = [ "" ]
        lines.append(str(g(c, 'athlete.age', '')))
        lines.append(str(g(c, 'athlete.displayHeight', '')))
        lines.append(str(g(c, 'athlete.displayWeight', '')))
        lines.append(str(g(c, 'athlete.displayReach', '')))
        lines.append(str(c.get('displayRecord', '')))
        lines.append('')
        if 'stats' in c:
            for stat in c['stats']:
                lines.append(str(stat['displayValue']))

        return Text('\n'.join(lines))

    def headings_block(a):
        heading_map = {
            "KD": "KNOCKDOWNS",
            "totalStrikes": "STRIKES",
            "sigStrikes": "SIG STRK",
            "headStrikes": "HEAD STRK",
            "bodyStrikes": "BODY STRK",
            "legStrikes": "LEG STRK",
            "TIC": "CTRL TIME",
            "takedowns": "TAKEDOWNS",
            "SM": "SUBS"
        }

        stat_headings = []
        if 'stats' in a:
            for stat in a['stats']:
                abv = stat['abbreviation']
                if abv in heading_map:
                    abv = abv.replace(abv, heading_map[abv])
                stat_headings.append(abv.upper())

        # Central headings, centered; width fixed at 8 via column settings
        labels = [ "", "AGE", "HEIGHT", "WEIGHT", "REACH", "RECORD", ""]
        labels.extend(stat_headings)
        return Text('\n'.join(labels), style="#888888")

    def name_country_block(c):
        name = g(c, 'athlete.displayName', '') or 'TBA'
        country = country_name(c) or ''
        text = Text()
        if name:
            text.append(f"{name}", style="#FFFFFF")
        if country:
            if name:
                text.append("\n")
            text.append(f"{country}", style="#888888")
        return text

    def render_figlet_text(text, font='future'):
        """Render text using figlet, fallback to original text on error"""
        if not font:
            return text
        figlet_cmd = shutil.which('figlet')
        if figlet_cmd and text:
            try:
                import subprocess
                result = subprocess.run([
                    figlet_cmd,
                    '-d', os.path.join(BASE_DIR, 'assets/figlet/'),
                    '-f', str(font),
                    '-w', str(args.tw),
                    '-C', "utf8",
                    '-c',
                    text
                ], capture_output=True, text=True, check=True)
                return result.stdout
            except Exception as e:
                print(f'FIGlet error:', e)
                return text
        else:
            return text

    for event_date, event_date_str, event_name, competitions in events:

        filtered_competitions = competitions

        if args.fighter:
            filtered_competitions = [
                competition
                for competition in competitions
                if any(
                    str(f).lower() in (g(c, 'athlete.displayName', '')).lower()
                    for c in competition.get('competitors', [])
                    for f in args.fighter
                )
            ]

        if len(filtered_competitions) == 0:
            continue

        for event_txt in event_name.split(':', 1):
            if args.figlet:
                event_heading = render_figlet_text(event_txt.strip(), args.font)
                header_text = Text.from_ansi(event_heading)
                console._print(Align.left(header_text, width=args.tw, pad=False))
            else:
                header_text = Text(event_txt.strip(), style=Style(bold=True, underline=True), justify="center")
                console._print(Align.center(header_text, width=args.tw, pad=False))

        if event_date:
            date_str = f"{event_date.strftime('%A, %B %d @ %-I%p')} EST"
        else:
            date_str = "UNKNOWN / TO BE ANNOUNCED"

        date_text = Text.assemble(date_str, justify="center")
        date_text.stylize(Style(italic=True))
        console._print(Align.center(date_text, width=args.tw, pad=False))

        for idx, comp in enumerate(filtered_competitions):
            if args.main and idx > 0:
                continue
            competitors = comp.get('competitors', []) or []
            if len(competitors) != 2:
                continue
            a, b = competitors[0], competitors[1]

            grid = Table.grid(expand=True, padding=0)
            # five columns: A_PIC, A_STATS (right), HEADINGS (center), B_STATS (left), B_PIC
            grid.add_column(width=max(20, args.width)+5, no_wrap=True, justify='center', vertical="middle")
            grid.add_column(width=STATS_VALUES_WIDTH, no_wrap=True, justify='right', vertical="top")
            grid.add_column(width=STATS_HEADINGS_WIDTH, no_wrap=True, justify='center', vertical="top")
            grid.add_column(width=STATS_VALUES_WIDTH, no_wrap=True, justify='left', vertical="top")
            grid.add_column(width=max(20, args.width)+5, no_wrap=True, justify='center', vertical="middle")

            # Name+country moved below pictures; wrap pic in a Panel; green border if winner
            a_pic_content = pic_block(a, args.width, args.refresh)
            b_pic_content = pic_block(b, args.width, args.refresh)

            completed = comp.get('status', {}).get('type', {}).get('completed', False)

            # Defaults
            a_title = ""
            a_subtitle = ""
            b_title = ""
            b_subtitle = ""

            # Titles/subtitles when fight is completed
            if completed:
                winner_title = "WINNER"
                winner_subtitle = ""
                result = comp.get('status', {}).get('result')
                if result:
                    loser_title = result.get('shortDisplayName', '???')
                    loser_subtitle = result.get('displayDescription', '')
                    target_desc = result.get('target', {}).get('displayDescription')
                    if target_desc and len(loser_subtitle)+len(target_desc)+5 < args.width:
                        loser_subtitle += f" ({target_desc})"

            # Borders and per-fighter labels
            if not a.get('winner') and not b.get('winner'):
                # Not decided yet (pre or live)
                a_border = b_border = '#FFFFFF'

                state = comp.get('status', {}).get('type', {}).get('state', '').lower()
                period = comp.get('status', {}).get('period')
                clock = comp.get('status', {}).get('displayClock')

                if state == 'in':
                    live_title = "LIVE"
                    live_subtitle = f"ROUND {period}" if period else ""
                    if clock:
                        live_subtitle = f"{live_subtitle} {clock}".strip()
                    a_title = b_title = live_title
                    a_subtitle = b_subtitle = live_subtitle
                elif state == 'pre':
                    sched_title = "SCHEDULED"
                    sched_subtitle = ""
                    date_str = comp.get('date')
                    if date_str:
                        try:
                            dt = datetime.fromisoformat(date_str.replace('Z', '+00:00')).astimezone()
                            sched_subtitle = dt.strftime('%b %d, %I:%M %p').lstrip('0')
                        except Exception:
                            sched_subtitle = ""
                    a_title = b_title = sched_title
                    a_subtitle = b_subtitle = sched_subtitle
                else:
                    # Fallback
                    a_title = b_title = ""
                    a_subtitle = b_subtitle = ""
            else:
                # Decided: set winner/loser borders and labels
                a_border = '#159900' if a.get('winner') else '#b00000'
                b_border = '#159900' if b.get('winner') else '#b00000'

                if completed:
                    a_title = winner_title if a.get('winner') else loser_title
                    a_subtitle = winner_subtitle if a.get('winner') else loser_subtitle
                    b_title = winner_title if b.get('winner') else loser_title
                    b_subtitle = winner_subtitle if b.get('winner') else loser_subtitle
                else:
                    # Edge case: API flags a winner but status not completed; fall back to minimal labels
                    a_title = "WINNER" if a.get('winner') else ""
                    b_title = "WINNER" if b.get('winner') else ""
                    a_subtitle = b_subtitle = ""

            a_box = b_box = box.HEAVY
            a_pic_panel = Align.center(Panel.fit(a_pic_content, border_style=a_border, padding=0, box=a_box, title=a_title, subtitle=a_subtitle))
            b_pic_panel = Align.center(Panel.fit(b_pic_content, border_style=b_border, padding=0, box=b_box, title=b_title, subtitle=b_subtitle))
            a_name = name_country_block(a)
            b_name = name_country_block(b)
            a_group = Group(a_pic_panel, a_name, fit=False)
            b_group = Group(b_pic_panel, b_name, fit=False)

            grid.add_row(
                a_group,
                stats_block(a),
                headings_block(a),
                stats_block(b),
                b_group,
            )

            console._print(Align.center(grid, width=args.tw, pad=False))

def main(argv=None):
    parser = argparse.ArgumentParser(description="Past and upcoming UFC cards with stats and headshots using (full colour) ANSI or IRC colors")
    parser.add_argument('--filter', nargs='*', help="Only show event names containing filter string (can be specified multiple times, case insensitive)")
    parser.add_argument('--fighter', nargs='*', help="Only show fighter names containing filter string (can be specified multiple times, case insensitive)")
    parser.add_argument('--prev', type=int, default=default_args['prev'], help='Include events from the past N days (default: 7)')
    parser.add_argument('--next', type=int, default=default_args['next'], help='Include events from the next N days (default: 999)')
    parser.add_argument('--tw', type=int, default=default_args['tw'], help='Terminal width for layout (default: 80)')
    parser.add_argument('--width', type=int, default=default_args['width'], help='Width of the ANSI headshots (default: 24)')
    parser.add_argument('--contrast', type=int, default=default_args['contrast'], help='img2irc contrast (default: 40)')
    parser.add_argument('--blocks', type=str, default=default_args['blocks'], help='comma-delimited of unicode block glyph sets to use, set to "all" to use all available (default: eighth,quarter,half,full)')
    parser.add_argument('--font', default=default_args['font'], help='Font for headings (default: future)')
    parser.add_argument('--figlet', action=argparse.BooleanOptionalAction, default=default_args['figlet'], help='Render figlet headings (default: on)')
    parser.add_argument('--refresh', action=argparse.BooleanOptionalAction, default=default_args['refresh'], help='Refresh event data and ANSI headshot cache (default: off)')
    parser.add_argument('--irc', action=argparse.BooleanOptionalAction, default=default_args['irc'], help='Render using IRC formatting (default: on)')
    parser.add_argument('--numbered', action=argparse.BooleanOptionalAction, default=default_args['numbered'], help='Numbered events only (default: off)')
    parser.add_argument('--ufc', action=argparse.BooleanOptionalAction, default=default_args['ufc'], help='Show UFC events only (default: on)')
    parser.add_argument('--fightnight', action=argparse.BooleanOptionalAction, default=default_args['fightnight'], help='Show Fight Night events only (default: off)')    
    parser.add_argument('--contender', action=argparse.BooleanOptionalAction, default=default_args['contender'], help='Show Contender events only (default: off)')    
    parser.add_argument('--main', action=argparse.BooleanOptionalAction, default=default_args['main'], help='Show main event only (default: off)')
    args = parser.parse_args(argv)

    _entrypoint(args)

if __name__ == '__main__':
    main()
