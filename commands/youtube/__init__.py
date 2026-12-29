import llm

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'(?:youtu\.?be[\.\w]*\/(?:(\w+)\/)*(?:.+?v=)*)([0-9a-zA-Z\-_]+)'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        import os
        import re
        import json
        import traceback
        import urllib.request
        from datetime import datetime, timezone

        try:
            api_key = llm.get_key('youtube')
        except Exception:
            api_key = os.environ.get("YOUTUBE_API_KEY")
        type_ = args[0] if args else None
        video_id = args[1] if len(args) > 1 else args[0]

        # If it's a YouTube Clip, resolve the underlying video ID
        if type_ == 'clip':
            try:
                clip_url = f"https://www.youtube.com/clip/{video_id}"
                with urllib.request.urlopen(clip_url) as resp:
                    html = resp.read().decode('utf-8', errors='ignore')
                m = re.search(r"%3D%252Fwatch%253Fv%253D([a-zA-Z0-9_\-]+)", html)
                if not m:
                    return  # fail silently
                video_id = m.group(1)
            except Exception:
                return  # fail silently

        url = (
            f"https://www.googleapis.com/youtube/v3/videos"
            f"?id={video_id}&key={api_key}"
            f"&part=snippet,statistics,contentDetails"
            f"&fields=items(snippet(title,channelTitle,publishedAt,description,liveBroadcastContent),contentDetails(duration),statistics(viewCount,likeCount))"
        )

        duration_pattern = re.compile(r'PT(?:(\d+)H)?(?:(\d+)M)?(?:(\d+)S)?')

        def format_count(n):
            if not n:
                return '0'
            n = int(n)
            if n >= 1_000_000:
                return f"{n/1e6:.1f}M"
            elif n >= 1_000:
                return f"{n/1e3:.0f}K"
            else:
                return str(n)

        def format_date(iso_date):
            try:
                dt = datetime.fromisoformat(iso_date.replace('Z', '+00:00'))
                now = datetime.now(timezone.utc)
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                diff = (now - dt).total_seconds()
                if diff < 0:
                    diff = 0
                if diff < 60:
                    return f"{int(diff)}s ago"
                if diff < 3600:
                    return f"{int(diff // 60)}m ago"
                if diff < 86400:
                    return f"{int(diff // 3600)}h ago"
                return dt.strftime("%b %d, %Y")
            except:
                return iso_date[:10]

        try:
            with urllib.request.urlopen(url) as response:
                data = json.loads(response.read().decode('utf-8', errors='ignore'))

            items = data.get('items')
            if items:
                snippet = items[0]['snippet']
                content_details = items[0].get('contentDetails', {})
                stats = items[0].get('statistics', {})
                title = snippet['title']
                title = " | ".join(title.split('\n'))
                channel = snippet['channelTitle']
                live_status = snippet.get('liveBroadcastContent', 'none')
                duration = content_details.get('duration')
                published_at = snippet.get('publishedAt', '')

                if live_status == 'live':
                    converted_duration = "\02\x03\x30\x34LIVE\x03\x30\x31\x02"
                elif live_status == 'upcoming':
                    converted_duration = "\02\x03\x30\x34UPCOMING\x03\x30\x31\x02"
                else:
                    if not duration or duration == 'P0D':
                        converted_duration = "00:00:00"
                    else:
                        match = duration_pattern.match(duration)
                        if match:
                            hours = int(match.group(1) or 0)
                            minutes = int(match.group(2) or 0)
                            seconds = int(match.group(3) or 0)
                            converted_duration = f"{hours:02}:{minutes:02}:{seconds:02}"
                        else:
                            converted_duration = "00:00:00"

                view_count = format_count(stats.get('viewCount'))
                like_count = format_count(stats.get('likeCount'))
                publish_date = format_date(published_at)

                c = "\x03"
                b = "\x02"
                o = "\x0f"
                left = "\u25d6"
                right = "\u25d7"
                play = "\u25b6"
                output  = f"{c}0,4 {play} {o} {c}1,15 {title} | {channel} {o}"
                output += f" {c}1,15[{converted_duration}]{o}"
                output += f" {c}1,15 {b}{view_count}{b} views {c} {c}1,15 {b}{like_count}{b} likes {o}"
                output += f" {c}1,15 {b}{publish_date}{b}{o}"
                print(output)

        except Exception as e:
            print(repr(e))
            traceback.print_exc()
