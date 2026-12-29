import llm


is_jew = False

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^!imdb (.+)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''


        import json
        import subprocess
        import os
        import requests
        import re
        from typing import Dict, Any, Optional

        from pyylmao.commands.img2irc import img2irc
        from pyylmao.kv.backends.sqlite import KvContext

        current_env = os.environ.copy()

        jews = [
            'Cohen', 'Goldberg', 'Levy', 'Rosenberg', 'Epstein', 'Goldstein', 'Shapiro', 'Friedman',
            'Weiss', 'Schwartz', 'Klein', 'Greenberg', 'Feldman', 'Kaplan', 'Zimmerman', 'Bernstein',
            'Abrams', 'Feinstein', 'Ginsberg', 'Horowitz', 'Jacobson', 'Katz', 'Lieberman', 'Miller',
            'Roth', 'Silverman', 'Stein', 'Waldman', 'Wexler', 'Zucker', 'Allen', 'Brooks', 'Coen',
            'Ephron', 'Kaufman', 'Mamet', 'Sorkin', 'Spielberg', 'Lumet', 'Polanski', 'Reiner',
            'Ramis', 'Zwick', 'Bellow', 'Malamud', 'Ozick', 'Singer', 'Trilling', 'Wiesel', 'Yehoshua'
        ]

        jew_suffixes = [
            'berg', 'stein', 'man', 'sky', 'witz', 'baum', 'feld', 
            'blum', 'thal', 'mann', 'sohn', 'owitz', 
            'ovitch', 'vitz', 'zweig', 'garten', 'vitch', 'ski'
        ]

        def name_is_jew(jname):
            parts = jname.split(' ')
            for surname in parts:
                for j in jews:
                    if j in surname:
                        return True

                for s in jew_suffixes:
                    if s in surname:
                        return True
            return False



        def create_ansi_art(poster_url: str, width: int = 52) -> Optional[str]:
            if not poster_url or poster_url == "N/A":
                return None

            kv = KvContext('commands.imdb')
            opts = kv.get('img2irc').expect() or {}

            #print(opts)

            try:
                return img2irc(poster_url, **opts)
            except Exception as e:
                print(str(e))
                return None

        def create_title_art(title: str) -> str:
            cmd = ["figlet", "-f", "/usr/src/app/figlet/smblock.flf", title]
            try:
                result = subprocess.run(cmd, capture_output=True, text=True)
                return result.stdout
            except  subprocess.CalledProcessError:
                return title

        def format_rating_stars(rating_value: str) -> str:
            star_ch = '✡ ' if is_jew else '★ '
            empty_ch = ' ' if is_jew else '☆ '
            """Convert rating to star representation with yellow color"""
            # Handle percentage ratings (e.g., "85%")
            if "%" in rating_value:
                try:
                    percentage = int(rating_value.strip("%"))
                    stars = round(percentage / 10 * 2) / 2  # Round to nearest 0.5
                    full_stars = int(stars)
                    half_star = 1 if stars - full_stars == 0.5 else 0
                    half_star = 0
                    empty_stars = 10 - full_stars - half_star
                    return f"\x038{star_ch * full_stars}{'⯨' * half_star}\x0342{empty_ch * empty_stars}\x03 ({rating_value})"
                except ValueError:
                    pass
        
            # Handle X/Y ratings (e.g., "8.5/10")
            match = re.search(r'(\d+\.?\d*)\/(\d+\.?\d*)', rating_value)
            if match:
                try:
                    numerator = float(match.group(1))
                    denominator = float(match.group(2))
                    stars = round((numerator / denominator) * 10 * 2) / 2  # Round to nearest 0.5
                    full_stars = int(stars)
                    half_star = 1 if stars - full_stars == 0.5 else 0
                    half_star = 0
                    empty_stars = 10 - full_stars - half_star
                    return f"\x038{star_ch * full_stars}{'⯨' * half_star}\x0342{empty_ch * empty_stars}\x03 ({rating_value})"
                except ValueError:
                    pass
        
            # Handle X/Y ratings without the slash (e.g., "4 out of 5")
            match = re.search(r'(\d+\.?\d*)[^\d\/]+(\d+\.?\d*)', rating_value)
            if match:
                try:
                    numerator = float(match.group(1))
                    denominator = float(match.group(2))
                    stars = round((numerator / denominator) * 10 * 2) / 2  # Round to nearest 0.5
                    full_stars = int(stars)
                    half_star = 1 if stars - full_stars == 0.5 else 0
                    half_star = 0
                    empty_stars = 10 - full_stars - half_star
                    return f"\x038{star_ch * full_stars}{'⯨' * half_star}\x0342{empty_ch * empty_stars}\x03 ({rating_value})"
                except ValueError:
                    pass
        
            # Return the original value if we can't parse it
            return f"\x038{'★' * 5}{'☆' * 5}\x03 ({rating_value})"

        def format_movie_info(movie_data: Dict[str, Any]) -> str:
            info = []
            if movie_data.get("Year"):
                info.append(f"\x02Year:\x02 \x0315{movie_data['Year']}")
            if movie_data.get("Runtime"):
                info.append(f"\x02Runtime:\x02 \x0315{movie_data['Runtime']}")
            if movie_data.get("Genre"):
                info.append(f"\x02Genre:\x02 \x0315{movie_data['Genre']}")
            info.append("")
            if movie_data.get("Plot"):
                words = movie_data["Plot"].split()
                plot_lines = []
                current_line = []
                line_length = 0
                max_width = 40
                for word in words:
                    if line_length + len(word) + 1 <= max_width:
                        current_line.append(word)
                        line_length += len(word) + 1
                    else:
                        new_line = " ".join(current_line)
                        plot_lines.append(f"\x03\x31\x35{new_line}\x03")
                        current_line = [word]
                        line_length = len(word)
                if current_line:
                    last_line = " ".join(current_line)
                    plot_lines.append(f"\x03\x31\x35{last_line}\x03")
                info.append("\x02Plot:\x02 \x0315")
                info.extend(plot_lines)
                info.append("")
            if movie_data.get("Director"):
                info.append(f"\x02Director:\x02 \x0315{movie_data['Director']}")
            if movie_data.get("Writer"):
                info.append(f"\x02Writer:\x02 \x0315{movie_data['Writer']}")
            if movie_data.get("Actors"):
                info.append(f"\x02Starring:\x02 \x0315{movie_data['Actors']}")
            info.append("")
            if movie_data.get("Ratings"):
                info.append("\x02Ratings:\x02")
                for rating in movie_data["Ratings"]:
                    info.append(f"  {rating['Source']}: {format_rating_stars(rating['Value'])}")
            if movie_data.get("imdbRating") and movie_data["imdbRating"] != "N/A" and not any(r['Source'] == 'Internet Movie Database' for r in movie_data.get("Ratings", [])):
                info.append(f"  IMDb: {format_rating_stars(movie_data['imdbRating'] + '/10')}")
            if movie_data.get("BoxOffice") and movie_data["BoxOffice"] != "N/A":
                info.append(f"\n\x02Box Office:\x02 \x0315{movie_data['BoxOffice']}")
            return "\n".join(info)

        def main(movie_data: Dict[str, Any]):
            global is_jew
            term_width = 80
            has_poster = "Poster" in movie_data and movie_data["Poster"] != "N/A"
        
            director = movie_data.get("Director") or "N/A"
            writer = movie_data.get("Writer") or "N/A"
            d_jew = name_is_jew(director)
            w_jew = name_is_jew(writer)
            is_jew = any((d_jew, w_jew))
            poster_art = None
            if has_poster:
                poster_art = create_ansi_art(movie_data["Poster"], 60)
        
            title_art = create_title_art(movie_data["Title"])
            title_lines = title_art.split("\n")
            info_text = format_movie_info(movie_data)
            info_lines = info_text.split("\n")
        
            if has_poster and poster_art:
                poster_lines = poster_art.split("\n")
                poster_width = max(len(line) for line in poster_lines)
                max_lines = max(len(poster_lines), len(title_lines) + len(info_lines))
            
                for i in range(max_lines):
                    if i < len(poster_lines):
                        print(poster_lines[i], end="")
                    else:
                        print(" " * poster_width, end="")
                    print("  ", end="")
                    if i < len(title_lines):
                        print(title_lines[i])
                    elif i - len(title_lines) < len(info_lines):
                        print(info_lines[i - len(title_lines)])
                    else:
                        print()
            else:
                # Print without poster
                for i in range(len(title_lines)):
                    print(title_lines[i])
                for i in range(len(info_lines)):
                    print(info_lines[i])

        def fetch_movie_data(query: str) -> Dict[str, Any]:
            """
            Fetch movie data from OMDb API.
            Allows disambiguation by appending (YEAR) to the query, e.g. "The Amateur (2025)".
            """
            # Check for "Title (Year)"
            m = re.match(r'^(.+)\s+\((\d{4})\)$', query)
            if m:
                title = m.group(1).strip()
                year = m.group(2)
            else:
                title = query
                year = None

            params = {
                'apikey': 'd2bb1f02',
            }

            if title.startswith('tt'):
                params['i'] = title
            else:
                params['t'] = title

            if year:
                params['y'] = year

            response = requests.get("https://www.omdbapi.com/", params=params)
            return response.json()

        movie_data = fetch_movie_data(args[0])
        if not movie_data.get("Title"):
            print(f"\x02No movie found for: {args[0]}\x02")
            return
        main(movie_data)
