import llm

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!weather(\s*.*)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        import sys, json, requests, html as htmlmod
        from urllib.parse import quote
        from pyylmao.kv import kv_set, kv_get
        E = htmlmod.escape

        def irc_color(text, color):
            return f"\x03{color}{text}\x0f"

        def get_weather_emoji_and_color(desc):
            d = desc.lower()
            if "sun" in d or "clear" in d: return "☀️", "08"
            if "cloud" in d or "overcast" in d: return "☁️", "15"
            if "rain" in d or "drizzle" in d: return "🌧️", "12"
            if "snow" in d or "sleet" in d or "blizzard" in d: return "❄️", "00"
            if "thunder" in d: return "⛈️", "13"
            if "fog" in d or "mist" in d or "haze" in d: return "🌫️", "07"
            return "🌡️", "09"

        def get_temp_color(temp_c):
            try: temp_c = int(float(temp_c))
            except (TypeError, ValueError): return "04"
            if temp_c <= 0: return "11"
            if temp_c <= 10: return "12"
            if temp_c <= 18: return "09"
            if temp_c <= 29: return "08"
            if temp_c <= 34: return "07"
            return "13"

        def uses_fahrenheit(country_str):
            if country_str in ['US', 'BS', 'KY', 'LR', 'PW', 'FM', 'MH']: return True
            return country_str.lower().strip() in ['united states', 'united states of america', 'usa']

        def num(v):
            try: return float(v)
            except (TypeError, ValueError): return None

        def fmt(v, suffix="", dec=0):
            f = num(v)
            if f is None: return None
            s = f"{f:.{dec}f}" if dec else str(int(round(f)))
            return f"{s}{suffix}"

        storage_key = 'commands.weather.cache'
        user_key = f"{username}@{hostname}"
        raw_query = args[0].strip() if args else ""
        try: prefs = kv_get(storage_key, expect=dict)
        except Exception: prefs = {}
        if not isinstance(prefs, dict): prefs = {}

        if raw_query:
            query = raw_query
            prefs[user_key] = query
            try: kv_set(storage_key, json.dumps(prefs))
            except Exception as e: print(irc_color(f"Error saving location: {e}", "04"))
        else:
            query = prefs.get(user_key)
            if not query:
                print(irc_color("Usage: !weather <location>", "04")); return

        url = f"http://wttr.in/{quote(query)}?format=j1"
        try:
            response = requests.get(url, timeout=10); response.raise_for_status()
            data = response.json()
        except Exception as e:
            print(irc_color(f"Error retrieving weather data: {e}", "04")); return

        current = (data.get('current_condition') or [{}])[0]
        nearest = (data.get('nearest_area') or [{}])[0]
        def area(k):
            v = nearest.get(k) or []
            return v[0].get('value', '') if v and isinstance(v[0], dict) else ''
        country_name = area('country')
        is_us = uses_fahrenheit(country_name)
        place = ", ".join(p for p in [area('areaName'), area('region')] if p) or query
        if len(place) > 24: place = place[:23].rstrip() + "…"

        temp_c = current.get('temp_C', 'N/A'); temp_f = current.get('temp_F', 'N/A')
        desc = (current.get('weatherDesc') or [{'value': 'N/A'}])[0].get('value', 'N/A')
        emoji, cond_color = get_weather_emoji_and_color(desc)
        unit = "°F" if is_us else "°C"
        temp = temp_f if is_us else temp_c
        feels_key = 'FeelsLikeF' if is_us else 'FeelsLikeC'
        feels = current.get(feels_key)
        feel_label, feel_val = "feels", feels
        try:
            if is_us and num(temp_f) is not None and num(temp_f) > 80 and current.get('HeatIndexF') not in (None,):
                feel_label, feel_val = "heat idx", current.get('HeatIndexF')
            elif num(temp_c) is not None and num(temp_c) <= 5 and current.get('WindChillF' if is_us else 'WindChillC'):
                feel_label, feel_val = "wind chill", current.get('WindChillF' if is_us else 'WindChillC')
        except Exception: pass
        feels_s = fmt(feel_val, unit)

        # Collect detail rows as plain strings (used for HTML and text fallback)
        rows = []
        wind = current.get('windspeedKmph'); gust = current.get('windgustKmph') or current.get('WindGustKmph')
        if wind is not None:
            s = f"{current.get('winddir16Point','')} {wind}km/h"
            if gust and str(gust) != str(wind): s += f" gust {gust}"
            rows.append(("Wind", s))
        if current.get('humidity') is not None:
            s = f"{current['humidity']}%"
            dew = fmt(current.get('dewPointF' if is_us else 'dewPointC'), "°")
            if dew: s += f" · dew {dew}"
            elif current.get('cloudcover') is not None: s += f" · cloud {current['cloudcover']}%"
            rows.append(("Humidity", s))
        vis_s = fmt(current.get('visibilityMiles' if is_us else 'visibility'), "mi" if is_us else "km")
        if vis_s: rows.append(("Visibility", vis_s))
        pres = fmt(current.get('pressure'), "hPa")
        if pres: rows.append(("Pressure", pres))

        today = (data.get('weather') or [{}])[0]
        hourly = today.get('hourly') or []
        today_s = ""; rain_s = ""
        if hourly:
            temps = [num(h.get('tempC')) for h in hourly if num(h.get('tempC')) is not None]
            rains = [num(h.get('chanceofrain')) for h in hourly if num(h.get('chanceofrain')) is not None]
            if temps:
                conv = (lambda c: int(round(c * 9/5 + 32))) if is_us else (lambda c: int(round(c)))
                today_s = f"{conv(min(temps))}–{conv(max(temps))}{unit}"
                rows.append(("Today", today_s))
            ptot = sum(num(h.get('precipMM')) or 0 for h in hourly)
            if rains: rain_s = f"{int(round(max(rains)))}%"
            if ptot: rain_s += f" {ptot:g}mm"
            if rain_s.strip(): rows.append(("Rain", rain_s.strip()))
        elif current.get('precipMM') not in (None, '0', '0.0'):
            rain_s = f"{current['precipMM']}mm"; rows.append(("Rain", rain_s))

        uv_s = ""
        try: uv = int(current.get('uvIndex'))
        except (TypeError, ValueError): uv = None
        if uv is not None:
            burn = "unlimited" if uv == 0 else f"~{int(167/uv)}m"
            uv_s = f"UV{uv} · burn {burn}"; rows.append(("UV", uv_s))

        astro = (today.get('astronomy') or [{}])[0] if today else {}
        sun_s = []
        if astro.get('sunrise'): sun_s.append(f"🌅 {astro['sunrise']}")
        if astro.get('sunset'): sun_s.append(f"🌇 {astro['sunset']}")
        moon_s = ""
        if astro.get('moon_phase'):
            illum = fmt(astro.get('moon_illumination'))
            moon_s = f"🌙 {astro['moon_phase']}" + (f" {illum}%" if illum else "")

        # Text fallback (previous rich 3-line format)
        line1 = f"{emoji} {irc_color(f'{temp}{unit}', get_temp_color(temp_c))} {irc_color(desc, cond_color)}"
        if feels_s: line1 += f" · {feel_label} {feels_s}"
        line1 += f" · {place}"

        # HTML render via html skill pattern: rich.html html_to_irc (see html_render command)
        try:
            from html2irc import html_to_irc
            rows_html = "".join(
                f'<tr><td class="lab" style="width:38%">{E(k)}</td><td style="width:62%">{E(v)}</td></tr>' for k, v in rows)
            foot = " · ".join(p for p in [" ".join(sun_s), moon_s] if p)
            feels_html = f"<p>{E(feel_label)} <b>{E(feels_s)}</b></p>" if feels_s else ""
            today_html = f"<p>Today <b>{E(today_s)}</b></p>" if today_s else ""
            _tc_hex = {"11":"#66d9ff","12":"#82aaff","09":"#7ee787","08":"#ffd866","07":"#ff9e64","13":"#ff6b81"}
            _cc_hex = {"08":"#ffd866","15":"#d6d6d6","12":"#82aaff","00":"#ffffff","13":"#ff6b81","07":"#ff9e64","09":"#7ee787"}
            temp_hex = _tc_hex.get(get_temp_color(temp_c), "#e8e8e8")
            desc_hex = _cc_hex.get(cond_color, "#e8e8e8")
            doc = (
                "<style>"
                "body{background:#000000;color:#e8e8e8}"
                ".page{display:flex;gap:2ch}"
                ".main{width:42%}.side{width:58%}"
                ".lab{background:#162433;color:#9ecbff;font-weight:bold;padding:0 1ch}"
                "td{background:#000000;color:#e8e8e8;padding:0 1ch}"
                "td.lab{background:#162433}"
                "h3{color:#ffffff;font-weight:bold}"
                "b{color:#ffffff}"
                "</style>"
                '<div class="page">'
                '<div class="main">'
                f'<h3 style="figlet-font:none">{E(place)}</h3>'
                f'<p><b style="color:{temp_hex}">{E(temp)}{E(unit)}</b></p>'
                f'<p><b style="color:{desc_hex}">{E(desc)}</b></p>'
                f"{feels_html}{today_html}"
                "</div>"
                '<div class="side"><table border="1">'
                f"{rows_html}"
                "</table></div>"
                "</div>"
                + (f"<p>{E(foot)}</p>" if foot else "")
            )
            print(html_to_irc(doc, width=80))
        except Exception as e:
            print(f"warning: html render failed ({e}), falling back to text")
            print(line1)
            if rows: print(" | ".join(f"{k} {v}" for k, v in rows))
            foot = " · ".join(p for p in [" ".join(sun_s), moon_s] if p)
            if foot: print(foot)
