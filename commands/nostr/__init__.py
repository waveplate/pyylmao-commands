import asyncio
import concurrent.futures
import json
import re
from datetime import datetime, timezone

import llm
import websockets
from bech32 import bech32_decode, convertbits
from pyylmao.kv.backends.sqlite import KvContext

from pyylmao.commands.twitter import TwitterTool

FALLBACK_RELAYS = [
    'wss://relay.damus.io',
    'wss://primal.relay.nostr.band',
    'wss://nos.lol',
    'wss://relay.nostr.band',
    'wss://nostr.wine',
]
REF_RE = re.compile(r'(nevent1[a-zA-Z0-9]+|note1[a-zA-Z0-9]+)')


def decode_ref(bech):
    """Return (event_id_hex, relay_hints). Parses all TLV entries."""
    bech = (bech or '').strip()
    if bech.startswith('nostr:'):
        bech = bech[6:]
    m = REF_RE.search(bech)
    if m:
        bech = m.group(1)
    hrp, data = bech32_decode(bech)
    if not hrp or hrp not in ('nevent', 'note'):
        raise ValueError('Unsupported Nostr reference type')
    decoded = bytes(convertbits(data, 5, 8, False))
    if hrp == 'note':
        return decoded.hex(), []
    event_id, relays = None, []
    i = 0
    while i + 2 <= len(decoded):
        t, l = decoded[i], decoded[i + 1]
        v = decoded[i + 2:i + 2 + l]
        if len(v) < l:
            break
        if t == 0:
            event_id = v.hex()
        elif t == 2:  # relay hint
            try:
                r = v.decode('utf-8').strip()
            except Exception:
                r = ''
            if r:
                if not r.startswith(('ws://', 'wss://')):
                    r = 'wss://' + r.lstrip('/')
                relays.append(r)
        i += 2 + l
    if not event_id:
        raise ValueError('Could not extract event id from nevent')
    return event_id, relays


def decode_nevent(bech):
    return decode_ref(bech)[0]


async def fetch_event(ws, filters, sub_id):
    await ws.send(json.dumps(['REQ', sub_id, filters]))
    while True:
        msg = await ws.recv()
        data = json.loads(msg)
        if not isinstance(data, list) or not data:
            continue
        if data[0] == 'EVENT' and len(data) > 2 and data[1] == sub_id:
            try:
                await ws.send(json.dumps(['CLOSE', sub_id]))
            except Exception:
                pass
            return data[2]
        if data[0] == 'EOSE' and len(data) > 1 and data[1] == sub_id:
            try:
                await ws.send(json.dumps(['CLOSE', sub_id]))
            except Exception:
                pass
            return None


def _run_coro_sync(coro):
    try:
        asyncio.get_running_loop()
        running = True
    except RuntimeError:
        running = False
    if not running:
        return asyncio.run(coro)
    def _runner():
        return asyncio.run(coro)
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
        return ex.submit(_runner).result(timeout=50)


def nostr_created_at_to_iso(created_at):
    try:
        return datetime.fromtimestamp(int(created_at), tz=timezone.utc).isoformat()
    except Exception:
        return ''


def nostr_tags_by_name(post, name):
    return [t for t in post.get('tags', []) if isinstance(t, list) and t and t[0] == name]


def extract_media_urls(post):
    urls, seen = [], set()
    for tag in nostr_tags_by_name(post, 'imeta'):
        for item in tag[1:]:
            if isinstance(item, str) and item.startswith('url '):
                u = item[4:].strip()
                if u and u not in seen:
                    seen.add(u); urls.append(u)
    return urls


def fetch_post_and_profile(event_ref):
    event_id, hints = decode_ref(event_ref)
    relays = list(dict.fromkeys([*hints, *FALLBACK_RELAYS]))

    async def try_relay(relay):
        async with websockets.connect(relay, open_timeout=5, close_timeout=5) as ws:
            post = await asyncio.wait_for(fetch_event(ws, {'ids': [event_id]}, 'post_fetch'), timeout=8)
            if not post:
                return None, {}
            profile_data = {}
            try:
                profile = await asyncio.wait_for(
                    fetch_event(ws, {'authors': [post.get('pubkey')], 'kinds': [0], 'limit': 1}, 'profile_fetch'),
                    timeout=8)
                if profile:
                    profile_data = json.loads(profile.get('content', '{}'))
            except Exception:
                pass
            return post, profile_data

    async def fetch_data():
        last_err = None
        for relay in relays:
            try:
                post, profile_data = await try_relay(relay)
                if post:
                    return post, profile_data
            except Exception as e:
                last_err = e
                continue
        if last_err:
            raise RuntimeError(last_err)
        return None, {}

    return event_id, _run_coro_sync(fetch_data())


def format_post_text(post, profile_data, event_id=''):
    content = (post.get('content') or '').strip() or '(no text)'
    display_name = profile_data.get('display_name') or profile_data.get('name') or 'Unknown User'
    username = profile_data.get('name') or (post.get('pubkey', '')[:12]) or 'unknown'
    media = extract_media_urls(post)
    lines = [
        f"Author: {display_name} (@{username})",
        f"Created: {nostr_created_at_to_iso(post.get('created_at'))}",
        f"Event ID: {post.get('id') or event_id}",
        f"Pubkey: {post.get('pubkey', '')}",
        "", content,
    ]
    if media:
        lines += ["", "Media:", *media]
    return '\n'.join(lines)


class NostrTool(llm.Toolbox):
    name = "Nostr Viewer"
    pattern = r'^(?:https?://(?:www\.)?(?:njump\.me|primal\.net)/|nostr:)?(nevent1[a-zA-Z0-9]+|note1[a-zA-Z0-9]+)'
    trigger_on = "pubmsg"
    match_field = "text"
    regexes = [r'nostr', r'nevent', r'note1', r'njump', r'view.*post', r'fetch.*post']

    def __init__(self, event=None, args=None):
        super().__init__()
        self.event = event
        self.args = args or []

    def _onload(self):
        if not self.args or not (self.args[0] or '').strip():
            return
        try:
            event_id, (post, profile_data) = fetch_post_and_profile(self.args[0])
        except ValueError as e:
            print(f'❌ nostr error: bad link: {e}')
            return
        except Exception as e:
            print(f'❌ nostr error: {type(e).__name__}: {e}')
            return
        if not post:
            print('❌ nostr: not found on any relay.')
            return
        content = post.get('content', '').strip() or '(no text)'
        display_name = profile_data.get('display_name') or profile_data.get('name') or 'Unknown User'
        username = profile_data.get('name') or post.get('pubkey', '')[:12] or 'unknown'
        res = KvContext('commands.nostr').get('.')
        if not res.success:
            print(format_post_text(post, profile_data, event_id))
            return
        config = res.expect()
        nostr_post = TwitterTool.SocialPost(
            platform='nostr', post_id=post.get('id'), text=content,
            created_at=nostr_created_at_to_iso(post.get('created_at')),
            user=TwitterTool.SocialUser(name=display_name, handle=username, avatar_url=profile_data.get('picture') or ''),
            retweet_count=0, favorite_count=0, reply_count=0,
            media=extract_media_urls(post), raw=post)
        TwitterTool.SocialPostRenderer.draw_post(nostr_post, config)

    def view_nostr_post(self, event_ref: str) -> str:
        """Fetch and view a Nostr post by its nevent or note reference.

        Use this when the user asks to view, fetch, or look up a Nostr post.
        Args:
            event_ref: nevent1..., note1..., nostr:nevent1..., or a njump/primal URL containing one.
        """
        event_ref = (event_ref or '').strip()
        if not event_ref:
            return "Error: event_ref cannot be empty. Provide a nevent1... or note1... reference."
        try:
            event_id, (post, profile_data) = fetch_post_and_profile(event_ref)
        except ValueError as e:
            return f"Error decoding Nostr reference: {e}"
        except Exception as e:
            return f"Error fetching Nostr event: {type(e).__name__}: {e}"
        if not post:
            return "No matching event found for that reference on any relay."
        return format_post_text(post, profile_data, event_id)


Command = NostrTool


@llm.hookimpl
def register_tools(register):
    register(NostrTool().view_nostr_post, "view_nostr_post")
