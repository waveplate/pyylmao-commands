import logging
import re
import llm
import requests
import time

logger = logging.getLogger(__name__)

API_BASE = "https://lrclib.net"
SEARCH_URL = f"{API_BASE}/api/search"
GET_URL = f"{API_BASE}/api/get"
HEADERS = {"User-Agent": "irc-bot-lrclib/1.0 (https://github.com/pyylmao)"}


class LrclibTools(llm.Toolbox):
    name = "Lrclib Lyrics Lookup"
    pattern = r"^!lrc(?:\s+(.*))?$"
    trigger_on = ["pubmsg", "privmsg"]
    match_field = "text"
    regexes = [r"lyrics?", r"lrclib", r"\blrc\b", r"find.*lyrics", r"what.*lyrics"]

    def __init__(self, event=None, args=None):
        super().__init__()
        self.event = event
        self.args = args

    @staticmethod
    def _usage() -> str:
        return "Usage: !lrc <query> | !lrc <artist> - <title> | !lrc <query>"

    def _onload(self):
        raw = self.args[0] if self.args and len(self.args) and self.args[0] else ""
        raw = (raw or "").strip()
        if not raw:
            print(self._usage())
            return
        result = self._lookup(raw)
        # keep IRC spam down: header + first ~10 lines
        lines = result.split('\n')
        for line in lines:
            print(f'\x0301,09 ♪ \x03 \x0301,15 {line} \x03')
            time.sleep(0.2)
#       if len(lines) > 12:
 #           result = "\n".join(lines[:12]) + f"\n... ({len(lines)} lines total, truncated)"
 #       if len(result) > 1500:
 #           result = result[:1500] + "..."

    def lookup_lyrics(self, query: str, artist_name: str = "", track_name: str = "") -> str:
        """
        Look up song lyrics via LRCLIB (lrclib.net). Returns plain lyrics with artist/title header.

        Args:
            query: Free-text query, e.g. `bohemian rhapsody queen` or `Artist - Title`. Used for fuzzy search if artist/track not given.
            artist_name: Optional exact artist name for precise lookup.
            track_name: Optional exact track title for precise lookup.
        """
        query = (query or "").strip()
        artist_name = (artist_name or "").strip()
        track_name = (track_name or "").strip()
        if not query and not (artist_name and track_name):
            return "Error: provide a query or artist_name + track_name."
        # if query looks like "artist - title" and no explicit fields, split it
        if query and not (artist_name and track_name) and " - " in query:
            a, t = [x.strip() for x in query.split(" - ", 1)]
            if a and t:
                artist_name, track_name = a, t
        return self._lookup(query, artist_name=artist_name, track_name=track_name)

    # ---- shared workers ----
    def _lookup(self, query: str, artist_name: str = "", track_name: str = "") -> str:
        # 1. try exact get if we have artist + track
        if artist_name and track_name:
            try:
                r = requests.get(GET_URL, params={"artist_name": artist_name, "track_name": track_name}, headers=HEADERS, timeout=15)
                if r.status_code == 200:
                    data = r.json()
                    if data and (data.get("plainLyrics") or data.get("syncedLyrics")):
                        return self._format(data)
            except requests.RequestException as exc:
                logger.error("lrclib get failed: %s", exc)
            # fall through to search
            query = f"{artist_name} {track_name}" if not query else query

        # 2. fuzzy search
        try:
            params = {"q": query} if query else {}
            if artist_name:
                params["artist_name"] = artist_name
            if track_name:
                params["track_name"] = track_name
            r = requests.get(SEARCH_URL, params=params, headers=HEADERS, timeout=15)
            if r.status_code != 200:
                return f"Error: lrclib search failed (HTTP {r.status_code})."
            results = r.json()
            if not results:
                return f"No lyrics found for '{query}'."
            best = results[0]
            return self._format(best)
        except requests.RequestException as exc:
            logger.error("lrclib search failed: %s", exc)
            return f"Error: lrclib request failed: {exc}"

    @staticmethod
    def _format(data: dict) -> str:
        artist = data.get("artistName", "Unknown") or "Unknown"
        track = data.get("trackName", "Unknown") or "Unknown"
        album = data.get("albumName", "") or ""
        dur = data.get("duration") or 0
        inst = data.get("instrumental", False)
        header = f"{artist} - {track}"
        if album:
            header += f" [{album}]"
        if dur:
            try:
                m, s = divmod(int(float(dur)), 60)
                header += f" ({m}:{s:02d})"
            except Exception:
                pass
        if inst:
            return header + "\n[Instrumental]"
        text = (data.get("plainLyrics") or "").strip()
        if not text:
            synced = (data.get("syncedLyrics") or "").strip()
            # strip [00:12.34] timestamps
            text = re.sub(r"\[\d+:\d+(?:\.\d+)?\]\s*", "", synced).strip()
        if not text:
            return header + "\nNo lyrics text available."
        return header + "\n" + text


@llm.hookimpl
def register_tools(register):
    tools = LrclibTools()
    register(tools.lookup_lyrics, "lookup_lyrics")
