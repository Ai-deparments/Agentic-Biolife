"""
Odobli yig'uvchi (httpx, async): ishlab chiqaruvchi saytidan bitta sahifani xavfsiz olish.

  Fetcher.fetch(url, delay=, allowed_hosts=, etag=, last_modified=) -> FetchResult

Himoyalar (har biri testda, tests/test_specs.py):
  - faqat http/https, 80/443 port, manzilda login:parol yo'q;
  - SSRF: host DNS orqali tekshiriladi, BIRORTA manzili xususiy/loopback/link-local/rezerv bo'lsa — so'rov yo'q;
    yo'naltirish (redirect) o'zimiz kuzatamiz va HAR qadam qayta tekshiriladi; ulangandan keyin haqiqiy server IP
    (network_stream.server_addr) ham tekshiriladi (DNS rebinding);
  - robots.txt (urllib.robotparser): taqiq — so'rov yo'q; Crawl-delay / Request-rate hurmat qilinadi;
    401/403 yoki 5xx/tarmoq xatosi — hammasi taqiq deb olinadi (RFC 9309), 404 — cheklov yo'q;
  - bitta hostga so'rovlar orasida kamida `delay` soniya (manbalar.MIN_DELAY_SECS = 1);
  - hajm chegarasi: Content-Length va o'qilgan (ochilgan gzip) baytlar; ortig'i o'qilmaydi;
  - shartli so'rov: If-None-Match / If-Modified-Since -> 304 = o'zgarmagan (not_modified);
  - kontent turi: HTML (va sitemap uchun XML); PDF va rasmlar yuklanmaydi.

Xato ko'tarmaydi: natija FetchResult.error ('robots', 'ssrf', 'sxema', 'port', 'host', 'dns', 'hajm', 'turi',
'redirect', 'timeout', 'tarmoq', 'http_404' ...). Tarmoq va soat sinov uchun almashtiriladi (transport, resolver,
sleep, clock) — testlar internetsiz.
"""

import asyncio
import hashlib
import ipaddress
import re
import socket
import time
import urllib.robotparser
import zlib
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit, urlunsplit

import httpx

BOT_NAME = "KumushNurSpecsBot"
BOT_VERSION = "1.0"
HTML_TYPES = ("text/html", "application/xhtml+xml")
XML_TYPES = ("application/xml", "text/xml", "application/rss+xml", "text/plain")
ALLOWED_PORTS = (None, 80, 443)
ROBOTS_MAX_BYTES = 512_000
MAX_CRAWL_DELAY = 120.0          # robots.txt bundan katta kechikish so'rasa — sayt amalda yig'ishga yopiq
REDIRECTS = (301, 302, 303, 307, 308)
_NAT64 = ipaddress.ip_network("64:ff9b::/96")
_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9_\-:.]+)""", re.I)


def user_agent(kontakt: str) -> str:
    """Odobli User-Agent: bot nomi + egasining aloqa manzili (manbalar.toml [umumiy] kontakt / SPECS_KONTAKT)."""
    k = re.sub(r"[\r\n()]", " ", kontakt or "").strip() or "kontakt yo'q"
    return f"{BOT_NAME}/{BOT_VERSION} (+mahsulot tarkibi uchun; {k})"


@dataclass
class FetchResult:
    url: str
    final_url: str = ""
    status: int = 0                  # 0 — so'rov yuborilmadi (himoya to'xtatdi yoki tarmoq xatosi)
    ok: bool = False
    not_modified: bool = False
    content: bytes = b""
    text: str = ""
    content_type: str = ""
    etag: str = ""
    last_modified: str = ""
    sha256: str = ""
    error: str = ""
    detail: str = ""
    elapsed_ms: int = 0


def ip_public(ip_text: str) -> bool:
    """Faqat global (internetdagi) manzil — True. Xususiy, loopback, link-local, CGNAT, multicast, rezerv — False.
    IPv6 ichidagi IPv4 (::ffff:127.0.0.1, 6to4, NAT64, Teredo) ham tekshiriladi."""
    try:
        ip = ipaddress.ip_address(str(ip_text).split("%", 1)[0].strip("[]"))
    except ValueError:
        return False
    if ip.version == 6:
        inner = ip.ipv4_mapped or ip.sixtofour
        if inner is None and ip.teredo:
            inner = ip.teredo[1]
        if inner is None and ip in _NAT64:
            inner = ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF)
        if inner is not None and not ip_public(str(inner)):
            return False
    return bool(ip.is_global and not ip.is_multicast and not ip.is_reserved and not ip.is_unspecified
                and not ip.is_loopback and not ip.is_link_local and not ip.is_private)


async def default_resolve(host: str, port: int) -> list[str]:
    """Event loop'ni to'smaydigan DNS (loop.getaddrinfo — o'z oqimida)."""
    loop = asyncio.get_running_loop()
    infos = await loop.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return sorted({str(i[4][0]) for i in infos})


def decode_html(content: bytes, content_type: str = "") -> str:
    """Kodlash: Content-Type charset -> BOM -> <meta charset> -> utf-8 -> cp1251 (ruscha eski saytlar)."""
    candidates: list[str] = []
    m = re.search(r"charset\s*=\s*[\"']?([A-Za-z0-9_\-:.]+)", content_type or "", re.I)
    if m:
        candidates.append(m.group(1))
    if content.startswith(b"\xef\xbb\xbf"):
        candidates.insert(0, "utf-8-sig")
    mm = _META_CHARSET.search(content[:4096])
    if mm:
        candidates.append(mm.group(1).decode("ascii", "ignore"))
    candidates += ["utf-8", "cp1251"]
    for enc in candidates:
        try:
            return content.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return content.decode("utf-8", "replace")


def _origin(url: str) -> str:
    p = urlsplit(url)
    return urlunsplit((p.scheme, p.netloc.lower(), "", "", ""))


def _peer_ip(resp: httpx.Response) -> str | None:
    ns = resp.extensions.get("network_stream")
    if ns is None:
        return None
    try:
        addr = ns.get_extra_info("server_addr")
    except Exception:
        return None
    return str(addr[0]) if addr else None


class _BadContent(Exception):
    def __init__(self, error: str, detail: str = ""):
        super().__init__(detail or error)
        self.error, self.detail = error, detail


class Fetcher:
    def __init__(self, *, kontakt: str = "", max_bytes: int = 3_000_000, timeout: float = 20.0,
                 max_redirects: int = 5, transport: httpx.AsyncBaseTransport | None = None,
                 resolver=None, sleep=None, clock=None, respect_robots: bool = True):
        self.user_agent = user_agent(kontakt)
        self.max_bytes = int(max_bytes)
        self.timeout = float(timeout)
        self.max_redirects = int(max_redirects)
        self.respect_robots = respect_robots
        self._transport = transport
        self._resolve = resolver or default_resolve
        self._sleep = sleep or asyncio.sleep
        self._clock = clock or time.monotonic
        self._client: httpx.AsyncClient | None = None
        self._robots: dict[str, tuple[urllib.robotparser.RobotFileParser | None, bool, float]] = {}
        self._next_at: dict[str, float] = {}
        self._host_locks: dict[str, asyncio.Lock] = {}
        self.requests = 0                    # haqiqatda yuborilgan so'rovlar (hisobot va test uchun)

    async def __aenter__(self) -> "Fetcher":
        self._client = httpx.AsyncClient(
            transport=self._transport, follow_redirects=False, trust_env=False, http2=False,
            timeout=httpx.Timeout(self.timeout, connect=min(10.0, self.timeout)),
            limits=httpx.Limits(max_connections=4, max_keepalive_connections=2),
            headers={"User-Agent": self.user_agent, "Accept-Encoding": "gzip, deflate",
                     "Accept-Language": "uz, ru;q=0.9, en;q=0.5"})
        return self

    async def __aexit__(self, *exc) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    # ── Manzil tekshiruvi (SSRF) ─────────────────────────────────────────────────────────────────────────────────
    async def check_target(self, url: str, allowed_hosts=None) -> tuple[str, str]:
        """('', '') — ruxsat; aks holda (xato turi, tafsilot). So'rov yuborishdan oldin HAR manzil uchun."""
        try:
            p = urlsplit(url)
            port = p.port
        except ValueError as e:
            return "sxema", f"noto'g'ri manzil: {e}"
        if p.scheme not in ("http", "https"):
            return "sxema", f"faqat http/https: {p.scheme or '-'}"
        host = (p.hostname or "").lower().rstrip(".")
        if not host:
            return "host", "host yo'q"
        if p.username or p.password:
            return "sxema", "manzilda login/parol"
        if port not in ALLOWED_PORTS:
            return "port", f"port {port}"
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal", ".lan", ".home.arpa")):
            return "ssrf", f"ichki nom: {host}"
        literal = True
        try:
            ipaddress.ip_address(host.strip("[]"))
            ips = [host.strip("[]")]
        except ValueError:
            literal, ips = False, []
        if literal and not ip_public(ips[0]):
            return "ssrf", f"xususiy/ichki manzil {ips[0]}"
        if allowed_hosts is not None and host not in allowed_hosts:
            return "host", f"boshqa sayt: {host}"           # begona hostni DNS'da ham so'ramaymiz
        if not literal:
            try:
                ips = await self._resolve(host, port or (443 if p.scheme == "https" else 80))
            except (OSError, UnicodeError) as e:
                return "dns", f"{host}: {e}"
        if not ips:
            return "dns", f"{host}: manzil topilmadi"
        bad = [ip for ip in ips if not ip_public(ip)]
        if bad:
            return "ssrf", f"{host} -> xususiy/ichki manzil {bad[0]}"
        return "", ""

    # ── robots.txt ───────────────────────────────────────────────────────────────────────────────────────────────
    async def robots(self, url: str) -> tuple[bool, float]:
        """(ruxsatmi, robots so'ragan kechikish). Bitta ishga tushirishda har origin uchun bir marta olinadi."""
        origin = _origin(url)
        if origin not in self._robots:
            self._robots[origin] = await self._load_robots(origin)
        rp, allow_all, rdelay = self._robots[origin]
        if rp is None:
            return allow_all, rdelay
        return rp.can_fetch(BOT_NAME, url), rdelay

    async def _load_robots(self, origin: str):
        res = await self._get(origin + "/robots.txt", delay=1.0, allowed_hosts=None, accept=None,
                              max_bytes=ROBOTS_MAX_BYTES)
        if res.status in (401, 403):
            return None, False, 0.0
        if 400 <= res.status < 500:
            return None, True, 0.0                       # robots.txt yo'q — cheklov yo'q
        if not res.ok:
            return None, False, 0.0                      # 5xx / tarmoq / ssrf / hajm — ehtiyot: hammasi taqiq
        rp = urllib.robotparser.RobotFileParser()
        rp.parse(res.text.splitlines())
        rdelay = 0.0
        try:
            cd = rp.crawl_delay(BOT_NAME)
            if cd:
                rdelay = float(cd)
            rr = rp.request_rate(BOT_NAME)
            if rr and rr.requests:
                rdelay = max(rdelay, float(rr.seconds) / float(rr.requests))
        except (TypeError, ValueError, ZeroDivisionError):
            pass
        if rdelay > MAX_CRAWL_DELAY:
            return None, False, rdelay
        return rp, True, rdelay

    # ── Kechikish (har host uchun) ───────────────────────────────────────────────────────────────────────────────
    async def _throttle(self, host: str) -> None:
        wait = self._next_at.get(host, 0.0) - self._clock()
        if wait > 0:
            await self._sleep(wait)

    # ── Asosiy ───────────────────────────────────────────────────────────────────────────────────────────────────
    async def fetch(self, url: str, *, delay: float = 1.0, allowed_hosts=None, etag: str = "",
                    last_modified: str = "", accept=HTML_TYPES, max_bytes: int | None = None) -> FetchResult:
        """Bitta sahifa (robots.txt + SSRF + kechikish + hajm). allowed_hosts — manba saytlari (yo'naltirish ham)."""
        return await self._get(url, delay=delay, allowed_hosts=allowed_hosts, etag=etag,
                               last_modified=last_modified, accept=accept, max_bytes=max_bytes,
                               robots=self.respect_robots)

    async def _get(self, url: str, *, delay: float, allowed_hosts, accept, etag: str = "",
                   last_modified: str = "", max_bytes: int | None = None, robots: bool = False) -> FetchResult:
        if self._client is None:
            raise RuntimeError("Fetcher 'async with' ichida ishlatiladi")
        t0 = self._clock()
        limit = int(max_bytes or self.max_bytes)
        res = FetchResult(url=url, final_url=url)
        current = url
        hosts = frozenset(h.lower() for h in allowed_hosts) if allowed_hosts is not None else None
        for _hop in range(self.max_redirects + 1):
            res.final_url = current
            err, detail = await self.check_target(current, hosts)
            if err:
                res.error, res.detail = err, detail
                return self._done(res, t0)
            eff_delay = max(float(delay), 0.0)
            if robots:
                allowed, rdelay = await self.robots(current)
                if not allowed:
                    res.error, res.detail = "robots", f"robots.txt taqiqlagan: {current}"
                    return self._done(res, t0)
                eff_delay = max(eff_delay, rdelay)
            host = (urlsplit(current).hostname or "").lower()
            lock = self._host_locks.setdefault(host, asyncio.Lock())
            async with lock:
                await self._throttle(host)
                try:
                    nxt = await self._request(current, res, limit, accept, etag, last_modified)
                finally:
                    self._next_at[host] = self._clock() + eff_delay
            if nxt is None:
                return self._done(res, t0)
            current = nxt
        res.error, res.detail = "redirect", f"{self.max_redirects} dan ko'p yo'naltirish"
        return self._done(res, t0)

    async def _request(self, url: str, res: FetchResult, limit: int, accept, etag: str,
                       last_modified: str) -> str | None:
        """Bitta HTTP so'rov. Yo'naltirish bo'lsa — keyingi manzil, aks holda None (natija res ichida)."""
        headers = {"Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.5" if accept == HTML_TYPES
                   else "*/*"}
        if etag:
            headers["If-None-Match"] = etag
        if last_modified:
            headers["If-Modified-Since"] = last_modified
        self.requests += 1
        try:
            async with asyncio.timeout(self.timeout * 2):
                async with self._client.stream("GET", url, headers=headers) as resp:
                    res.status = resp.status_code
                    peer = _peer_ip(resp)
                    if peer is not None and not ip_public(peer):
                        res.error, res.detail = "ssrf", f"server manzili ichki: {peer}"
                        return None
                    if resp.status_code in REDIRECTS:
                        loc = resp.headers.get("location", "").strip()
                        if not loc:
                            res.error, res.detail = "redirect", "Location yo'q"
                            return None
                        return urljoin(url, loc)
                    res.etag = resp.headers.get("etag", "")
                    res.last_modified = resp.headers.get("last-modified", "")
                    res.content_type = resp.headers.get("content-type", "")
                    if resp.status_code == 304:
                        res.ok = res.not_modified = True
                        res.etag = res.etag or etag
                        res.last_modified = res.last_modified or last_modified
                        return None
                    if resp.status_code >= 400:
                        res.error = f"http_{resp.status_code}"
                        return None
                    if resp.status_code != 200:
                        res.error, res.detail = "http", f"kutilmagan holat {resp.status_code}"
                        return None
                    mime = res.content_type.split(";", 1)[0].strip().lower()
                    if accept and mime and mime not in accept:
                        res.error, res.detail = "turi", f"kontent turi {mime}"
                        return None
                    cl = resp.headers.get("content-length", "")
                    if cl.isdigit() and int(cl) > limit:
                        res.error, res.detail = "hajm", f"Content-Length {cl} > {limit}"
                        return None
                    res.content = await self._read_limited(resp, limit)
        except _BadContent as e:
            res.error, res.detail = e.error, e.detail
            res.content = b""
            return None
        except (TimeoutError, httpx.TimeoutException):
            res.error, res.detail = "timeout", f"{self.timeout:.0f} s"
            return None
        except httpx.HTTPError as e:
            res.error, res.detail = "tarmoq", f"{type(e).__name__}: {e}"[:300]
            return None
        except (httpx.InvalidURL, UnicodeError, ValueError) as e:      # buzuq Location / IDNA
            res.error, res.detail = "sxema", f"{type(e).__name__}: {e}"[:300]
            return None
        res.sha256 = hashlib.sha256(res.content).hexdigest()
        res.text = decode_html(res.content, res.content_type)
        res.ok = True
        return None

    @staticmethod
    async def _read_limited(resp: httpx.Response, limit: int) -> bytes:
        """Xom baytlar o'zimiz ochamiz (gzip/deflate) — ochilgan hajm ham chegaralanadi (gzip bombasi)."""
        try:                                             # javob allaqachon o'qilgan (masalan soxta transport)
            ready = resp.content
        except httpx.ResponseNotRead:
            ready = None
        if ready is not None:
            if len(ready) > limit:
                raise _BadContent("hajm", f"{limit} baytdan katta")
            return bytes(ready)
        enc = resp.headers.get("content-encoding", "").strip().lower()
        if enc in ("", "identity"):
            decoder = None
        elif enc in ("gzip", "x-gzip"):
            decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
        elif enc == "deflate":
            decoder = zlib.decompressobj()
        else:
            raise _BadContent("turi", f"Content-Encoding {enc}")
        buf = bytearray()
        raw_total = 0
        first = True
        async for chunk in resp.aiter_raw():
            raw_total += len(chunk)
            if raw_total > limit:
                raise _BadContent("hajm", f"{limit} baytdan katta")
            if decoder is None:
                buf += chunk
            else:
                try:
                    data = decoder.decompress(chunk, limit + 1 - len(buf))
                except zlib.error:
                    if enc == "deflate" and first:              # ba'zi serverlar "xom" deflate yuboradi
                        decoder = zlib.decompressobj(-zlib.MAX_WBITS)
                        data = decoder.decompress(chunk, limit + 1 - len(buf))
                    else:
                        raise _BadContent("tarmoq", "buzilgan siqilgan ma'lumot") from None
                buf += data
                if decoder.unconsumed_tail:
                    raise _BadContent("hajm", f"ochilgani {limit} baytdan katta")
            first = False
            if len(buf) > limit:
                raise _BadContent("hajm", f"{limit} baytdan katta")
        return bytes(buf)

    def _done(self, res: FetchResult, t0: float) -> FetchResult:
        res.elapsed_ms = int((self._clock() - t0) * 1000)
        return res
