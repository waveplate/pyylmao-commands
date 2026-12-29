import llm

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'spotify.com\/(\w+)\/(\w+)'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''


        import re
        import requests
        import html

        # Extract the type and ID from args
        spotify_type = args[0]  # 'track', 'album', or 'artist'
        spotify_id = args[1]    # The ID part of the URL

        # Build the Spotify page URL
        url = f"https://open.spotify.com/{spotify_type}/{spotify_id}"

        # Fetch the page content
        response = requests.get(url)
        page_html = response.text

        # Parse the <title> for track and artist using regex
        title_re = re.compile(r'<title>(.+?) - .+? by (.+?) . Spotify', re.IGNORECASE)
        match = title_re.search(page_html)

        if match:
            raw_title = match.group(1)
            raw_artist = match.group(2)
            # Unescape HTML entities
            title = html.unescape(raw_title)
            artist = html.unescape(raw_artist)
            # Prepare IRC formatted output
            output = f"\x031,9 \u266a \x03 \x031,97 {title} - {artist} \x03"
            print(output)
        else:
            # Could not parse title; add fallback logic here if desired
            pass

