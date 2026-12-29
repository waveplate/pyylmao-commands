import llm

import re
import time
import requests
from bs4 import BeautifulSoup
from art import text2art
from urllib.parse import urlparse
from pyylmao.kv.backends.sqlite import KvContext

try:
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
except Exception:
    pass

try:
    from curl_cffi import requests as cffi_requests
    HAS_CFFI = True
except Exception:
    HAS_CFFI = False

kv = KvContext("commands.link_title")

RATE_LIMIT = 3
RATE_WINDOW = 10  # seconds
MAX_CONTENT_LENGTH = 50 * 1024 * 1024  # 50 MB
MAX_REDIRECTS = 15


CHROME_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
    "Accept-Language": "en-US,en;q=0.9",
    "Cache-Control": "max-age=0",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
    "sec-ch-ua": '"Not/A)Brand";v="8", "Chromium";v="126", "Google Chrome";v="126"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
}

CURL_HEADERS = {
    "User-Agent": "curl/8.12.1",
    "Accept": "*/*",
}

# simple curl headers are the default
DEFAULT_HEADERS = CURL_HEADERS

# None = plain curl (no impersonation), rest = chrome/safari fallback
IMPERSONATE_LIST = [None, "chrome126", "chrome124", "safari18_0"]


def _dprint(msg, debug):
    if debug:
        print(f"[debug] {msg}")


def _clean_url(url):
    url = url.rstrip(').,;!?\'"]>')
    url = url.replace("&amp;", "&")
    if url.startswith("//"):
        url = "https:" + url
    # normalize scheme case so Https:// / HTTP:// still fetch (debug flag is checked before this)
    if "://" in url:
        scheme, rest = url.split("://", 1)
        # only lower the scheme part, preserve rest case
        if scheme.lower() in ("http", "https", "ftp"):
            url = scheme.lower() + "://" + rest
    return url


def _check_head_cffi(url, debug=False):
    if not HAS_CFFI:
        _dprint(f"head: skip, no curl_cffi", debug)
        return None
    for imp in IMPERSONATE_LIST[:1]:
        try:
            kwargs = dict(timeout=6, headers=DEFAULT_HEADERS, allow_redirects=True, max_redirects=MAX_REDIRECTS, verify=False)
            if imp:
                kwargs["impersonate"] = imp
            r = cffi_requests.head(url, **kwargs)
            _dprint(f"head [{imp}] status={r.status_code} final={r.url} ct={r.headers.get('Content-Type','')} cl={r.headers.get('Content-Length','')}", debug)
            if r.status_code in (405, 403, 404, 501):
                return None
            r.raise_for_status()
            ct = r.headers.get("Content-Type", "").lower()
            cl = r.headers.get("Content-Length")
            valid = ("text/html", "text/plain", "application/xhtml+xml", "application/xml")
            if ct and not ct.startswith(valid):
                if ct.startswith(("image/", "video/", "audio/", "application/pdf", "application/octet-stream", "application/zip")):
                    _dprint(f"head: blocked by content-type {ct}", debug)
                    return False
            if cl:
                try:
                    if int(cl) > MAX_CONTENT_LENGTH:
                        _dprint(f"head: blocked by content-length {cl}", debug)
                        return False
                except ValueError:
                    pass
            return True
        except Exception as e:
            _dprint(f"head [{imp}] err={type(e).__name__}: {e}", debug)
            return None
    return None


def _fetch_with_cffi(url, debug=False):
    for imp in IMPERSONATE_LIST:
        try:
            sess_kwargs = dict(timeout=10, allow_redirects=True, max_redirects=MAX_REDIRECTS, verify=False)
            if imp:
                sess_kwargs["impersonate"] = imp
            sess = cffi_requests.Session(**sess_kwargs)
            sess.headers.update(DEFAULT_HEADERS)
            try:
                p = urlparse(url)
                sess.headers.update({"Referer": f"{p.scheme}://{p.netloc}/"})
            except Exception:
                pass
            # Session persists cookies across redirects automatically - Set-Cookie from 302 chain is resent
            r = sess.get(url, timeout=10, stream=True, verify=False, allow_redirects=True, max_redirects=MAX_REDIRECTS)
            _dprint(f"GET cffi [{imp}] status={r.status_code} final={r.url} ct={r.headers.get('Content-Type','')} cl={r.headers.get('Content-Length','')}", debug)
            r.raise_for_status()
            return r
        except Exception as e:
            _dprint(f"GET cffi [{imp}] err={type(e).__name__}: {e}", debug)
            continue
    return None


def _get_title_from_url(url, debug=False):
    orig = url
    url = _clean_url(url)
    _dprint(f"orig={orig}", debug)
    _dprint(f"clean_url={url} HAS_CFFI={HAS_CFFI}", debug)
    head_res = _check_head_cffi(url, debug=debug)
    _dprint(f"head_res={head_res}", debug)
#    if head_res is False:
#        return None
    r = None
    if HAS_CFFI:
        r = _fetch_with_cffi(url, debug=debug)
        if r is None:
            _dprint("cffi all impersonations failed, falling back to requests", debug)
        else:
            _dprint(f"cffi success final_url={getattr(r, 'url', url)}", debug)
    if r is None:
        try:
            sess = requests.Session()
            sess.max_redirects = MAX_REDIRECTS
            sess.headers.update(CURL_HEADERS)
            r = sess.get(url, timeout=8, stream=True, allow_redirects=True, verify=False)
            _dprint(f"GET requests+curl status={r.status_code} final={r.url} ct={r.headers.get('Content-Type','')} cl={r.headers.get('Content-Length','')}", debug)
            r.raise_for_status()
        except Exception as e:
            _dprint(f"GET requests+curl err={type(e).__name__}: {e}", debug)
            try:
                sess2 = requests.Session()
                sess2.max_redirects = MAX_REDIRECTS
                sess2.headers.update(CHROME_HEADERS)
                r = sess2.get(url, timeout=8, stream=True, allow_redirects=True, verify=False)
                _dprint(f"GET requests+chrome status={r.status_code} final={r.url} ct={r.headers.get('Content-Type','')} cl={r.headers.get('Content-Length','')}", debug)
                r.raise_for_status()
            except Exception as e2:
                _dprint(f"GET requests+chrome err={type(e2).__name__}: {e2}", debug)
                return None
    try:
        ct = r.headers.get("Content-Type", "").lower() if hasattr(r, "headers") else ""
        _dprint(f"final_url={getattr(r, 'url', url)} content-type={ct}", debug)
        if ct:
            if ct.startswith(("image/", "video/", "audio/", "application/pdf", "application/octet-stream", "application/zip", "application/gzip", "font/")):
                _dprint(f"blocked: non-html content-type {ct}", debug)
                try:
                    r.close()
                except Exception:
                    pass
                return None
            cl = r.headers.get("Content-Length")
            _dprint(f"content-length header={cl}", debug)
            if cl:
                try:
                    if int(cl) > MAX_CONTENT_LENGTH:
                        _dprint(f"blocked: too large {cl}", debug)
                        try:
                            r.close()
                        except Exception:
                            pass
                        return None
                except ValueError:
                    pass
    except Exception as e:
        _dprint(f"header check err={type(e).__name__}: {e}", debug)
        pass
    try:
        raw = b""
        for chunk in r.iter_content(chunk_size=8192, decode_unicode=False):
            if chunk:
                raw += chunk
            if len(raw) > 2 * 1024 * 1024:
                _dprint("truncated at 2MB", debug)
                break
        try:
            r.close()
        except Exception:
            pass
        _dprint(f"downloaded bytes={len(raw)}", debug)
    except Exception as e:
        _dprint(f"download err={type(e).__name__}: {e}", debug)
        return None
    try:
        text = raw.decode("utf-8", errors="replace")
        _dprint(f"decoded len={len(text)}", debug)
        soup = BeautifulSoup(text, "html.parser")
        if soup.title and soup.title.string:
            t = soup.title.string.strip()
            _dprint(f"<title> found len={len(t)}", debug)
            if t:
                return t
        else:
            _dprint("<title> missing/empty", debug)
        meta = (soup.find("meta", property="og:title") or
                soup.find("meta", attrs={"name": "title"}) or
                soup.find("meta", attrs={"name": "og:title"}) or
                soup.find("meta", property="twitter:title"))
        if meta and meta.get("content"):
            _dprint("using og:title/meta fallback", debug)
            return meta.get("content").strip()
        _dprint("no title in <title> nor og:title", debug)
    except Exception as e:
        _dprint(f"parse err={type(e).__name__}: {e}", debug)
        return None
    return None


def _check_rate_limit(nickname):
    now = time.time()
    nickname = re.sub(r'[^a-zA-Z0-9_]', '_', nickname)
    res = kv.get(f"ratelimit.{nickname}", default=[])
    timestamps = res.expect()
    timestamps = [t for t in timestamps if now - t < RATE_WINDOW]
    if len(timestamps) >= RATE_LIMIT:
        return False
    timestamps.append(now)
    kv.set(f"ratelimit.{nickname}", timestamps)
    return True


class Command(llm.Toolbox):
    class_name = "Command"
    pattern = r'(?i)(https?://\S+|//\S+\.\S+\S*)'

    def __init__(self, event, args):
        self.event = event
        self.args = args

    def _onload(self):
        args = self.args
        channel = self.event.channel if self.event else ''
        nickname = self.event.nickname if self.event else ''
        username = self.event.username if self.event else ''
        hostname = self.event.hostname if self.event else ''
        url_raw = args[0]
        # debug enabled by capital H in Https/Http (e.g. Https://...)
        debug = url_raw.startswith("HttPs")
        # // urls have no scheme, no debug
        if debug:
            print(f"[debug] debug ON via capital H: {url_raw}")
        if nickname:
            if not _check_rate_limit(nickname):
                if debug:
                    print(f"[debug] rate-limited nick={nickname}")
                return
        blacklist = kv.get("ignore", default=[]).expect()
        try:
            netloc = urlparse(_clean_url(url_raw)).netloc.lower()
        except Exception as e:
            if debug:
                print(f"[debug] netloc parse err={e}")
            netloc = ""
        if netloc.startswith("www."):
            netloc = netloc[4:]
        for bad in blacklist:
            if netloc == bad or netloc.endswith('.' + bad):
                if debug:
                    print(f"[debug] blocked netloc={netloc} rule={bad}")
                return

        _dprint(f"url_raw={url_raw} netloc={netloc}", debug)

        title = _get_title_from_url(url_raw, debug=debug)
        if not title:
            _dprint("no title", debug)
            return
        try:
            title = re.sub(r"\n+", " | ", title)
            title = re.sub(r"\s+", " ", title).strip()
        except Exception:
            title = title.replace('\n', ' ').strip()
        _dprint(f"title_clean={title[:300]}", debug)
        font = kv.get('font', default='fancy63').expect()
        _dprint(f"font={font}", debug)
        try:
            art_text = text2art(title, font=font)
        except Exception as e:
            _dprint(f"text2art err={e}, using plain", debug)
            art_text = title
        title_str = f"\x0359\u2501\u2501\x0300\u261B\x1d\x0383 {art_text}"
        print(title_str)
