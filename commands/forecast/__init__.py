import llm

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!forecast(\s*.*)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''
        import requests, datetime, json, unicodedata
        from pyylmao.kv import kv_set, kv_get

        def get_display_width(text):
            width = 0
            for char in text:
                if char in ('\ufe0f', '\u200d') or unicodedata.category(char) in ('Mn', 'Me', 'Cf'):
                    continue
                if unicodedata.category(char) in ('So', 'Cn') or ord(char) >= 0x1F000:
                    width += 2
                elif unicodedata.east_asian_width(char) in ('W', 'F'):
                    width += 2
                else:
                    width += 1
            return width

        def get_emoji(c):
            try: c = int(c)
            except (TypeError, ValueError): return "❓ "
            if c == 0: return "🌞 "
            if c in (1, 2, 3): return "⛅️ "
            if c in (45, 48): return "🌁 "
            if c in (51, 53, 55): return "💧 "
            if c in (56, 57, 61, 63, 65, 66, 67, 80, 81, 82): return "☔ "
            if c in (71, 73, 75, 77, 85, 86): return "⛄ "
            if c in (95, 96, 99): return "⚡ "
            return "❓ "

        def get_word(c):
            try: c = int(c)
            except (TypeError, ValueError): return "?"
            if c == 0: return "Sun"
            if c in (1, 2, 3): return "P.Cloud"
            if c in (45, 48): return "Fog"
            if c in (51, 53, 55): return "Drizzle"
            if c in (56, 57, 61, 63, 65, 66, 67, 80, 81, 82): return "Rain"
            if c in (71, 73, 75, 77, 85, 86): return "Snow"
            if c in (95, 96, 99): return "Storm"
            return "?"

        def create_box_table(headers, rows):
            col_widths = [max(get_display_width(str(row[i])) for row in rows) for i in range(len(rows[0]))]
            col_widths = [max(get_display_width(headers[i]), col_widths[i]) for i in range(len(headers))]
            h = "─"
            table = ["┌" + "┬".join(h*(w+2) for w in col_widths) + "┐"]
            table.append("│" + "│".join(f" {headers[i]}{' '*(col_widths[i]-get_display_width(headers[i]))} " for i in range(len(headers))) + "│")
            table.append("├" + "┼".join(h*(w+2) for w in col_widths) + "┤")
            for row in rows:
                table.append("│" + "│".join(f" {row[i]}{' '*(col_widths[i]-get_display_width(str(row[i])))} " for i in range(len(row))) + "│")
            table.append("└" + "┴".join(h*(w+2) for w in col_widths) + "┘")
            return "\n".join(table)

        # kv_get returns a dict (see !weather); old code json.loads(dict) broke bare !forecast.
        history = {}
        try:
            raw = kv_get('commands.weather.cache', expect=dict)
            if isinstance(raw, dict): history = raw
            elif isinstance(raw, str) and raw: history = json.loads(raw)
        except Exception: history = {}
        if not isinstance(history, dict): history = {}

        user_key = f"{username}@{hostname}"
        if args and len(args) >= 1 and args[0].strip():
            location_query = args[0].strip()
            history[user_key] = location_query
            try: kv_set('commands.weather.cache', json.dumps(history))
            except Exception: pass
        else:
            location_query = history.get(user_key)
            if not location_query:
                print("Usage: !forecast <location>"); return

        lat = lon = None; country_code = ""; location_name = location_query; geo_error = None
        try:
            r = requests.get("https://geocoding-api.open-meteo.com/v1/search",
                             params={"name": location_query, "count": 1, "language": "en", "format": "json"},
                             headers={"User-Agent": "pyylmeaux-IRC-bot/1.0"}, timeout=10)
            if r.status_code != 200: geo_error = f"geocode HTTP {r.status_code}: {r.text[:200]}"
            else:
                results = (r.json() or {}).get("results") or []
                if not results: print("Location not found"); return
                hit = results[0]; lat, lon = hit.get("latitude"), hit.get("longitude")
                country_code = (hit.get("country_code") or "").lower()
                parts = [hit.get("name", ""), hit.get("admin1", ""), hit.get("country", "")]
                location_name = ", ".join(p for p in parts if p) or location_query
        except Exception as e: geo_error = str(e)

        if lat is None:
            try:
                r = requests.get("https://nominatim.openstreetmap.org/search",
                                 params={"q": location_query, "format": "json", "addressdetails": 1, "limit": 1},
                                 headers={"User-Agent": "pyylmeaux-IRC-bot/1.0"}, timeout=10)
                if r.status_code != 200:
                    print(f"Error retrieving location data ({geo_error or 'HTTP '+str(r.status_code)})"); return
                data = r.json() or []
                if not data: print("Location not found"); return
                lat, lon = data[0]["lat"], data[0]["lon"]
                country_code = ((data[0].get("address") or {}).get("country_code", "") or "").lower()
                location_name = data[0].get("display_name", "").split(",")[0]
            except Exception as e:
                print(f"Error retrieving location data ({geo_error or e})"); return

        is_usa = country_code == "us" or "united states" in location_name.lower() or location_name.lower().endswith("usa")
        unit = "F" if is_usa else "C"
        def conv(t):
            if t is None: return None
            return int(round(t * 9/5 + 32)) if is_usa else int(round(t))

        today = datetime.date.today(); end_date = today + datetime.timedelta(days=6)
        daily_vars = ("weather_code,temperature_2m_max,temperature_2m_min,"
                      "precipitation_probability_max,precipitation_sum,"
                      "wind_speed_10m_max,uv_index_max")
        forecast_json = None; last_error = None
        for code_key in ("weather_code", "weathercode"):
            try:
                r = requests.get("https://api.open-meteo.com/v1/forecast",
                                 params={"latitude": lat, "longitude": lon, "timezone": "auto",
                                         "start_date": today.isoformat(), "end_date": end_date.isoformat(),
                                         "daily": daily_vars.replace("weather_code", code_key)},
                                 headers={"User-Agent": "pyylmeaux-IRC-bot/1.0"}, timeout=10)
                if r.status_code != 200: last_error = f"HTTP {r.status_code}: {r.text[:200]}"; continue
                forecast_json = r.json(); break
            except Exception as e: last_error = str(e)
        if forecast_json is None:
            print(f"Error retrieving forecast data ({last_error})"); return

        daily = forecast_json.get("daily", {}) or {}
        dates = daily.get("time") or []
        codes = daily.get("weather_code") or daily.get("weathercode") or []
        his = daily.get("temperature_2m_max") or []
        if len(dates) < 7 or len(codes) < 7 or len(his) < 7:
            print(f"Incomplete forecast data (dates={len(dates)} codes={len(codes)} temps={len(his)})"); return
        los = daily.get("temperature_2m_min") or [None]*7
        rainp = daily.get("precipitation_probability_max") or [None]*7
        rains = daily.get("precipitation_sum") or [None]*7
        winds = daily.get("wind_speed_10m_max") or [None]*7
        uvs = daily.get("uv_index_max") or [None]*7
        # older API without the new vars: fall back to hi/temp-only rows gracefully
        extra_rows = any(v is not None for v in (los[0], rainp[0], winds[0]))

        headers, emoji_row, hi_row, lo_row, rain_row, wind_row = [], [], [], [], [], []
        for i in range(7):
            try: headers.append(datetime.datetime.strptime(dates[i], "%Y-%m-%d").strftime("%a"))
            except Exception: headers.append(str(dates[i])[:3])
            emoji_row.append(get_emoji(codes[i]))
            hi_row.append(f"{conv(his[i])}°" if conv(his[i]) is not None else "N/A")
            if extra_rows:
                lo_row.append(f"{conv(los[i])}°" if i < len(los) and los[i] is not None else "–")
                rain_row.append(f"{int(round(rainp[i]))}%" if i < len(rainp) and rainp[i] is not None else "–")
                wind_row.append(str(int(round(winds[i]))) if i < len(winds) and winds[i] is not None else "–")
        # All new cells are <=3 chars ("24°","80%","18") — same column width as the old box.

        short_place = location_name.split(",")[0]
        if len(short_place) > 28: short_place = short_place[:27].rstrip() + "…"

        # Summary bits (shared by HTML and text fallback)
        bits = []
        try:
            hi_vals = [conv(v) for v in his[:7] if v is not None]
            lo_vals = [conv(v) for v in los[:7] if v is not None]
            def day(i):
                try: return datetime.datetime.strptime(dates[i], "%Y-%m-%d").strftime("%a")
                except Exception: return headers[i] if i < len(headers) else "?"
            if extra_rows and any(v is not None for v in rainp[:7]):
                def score(i):
                    s = 0; s -= (rainp[i] or 0); s -= max(0, (winds[i] or 0) - 20); s -= abs((his[i] or 20) - 22) * 2; return s
                bi = max(range(7), key=score)
                bits.append(f"Best {day(bi)} {get_emoji(codes[bi]).strip()} {conv(his[bi])}°")
            if uvs and uvs[0] is not None: bits.append(f"UV {uvs[0]:g}")
        except Exception as e:
            bits = [f"(summary unavailable: {e})"]

        # HTML render via html skill pattern: rich.html html_to_irc, text box fallback
        try:
            import html as htmlmod
            from html2irc import html_to_irc
            E = htmlmod.escape
            def rain_bg(v):
                try: v=float(v)
                except Exception: return ""
                if v>=70: return "background-color:#1c4e80;color:#dbeafe;"
                if v>=40: return "background-color:#173a5e;color:#dbeafe;"
                if v>=10: return "background-color:#12283f;color:#dbeafe;"
                return "background-color:#000000;color:#e8e8e8;"
            def hi_bg(v):
                try: v=float(v)
                except Exception: return "background-color:#000000;color:#e8e8e8;"
                if v>=30: return "background-color:#8a4b08;color:#ffe9c9;"
                if v>=20: return "background-color:#5c3d0a;color:#ffe9c9;"
                if v<=5: return "background-color:#144a6b;color:#dbeafe;"
                return "background-color:#000000;color:#e8e8e8;"
            def sky_bg(c):
                try: c=int(c)
                except Exception: return "background-color:#1a1a1a;color:#e8e8e8;"
                if c==0: return "background-color:#7a5c00;color:#fff3bf;"
                if c in (1,2,3): return "background-color:#6b5510;color:#fff3bf;"
                if c in (45,48): return "background-color:#2a2f36;color:#e8e8e8;"
                if c in (51,53,55): return "background-color:#14532d;color:#d3f9d8;"
                if c in (56,57,61,63,65,66,67,80,81,82): return "background-color:#1c4e80;color:#dbeafe;"
                if c in (71,73,75,77,85,86): return "background-color:#33566e;color:#eaf6ff;"
                if c in (95,96,99): return "background-color:#3b2a63;color:#e5dbff;"
                return "background-color:#1a1a1a;color:#e8e8e8;"
            def lo_bg(v):
                try: v=float(v)
                except Exception: return "background-color:#000000;color:#e8e8e8;"
                if v<=0: return "background-color:#144a6b;color:#dbeafe;"
                if v<=10: return "background-color:#1b2f4a;color:#dbeafe;"
                return "background-color:#000000;color:#e8e8e8;"
            def wind_bg(v):
                try: v=float(v)
                except Exception: return "background-color:#000000;color:#e8e8e8;"
                if v>=50: return "background-color:#7a1f1f;color:#ffe3e3;"
                if v>=30: return "background-color:#5a1f1f;color:#ffe3e3;"
                if v>=15: return "background-color:#331a1a;color:#ffe3e3;"
                return "background-color:#000000;color:#e8e8e8;"
            th = "".join(f'<th style="width:12%">{E(h)}</th>' for h in headers)
            def row(label, cells): return f"<tr><td class=\"lab\" style='width:12%'>{label}</td>" + "".join(cells) + "</tr>"
            r_emoji = row("Sky", [f"<td style='{sky_bg(codes[i])}width:12%'>{E(get_emoji(codes[i]).strip())}</td>" for i in range(7)])
            r_hi = row("Hi", [f"<td style='{hi_bg(his[i])}width:12%'><b>{E(hi_row[i])}</b></td>" for i in range(7)])
            rows_html = r_emoji + r_hi
            if extra_rows:
                rows_html += row("Lo", [f"<td style='{lo_bg(los[i])}width:12%'>{E(lo_row[i])}</td>" for i in range(7)])
                rows_html += row("Rain", [f"<td style='{rain_bg(rainp[i])}width:12%'>{E(rain_row[i])}</td>" for i in range(7)])
                rows_html += row("Wind", [f"<td style='{wind_bg(winds[i])}width:12%'>{E(wind_row[i])}</td>" for i in range(7)])
                if any(v is not None for v in rains[:7]):
                    rows_html += row("mm", [f"<td style='width:12%'>{E(f'{rains[i]:g}' if rains[i] is not None else '–')}</td>" for i in range(7)])
            header_right = " · ".join(bits)
            doc = ("<style>body{background:#000000;color:#e8e8e8}.lab{background:#162433;color:#9ecbff;font-weight:bold;padding:0 1ch}"
                   "th{background:#162433;color:#9ecbff;font-weight:bold}"
                   "td{background:#000000;color:#e8e8e8}"
                   "td,th{padding:0 1ch;text-align:center}</style>"
                   # borderless header table (no float): place left, useful bits top-right
                   f'<table border="0"><tr><td style="width:45%;text-align:left"><b>{E(short_place)}</b></td>'
                   f'<td style="width:55%;text-align:right">{E(header_right)}</td></tr>'
                   f'<tr><td colspan="2" style="text-align:left">°{E(unit)} · rain% · wind km/h' + (" · hi/lo" if extra_rows else "") + "</td></tr></table>"
                   f'<table border="1"><tr><th style="width:12%"></th>{th}</tr>{rows_html}</table>'
)
            # bits (Best / UV only) shown top-right in borderless header table, not after it
            print(html_to_irc(doc, width=54))
        except Exception as e:
            print(f"warning: html render failed ({e}), falling back to text")
            print(f"📍 {short_place} · °{unit}, rain%, wind km/h" + (" · hi/lo" if extra_rows else ""))
            rows = [emoji_row, hi_row] + ([lo_row, rain_row, wind_row] if extra_rows else [])
            box = create_box_table(headers, rows)
            if bits:
                summary_txt = " · ".join(bits)
                bw = get_display_width(box.splitlines()[0]) if box else 54
                print(" " * max(0, bw - get_display_width(summary_txt)) + summary_txt)
            print(box)
