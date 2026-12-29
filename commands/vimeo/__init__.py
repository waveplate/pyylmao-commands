import llm

import urllib.request
import json

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'(?:vimeo\.com|player\.vimeo\.com)/(?:video/)?(\d+)'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        video_id = args[0]
        oembed_url = f"https://vimeo.com/api/oembed.json?url=https://vimeo.com/{video_id}"
    
        try:
            with urllib.request.urlopen(oembed_url) as response:
                data = json.loads(response.read().decode())
        
            title = data['title']
            channel = data['author_name']
            duration_secs = data.get('duration', 0)
        
            if duration_secs == 0:
                converted_duration = "\02\x03\x30\x34LIVE\x03\x30\x31\x02"
            else:
                hours = duration_secs // 3600
                minutes = (duration_secs % 3600) // 60
                seconds = duration_secs % 60
                converted_duration = f"{hours:02}:{minutes:02}:{seconds:02}"
        
            c = "\x03"
            print(f"{c}00,04 \u25b6 {c} {c}1,15 {title} | {channel} {c} {c}1,15[{converted_duration}]{c}")
    
        except Exception as e:
            print(str(e))
