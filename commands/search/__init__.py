import hashlib
import html
import io
import ipaddress
import json
import logging
import math
import os
import re
import socket
import sqlite3
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor, wait
from html.parser import HTMLParser
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

import llm
import numpy as np
import openai
import requests
import trafilatura
from ddgs import DDGS
from llm import get_key
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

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

logger = logging.getLogger(__name__)

try:
    OPENROUTER_API_KEY = get_key("openrouter")
except Exception:
    OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "")

DEFAULT_EMBEDDING_MODEL = "baai/bge-m3"

# same shit as link_title to avoid blocked/cf challenge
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
    "Accept-Encoding": "gzip, deflate, br, zstd",
    "DNT": "1",
    "Connection": "keep-alive",
    "Referer": "https://www.google.com/",
}

CURL_HEADERS = {
    "User-Agent": "curl/8.12.1",
    "Accept": "*/*",
}

DEFAULT_HEADERS = CHROME_HEADERS
IMPERSONATE_LIST = ["chrome126", "chrome124", "chrome120", "safari18_0", "safari15_5", None]
MAX_REDIRECTS = 15

PROFILES: Dict[str, Dict[str, Any]] = {
    "instant": {
        "description": "Lowest latency; one result query and a small evidence set",
        "max_chars": 20000,
        "fetch_max_time": 4.5,
        "per_request_timeout": 4.0,
        "max_concurrency": 3,
        "top_n": 7,
        "query_count": 1,
        "similarity_top_k": 5,
        "chunk_size": 850,
        "chunk_overlap": 100,
        "max_chunks": 100,
        "per_document_chars": 12000,
    },
    "concise": {
        "description": "Fast search with compact, source-diverse evidence",
        "max_chars": 30000,
        "fetch_max_time": 6.5,
        "per_request_timeout": 5.5,
        "max_concurrency": 3,
        "top_n": 11,
        "query_count": 1,
        "similarity_top_k": 8,
        "chunk_size": 950,
        "chunk_overlap": 120,
        "max_chunks": 180,
        "per_document_chars": 18000,
    },
    "balanced": {
        "description": "Hybrid dense and lexical retrieval; use this by default",
        "max_chars": 50000,
        "fetch_max_time": 9.0,
        "per_request_timeout": 7.0,
        "max_concurrency": 4,
        "top_n": 18,
        "query_count": 2,
        "similarity_top_k": 13,
        "chunk_size": 1100,
        "chunk_overlap": 150,
        "max_chunks": 340,
        "per_document_chars": 28000,
    },
    "comprehensive": {
        "description": "Several result queries and a larger evidence set for research",
        "max_chars": 80000,
        "fetch_max_time": 13.0,
        "per_request_timeout": 9.0,
        "max_concurrency": 6,
        "top_n": 26,
        "query_count": 3,
        "similarity_top_k": 24,
        "chunk_size": 1300,
        "chunk_overlap": 180,
        "max_chunks": 600,
        "per_document_chars": 45000,
    },
    "exhaustive": {
        "description": "Broad, slower search for obscure or multi-part research",
        "max_chars": 150000,
        "fetch_max_time": 19.0,
        "per_request_timeout": 12.0,
        "max_concurrency": 8,
        "top_n": 38,
        "query_count": 4,
        "similarity_top_k": 40,
        "chunk_size": 1500,
        "chunk_overlap": 220,
        "max_chunks": 950,
        "per_document_chars": 65000,
    },
}

TRACKING_PARAMETERS = {
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid",
    "ref_src", "ref_url", "spm", "yclid",
}

STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "by", "for", "from",
    "how", "in", "is", "it", "of", "on", "or", "that", "the", "this",
    "to", "was", "were", "what", "when", "where", "which", "who", "why",
    "with",
}

BLOCK_TAGS = {
    "article", "aside", "blockquote", "br", "dd", "div", "dl", "dt",
    "figcaption", "figure", "footer", "h1", "h2", "h3", "h4", "h5",
    "h6", "header", "hr", "li", "main", "nav", "ol", "p", "pre",
    "section", "table", "tbody", "td", "th", "thead", "tr", "ul",
}


class _VisibleHTMLParser(HTMLParser):
    """Small stdlib fallback for pages that Trafilatura cannot extract."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: List[str] = []
        self.hidden_depth = 0

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]):
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg", "template"}:
            self.hidden_depth += 1
        elif self.hidden_depth == 0 and tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_endtag(self, tag: str):
        tag = tag.lower()
        if tag in {"script", "style", "noscript", "svg", "template"}:
            self.hidden_depth = max(0, self.hidden_depth - 1)
        elif self.hidden_depth == 0 and tag in BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data: str):
        if self.hidden_depth == 0:
            self.parts.append(data)

    def text(self) -> str:
        return "".join(self.parts)


class _SQLiteEmbeddingCache:
    """A bounded, persistent cache. Float32 storage keeps it compact."""

    def __init__(self):
        root = os.environ.get(
            "PYYLMAO_SEARCH_CACHE",
            os.path.join(os.path.expanduser("~"), ".cache", "pyylmao", "search"),
        )
        self.connection: Optional[sqlite3.Connection] = None
        try:
            os.makedirs(root, exist_ok=True)
            self.connection = sqlite3.connect(
                os.path.join(root, "embeddings.sqlite3"), timeout=5.0
            )
            self.connection.execute("PRAGMA journal_mode=WAL")
            self.connection.execute(
                "CREATE TABLE IF NOT EXISTS embeddings ("
                "model TEXT NOT NULL, digest TEXT NOT NULL, vector BLOB NOT NULL, "
                "created REAL NOT NULL, PRIMARY KEY(model, digest))"
            )
            self.connection.commit()
        except Exception as exc:
            logger.debug("Embedding cache is unavailable: %s", exc)
            self.connection = None

    @staticmethod
    def digest(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8", "ignore")).hexdigest()

    def get_many(self, model: str, texts: Sequence[str]) -> Dict[int, np.ndarray]:
        if not self.connection or not texts:
            return {}
        output: Dict[int, np.ndarray] = {}
        try:
            digests = [self.digest(text) for text in texts]
            for start in range(0, len(digests), 400):
                group = digests[start:start + 400]
                placeholders = ",".join("?" for _ in group)
                rows = self.connection.execute(
                    "SELECT digest, vector FROM embeddings WHERE model=? "
                    f"AND digest IN ({placeholders})",
                    [model] + group,
                ).fetchall()
                found = {digest: blob for digest, blob in rows}
                for offset, digest in enumerate(group):
                    blob = found.get(digest)
                    if blob:
                        output[start + offset] = np.frombuffer(blob, dtype=np.float32).copy()
        except Exception as exc:
            logger.debug("Could not read embedding cache: %s", exc)
        return output

    def put_many(self, model: str, items: Sequence[Tuple[str, np.ndarray]]):
        if not self.connection or not items:
            return
        try:
            now = time.time()
            rows = [
                (
                    model,
                    self.digest(text),
                    np.asarray(vector, dtype=np.float32).tobytes(),
                    now,
                )
                for text, vector in items
            ]
            self.connection.executemany(
                "INSERT OR REPLACE INTO embeddings(model,digest,vector,created) "
                "VALUES(?,?,?,?)",
                rows,
            )
            self.connection.commit()
            if int(now) % 97 == 0:
                self.connection.execute(
                    "DELETE FROM embeddings WHERE created < ?", (now - 60 * 60 * 24 * 45,)
                )
                self.connection.commit()
        except Exception as exc:
            logger.debug("Could not write embedding cache: %s", exc)


class _Embedder:
    def __init__(self, model: str, api_key: str):
        if not api_key:
            raise RuntimeError("OpenRouter API key is not configured")
        self.model = model
        self.client = openai.OpenAI(
            api_key=api_key,
            base_url="https://openrouter.ai/api/v1",
            timeout=30.0,
            max_retries=2,
        )
        self.cache = _SQLiteEmbeddingCache()

    def embed(self, texts: Sequence[str], batch_size: int = 48) -> List[np.ndarray]:
        texts = [str(text) for text in texts]
        cached = self.cache.get_many(self.model, texts)
        output: List[Optional[np.ndarray]] = [cached.get(i) for i in range(len(texts))]
        missing = [i for i, value in enumerate(output) if value is None]

        for start in range(0, len(missing), batch_size):
            indices = missing[start:start + batch_size]
            batch = [texts[index] for index in indices]
            response = self.client.embeddings.create(model=self.model, input=batch)
            vectors = [np.asarray(item.embedding, dtype=np.float32) for item in response.data]
            if len(vectors) != len(indices):
                raise RuntimeError("Embedding provider returned an incomplete batch")
            self.cache.put_many(
                self.model, [(texts[index], vector) for index, vector in zip(indices, vectors)]
            )
            for index, vector in zip(indices, vectors):
                output[index] = vector

        return [value for value in output if value is not None]


class WebSearch(llm.Toolbox):
    name = "Web Search Tools"
    regexes = [r"search", r"look( it)? up", r"find", r"research", r"fetch", r"image", r"picture", r"photo"]

    _defaults: Dict[str, Any] = {
        "embedding_model": DEFAULT_EMBEDDING_MODEL,
        "max_download_bytes": 8 * 1024 * 1024,
        "page_cache_ttl": 600.0,
    }

    def __init__(self):
        super().__init__()
        self._local = threading.local()
        self._page_cache: Dict[str, Tuple[float, Dict[str, Any]]] = {}
        self._page_cache_lock = threading.Lock()

    def _session(self) -> requests.Session:
        session = getattr(self._local, "session", None)
        if session is not None:
            return session
        session = requests.Session()
        session.max_redirects = MAX_REDIRECTS
        session.verify = False
        session.headers.update(CHROME_HEADERS)
        retry = Retry(
            total=1,
            connect=1,
            read=0,
            status=1,
            backoff_factor=0.15,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        self._local.session = session
        return session

    def _chrome_session(self) -> requests.Session:
        sess = getattr(self._local, "chrome_session", None)
        if sess is not None:
            return sess
        sess = requests.Session()
        sess.max_redirects = MAX_REDIRECTS
        sess.verify = False
        sess.headers.update(CHROME_HEADERS)
        retry = Retry(
            total=1,
            connect=1,
            read=0,
            status=1,
            backoff_factor=0.15,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=frozenset({"GET"}),
            respect_retry_after_header=False,
        )
        adapter = HTTPAdapter(max_retries=retry, pool_connections=4, pool_maxsize=4)
        sess.mount("http://", adapter)
        sess.mount("https://", adapter)
        self._local.chrome_session = sess
        return sess

    def _cffi_session(self, imp):
        if not HAS_CFFI:
            return None
        store = getattr(self._local, "cffi_sessions", None)
        if store is None:
            store = {}
            self._local.cffi_sessions = store
        key = str(imp)
        sess = store.get(key)
        if sess is not None:
            return sess
        try:
            kwargs = dict(timeout=10, allow_redirects=False, max_redirects=MAX_REDIRECTS, verify=False)
            if imp:
                kwargs["impersonate"] = imp
            sess = cffi_requests.Session(**kwargs)
            sess.headers.update(DEFAULT_HEADERS)
            store[key] = sess
            return sess
        except Exception as exc:
            logger.debug("cffi session create failed [%s]: %s", imp, exc)
            return None

    def _http_get(self, url: str, timeout_tuple, referer: str = ""):
        import random as _rnd, time as _t
        _t.sleep(_rnd.uniform(0.15, 0.6))
        headers = dict(DEFAULT_HEADERS)
        if referer:
            headers["Referer"] = referer
        # 1) try curl_cffi impersonations first (same as link_title)
        if HAS_CFFI:
            for imp in IMPERSONATE_LIST:
                sess = self._cffi_session(imp)
                if sess is None:
                    continue
                try:
                    try:
                        p = urlsplit(url)
                        sess.headers.update({"Referer": f"{p.scheme}://{p.netloc}/"})
                    except Exception:
                        pass
                    # per-request headers to include Referer
                    r = sess.get(url, timeout=timeout_tuple if isinstance(timeout_tuple, (int, float)) else timeout_tuple[1], stream=True, allow_redirects=False, verify=False, headers=headers if not referer else None)
                    # cffi session already has Referer set above, ignore per-req headers if we set session one
                    return r
                except Exception as exc:
                    logger.debug("cffi GET [%s] failed: %s", imp, exc)
                    # drop broken session so next call recreates
                    try:
                        store = getattr(self._local, "cffi_sessions", {})
                        store.pop(str(imp), None)
                    except Exception:
                        pass
                    continue
        # 2) fallback plain requests with curl headers (same as link_title)
        try:
            return self._session().get(
                url,
                timeout=timeout_tuple,
                stream=True,
                allow_redirects=False,
                verify=False,
                headers=headers,
            )
        except Exception:
            # 3) last resort chrome headers (same as link_title)
            return self._chrome_session().get(
                url,
                timeout=timeout_tuple,
                stream=True,
                allow_redirects=False,
                verify=False,
            )

    @staticmethod
    def _public_url(url: str) -> Tuple[bool, str]:
        try:
            parsed = urlsplit(url)
            if parsed.scheme.lower() not in {"http", "https"}:
                return False, "only HTTP and HTTPS URLs are supported"
            if not parsed.hostname or parsed.username or parsed.password:
                return False, "invalid URL host"
            host = parsed.hostname.rstrip(".").lower()
            if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
                return False, "local network URLs are not allowed"
            addresses = socket.getaddrinfo(host, parsed.port, type=socket.SOCK_STREAM)
            if not addresses:
                return False, "URL host did not resolve"
            for entry in addresses:
                address = ipaddress.ip_address(entry[4][0])
                if not address.is_global:
                    return False, "private or special-use network URLs are not allowed"
            return True, ""
        except Exception as exc:
            return False, f"invalid or unresolved URL: {exc}"

    @staticmethod
    def _decode(data: bytes, encoding: Optional[str]) -> str:
        candidates = [encoding, "utf-8", "windows-1252"]
        for candidate in candidates:
            if not candidate:
                continue
            try:
                return data.decode(candidate)
            except (LookupError, UnicodeDecodeError):
                pass
        return data.decode("utf-8", errors="replace")

    @staticmethod
    def _normalize_text(text: str) -> str:
        text = html.unescape(text or "").replace("\x00", "")
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        text = re.sub(r"[\t\f\v ]+", " ", text)
        text = re.sub(r" *\n *", "\n", text)
        text = re.sub(r"\n{3,}", "\n\n", text)
        return text.strip()

    def _extract_html(self, downloaded: str) -> str:
        extracted = None
        try:
            extracted = trafilatura.extract(
                downloaded,
                include_comments=False,
                include_tables=True,
                include_links=False,
                deduplicate=True,
            )
        except Exception as exc:
            logger.debug("Trafilatura extraction failed: %s", exc)
        if extracted and len(extracted.strip()) >= 120:
            return self._normalize_text(extracted)

        parser = _VisibleHTMLParser()
        try:
            parser.feed(downloaded)
            return self._normalize_text(parser.text())
        except Exception:
            without_tags = re.sub(r"(?s)<[^>]+>", " ", downloaded)
            return self._normalize_text(without_tags)

    def _extract_pdf(self, data: bytes) -> str:
        try:
            from pypdf import PdfReader
        except Exception:
            return ""
        try:
            reader = PdfReader(io.BytesIO(data), strict=False)
            pages = []
            for page in reader.pages[:100]:
                pages.append(page.extract_text() or "")
            return self._normalize_text("\n\n".join(pages))
        except Exception as exc:
            logger.debug("PDF extraction failed: %s", exc)
            return ""

    def _fetch_document(
        self,
        url: str,
        timeout: float,
        max_chars: int,
        max_download_bytes: int,
        use_cache: bool = True,
    ) -> Dict[str, Any]:
        cache_key = self._canonical_url(url)
        if use_cache:
            with self._page_cache_lock:
                cached = self._page_cache.get(cache_key)
                if cached and time.monotonic() - cached[0] <= self._defaults["page_cache_ttl"]:
                    return dict(cached[1])

        current = url
        started = time.monotonic()
        for _ in range(MAX_REDIRECTS):
            allowed, reason = self._public_url(current)
            if not allowed:
                return {"ok": False, "url": current, "text": "", "error": reason}
            remaining = timeout - (time.monotonic() - started)
            if remaining <= 0:
                return {"ok": False, "url": current, "text": "", "error": "fetch timed out"}
            try:
                timeout_tuple = (min(3.0, remaining), max(0.5, remaining))
                try:
                    p = urlsplit(current)
                    referer = f"{p.scheme}://{p.netloc}/"
                except Exception:
                    referer = ""
                response = self._http_get(current, timeout_tuple, referer)
            except Exception as exc:
                return {"ok": False, "url": current, "text": "", "error": str(exc)}

            try:
                location = response.headers.get("location") if hasattr(response, "headers") else None
            except Exception:
                location = None
            try:
                is_redir_attr = bool(getattr(response, "is_redirect", False) or getattr(response, "is_permanent_redirect", False))
            except Exception:
                is_redir_attr = False
            try:
                status = int(getattr(response, "status_code", 200))
            except Exception:
                status = 200
            if is_redir_attr or (status in (301, 302, 303, 307, 308) and location):
                try:
                    response.close()
                except Exception:
                    pass
                if not location:
                    return {"ok": False, "url": current, "text": "", "error": "empty redirect"}
                current = urljoin(current, location)
                continue

            try:
                response.raise_for_status()
                declared = int(response.headers.get("content-length", "0") or 0)
                if declared > max_download_bytes:
                    response.close()
                    return {
                        "ok": False,
                        "url": current,
                        "text": "",
                        "error": "document exceeds the download limit",
                    }
                chunks = []
                size = 0
                for part in response.iter_content(chunk_size=65536):
                    if not part:
                        continue
                    size += len(part)
                    if size > max_download_bytes:
                        response.close()
                        return {
                            "ok": False,
                            "url": current,
                            "text": "",
                            "error": "document exceeds the download limit",
                        }
                    chunks.append(part)
                data = b"".join(chunks)
                content_type = response.headers.get("content-type", "").split(";", 1)[0].lower()
                encoding = getattr(response, "encoding", None)
            except Exception as exc:
                try:
                    response.close()
                except Exception:
                    pass
                # retry once with chrome fallback if cffi/curl failed with 403 etc
                msg = str(exc)
                if "403" in msg or "Forbidden" in msg:
                    try:
                        r2 = self._chrome_session().get(current, timeout=timeout_tuple, stream=True, allow_redirects=False, verify=False)
                        # manual redirect check for retry
                        loc2 = r2.headers.get("location") if hasattr(r2, "headers") else None
                        st2 = int(getattr(r2, "status_code", 200))
                        if st2 in (301, 302, 303, 307, 308) and loc2:
                            try:
                                r2.close()
                            except Exception:
                                pass
                            current = urljoin(current, loc2)
                            continue
                        r2.raise_for_status()
                        declared = int(r2.headers.get("content-length", "0") or 0)
                        if declared > max_download_bytes:
                            try:
                                r2.close()
                            except Exception:
                                pass
                            return {"ok": False, "url": current, "text": "", "error": "document exceeds the download limit"}
                        chunks = []
                        size = 0
                        for part in r2.iter_content(chunk_size=65536):
                            if not part:
                                continue
                            size += len(part)
                            if size > max_download_bytes:
                                try:
                                    r2.close()
                                except Exception:
                                    pass
                                return {"ok": False, "url": current, "text": "", "error": "document exceeds the download limit"}
                            chunks.append(part)
                        data = b"".join(chunks)
                        content_type = r2.headers.get("content-type", "").split(";", 1)[0].lower()
                        encoding = getattr(r2, "encoding", None)
                        try:
                            r2.close()
                        except Exception:
                            pass
                    except Exception as exc2:
                        try:
                            r2.close()
                        except Exception:
                            pass
                        return {"ok": False, "url": current, "text": "", "error": str(exc2)}
                else:
                    return {"ok": False, "url": current, "text": "", "error": str(exc)}
            finally:
                try:
                    response.close()
                except Exception:
                    pass

            is_pdf = content_type == "application/pdf" or data[:5] == b"%PDF-"
            if is_pdf:
                text = self._extract_pdf(data)
                if not text:
                    return {
                        "ok": False,
                        "url": current,
                        "text": "",
                        "error": "PDF text extraction is unavailable or produced no text",
                    }
            else:
                text_types = (
                    content_type.startswith("text/")
                    or content_type in {
                        "", "application/json", "application/ld+json", "application/xml",
                        "application/xhtml+xml", "application/rss+xml", "application/atom+xml",
                    }
                )
                if not text_types:
                    return {
                        "ok": False,
                        "url": current,
                        "text": "",
                        "error": f"unsupported content type: {content_type or 'unknown'}",
                    }
                downloaded = self._decode(data, encoding)
                looks_html = (
                    content_type in {"text/html", "application/xhtml+xml"}
                    or "<html" in downloaded[:4096].lower()
                    or "<!doctype html" in downloaded[:4096].lower()
                )
                text = self._extract_html(downloaded) if looks_html else self._normalize_text(downloaded)

            if len(text) > max_chars:
                text = text[:max_chars].rsplit(" ", 1)[0].rstrip()
            result = {
                "ok": bool(text),
                "url": current,
                "text": text,
                "content_type": content_type,
                "error": "" if text else "no readable text was extracted",
            }
            if use_cache and text:
                with self._page_cache_lock:
                    if len(self._page_cache) > 256:
                        oldest = min(self._page_cache, key=lambda key: self._page_cache[key][0])
                        self._page_cache.pop(oldest, None)
                    self._page_cache[cache_key] = (time.monotonic(), dict(result))
            return result

        return {"ok": False, "url": current, "text": "", "error": "too many redirects"}

    def fetch_url_contents(self, url: str) -> str:
        """
        Fetch text from a public URL without a browser.

        HTML boilerplate is removed with Trafilatura. Text, JSON, XML, and
        text-based PDFs are supported. The result is limited to 500,000
        characters. Private-network and non-HTTP URLs are rejected.

        Args:
            url: Public HTTP or HTTPS URL to fetch.
        """
        result = self._fetch_document(
            url=url,
            timeout=12.0,
            max_chars=500000,
            max_download_bytes=12 * 1024 * 1024,
            use_cache=True,
        )
        if not result.get("ok"):
            return f"Fetch error: {result.get('error', 'unknown error')}"
        return result["text"]

    def extract_url_contents(self, url: str, patterns: list) -> str:
        """
        Fetch raw HTTP response body and return only regex matches.

        Unlike fetch_url_contents (which strips to readable text), this
        matches against the raw decoded response data (HTML/CSS/JS/font
        CSS, etc.), so @font-face / font-family info is preserved.

        Args:
            url: Public HTTP or HTTPS URL to fetch.
            patterns: List of regular expression strings. Each is applied
                with DOTALL|MULTILINE|IGNORECASE. All matches are returned.
                Example: ["@font-face.*?}", "font-family[^;]+;"]
        """
        import re as _re
        raw_url = str(url or "").strip()
        if not raw_url:
            return "Extract error: url is empty."
        # normalize patterns to list[str]
        if isinstance(patterns, str):
            pat_list = [patterns]
        else:
            try:
                pat_list = list(patterns or [])
            except Exception:
                return "Extract error: patterns must be a list of regex strings."
        if not pat_list:
            return "Extract error: patterns list is empty."
        # compile, report bad ones
        compiled = []
        for p in pat_list:
            try:
                compiled.append((_re.compile(str(p), _re.DOTALL | _re.MULTILINE | _re.IGNORECASE), str(p)))
            except Exception as exc:
                return f"Extract error: invalid regex {p!r}: {exc}"
        # raw fetch with redirects (mirrors _fetch_document but keeps raw)
        current = raw_url
        import time as _time
        from urllib.parse import urljoin as _urljoin
        from urllib.parse import urlsplit as _urlsplit
        started = _time.monotonic()
        timeout = 12.0
        max_bytes = 12 * 1024 * 1024
        raw_text = ""
        final_url = current
        for _ in range(MAX_REDIRECTS):
            allowed, reason = self._public_url(current)
            if not allowed:
                return f"Extract error: {reason}"
            remaining = timeout - (_time.monotonic() - started)
            if remaining <= 0:
                return "Extract error: fetch timed out"
            tt = (min(3.0, remaining), max(0.5, remaining))
            try:
                try:
                    _p = _urlsplit(current)
                    _ref = f"{_p.scheme}://{_p.netloc}/"
                except Exception:
                    _ref = ""
                resp = self._http_get(current, tt, _ref)
            except Exception as exc:
                return f"Extract error: {exc}"
            try:
                loc = resp.headers.get("location") if hasattr(resp, "headers") else None
            except Exception:
                loc = None
            try:
                redir = bool(getattr(resp, "is_redirect", False) or getattr(resp, "is_permanent_redirect", False))
            except Exception:
                redir = False
            try:
                status = int(getattr(resp, "status_code", 200))
            except Exception:
                status = 200
            if redir or (status in (301, 302, 303, 307, 308) and loc):
                try:
                    resp.close()
                except Exception:
                    pass
                if not loc:
                    return "Extract error: empty redirect"
                current = _urljoin(current, loc)
                continue
            try:
                resp.raise_for_status()
                chunks = []
                size = 0
                for part in resp.iter_content(chunk_size=65536):
                    if not part:
                        continue
                    size += len(part)
                    if size > max_bytes:
                        try:
                            resp.close()
                        except Exception:
                            pass
                        return "Extract error: document exceeds the download limit"
                    chunks.append(part)
                data = b"".join(chunks)
                enc = getattr(resp, "encoding", None)
                raw_text = self._decode(data, enc)
                final_url = current
            except Exception as exc:
                try:
                    resp.close()
                except Exception:
                    pass
                return f"Extract error: {exc}"
            finally:
                try:
                    resp.close()
                except Exception:
                    pass
            break
        else:
            return "Extract error: too many redirects"
        if not raw_text:
            return "Extract error: empty response body"
        # match
        out_lines = [f"Raw matches from {final_url} ({len(raw_text)} chars raw):", ""]
        total = 0
        LIMIT = 500000
        for rx, src in compiled:
            try:
                matches = rx.findall(raw_text)
            except Exception as exc:
                out_lines.append(f"[pattern {src!r} error: {exc}]")
                continue
            # normalize findall tuples -> strings
            norm = []
            for m in matches:
                if isinstance(m, tuple):
                    # join non-empty groups
                    s = next((g for g in m if g), "")
                    norm.append(str(s))
                else:
                    norm.append(str(m))
            # dedupe preserve order, skip empties
            seen = set()
            uniq = []
            for s in norm:
                s = s.strip()
                if not s or s in seen:
                    continue
                seen.add(s)
                uniq.append(s)
            out_lines.append(f"## pattern: {src} ({len(uniq)} matches)")
            if not uniq:
                out_lines.append("(no matches)")
                out_lines.append("")
                continue
            for i, s in enumerate(uniq, 1):
                chunk = s[:5000]
                if len(s) > 5000:
                    chunk += f"... [+{len(s)-5000} chars]"
                block = f"[{i}] {chunk}"
                if total + len(block) > LIMIT:
                    out_lines.append(f"... truncated at {LIMIT} chars total")
                    return "\n".join(out_lines)[:LIMIT]
                out_lines.append(block)
                total += len(block)
            out_lines.append("")
        res = "\n".join(out_lines).strip()
        return res[:LIMIT] if res else "(no matches for any pattern)"

    @staticmethod
    def _canonical_url(url: str) -> str:
        try:
            parsed = urlsplit(url)
            scheme = parsed.scheme.lower() or "https"
            host = (parsed.hostname or "").lower().rstrip(".")
            port = parsed.port
            netloc = host
            if port and not ((scheme == "http" and port == 80) or (scheme == "https" and port == 443)):
                netloc = f"{host}:{port}"
            path = re.sub(r"/{2,}", "/", parsed.path or "/")
            if path != "/":
                path = path.rstrip("/")
            query = []
            for key, value in parse_qsl(parsed.query, keep_blank_values=True):
                lower = key.lower()
                if lower.startswith("utm_") or lower in TRACKING_PARAMETERS:
                    continue
                query.append((key, value))
            return urlunsplit((scheme, netloc, path, urlencode(sorted(query)), ""))
        except Exception:
            return url.split("#", 1)[0]

    @staticmethod
    def _host(url: str) -> str:
        try:
            return (urlsplit(url).hostname or "").lower().removeprefix("www.")
        except Exception:
            return ""

    @staticmethod
    def _query_variants(query: str, phrases: Sequence[str], count: int) -> List[str]:
        variants = [query.strip()]
        query_lower = query.lower()
        for phrase in phrases:
            phrase = re.sub(r"\s+", " ", str(phrase)).strip()[:160]
            if not phrase or phrase.lower() in query_lower:
                continue
            variants.append(f"{query.strip()} {phrase}")
            if len(variants) >= count:
                break
        return variants[:count]

    def _discover(self, variants: Sequence[str], top_n: int) -> Tuple[List[Dict[str, Any]], List[str]]:
        merged: Dict[str, Dict[str, Any]] = {}
        errors: List[str] = []
        per_query = max(7, math.ceil(top_n / max(1, len(variants))) + 5)

        for query_index, variant in enumerate(variants):
            try:
                iterator = DDGS().text(
                    variant,
                    region="en-en",
                    safesearch="off",
                    max_results=per_query,
                )
                for rank, item in enumerate(iterator or [], start=1):
                    if not isinstance(item, dict):
                        continue
                    url = item.get("href") or item.get("url")
                    if not url or not str(url).startswith(("http://", "https://")):
                        continue
                    canonical = self._canonical_url(str(url))
                    record = merged.get(canonical)
                    score = 1.0 / (60.0 + rank)
                    if record is None:
                        merged[canonical] = {
                            "url": str(url),
                            "canonical": canonical,
                            "title": str(item.get("title") or "").strip(),
                            "description": str(item.get("body") or item.get("description") or "").strip(),
                            "search_score": score,
                            "best_rank": rank,
                            "query_hits": 1,
                            "query_index": query_index,
                        }
                    else:
                        record["search_score"] += score
                        record["best_rank"] = min(record["best_rank"], rank)
                        record["query_hits"] += 1
                        if not record["title"]:
                            record["title"] = str(item.get("title") or "").strip()
                        if len(record["description"]) < len(str(item.get("body") or "")):
                            record["description"] = str(item.get("body") or "").strip()
            except Exception as exc:
                errors.append(f"{variant[:80]}: {exc}")

        ranked = sorted(
            merged.values(),
            key=lambda item: (-item["search_score"], item["best_rank"]),
        )

        selected: List[Dict[str, Any]] = []
        deferred: List[Dict[str, Any]] = []
        host_counts: Counter = Counter()
        host_cap = max(2, math.ceil(top_n * 0.20))
        for item in ranked:
            host = self._host(item["url"])
            if host_counts[host] >= host_cap:
                deferred.append(item)
                continue
            selected.append(item)
            host_counts[host] += 1
            if len(selected) >= top_n:
                break
        if len(selected) < top_n:
            for item in deferred:
                selected.append(item)
                if len(selected) >= top_n:
                    break
        for index, item in enumerate(selected, start=1):
            item["source_rank"] = index
        return selected, errors

    def _fetch_results(
        self,
        results: Sequence[Dict[str, Any]],
        config: Dict[str, Any],
    ) -> Tuple[List[Dict[str, Any]], int]:
        futures = {}
        executor = ThreadPoolExecutor(max_workers=int(config["max_concurrency"]))
        for item in results:
            future = executor.submit(
                self._fetch_document,
                item["url"],
                float(config["per_request_timeout"]),
                int(config["per_document_chars"]),
                int(config["max_download_bytes"]),
                True,
            )
            futures[future] = item["canonical"]

        done, pending = wait(futures, timeout=float(config["fetch_max_time"]))
        fetched: Dict[str, Dict[str, Any]] = {}
        for future in done:
            try:
                fetched[futures[future]] = future.result()
            except Exception as exc:
                fetched[futures[future]] = {"ok": False, "text": "", "error": str(exc)}
        for future in pending:
            future.cancel()
        executor.shutdown(wait=False, cancel_futures=True)

        documents: List[Dict[str, Any]] = []
        content_seen = set()
        fetched_count = 0
        for item in results:
            response = fetched.get(item["canonical"], {})
            text = str(response.get("text") or "").strip()
            is_snippet = False
            if text:
                fetched_count += 1
                digest = hashlib.sha256(re.sub(r"\s+", " ", text[:20000]).encode()).hexdigest()
                if digest in content_seen:
                    continue
                content_seen.add(digest)
            else:
                text = item.get("description", "").strip()
                is_snippet = True
            if not text:
                continue
            documents.append({
                "url": response.get("url") or item["url"],
                "title": item.get("title") or self._host(item["url"]),
                "description": item.get("description", ""),
                "text": text,
                "is_snippet": is_snippet,
                "source_rank": item["source_rank"],
                "search_score": item["search_score"],
            })
        return documents, fetched_count

    @staticmethod
    def _split_long_block(block: str, limit: int) -> List[str]:
        if len(block) <= limit:
            return [block]
        sentences = re.split(r"(?<=[.!?])\s+(?=[\w\"'“‘(])", block)
        pieces: List[str] = []
        current = ""
        for sentence in sentences:
            if len(sentence) > limit:
                if current:
                    pieces.append(current.strip())
                    current = ""
                cursor = 0
                while cursor < len(sentence):
                    end = min(len(sentence), cursor + limit)
                    if end < len(sentence):
                        space = sentence.rfind(" ", cursor, end)
                        if space > cursor + limit // 2:
                            end = space
                    pieces.append(sentence[cursor:end].strip())
                    cursor = end
            elif not current:
                current = sentence
            elif len(current) + 1 + len(sentence) <= limit:
                current += " " + sentence
            else:
                pieces.append(current.strip())
                current = sentence
        if current.strip():
            pieces.append(current.strip())
        return [piece for piece in pieces if piece]

    def _chunk_text(self, text: str, size: int, overlap: int) -> List[str]:
        paragraphs = [part.strip() for part in re.split(r"\n{2,}", text) if part.strip()]
        blocks: List[str] = []
        for paragraph in paragraphs:
            blocks.extend(self._split_long_block(paragraph, size))
        if not blocks and text.strip():
            blocks = self._split_long_block(text.strip(), size)

        chunks: List[str] = []
        current: List[str] = []
        current_len = 0
        for block in blocks:
            addition = len(block) + (2 if current else 0)
            if current and current_len + addition > size:
                chunk = "\n\n".join(current).strip()
                chunks.append(chunk)
                tail = chunk[-overlap:].lstrip() if overlap else ""
                if tail and len(tail) < len(chunk):
                    first_space = tail.find(" ")
                    if 0 <= first_space < 40:
                        tail = tail[first_space + 1:]
                    current = [tail] if tail else []
                    current_len = len(tail)
                else:
                    current = []
                    current_len = 0
            current.append(block)
            current_len += len(block) + (2 if len(current) > 1 else 0)
        if current:
            chunks.append("\n\n".join(current).strip())
        return [chunk for chunk in chunks if len(chunk) >= 40]

    def _make_chunks(self, documents: Sequence[Dict[str, Any]], config: Dict[str, Any]) -> List[Dict[str, Any]]:
        by_document: List[List[Dict[str, Any]]] = []
        exact_seen = set()
        for source_index, document in enumerate(documents):
            parts = self._chunk_text(
                document["text"], int(config["chunk_size"]), int(config["chunk_overlap"])
            )
            doc_chunks = []
            for part_index, part in enumerate(parts):
                normalized = re.sub(r"\s+", " ", part).strip().lower()
                digest = hashlib.sha256(normalized.encode()).hexdigest()
                if digest in exact_seen:
                    continue
                exact_seen.add(digest)
                retrieval_text = "\n".join(
                    value for value in (
                        document["title"], document.get("description", "")[:500], part
                    ) if value
                )
                doc_chunks.append({
                    "text": part,
                    "retrieval_text": retrieval_text,
                    "url": document["url"],
                    "title": document["title"],
                    "is_snippet": document["is_snippet"],
                    "source_rank": document["source_rank"],
                    "source_index": source_index,
                    "part_index": part_index,
                })
            by_document.append(doc_chunks)

        output: List[Dict[str, Any]] = []
        layer = 0
        limit = int(config["max_chunks"])
        while len(output) < limit:
            added = False
            for doc_chunks in by_document:
                if layer < len(doc_chunks):
                    output.append(doc_chunks[layer])
                    added = True
                    if len(output) >= limit:
                        break
            if not added:
                break
            layer += 1
        return output

    @staticmethod
    def _tokens(text: str) -> List[str]:
        return [
            token for token in re.findall(r"(?u)\b[\w-]{2,}\b", text.lower())
            if token not in STOPWORDS
        ]

    def _bm25(self, texts: Sequence[str], query: str) -> np.ndarray:
        if not texts:
            return np.zeros(0, dtype=np.float32)
        documents = [self._tokens(text) for text in texts]
        terms = self._tokens(query)
        if not terms:
            return np.zeros(len(texts), dtype=np.float32)
        doc_freq: Counter = Counter()
        for document in documents:
            doc_freq.update(set(document))
        n_docs = len(documents)
        average_length = sum(len(document) for document in documents) / max(1, n_docs)
        scores = np.zeros(n_docs, dtype=np.float32)
        for index, document in enumerate(documents):
            frequencies = Counter(document)
            length_norm = 1.0 - 0.75 + 0.75 * len(document) / max(1.0, average_length)
            for term, query_count in Counter(terms).items():
                frequency = frequencies.get(term, 0)
                if not frequency:
                    continue
                inverse = math.log(1.0 + (n_docs - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
                scores[index] += (
                    inverse
                    * (frequency * 2.2 / (frequency + 1.2 * length_norm))
                    * min(2, query_count)
                )
        return scores

    @staticmethod
    def _rank_positions(scores: np.ndarray, positive_only: bool = False) -> Dict[int, int]:
        order = np.argsort(-scores, kind="stable")
        ranks: Dict[int, int] = {}
        rank = 1
        for index in order:
            if positive_only and float(scores[index]) <= 0.0:
                continue
            ranks[int(index)] = rank
            rank += 1
        return ranks

    @staticmethod
    def _normalize_rows(matrix: np.ndarray) -> np.ndarray:
        norms = np.linalg.norm(matrix, axis=1, keepdims=True)
        return matrix / np.maximum(norms, 1e-12)

    def _hybrid_rank(
        self,
        chunks: List[Dict[str, Any]],
        expanded_query: str,
        config: Dict[str, Any],
    ) -> Tuple[List[int], bool]:
        texts = [chunk["retrieval_text"] for chunk in chunks]
        lexical = self._bm25(texts, expanded_query)
        lexical_ranks = self._rank_positions(lexical, positive_only=True)
        dense_matrix: Optional[np.ndarray] = None
        dense_scores: Optional[np.ndarray] = None
        dense_used = False

        try:
            embedder = _Embedder(str(config["embedding_model"]), OPENROUTER_API_KEY)
            query_input = (
                "Instruct: Retrieve web passages that directly answer the research query.\n"
                f"Query: {expanded_query}"
            )
            vectors = embedder.embed([query_input] + texts)
            if len(vectors) != len(texts) + 1:
                raise RuntimeError("Embedding count mismatch")
            dense_matrix = self._normalize_rows(np.vstack(vectors[1:]))
            query_vector = vectors[0] / max(float(np.linalg.norm(vectors[0])), 1e-12)
            dense_scores = dense_matrix @ query_vector
            dense_used = True
        except Exception as exc:
            logger.warning("Dense web reranking failed; using lexical fallback: %s", exc)

        dense_ranks = self._rank_positions(dense_scores) if dense_scores is not None else {}
        fused = np.zeros(len(chunks), dtype=np.float64)
        for index, chunk in enumerate(chunks):
            if index in dense_ranks:
                fused[index] += 1.0 / (60.0 + dense_ranks[index])
            if index in lexical_ranks:
                fused[index] += 0.85 / (60.0 + lexical_ranks[index])
            fused[index] += 0.25 / (60.0 + int(chunk["source_rank"]))

        low = float(fused.min())
        high = float(fused.max())
        relevance = (fused - low) / max(1e-12, high - low)
        candidate_order = list(np.argsort(-fused, kind="stable")[:min(len(chunks), 140)])

        selected: List[int] = []
        source_counts: Counter = Counter()
        wanted = min(int(config["similarity_top_k"]), len(chunks))
        max_per_source = 2 if wanted <= 12 else 3

        while candidate_order and len(selected) < wanted:
            best_index = None
            best_score = -1e9
            for index in candidate_order:
                source = chunks[index]["source_index"]
                if source_counts[source] >= max_per_source:
                    continue
                novelty_penalty = 0.0
                if selected and dense_matrix is not None:
                    novelty_penalty = max(float(dense_matrix[index] @ dense_matrix[other]) for other in selected)
                score = 0.82 * float(relevance[index]) - 0.18 * novelty_penalty
                score -= 0.035 * source_counts[source]
                if score > best_score:
                    best_score = score
                    best_index = index
            if best_index is None:
                max_per_source += 1
                if max_per_source > wanted:
                    break
                continue
            selected.append(int(best_index))
            source_counts[chunks[best_index]["source_index"]] += 1
            candidate_order.remove(best_index)

        return selected, dense_used

    @staticmethod
    def _format_results(
        chunks: Sequence[Dict[str, Any]],
        selected: Sequence[int],
        max_chars: int,
        diagnostics: str,
    ) -> str:
        citation_by_url: Dict[str, int] = {}
        sources: List[Tuple[int, str, str, bool]] = []
        blocks: List[str] = []
        used = 0
        reserve = min(3000, max(700, len(diagnostics) + 500))
        content_budget = max(500, max_chars - reserve)

        for index in selected:
            chunk = chunks[index]
            url = chunk["url"]
            if url not in citation_by_url:
                citation = len(citation_by_url) + 1
                citation_by_url[url] = citation
                sources.append((citation, chunk["title"], url, chunk["is_snippet"]))
            citation = citation_by_url[url]
            label = " (search-result snippet)" if chunk["is_snippet"] else ""
            block = f"[{citation}] {chunk['title']}{label}\n{chunk['text'].strip()}\n\n"
            if used + len(block) > content_budget:
                remaining = content_budget - used
                if remaining >= 200:
                    blocks.append(block[:remaining].rsplit(" ", 1)[0] + "…\n\n")
                break
            blocks.append(block)
            used += len(block)

        source_lines = ["Sources:"]
        for citation, title, url, snippet in sources:
            suffix = " [snippet only]" if snippet else ""
            source_lines.append(f"[{citation}] {title} — {url}{suffix}")
        ending = "\n".join(source_lines) + "\n\nSearch diagnostics: " + diagnostics
        result = "Retrieved evidence:\n\n" + "".join(blocks) + ending
        return result[:max_chars]

    def image_search(self, query: str, max_results: int = 12) -> str:
        """
        Search the web for images and return LLM-useful metadata.

        Uses DDGS image search. Returns a markdown formatted list where each
        entry includes the title, direct image URL, thumbnail URL, source page
        URL, dimensions, and source domain. Use the direct image URLs to
        display, download, or inspect images.

        Args:
            query: Concise image search query with names, keywords, and context.
            max_results: Desired number of images, 1-30 (default 12).
        """
        q = re.sub(r"\s+", " ", str(query or "")).strip()[:600]
        if not q:
            return "Image search error: query is empty."
        try:
            count = int(max_results)
        except Exception:
            count = 12
        count = max(1, min(30, count))
        try:
            raw = DDGS().images(q, region="en-en", safesearch="off", max_results=count)
            items = list(raw or [])
        except Exception as exc:
            return f"Image search error: {exc}"
        if not items:
            return f'No images found for "{q}".'
        lines = [f'Images for "{q}" ({len(items)} results):', ""]
        for number, item in enumerate(items, start=1):
            if not isinstance(item, dict):
                continue
            title = re.sub(r"\s+", " ", str(item.get("title") or "Untitled")).strip()[:300]
            direct = str(item.get("image") or "").strip()
            thumbnail = str(item.get("thumbnail") or "").strip()
            page = str(item.get("url") or item.get("source_url") or "").strip()
            source = str(item.get("source") or "").strip()
            try:
                w = int(item.get("width")) if item.get("width") is not None else None
            except Exception:
                w = None
            try:
                h = int(item.get("height")) if item.get("height") is not None else None
            except Exception:
                h = None
            if w is not None and h is not None:
                dims = f"{w}x{h}"
            elif w is not None:
                dims = f"{w}w"
            elif h is not None:
                dims = f"{h}h"
            else:
                dims = "dimensions unknown"
            domain = self._host(page or direct)
            if not source:
                source = domain or "unknown source"
            safe_title = title.replace("[", "\\[").replace("]", "\\]")
            if page:
                lines.append(f"{number}. **[{safe_title}]({page})** - {dims} - {source}")
            elif direct:
                lines.append(f"{number}. **[{safe_title}]({direct})** - {dims} - {source}")
            else:
                lines.append(f"{number}. **{safe_title}** - {dims} - {source}")
            if direct:
                lines.append(f"   - Image: {direct}")
            if thumbnail and thumbnail != direct:
                lines.append(f"   - Thumbnail: {thumbnail}")
            if page:
                lines.append(f"   - Page: {page}")
            if domain:
                lines.append(f"   - Domain: {domain}")
        return "\n".join(lines).strip()[:12000]

    def semantic_search(
        self,
        query: str,
        phrases: List[str],
        profile: str = "balanced",
    ) -> str:
        """
        Search the live web and return citation-ready, relevant passages.

        The tool runs one or more web queries, fetches pages concurrently,
        extracts readable content, and chunks it on paragraph and sentence
        boundaries. It ranks passages with BM25 plus a cheap Qwen3 embedding,
        uses reciprocal-rank fusion, and applies source-diverse MMR selection.
        Search snippets are retained when a page cannot be fetched. Use the
        returned source numbers when you cite evidence.

        Args:
            query: Concise web-search query with names, dates, and keywords.
            phrases: Concepts or answer details to emphasize during retrieval.
            profile: One of instant, concise, balanced, comprehensive, or exhaustive.
        """
        started = time.monotonic()
        query = re.sub(r"\s+", " ", str(query or "")).strip()[:600]
        phrases = [
            re.sub(r"\s+", " ", str(phrase)).strip()[:300]
            for phrase in (phrases or [])
            if str(phrase).strip()
        ][:10]
        if not query:
            return "Search error: query is empty."
        if profile not in PROFILES:
            return (
                f"Search error: unknown profile '{profile}'. Available profiles: "
                + ", ".join(PROFILES)
            )

        config = dict(self._defaults)
        config.update(PROFILES[profile])
        variants = self._query_variants(query, phrases, int(config["query_count"]))
        results, search_errors = self._discover(variants, int(config["top_n"]))
        if not results:
            detail = f" ({search_errors[0]})" if search_errors else ""
            return "No web search results were found." + detail

        documents, fetched_count = self._fetch_results(results, config)
        if not documents:
            return "Search results were found, but no readable pages or snippets were available."

        chunks = self._make_chunks(documents, config)
        if not chunks:
            return "Search results were found, but no usable text passages were extracted."

        expanded_query = query
        if phrases:
            expanded_query += "\nRelevant answer concepts: " + "; ".join(phrases)
        selected, dense_used = self._hybrid_rank(chunks, expanded_query, config)
        elapsed = time.monotonic() - started
        snippets = sum(1 for document in documents if document["is_snippet"])
        diagnostics = (
            f"{elapsed:.2f}s; profile={profile}; queries={len(variants)}; "
            f"results={len(results)}; fetched_pages={fetched_count}; "
            f"snippet_fallbacks={snippets}; candidate_passages={len(chunks)}; "
            f"selected_passages={len(selected)}; "
            f"ranking={'BM25+dense RRF/MMR' if dense_used else 'BM25 RRF fallback'}"
        )
        if search_errors:
            diagnostics += f"; failed_queries={len(search_errors)}"
        return self._format_results(chunks, selected, int(config["max_chars"]), diagnostics)


@llm.hookimpl
def register_tools(register):
    web_search = WebSearch()
    register(web_search.semantic_search, "semantic_search")
    register(web_search.fetch_url_contents, "fetch_url_contents")
    register(web_search.extract_url_contents, "extract_url_contents")
    register(web_search.image_search, "image_search")
