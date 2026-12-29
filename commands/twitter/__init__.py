import html
import json
import os
import re
import time
from datetime import datetime
import llm
import requests
from jsonpath_ng import parse
from pyylmao.commands.img2irc import img2irc
from pyylmao.kv.backends.sqlite import KvContext

def _resolve_api_key():
    try:
        return llm.get_key('rapid')
    except Exception:
        pass
    return os.getenv('RAPID_API_KEY')


_RECENT_PARENT_WINDOW_SECONDS = 3600

def _tweet_created_epoch(created_at):
    if not created_at:
        return None
    dt = None
    if isinstance(created_at, datetime):
        dt = created_at
    else:
        txt = str(created_at).strip()
        for fmt in ('%a %b %d %H:%M:%S %z %Y', '%a %b %d %H:%M:%S %Y'):
            try:
                dt = datetime.strptime(txt, fmt)
                break
            except Exception:
                pass
        if dt is None:
            try:
                dt = datetime.fromisoformat(txt.replace('Z', '+00:00'))
            except Exception:
                return None
    try:
        if dt.tzinfo is None:
            from datetime import timezone
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None

def _recent_kv(kv=None):
    if kv is not None:
        return kv
    try:
        return KvContext('commands.twitter')
    except Exception:
        return None

def _kv_recent_entry(kv, tweet_id):
    if kv is None or not tweet_id:
        return {}
    try:
        res = kv.get(['recent_tweets', str(tweet_id)], default={})
        if not getattr(res, 'success', True):
            return {}
        val = res.expect(dict)
        return val if isinstance(val, dict) else {}
    except Exception:
        return {}

def _prune_recent_tweets(kv, now):
    return
    # Bounded state: drop entries whose tweet was sent >1h ago and not seen in >1h.
    # The direct parent timestamp is still checked as a fallback in
    # _suppress_recent_parent(), so pruning never changes that decision.
    try:
        res = kv.keys('recent_tweets')
        if not res.success:
            return
        for key in res.expect(list):
            entry = _kv_recent_entry(kv, key)
            created = entry.get('created_at_epoch')
            seen = entry.get('last_seen_at')
            try:
                if created is not None and seen is not None and float(created) < now - _RECENT_PARENT_WINDOW_SECONDS and float(seen) < now - _RECENT_PARENT_WINDOW_SECONDS:
                    kv.delete(['recent_tweets', str(key)])
            except Exception:
                pass
    except Exception:
        pass

def _record_recent_tweet(post, kv=None):
    """Persist a shown/fetched tweet in KV: commands.twitter.recent_tweets.<id>."""
    return  # disabled: KV write/prune on every tweet caused OOM/crash; suppression uses payload timestamps only
    kv = _recent_kv(kv)
    if kv is None or post is None:
        return
    pid = str(getattr(post, 'id_str', '') or getattr(post, 'id', '') or '')
    epoch = _tweet_created_epoch(getattr(post, 'created_at', ''))
    if not pid or epoch is None:
        return
    now = time.time()
    try:
        prev = _kv_recent_entry(kv, pid)
        kv.set(['recent_tweets', pid], {
            'created_at_epoch': epoch,
            'created_at': str(getattr(post, 'created_at', '') or ''),
            'first_seen_at': prev.get('first_seen_at', now),
            'last_seen_at': now,
        })
        _prune_recent_tweets(kv, now)
    except Exception:
        pass

def _suppress_recent_parent(post, kv=None):
    """True if post.reply_to was sent within the last hour.

    'Last hour' is checked both relative to the reply's own created_at
    (0 <= reply - parent <= 3600s) and relative to now (parent sent in the
    last hour at display time, allowing 300s clock skew). The parent's
    timestamp is taken from the fetched post, falling back to the KV entry
    recorded when that tweet was previously seen; both tweets are then
    (re)recorded in KV so later replies can be recognised.
    """
    parent = getattr(post, 'reply_to', None) if post else None
    if not parent:
        _record_recent_tweet(post, kv)
        return False
    kv = None
    kv_entry = {}
    parent_epoch = _tweet_created_epoch(getattr(parent, 'created_at', ''))
    if parent_epoch is None and kv_entry.get('created_at_epoch') is not None:
        try:
            parent_epoch = float(kv_entry['created_at_epoch'])
        except Exception:
            parent_epoch = None
    if parent_epoch is None:
        return False
    child_epoch = _tweet_created_epoch(getattr(post, 'created_at', ''))
    if child_epoch is not None and 0 <= child_epoch - parent_epoch <= _RECENT_PARENT_WINDOW_SECONDS:
        return True
    now = time.time()
    return -300 <= now - parent_epoch <= _RECENT_PARENT_WINDOW_SECONDS

class TwitterTool(llm.Toolbox):
    name = "Twitter Tweet Lookup"
    class_name = "TwitterTool"
    pattern = r'^http.+(?:twitter|x|xcancel|nitter|goyimx)\.(?:com|net)/.+?/status/(\d+)'
    trigger_on = 'pubmsg'
    match_field = 'text'
    regexes = [r'tweet', r'twitter', r'x\.com']

    class SocialUser:
        def __init__(self, name='', handle='', avatar_url=''):
            self.name = name or handle
            self.screen_name = handle or ''
            self.handle = handle or ''
            self.profile_image_url = avatar_url or ''
            self.avatar_url = avatar_url or ''

    class SocialPost:
        def __init__(self, *, platform='twitter', post_id=None, text='', created_at='', user=None, retweet_count=0, favorite_count=0, reply_count=0, quote_count=0, poll=None, reply_to=None, quoted=None, media=None, raw=None, reply_to_id=None):
            self.platform = platform
            self.id = post_id
            self.id_str = str(post_id) if post_id is not None else ''
            self.text = text or ''
            self.full_text = self.text
            self.created_at = created_at or ''
            self.user = user or TwitterTool.SocialUser()
            self.retweet_count = retweet_count or 0
            self.favorite_count = favorite_count or 0
            self.reply_count = reply_count or 0
            self.quote_count = quote_count or 0
            self.poll = poll
            self.reply_to = reply_to
            self.reply_to_id = str(reply_to_id) if reply_to_id else None
            self.quoted = quoted
            self.media = media or []
            self.raw = raw
        @property
        def reply_to_tweet(self):
            return self.reply_to
        @reply_to_tweet.setter
        def reply_to_tweet(self, value):
            self.reply_to = value
        @property
        def quoted_tweet(self):
            return self.quoted
        @quoted_tweet.setter
        def quoted_tweet(self, value):
            self.quoted = value

    class SocialPostRenderer:
        @staticmethod
        def wrap_text(input_text, line_length):
            paragraphs = str(input_text or '').split('\n')
            result = []
            line_length = max(1, int(line_length or 1))
            for paragraph in paragraphs:
                words = paragraph.split(' ')
                line = ''
                for word in words:
                    if not line:
                        line = word
                    elif len(line) + len(word) + 1 <= line_length:
                        line += ' ' + word
                    else:
                        result.append(line)
                        line = word
                result.append(line)
            return '\n'.join(result)
        @staticmethod
        def pfp_config(config):
            ansi = config.get('ansi', {})
            return ansi.get('pfp', ansi)
        @staticmethod
        def media_config(config):
            ansi = config.get('ansi', {})
            return ansi.get('media', ansi)
        @staticmethod
        def append_multiline_strings(str1, str2, padding, config, indent=0):
            lines1 = str1.split('\n')
            lines2 = str2.split('\n')
            max_length = max(len(lines1), len(lines2))
            ansi_width = TwitterTool.SocialPostRenderer.pfp_config(config).get('width', config.get('ansi', {}).get('width', 0))
            result = []
            for i in range(max_length):
                line1 = lines1[i] if i < len(lines1) else ''
                line2 = lines2[i] if i < len(lines2) else ''
                line1padding = max(0, ansi_width + indent - len(line1))
                result.append(line1 + ' ' * line1padding + ' ' * padding + line2)
            return '\n'.join(result).strip()
        @staticmethod
        def print_multiline_message(message):
            for line in str(message).split('\n'):
                print(f'\x0f{line}')
        @classmethod
        def format_date(cls, created_at):
            if not created_at:
                return ''
            if isinstance(created_at, datetime):
                return created_at.strftime('%b %d %Y')
            for fmt in ('%a %b %d %H:%M:%S %z %Y',):
                try:
                    return datetime.strptime(str(created_at), fmt).strftime('%b %d %Y')
                except Exception:
                    pass
            try:
                return datetime.fromisoformat(str(created_at).rstrip('Z')).strftime('%b %d %Y')
            except Exception:
                return ''
        @classmethod
        def draw_post(cls, post, config, indent=0):
            try:
                text = getattr(post, 'full_text', getattr(post, 'text', ''))
                tweet_text = text if len(text) <= config['maxTweetLength'] else text[:config['maxTweetLength']] + '...'
                tweet_text = html.unescape(tweet_text)
                user = getattr(post, 'user', TwitterTool.SocialUser())
                name = getattr(user, 'name', '') or getattr(user, 'display_name', '') or getattr(user, 'handle', '')
                handle = getattr(user, 'screen_name', '') or getattr(user, 'handle', '')
                avatar_url = (getattr(user, 'profile_image_url', '') or getattr(user, 'avatar_url', '') or getattr(user, 'avatar', ''))
                twit_date = cls.format_date(getattr(post, 'created_at', ''))
                stats = []
                if hasattr(post, 'reply_count'):
                    stats.append(('replies', f"{config['symbols']['replies']} {getattr(post, 'reply_count', 0)}"))
                stats.append(('retweets', f"{config['symbols']['retweets']} {getattr(post, 'retweet_count', 0)}"))
                stats.append(('likes', f"{config['symbols']['likes']} {getattr(post, 'favorite_count', 0)}"))
                stats_str = ' '.join(f"\x03{config['colors'][key]}{value}\x03" for key, value in stats)
                header = (f"\x03{config['colors']['name']}\x1f\x02{name}\x02\x1f " f"\x03{config['colors']['user']}@{handle} " f"\x03{config['colors']['date']}{twit_date}\n")
                wrapped = cls.wrap_text(tweet_text, config['wrapLen'] - indent)
                if config['colors']['text']:
                    wrapped = '\n'.join(f"\x03{config['colors']['text']}{line}\x03" for line in wrapped.split('\n'))
                poll_block = cls.draw_poll(getattr(post, 'poll', None), config)
                text_block = header + wrapped + poll_block
                has_pfp = bool(config['twitPic'] and avatar_url)
                pfp_width = cls.pfp_config(config).get('width', config.get('ansi', {}).get('width', 0))
                content_indent = indent + pfp_width + 1 if has_pfp else indent
                if has_pfp:
                    ansi = img2irc(avatar_url, **cls.pfp_config(config))
                    ansi_lines = ansi.split('\n')
                    ansi_height = len(ansi_lines)
                    indented_ansi = '\n'.join('⠀' * indent + line for line in ansi_lines)
                    num_lines = len(text_block.split('\n'))
                    if num_lines < ansi_height:
                        text_block += '\n' * (ansi_height - num_lines)
                    message = cls.append_multiline_strings(indented_ansi, text_block, 1, config, indent)
                else:
                    message_lines = text_block.split('\n')
                    message = '\n'.join('⠀' * indent + line for line in message_lines)
                cls.print_multiline_message(message)
                media_list = getattr(post, 'media', []) or []
                if media_list:
                    first_url = media_list[0]
                    try:
                        pic = img2irc(first_url, **cls.media_config(config))
                        if content_indent:
                            pic = '\n'.join('⠀' * content_indent + line for line in pic.split('\n'))
                        print(f'\x0f{"⠀" * content_indent}')
                        cls.print_multiline_message(pic)
                    except Exception as e:
                        pass
                        print(f'\x0f{"⠀" * content_indent}{first_url}')
                    if len(media_list) > 1:
                        print(f'\x0f{"⠀" * content_indent}+{len(media_list)-1} images omitted')
                if stats_str:
                    print(f'\x0f{"⠀" * content_indent}{stats_str}')
            except Exception as e:
                pass
        @classmethod
        def draw_poll(cls, poll, config):
            if not poll:
                return ''
            choices = poll.get('choices', [])
            total_votes = poll.get('total_votes', 0)
            max_label_len = max((len(c['label']) for c in choices), default=0)
            bar_max_width = 15
            poll_lines = []
            for c in choices:
                percent = c['percent']
                filled_chars = int(round((percent / 100.0) * bar_max_width))
                filled_chars = max(0, min(bar_max_width, filled_chars))
                empty_chars = bar_max_width - filled_chars
                color_code = 40 + (c['index'] - 1)
                if color_code > 51:
                    color_code = 40 + (color_code - 40) % 12
                bar_str = f"[\x03{color_code}{'█' * filled_chars}\x0314{'░' * empty_chars}\x03]"
                label_padded = c['label'].ljust(max_label_len)
                poll_lines.append(f"\x02{label_padded}\x02 {bar_str} \x02{percent:.1f}%\x02 ({c['count']})")
            poll_lines.append(f"\x03{config['colors'].get('date', '14')}Total votes: {total_votes}\x03")
            return '\n' + '\n'.join(poll_lines)
        drawTweet = draw_post

    class TweetService:
        def __init__(self, config, *, nickname='', hostname=''):
            self.config = config
            self.api_key = _resolve_api_key()
            self.nickname = nickname
            self.hostname = hostname
            self.renderer = TwitterTool.SocialPostRenderer
        @staticmethod
        def jp_first(expr, data, default=None):
            matches = [m.value for m in parse(expr).find(data or {})]
            return matches[0] if matches else default
        @staticmethod
        def jp_all(expr, data):
            return [m.value for m in parse(expr).find(data or {})]
        @staticmethod
        def own_legacy(result_node):
            if not isinstance(result_node, dict):
                return {}
            tweet = result_node.get('tweet') or result_node
            return tweet.get('legacy') or tweet
        @staticmethod
        def extract_media_urls(result_node):
            urls = []
            seen = set()
            for block_name in ('extended_entities', 'entities'):
                block = result_node.get(block_name, {}) if isinstance(result_node, dict) else {}
                for item in block.get('media') or []:
                    if not isinstance(item, dict):
                        continue
                    media_type = item.get('type')
                    url = item.get('media_url_https') or item.get('media_url')
                    if media_type != 'photo':
                        url = None
                    media_info = item.get('media_results', {}).get('result', {}).get('media_info') or {}
                    url = (url or media_info.get('original_img_url') or (media_info.get('preview_image') or {}).get('original_img_url'))
                    if url and url not in seen:
                        seen.add(url)
                        urls.append(url)
            return urls
        def extract_post(self, result_node):
            if not result_node:
                return None
            try:
                tweet = result_node.get('tweet') or result_node
                legacy = self.own_legacy(result_node)
                note = tweet.get('note_tweet') or legacy.get('note_tweet') or {}
                note_text = self.jp_first('$..text', note)
                text = note_text or legacy.get('full_text', '')
                created_at = legacy.get('created_at', '')
                favorite_count = legacy.get('favorite_count', 0)
                quote_count = legacy.get('quote_count', 0)
                reply_count = legacy.get('reply_count', 0)
                retweet_count = legacy.get('retweet_count', 0)
                post_id = legacy.get('id_str') or tweet.get('rest_id')
                reply_to_id = (legacy.get('in_reply_to_status_id_str') or legacy.get('in_reply_to_status_id') or legacy.get('in_reply_to_tweet_id') or tweet.get('in_reply_to_status_id_str') or tweet.get('in_reply_to_tweet_id') or (tweet.get('reply_to_results') or {}).get('rest_id') or (legacy.get('reply_to_results') or {}).get('rest_id'))
                user_res = result_node.get('user') or self.jp_first('$.core.user_results.result', tweet, {})
                user_core = user_res.get('core') or {}
                user_legacy = user_res.get('legacy') or {}
                screen_name = user_core.get('screen_name') or user_legacy.get('screen_name') or user_res.get('screen_name', '')
                name = user_core.get('name') or user_legacy.get('name') or user_res.get('name') or screen_name
                profile_img = (((user_res.get('avatar') or {}).get('image_url')) or user_legacy.get('profile_image_url_https') or user_res.get('profile_image_url_https', ''))
                media = self.extract_media_urls(legacy)
                user = TwitterTool.SocialUser(name=name, handle=screen_name, avatar_url=profile_img)
                return TwitterTool.SocialPost(platform='twitter', post_id=post_id, text=text, created_at=created_at, user=user, retweet_count=retweet_count, favorite_count=favorite_count, reply_count=reply_count, quote_count=quote_count, media=media, raw=result_node, reply_to_id=reply_to_id)
            except Exception:
                return None
        @staticmethod
        def _reply_id_from(legacy):
            if not isinstance(legacy, dict):
                return None
            return legacy.get('in_reply_to_status_id_str') or legacy.get('in_reply_to_status_id') or legacy.get('in_reply_to_tweet_id') or (legacy.get('reply_to_results') or {}).get('rest_id')
        def get_tweet_ctx(self, tweet_id, tweet_json):
            want = str(tweet_id) if tweet_id else ''
            tweet = (tweet_json or {}).get('tweet') or {}
            legacy = self.own_legacy(tweet)
            if want and want in (str(tweet.get('rest_id') or ''), str(legacy.get('id_str') or '')):
                return tweet_json, self._reply_id_from(legacy) or self._reply_id_from(tweet)
            for match in parse('$..tweet_results.result').find(tweet_json or {}):
                res = match.value
                if not isinstance(res, dict):
                    continue
                rest_id = str(res.get('rest_id') or '')
                leg = self.own_legacy(res)
                leg_id = str(leg.get('id_str') or '')
                if want and want in (rest_id, leg_id):
                    return res, self._reply_id_from(leg)
            for match in parse('$..id_str').find(tweet_json or {}):
                if want and str(match.value) == want:
                    ctx = match.context.value if hasattr(match.context, 'value') else {}
                    replying_to_id = self._reply_id_from(ctx) if isinstance(ctx, dict) else None
                    node = match.context
                    for _ in range(8):
                        try:
                            node = node.context
                        except Exception:
                            break
                        v = getattr(node, 'value', None)
                        if isinstance(v, dict) and 'tweet_results' in v:
                            return v.get('tweet_results', {}).get('result', v), replying_to_id
                        if isinstance(v, dict) and str(v.get('rest_id') or '') == want:
                            return v, replying_to_id
                    return ctx, replying_to_id
            return None, None
        def resolve_reply_post(self, reply_id, tweet_json, tweet_result=None):
            # 1) Embedded parent (in_reply_to_status_result and similar), like quoted_status_result.
            for expr in ('$..in_reply_to_status_result.result', '$..in_reply_to_result.result', '$..reply_to_result.result'):
                for source in (tweet_result, tweet_json):
                    if not source:
                        continue
                    r = self.jp_first(expr, source)
                    if r:
                        p = self.extract_post(r)
                        if p and (not reply_id or str(p.id_str) == str(reply_id)):
                            return p
            if not reply_id:
                return None
            reply_id = str(reply_id)
            # 2) Parent elsewhere in the same payload.
            r, _ = self.get_tweet_ctx(reply_id, tweet_json)
            if r:
                p = self.extract_post(r)
                if p:
                    return p
            # 3) API no longer embeds the parent in the child's payload: fetch it by id.
            fetched = self.fetch_tweet_json(reply_id)
            if fetched:
                r, _ = self.get_tweet_ctx(reply_id, fetched)
                if r:
                    return self.extract_post(r)
            return None
        def extract_poll(self, tweet_result):
            card = tweet_result.get('card') or tweet_result.get('tweet', {}).get('card')
            if not card:
                return None
            binding_values = self.jp_all('$..binding_values[*]', card)
            if not binding_values:
                return None
            binding_dict = {}
            for item in binding_values:
                key = item.get('key')
                value = item.get('value', {})
                val = (value.get('string_value') or value.get('boolean_value') or value.get('integer_value'))
                if key:
                    binding_dict[key] = val
            choices = []
            for i in range(1, 10):
                label_key = f'choice{i}_label'
                count_key = f'choice{i}_count'
                if label_key not in binding_dict:
                    continue
                try:
                    count = int(binding_dict.get(count_key, '0'))
                except (ValueError, TypeError):
                    count = 0
                choices.append({'index': i, 'label': binding_dict[label_key], 'count': count})
            if not choices:
                return None
            total_votes = sum(c['count'] for c in choices)
            for choice in choices:
                choice['percent'] = (choice['count'] / total_votes * 100.0) if total_votes > 0 else 0.0
            return {'choices': choices, 'total_votes': total_votes, 'counts_are_final': binding_dict.get('counts_are_final', False)}
        def fetch_tweet_json(self, tweet_id):
            for attempt in range(4):
                try:
                    response = requests.get(f'https://twitter241.p.rapidapi.com/tweet?pid={tweet_id}', headers={'x-rapidapi-host': 'twitter241.p.rapidapi.com', 'x-rapidapi-key': self.api_key}, timeout=10)
                    if response.status_code == 429 and attempt < 3:
                        try:
                            wait = int(response.headers.get('Retry-After') or 0)
                        except Exception:
                            wait = 0
                        time.sleep(min(max(wait, 3 * (attempt + 1)), 20))
                        continue
                    response.raise_for_status()
                    return response.json()
                except requests.exceptions.Timeout:
                    pass
                    if attempt < 3:
                        time.sleep(2 * (attempt + 1))
                        continue
                except requests.exceptions.RequestException as e:
                    status = getattr(getattr(e, 'response', None), 'status_code', 'unknown')
                    pass
                    if status == 429 and attempt < 3:
                        time.sleep(3 * (attempt + 1))
                        continue
                except Exception as e:
                    pass
                return None
            return None
        def fetch_reply_to_id_v2(self, tweet_id):
            # /tweet strips in_reply_to_*; /tweet-v2 exposes result.reply_to_results.rest_id
            for attempt in range(2):
                try:
                    if attempt:
                        time.sleep(2)
                    else:
                        time.sleep(1.2)
                    resp = requests.get('https://twitter241.p.rapidapi.com/tweet-v2', headers={'x-rapidapi-host': 'twitter241.p.rapidapi.com', 'x-rapidapi-key': self.api_key}, params={'pid': tweet_id}, timeout=10)
                    if resp.status_code == 429 and attempt == 0:
                        continue
                    resp.raise_for_status()
                    data = resp.json()
                    for m in parse('$..reply_to_results.rest_id').find(data or {}):
                        if m.value:
                            return str(m.value)
                    return None
                except Exception as e:
                    if attempt == 0:
                        continue
                    pass
                    return None
            return None
        def getTweetData(self, tweet_id):
            tweet_json = self.fetch_tweet_json(tweet_id)
            if not tweet_json:
                return None
            try:
                with open('xdata.json', 'w') as f:
                    json.dump(tweet_json, f)
                tweet_result, replying_to_id = self.get_tweet_ctx(tweet_id, tweet_json)
                if not tweet_result:
                    pass
                    return None
                post = self.extract_post(tweet_result)
                if not post:
                    pass
                    return None
                post.reply_to = self.resolve_reply_post(replying_to_id or getattr(post, 'reply_to_id', None), tweet_json, tweet_result)
                if not post.reply_to:
                    _vid = self.fetch_reply_to_id_v2(tweet_id)
                    if _vid:
                        post.reply_to = self.resolve_reply_post(_vid, tweet_json, tweet_result)
                quoted_result = self.jp_first('$..quoted_status_result.result', tweet_result)
                post.quoted = self.extract_post(quoted_result) if quoted_result else None
                post.poll = self.extract_poll(tweet_result)
                return post
            except Exception as e:
                pass
                return None
        def drawTweet(self, post, indent=0):
            return self.renderer.drawTweet(post, self.config, indent=indent)
        def drawThread(self, post):
            pfp_cfg = self.renderer.pfp_config(self.config)
            pic_width = pfp_cfg.get('width', self.config.get('ansi', {}).get('width', 0))
            sep = '\x0314' + '─' * max(0, (self.config['wrapLen']))
            indented_sep = '⠀' * pic_width + sep
            if post.reply_to and not _suppress_recent_parent(post):
                self.drawTweet(post.reply_to)
                self.renderer.print_multiline_message(indented_sep)
                self.drawTweet(post, indent=pic_width)
            else:
                # No parent, or parent sent within the last hour (KV-tracked
                # in commands.twitter.recent_tweets): show the reply only.
                _record_recent_tweet(post)
                self.drawTweet(post)
            if post.quoted:
                self.renderer.print_multiline_message(indented_sep)
                self.drawTweet(post.quoted, indent=pic_width)

    def __init__(self, event=None, args=None):
        super().__init__()
        self.event = event
        self.args = args or []
        self.api_key = _resolve_api_key()
    def _onload(self):
        if not self.api_key:
            pass
            return
        nickname = self.event.nickname if self.event else ''
        hostname = self.event.hostname if self.event else ''
        kv = KvContext('commands.twitter')
        res = kv.get('.')
        if not res.success:
            pass
            return
        config = res.expect()
        if isinstance(config, dict):
            config.pop('recent_tweets', None)
        if not self.args:
            pass
            return
        tweet_id = self.args[0]
        service = self.TweetService(config, nickname=nickname, hostname=hostname)
        tweet = None
        for attempt in range(1, 4):
            tweet = service.getTweetData(tweet_id)
            if tweet:
                break
            time.sleep(1)
        if not tweet:
            pass
            return
        service.drawThread(tweet)
    @staticmethod
    def _format_post_text(post) -> str:
        if not post:
            return ''
        user = getattr(post, 'user', None)
        name = getattr(user, 'name', '') if user else ''
        handle = getattr(user, 'screen_name', '') or getattr(user, 'handle', '') if user else ''
        date = TwitterTool.SocialPostRenderer.format_date(getattr(post, 'created_at', ''))
        text = html.unescape(getattr(post, 'full_text', getattr(post, 'text', '')) or '')
        pid = getattr(post, 'id_str', '') or str(getattr(post, 'id', ''))
        lines = [f"Tweet id: {pid}", f"Author: {name} (@{handle})", f"Date: {date}", f"Likes: {getattr(post, 'favorite_count', 0)} | Retweets: {getattr(post, 'retweet_count', 0)} | Replies: {getattr(post, 'reply_count', 0)} | Quotes: {getattr(post, 'quote_count', 0)}", f"Text: {text}"]
        media = getattr(post, 'media', []) or []
        if media:
            lines.append("Media: " + ", ".join(media))
        poll = getattr(post, 'poll', None)
        if poll:
            lines.append(f"Poll (total votes: {poll.get('total_votes', 0)}):")
            for c in poll.get('choices', []):
                lines.append(f"  - {c.get('label')}: {c.get('count')} ({c.get('percent', 0.0):.1f}%)")
        return "\n".join(lines)
    @classmethod
    def _format_thread_text(cls, post) -> str:
        parts = []
        _record_recent_tweet(post)
        if getattr(post, 'reply_to', None) and not _suppress_recent_parent(post):
            parts.append("[In reply to]\n" + cls._format_post_text(post.reply_to))
        parts.append("[Main tweet]\n" + cls._format_post_text(post))
        if getattr(post, 'quoted', None):
            parts.append("[Quoted tweet]\n" + cls._format_post_text(post.quoted))
        return "\n\n---\n\n".join(parts)
    @staticmethod
    def _normalize_tweet_id(tweet_id: str) -> str:
        s = (tweet_id or '').strip()
        if not s:
            return ''
        m = re.search(r'/status/(\d+)', s)
        if m:
            return m.group(1)
        m = re.search(r'(\d{5,25})', s)
        if m:
            return m.group(1)
        return s
    def get_tweet(self, tweet_id: str) -> str:
        """
        Fetch a tweet by its numeric id and return its contents as plain text.
        Use this when the user asks about a tweet, provides a twitter/x URL, or provides a tweet id.
        Args:
            tweet_id: Numeric tweet id, or a full twitter/x/xcancel/nitter status URL containing /status/<id>.
        """
        tid = self._normalize_tweet_id(tweet_id)
        if not tid or not tid.isdigit():
            return f"Error: invalid tweet id '{tweet_id}'. Provide a numeric id like 1234567890 or a URL like https://x.com/user/status/1234567890."
        api_key = _resolve_api_key()
        if not api_key:
            return "Error: rapidapi API key not set."
        url = f'https://twitter241.p.rapidapi.com/tweet?pid={tid}'
        headers = {'x-rapidapi-host': 'twitter241.p.rapidapi.com', 'x-rapidapi-key': api_key}
        try:
            resp = requests.get(url, headers=headers, timeout=15)
            resp.raise_for_status()
            tweet_json = resp.json()
        except requests.exceptions.Timeout:
            return f"Error: request timed out fetching tweet {tid}."
        except requests.exceptions.RequestException as e:
            status = getattr(getattr(e, 'response', None), 'status_code', 'unknown')
            return f"Error: HTTP {status} fetching tweet {tid}: {e}"
        except Exception as e:
            return f"Error: failed to fetch tweet {tid}: {type(e).__name__}: {e}"
        try:
            svc = self.TweetService(config={})
            tweet_result, replying_to_id = svc.get_tweet_ctx(tid, tweet_json)
            if not tweet_result:
                return f"Error: could not find tweet {tid} in API response."
            post = svc.extract_post(tweet_result)
            if not post:
                return f"Error: could not parse tweet {tid}."
            post.reply_to = svc.resolve_reply_post(replying_to_id or getattr(post, 'reply_to_id', None), tweet_json, tweet_result)
            if not post.reply_to:
                _vid = svc.fetch_reply_to_id_v2(tid)
                if _vid:
                    post.reply_to = svc.resolve_reply_post(_vid, tweet_json, tweet_result)
            quoted_result = svc.jp_first('$..quoted_status_result.result', tweet_result)
            if quoted_result:
                post.quoted = svc.extract_post(quoted_result)
            post.poll = svc.extract_poll(tweet_result)
            return self._format_thread_text(post)
        except Exception as e:
            return f"Error: failed to process tweet {tid}: {type(e).__name__}: {e}"

@llm.hookimpl
def register_tools(register):
    tools = TwitterTool()
    register(tools.get_tweet, "get_tweet")
