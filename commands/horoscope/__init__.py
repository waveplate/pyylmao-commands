import llm

import hashlib
import requests
from pyylmao.kv.backends.sqlite import kv_get, kv_set

class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'^\.horoscope\s?(\w*)$'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''

        userhost = f'{username}@{hostname}'
        hashed_userhost = hashlib.md5(userhost.encode()).hexdigest()
        sign = args[0].lower() if len(args) > 0 and args[0] else None
    
        if sign:
            # Set the user's sign in KV store
            kv_set(f"commands.horoscope.cache.{hashed_userhost}", sign)
        else:
            try:
                # Try to get the sign from KV store
                sign = kv_get(f"commands.horoscope.cache.{hashed_userhost}", default=None)
            except Exception:
                print("ummmm do i know u? whats ur sine")
                return

        url = f"https://api.api-ninjas.com/v1/horoscope?zodiac={sign}"
        response = requests.get(url)
    
        if response.status_code == 200:
            data = response.json()
            horoscope = data['horoscope']
        
            color_map = {
                'aries': '04',
                'taurus': '09',
                'gemini': '08',
                'cancer': '15',
                'leo': '53',
                'virgo': '41',
                'libra': '86',
                'scorpio': '14',
                'sagittarius': '06',
                'capricorn': '15',
                'aquarius': '19',
                'pisces': '46'
            }
            color = color_map.get(sign, '01')
        
            # IRC formatting: \x03color bold \x02text\x02 \x03 to reset
            colored_horoscope = f"\x03{color}\x02{horoscope}\x02\x03"
            print(colored_horoscope)
        else:
            print(f"Sorry, {nickname}, couldn't fetch the horoscope for {sign}.")

