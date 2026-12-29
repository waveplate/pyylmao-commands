import llm

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'rumble\.com\/([^\-]+?)\-'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''


        import requests
        import json
        import re

        def fetch_url_with_redirects(url):
            try:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/58.0.3029.110 Safari/537.36',
                }
                response = requests.get(url, headers=headers, allow_redirects=True)
                response.raise_for_status()  # Raise an exception for HTTP errors
                return response.text  # Return page content as a string
            except Exception as e:
                print(f"Error fetching {url}: {str(e)}")
                return None

        # Get the video ID from command-line arguments
        video_id = args[0]

        # Step 1: Fetch the HTML page and follow redirects
        page_url = f"https://rumble.com/{video_id}-video.html"

        try:
            # Fetch the page source
            page_source = fetch_url_with_redirects(page_url)

            # Step 2: Parse the page source to extract the embed ID
            embed_pattern = re.compile(r'rumble\.com\/embed\/(\w+?)\/')
            match = embed_pattern.search(page_source)

            if match:
                embed_id = match.group(1)
            else:
                raise ValueError("Embed ID not found")

            # Step 3: Use the extracted embed ID to make the API request
            api_url = f"https://rumble.com/embedJS/u3/?request=video&ver=2&v={embed_id}"

            # Fetch data from Rumble API
            response = fetch_url_with_redirects(api_url)
            data = json.loads(response)

            # Extract video information if available
            title = data.get('title', 'Unknown Title')
            channel = data['author'].get('name', 'Unknown Channel')
            duration_seconds = data.get('duration', 0)

            # Convert duration from seconds to H:M:S format
            hours = duration_seconds // 3600
            minutes = (duration_seconds % 3600) // 60
            seconds = duration_seconds % 60
            converted_duration = f"{hours:02}:{minutes:02}:{seconds:02}"

            c = "\x03"
            # Format and print the output
            print(f"{c}01,44 \u25b6 {c} {c}97,89 {title} | {channel} {c} {c}97,89[{converted_duration}]{c}")

        except Exception as e:
            print(str(e))
            pass

