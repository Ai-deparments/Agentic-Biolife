"""
Ishlab chiqaruvchi saytlari ro'yxati (specs/manbalar.toml). Har manba: ishlab chiqaruvchi, brendlar, base_url,
boshlang'ich sahifalar yoki sitemap, parser turi (jsonld | table | pdf-link), refresh_days (1..3), enabled,
max_pages, delay_secs (>= 1 s, saytga sekundiga 1 tadan ko'p so'rov yo'q), auto_approve (standart o'chiq).

  load(path)            — TOML -> Config (manbalar + umumiy sozlamalar); xatolar bitta ManbaError'da
  due(src, last_ok, now) — refresh_days o'tdimi (oxirgi MUVAFFAQIYATLI yig'ishdan, POYDEVOR 7-oltin qoida)

Manzil tekshiruvi: faqat http(s), login:parol yo'q, start_urls/sitemap — o'sha sayt (yoki extra_hosts) ichida.
Namuna manzillar (.example, .invalid, .test, <...>) hech qachon yig'ilmaydi — egasi haqiqiy saytni tasdiqlaguncha.
"""

import os
import re
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import urlsplit

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_PATH = os.path.join(BASE_DIR, "specs", "manbalar.toml")

PARSERS = ("jsonld", "table", "pdf-link")
LANGS = ("", "uz", "ru", "en")
MIN_DELAY_SECS = 1.0
REFRESH_MIN, REFRESH_MAX = 1, 3
MAX_PAGES_LIMIT = 5000
KONTAKT_NAMUNA = "<kontakt: egasi kiritadi>"
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
_PLACEHOLDER_SUFFIXES = (".example", ".invalid", ".test", ".localhost", ".local")
_PLACEHOLDER_HOSTS = {"example.com", "example.org", "example.net", "localhost"}


class ManbaError(ValueError):
    """manbalar.toml noto'g'ri — hamma xato bir xabarda (egasi bir martada tuzatsin)."""


@dataclass(frozen=True)
class Source:
    id: str
    manufacturer: str
    base_url: str
    brands: tuple[str, ...] = ()
    start_urls: tuple[str, ...] = ()
    sitemaps: tuple[str, ...] = ()
    parser: str = "jsonld"
    refresh_days: int = 2
    enabled: bool = False
    max_pages: int = 200
    delay_secs: float = 2.0
    auto_approve: bool = False
    url_include: tuple[str, ...] = ()
    url_exclude: tuple[str, ...] = ()
    lang: str = ""
    extra_hosts: tuple[str, ...] = ()
    note: str = ""
    warnings: tuple[str, ...] = field(default=(), compare=False)

    @property
    def host(self) -> str:
        return (urlsplit(self.base_url).hostname or "").lower()

    @property
    def allowed_hosts(self) -> frozenset[str]:
        h = self.host
        alt = h[4:] if h.startswith("www.") else "www." + h
        return frozenset({h, alt, *(x.lower() for x in self.extra_hosts)})

    @property
    def placeholder(self) -> bool:
        """Namuna manba (haqiqiy sayt emas) — yig'uvchi unga hech qachon so'rov yubormaydi."""
        return any(is_placeholder_url(u) for u in (self.base_url, *self.start_urls, *self.sitemaps))

    def url_allowed(self, url: str) -> bool:
        """Sahifa shu manbaniki va url_include/url_exclude filtridan o'tadimi."""
        try:
            p = urlsplit(url)
        except ValueError:
            return False
        if p.scheme not in ("http", "https") or (p.hostname or "").lower() not in self.allowed_hosts:
            return False
        path = p.path + (("?" + p.query) if p.query else "")
        if any(re.search(rx, path) for rx in self.url_exclude):
            return False
        return True

    def is_product_url(self, url: str) -> bool:
        """url_include berilgan bo'lsa — mahsulot sahifasi shablonimi; berilmagan bo'lsa har sahifa nomzod."""
        if not self.url_include:
            return True
        p = urlsplit(url)
        path = p.path + (("?" + p.query) if p.query else "")
        return any(re.search(rx, path) for rx in self.url_include)


@dataclass(frozen=True)
class Config:
    sources: tuple[Source, ...]
    kontakt: str = KONTAKT_NAMUNA
    max_bytes: int = 3_000_000
    timeout_secs: float = 20.0
    max_redirects: int = 5
    path: str = ""

    @property
    def kontakt_ok(self) -> bool:
        k = (self.kontakt or "").strip()
        return bool(k) and "<" not in k and ">" not in k

    def get(self, source_id: str) -> Source | None:
        return next((s for s in self.sources if s.id == source_id), None)


def is_placeholder_url(url: str) -> bool:
    if "<" in url or ">" in url:
        return True
    host = (urlsplit(url).hostname or "").lower()
    return host in _PLACEHOLDER_HOSTS or host.endswith(_PLACEHOLDER_SUFFIXES)


def check_url(url: str) -> str:
    """Bo'sh satr — yaroqli; aks holda sabab (manba sozlamasi uchun, yig'uvchida SSRF tekshiruvi alohida)."""
    if not isinstance(url, str) or not url.strip():
        return "bo'sh manzil"
    try:
        p = urlsplit(url.strip())
        port = p.port
    except ValueError as e:
        return f"noto'g'ri manzil ({e})"
    if p.scheme not in ("http", "https"):
        return f"faqat http/https ruxsat ({p.scheme or 'sxemasiz'})"
    if not p.hostname:
        return "host yo'q"
    if p.username or p.password:
        return "manzilda login/parol bo'lmasin"
    if port not in (None, 80, 443):
        return f"port {port} ruxsat etilmagan (faqat 80/443)"
    return ""


def _strs(v, name: str, errs: list[str], where: str) -> tuple[str, ...]:
    if v is None or v == "":
        return ()
    if isinstance(v, str):
        v = [v]
    if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
        errs.append(f"{where}: '{name}' satr yoki satrlar ro'yxati bo'lsin")
        return ()
    return tuple(x.strip() for x in v if x.strip())


def _source(raw: dict, idx: int, errs: list[str]) -> Source | None:
    where = f"manba #{idx + 1}"
    if not isinstance(raw, dict):
        errs.append(f"{where}: jadval ([[manba]]) bo'lsin")
        return None
    sid = str(raw.get("id", "")).strip()
    where = f"manba '{sid or idx + 1}'"
    n0 = len(errs)
    warns: list[str] = []
    if not _ID_RE.match(sid):
        errs.append(f"{where}: id kichik lotin harf/raqam/-/_ bo'lsin (masalan 'kalde-quvur')")
    manufacturer = str(raw.get("manufacturer", "")).strip()
    if not manufacturer:
        errs.append(f"{where}: 'manufacturer' bo'sh")
    base_url = str(raw.get("base_url", "")).strip()
    why = check_url(base_url)
    if why:
        errs.append(f"{where}: base_url — {why}")
    parser = str(raw.get("parser", "jsonld")).strip().lower()
    if parser not in PARSERS:
        errs.append(f"{where}: parser {parser!r} — faqat {', '.join(PARSERS)}")
    start_urls = _strs(raw.get("start_urls"), "start_urls", errs, where)
    sitemaps = _strs(raw.get("sitemap", raw.get("sitemaps")), "sitemap", errs, where)
    if not start_urls and not sitemaps:
        errs.append(f"{where}: start_urls yoki sitemap kerak")
    brands = _strs(raw.get("brands"), "brands", errs, where) or ((manufacturer,) if manufacturer else ())
    extra_hosts = _strs(raw.get("extra_hosts"), "extra_hosts", errs, where)
    url_include = _strs(raw.get("url_include"), "url_include", errs, where)
    url_exclude = _strs(raw.get("url_exclude"), "url_exclude", errs, where)
    for rx in (*url_include, *url_exclude):
        try:
            re.compile(rx)
        except re.error as e:
            errs.append(f"{where}: regex {rx!r} noto'g'ri ({e})")
    try:
        refresh = int(raw.get("refresh_days", 2))
    except (TypeError, ValueError):
        errs.append(f"{where}: refresh_days butun son bo'lsin")
        refresh = 2
    if not REFRESH_MIN <= refresh <= REFRESH_MAX:
        warns.append(f"refresh_days {refresh} -> {min(max(refresh, REFRESH_MIN), REFRESH_MAX)} (1..3 kun)")
        refresh = min(max(refresh, REFRESH_MIN), REFRESH_MAX)
    try:
        delay = float(raw.get("delay_secs", 2.0))
    except (TypeError, ValueError):
        errs.append(f"{where}: delay_secs son bo'lsin")
        delay = 2.0
    if delay < MIN_DELAY_SECS:
        warns.append(f"delay_secs {delay} -> {MIN_DELAY_SECS} (saytga sekundiga 1 tadan ko'p so'rov yo'q)")
        delay = MIN_DELAY_SECS
    try:
        max_pages = int(raw.get("max_pages", 200))
    except (TypeError, ValueError):
        errs.append(f"{where}: max_pages butun son bo'lsin")
        max_pages = 200
    if not 1 <= max_pages <= MAX_PAGES_LIMIT:
        warns.append(f"max_pages {max_pages} -> 1..{MAX_PAGES_LIMIT}")
        max_pages = min(max(max_pages, 1), MAX_PAGES_LIMIT)
    lang = str(raw.get("lang", "")).strip().lower()
    if lang not in LANGS:
        errs.append(f"{where}: lang faqat uz/ru/en yoki bo'sh")
    for key in ("enabled", "auto_approve"):
        if key in raw and not isinstance(raw[key], bool):
            errs.append(f"{where}: '{key}' true/false bo'lsin")
    src = Source(
        id=sid, manufacturer=manufacturer, base_url=base_url, brands=brands, start_urls=start_urls,
        sitemaps=sitemaps, parser=parser, refresh_days=refresh, enabled=raw.get("enabled", False) is True,
        max_pages=max_pages, delay_secs=delay, auto_approve=raw.get("auto_approve", False) is True,
        url_include=url_include, url_exclude=url_exclude, lang=lang, extra_hosts=extra_hosts,
        note=str(raw.get("note", "")).strip(), warnings=tuple(warns))
    if len(errs) == n0 and not why:
        for u in (*start_urls, *sitemaps):
            w = check_url(u)
            if w:
                errs.append(f"{where}: {u} — {w}")
            elif (urlsplit(u).hostname or "").lower() not in src.allowed_hosts:
                errs.append(f"{where}: {u} — boshqa sayt (base_url hosti yoki extra_hosts bo'lsin)")
    if src.auto_approve and src.placeholder:
        errs.append(f"{where}: namuna manbada auto_approve yoqilmaydi")
    return src if len(errs) == n0 else None


def parse(data: dict, path: str = "") -> Config:
    errs: list[str] = []
    umumiy = data.get("umumiy", {}) or {}
    if not isinstance(umumiy, dict):
        errs.append("[umumiy] jadval bo'lsin")
        umumiy = {}
    raw_sources = data.get("manba", []) or []
    if not isinstance(raw_sources, list):
        errs.append("[[manba]] ro'yxat bo'lsin")
        raw_sources = []
    sources: list[Source] = []
    for i, raw in enumerate(raw_sources):
        s = _source(raw, i, errs)
        if s is not None:
            sources.append(s)
    ids = [s.id for s in sources]
    for dup in sorted({x for x in ids if ids.count(x) > 1}):
        errs.append(f"manba id takrorlangan: {dup}")
    try:
        max_bytes = int(umumiy.get("max_bytes", 3_000_000))
        timeout = float(umumiy.get("timeout_secs", 20))
        max_redirects = int(umumiy.get("max_redirects", 5))
    except (TypeError, ValueError):
        errs.append("[umumiy]: max_bytes/timeout_secs/max_redirects son bo'lsin")
        max_bytes, timeout, max_redirects = 3_000_000, 20.0, 5
    if errs:
        raise ManbaError("; ".join(errs))
    kontakt = os.getenv("SPECS_KONTAKT", "").strip() or str(umumiy.get("kontakt", KONTAKT_NAMUNA)).strip()
    return Config(sources=tuple(sources), kontakt=kontakt, max_bytes=min(max(max_bytes, 10_000), 20_000_000),
                  timeout_secs=min(max(timeout, 2.0), 120.0), max_redirects=min(max(max_redirects, 0), 10), path=path)


def load(path: str | None = None) -> Config:
    path = path or os.getenv("SPECS_MANBALAR", "").strip() or DEFAULT_PATH
    try:
        with open(path, "rb") as f:
            data = tomllib.load(f)
    except FileNotFoundError:
        raise ManbaError(f"manbalar fayli topilmadi: {path}") from None
    except tomllib.TOMLDecodeError as e:
        raise ManbaError(f"{path}: TOML xato ({e})") from None
    return parse(data, path)


def _parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def due(source: Source, last_ok: str | None, now: datetime | None = None) -> bool:
    """Oxirgi muvaffaqiyatli yig'ishdan refresh_days o'tgan bo'lsa (yoki hech yig'ilmagan bo'lsa) — True.
    Bir necha soat erta ishga tushsa ham (taymer 02:30, oldingi yig'ish 03:10) kun hisobiga kiradi."""
    last = _parse_iso(last_ok)
    if last is None:
        return True
    now = now or datetime.now(timezone.utc)
    return now - last >= timedelta(days=source.refresh_days) - timedelta(hours=3)
