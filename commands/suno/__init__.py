import llm
import re
import html
import json
import urllib.request

class SunoTool(llm.Toolbox):
    name = "Suno Tool"
    pattern = r'https://suno\.com/.+'
    trigger_on = ['pubmsg', 'privmsg']
    match_field = 'text'

    def __init__(self, event=None, args=None):
        self.event = event
        self.args = args

    def _onload(self):
        try:
            url = ""
            if self.args and len(self.args) > 0 and self.args[0]:
                url = self.args[0]
            if not url or "suno.com" not in url:
                txt = ""
                try:
                    txt = self.event.text if self.event else ""
                except:
                    txt = ""
                m = re.search(r'(https://suno\.com/\S+)', txt)
                if m:
                    url = m.group(1)
            if not url:
                return
            url = url.strip().rstrip(').,;!\'"')
            title, artist = self.fetch_title_artist(url)
            if not title:
                return
            if not artist:
                artist = "unknown"
            print(f'\x0365🟠 \x02"{title}"\x02 \x0377by\x03 \x02\x0365{artist}\x03\x02')
        except Exception:
            return

    def fetch_title_artist(self, url: str):
        """Fetch suno page and extract title and artist."""
        req = urllib.request.Request(url, headers={
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Accept': 'text/html,*/*',
            'Accept-Language': 'en-US,en;q=0.9',
        })
        with urllib.request.urlopen(req, timeout=15) as r:
            raw = r.read(500000)
        text = raw.decode('utf-8', errors='ignore')

        og_title = None
        m = re.search(r'<meta[^>]+property=["\']og:title["\'][^>]+content=["\']([^"\']+)["\']', text, re.I)
        if m:
            og_title = m.group(1)
        else:
            m = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+property=["\']og:title["\']', text, re.I)
            if m:
                og_title = m.group(1)
        if not og_title:
            m = re.search(r'<meta[^>]+name=["\']twitter:title["\'][^>]+content=["\']([^"\']+)["\']', text, re.I)
            if m:
                og_title = m.group(1)

        title_tag = None
        m = re.search(r'<title[^>]*>(.*?)</title>', text, re.I | re.S)
        if m:
            title_tag = m.group(1).strip()

        # artist from <title>TITLE by ARTIST | Suno</title>
        title_tag_artist = ""
        title_tag_title = ""
        if title_tag:
            tt = html.unescape(title_tag).strip()
            tt = re.sub(r'\s+', ' ', tt)
            mt = re.search(r'^(.*?)\s+by\s+([^|]+?)\s*\|\s*Suno\s*$', tt, re.I)
            if mt:
                title_tag_title = mt.group(1).strip()
                title_tag_artist = mt.group(2).strip()

        # artist from meta description: "TITLE by ARTIST (@HANDLE)..."
        desc_artist = ""
        desc_handle = ""
        md = re.search(r'<meta[^>]+name=["\']description["\'][^>]+content=["\']([^"\']+)["\']', text, re.I)
        if not md:
            md = re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]+name=["\']description["\']', text, re.I)
        if md:
            desc = html.unescape(md.group(1)).strip()
            # e.g. "CRISPY NEW FREESTYLE - dinky somalian by singlemode (@singlemode). Listen..."
            mdesc = re.search(r'\s+by\s+(.+?)\s*\(@([^\)]+)\)', desc, re.I)
            if mdesc:
                desc_artist = mdesc.group(1).strip()
                desc_handle = mdesc.group(2).strip().lstrip('@')

        raw_title = og_title or title_tag_title or title_tag or ""
        raw_title = html.unescape(raw_title).strip()
        raw_title = re.sub(r'\s+', ' ', raw_title)

        for suffix in [' | Suno', ' – Suno', ' - Suno', ' | SUNO', ' on Suno']:
            if raw_title.endswith(suffix):
                raw_title = raw_title[:-len(suffix)].strip()

        # title stays intact - do NOT split on ' - '
        title = raw_title.strip().strip('"\'')
        # if title still has trailing " by ARTIST" (from title_tag fallback), strip it
        # only when og_title was missing
        if not og_title and title_tag_artist and re.search(r'\s+by\s+' + re.escape(title_tag_artist) + r'\s*$', title, re.I):
            title = re.sub(r'\s+by\s+' + re.escape(title_tag_artist) + r'\s*$', '', title, flags=re.I).strip()

        artist = self.extract_artist(text)
        # priority: description handle/artist > title_tag artist > extracted
        if not artist or artist.lower() in ('unknown', 'suno', ''):
            if desc_artist:
                artist = desc_artist
            elif desc_handle:
                artist = desc_handle
            elif title_tag_artist:
                artist = title_tag_artist

        # last resort only: "TITLE by ARTIST" - never dash
        if not artist and re.search(r'\s+[Bb][Yy]\s+', title):
            mparts = re.split(r'\s+[Bb][Yy]\s+', title)
            if len(mparts) >= 2:
                title = mparts[0].strip().strip('"\'')
                artist = mparts[-1].strip().strip('"\'')
        title = title.strip().strip('"\'')
        artist = (artist or "").strip().strip('"\'')
        artist = re.sub(r'\s*\|\s*Suno\s*$', '', artist, flags=re.I).strip()
        # artist should never contain ' - '
        if ' - ' in artist and desc_handle:
            artist = desc_handle
        return title, artist

    def extract_artist(self, text: str) -> str:
        # 0. explicit (@handle) e.g. description "by singlemode (@singlemode)"
        try:
            mh = re.search(r'\(@([A-Za-z0-9_\.\-]+)\)', text)
            if mh:
                cand = mh.group(1).strip()
                # make sure it's near a " by " to avoid random mentions, else still ok if single
                if cand and len(cand) < 64:
                    # verify page actually mentions this handle in description/title context
                    # return it as fallback candidate but let caller prioritize - store for now
                    # we return it directly since JSON blobs are currently just {{displayName}} templates
                    # check it's not a generic word
                    if cand.lower() not in ('suno', 'unknown'):
                        # only return immediately if description-style " by X (@Y)" exists
                        if re.search(r'\sby\s+[^\n<>]*\(@' + re.escape(cand) + r'\)', text, re.I):
                            return cand
        except Exception:
            pass

        # 1. __NEXT_DATA__ / application/json blobs, recursive search
        try:
            blobs = []
            m = re.search(r'<script[^>]+id="__NEXT_DATA__"[^>]*>(.*?)</script>', text, re.I | re.S)
            if m:
                blobs.append(m.group(1))
            for sm in re.finditer(r'<script[^>]+type=["\']application/json["\'][^>]*>(.*?)</script>', text, re.I | re.S):
                blobs.append(sm.group(1))
            for sm in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', text, re.I | re.S):
                blobs.append(sm.group(1))
            good_keys = {'displayname','display_name','artistname','artist_name','username','user_name','handle','author','creator','creatorname','creator_name','owner','ownername','profilename','profile_name'}
            for blob in blobs:
                try:
                    data = json.loads(blob.strip())
                except:
                    continue
                stack = [data]
                while stack:
                    cur = stack.pop()
                    if isinstance(cur, dict):
                        for k, v in cur.items():
                            try:
                                kl = str(k).lower()
                            except:
                                continue
                            if kl in good_keys and isinstance(v, str) and v.strip():
                                cand = html.unescape(v.strip())
                                if cand.lower() not in ('suno','unknown','suno ai',''):
                                    # avoid returning title-like long strings or template placeholders
                                    if len(cand) < 64 and '{{' not in cand and '}}' not in cand:
                                        return cand
                            if isinstance(v, (dict, list)):
                                stack.append(v)
                    elif isinstance(cur, list):
                        stack.extend(cur)
        except Exception:
            pass

        # 2. expanded regex list, in priority order - skip {{template}} hits
        patterns = [
            r'"displayName"\s*:\s*"([^"]+)"',
            r'"display_name"\s*:\s*"([^"]+)"',
            r'"artistName"\s*:\s*"([^"]+)"',
            r'"artist_name"\s*:\s*"([^"]+)"',
            r'"creatorName"\s*:\s*"([^"]+)"',
            r'"authorName"\s*:\s*"([^"]+)"',
            r'"username"\s*:\s*"([^"]+)"',
            r'"userName"\s*:\s*"([^"]+)"',
            r'"user_name"\s*:\s*"([^"]+)"',
            r'"handle"\s*:\s*"([^"]+)"',
            r'"creator"\s*:\s*"([^"]+)"',
            r'"author"\s*:\s*"([^"]+)"',
            r"'displayName'\s*:\s*'([^']+)'",
            r'displayName\s*[:=]\s*"([^"]+)"',
        ]
        for pat in patterns:
            try:
                for jm in re.finditer(pat, text):
                    cand = html.unescape(jm.group(1)).strip()
                    if not cand or '{{' in cand or '}}' in cand:
                        continue
                    if cand and cand.lower() not in ('suno','unknown','') and len(cand) < 64 and ' - ' not in cand:
                        # filter obvious non-artist values
                        if not re.search(r'\.(com|net|jpg|png)$', cand, re.I):
                            return cand
            except:
                continue

        # 3. meta tags
        for mp in [
            r'<meta[^>]+name=["\']author["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+property=["\']og:audio:artist["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+name=["\']twitter:creator["\'][^>]+content=["\']([^"\']+)["\']',
            r'<meta[^>]+property=["\']music:musician["\'][^>]+content=["\']([^"\']+)["\']',
        ]:
            mm = re.search(mp, text, re.I)
            if mm:
                cand = html.unescape(mm.group(1)).strip().lstrip('@')
                if cand and cand.lower() != 'suno':
                    return cand

        # 4. visible "by @handle" / "@handle" link for suno profile
        m4 = re.search(r'suno\.com/@([A-Za-z0-9_\.\-]+)', text)
        if m4:
            return m4.group(1).strip()
        m4 = re.search(r'by\s+@([A-Za-z0-9_\-]+)', text, re.I)
        if m4:
            return m4.group(1).strip()
        # generic (@handle) fallback
        m4 = re.search(r'\(@([A-Za-z0-9_\.\-]+)\)', text)
        if m4:
            return m4.group(1).strip()
        return ""

    def suno_lookup(self, url: str) -> str:
        """
        Look up a suno.com link and return title and artist.

        Args:
            url: Full https://suno.com/... URL.
        """
        t, a = self.fetch_title_artist(url)
        return f'"{t}" by {a}'

@llm.hookimpl
def register_tools(register):
    tool = SunoTool()
    register(tool.suno_lookup, "suno_lookup")
