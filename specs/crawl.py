"""
Bitta manbani yig'ish: sitemap / boshlang'ich sahifalar -> mahsulot sahifalari -> ajratish -> bog'lash -> navbat.

  await crawl_source(src, store, matcher, fetcher) -> SourceReport
  process_item(...)   — bitta ajratilgan mahsulot: bog'lash, eski faktlar bilan solishtirish, navbat / avto-tasdiq
  plan(src)           — tarmoqsiz reja (specs_run.py --dry-run)

Tartib:
  - har sahifa: robots.txt, SSRF, kechikish — fetch.Fetcher ichida; holat (ETag, Last-Modified, sha256) omborda;
  - mahsulot sahifasi o'zgarmagan (304 yoki sha256 o'sha) — qayta ajratilmaydi;
  - bog'lanmagan (katalogda yo'q) mahsulot navbatga TUSHMAYDI (ishlab chiqaruvchining hamma moli bizda sotilmaydi);
  - avto-tasdiq faqat: manbada auto_approve = true, ishonch >= 0.85, noaniqlik yo'q, xavfli qiymat (telefon, sayt)
    yo'q. Qolgan hamma narsa — odam tasdiqlaydi (POYDEVOR 11.1 #18);
  - saytdan yo'qolgan fakt — stale (o'chirilmaydi), o'zgargan — yangi nomzod (eski tasdiqlangani turadi);
  - manba muvaffaqiyatli bo'lsa last_ok yangilanadi, aks holda faqat last_attempt va last_error (7-oltin qoida).
"""

import asyncio
import logging
from collections import deque
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

from .extract import ExtractedItem, extract, risky_value, sitemap_urls
from .fetch import XML_TYPES, Fetcher
from .manbalar import Source
from .match import AUTO_THRESHOLD, CatalogMatcher
from .store import SpecStore, now_iso

log = logging.getLogger("specs.crawl")

MIN_QUEUE_SCORE = 0.45          # bundan past — bizning katalogda yo'q mahsulot, navbatga tushmaydi
MAX_SITEMAPS = 20
MAX_QUEUE_FACTOR = 20           # navbatdagi URL'lar soni <= max_pages * shu
ERROR_RATIO_FAIL = 0.5          # sahifalarning yarmidan ko'pi xato — manba muvaffaqiyatsiz
MAX_LIST_DEPTH = 3              # ro'yxat sahifalari start_urls dan shuncha qadamgacha (mahsulot havolasi — doim)


@dataclass
class SourceReport:
    source_id: str
    started_at: str = ""
    finished_at: str = ""
    ok: bool = False
    error: str = ""
    robots_ok: bool | None = None
    pages: int = 0
    fetched: int = 0
    not_modified: int = 0
    unchanged_pages: int = 0
    product_pages: int = 0
    errors: int = 0
    error_kinds: dict = field(default_factory=dict)
    items: int = 0
    unmatched: int = 0
    unchanged_items: int = 0
    queued: int = 0
    auto_approved: int = 0
    stale_facts: int = 0
    restored_facts: int = 0
    approved_facts: int = 0

    @property
    def snapshot_changed(self) -> bool:
        """Bot ko'radigan faktlar o'zgardi (tasdiq, eskirish yoki qaytish) — snapshot qayta quriladi."""
        return bool(self.approved_facts or self.stale_facts or self.restored_facts)

    def to_dict(self) -> dict:
        return asdict(self)


def plan(src: Source) -> dict:
    """Tarmoqsiz: nima yig'ilishi rejalashtirilgan (dry-run)."""
    return {"id": src.id, "manufacturer": src.manufacturer, "enabled": src.enabled, "placeholder": src.placeholder,
            "parser": src.parser, "refresh_days": src.refresh_days, "delay_secs": src.delay_secs,
            "max_pages": src.max_pages, "auto_approve": src.auto_approve, "start_urls": list(src.start_urls),
            "sitemaps": list(src.sitemaps), "hosts": sorted(src.allowed_hosts), "warnings": list(src.warnings)}


async def _call(fn, *args, **kw):
    return await asyncio.to_thread(fn, *args, **kw)


async def process_item(item: ExtractedItem, src: Source, store: SpecStore, matcher: CatalogMatcher,
                       rep: SourceReport, *, page_hash: str = "", fetched_at: str = "") -> str:
    """Natija: 'bosh' | 'boglanmadi' | 'ozgarmagan' | 'navbat' | 'takror' | 'avto'."""
    rep.items += 1
    if not item.fields and not item.datasheets:
        return "bosh"
    mres = matcher.match(item, source_brands=src.brands)
    if mres.best is None or mres.best.score < MIN_QUEUE_SCORE:
        rep.unmatched += 1
        return "boglanmadi"
    best = mres.best
    refresh = await _call(store.refresh_from_page, item.url, [best.product_id],
                          {f: {"value": v.value, "value_uz": v.value_uz, "value_ru": v.value_ru}
                           for f, v in item.fields.items()})
    rep.stale_facts += len(refresh["stale"])
    rep.restored_facts += len(refresh.get("restored", []))
    if not refresh["changed"] and not refresh["new"] and not (item.datasheets and not item.fields):
        rep.unchanged_items += 1
        return "ozgarmagan"
    risky = sorted(f for f, v in item.fields.items() if risky_value(v.value))
    reasons = []
    if best.score < AUTO_THRESHOLD:
        reasons.append("past_ishonch")
    if mres.ambiguous:
        reasons.append("noaniq")
    if risky:
        reasons.append("xavfli_qiymat")
    if refresh["changed"]:
        reasons.append("ozgargan")
    if not src.auto_approve:
        reasons.append("avto_ochiq")
    if not item.fields:
        reasons.append("faqat_hujjat")
    entry = {
        "source_id": src.id, "manufacturer": src.manufacturer, "url": item.url, "page_hash": page_hash,
        "fetched_at": fetched_at or now_iso(), "product_id": best.product_id, "product_name": best.name,
        "confidence": best.score, "ambiguous": mres.ambiguous,
        "candidates": [m.to_dict() for m in mres.candidates], "extracted": item.to_dict(),
        "facts_hash": item.facts_hash(), "reasons": reasons, "risky_fields": risky,
        "changed_fields": refresh["changed"], "new_fields": refresh["new"],
    }
    qid, created = await _call(store.queue_add, entry)
    if not created:
        return "takror"
    rep.queued += 1
    if src.auto_approve and mres.auto_ok() and not risky and item.fields:
        n = await _call(store.approve, qid, by=f"avto:{src.id}", publish=False)   # snapshot — oxirida bir marta
        rep.auto_approved += 1
        rep.approved_facts += n
        return "avto"
    return "navbat"


async def _sitemap_seeds(src: Source, fetcher: Fetcher, rep: SourceReport) -> list[str]:
    pages: list[str] = []
    todo = deque(src.sitemaps)
    seen: set[str] = set()
    while todo and len(seen) < MAX_SITEMAPS:
        sm = todo.popleft()
        if sm in seen:
            continue
        seen.add(sm)
        res = await fetcher.fetch(sm, delay=src.delay_secs, allowed_hosts=src.allowed_hosts, accept=XML_TYPES)
        rep.pages += 1
        if not res.ok:
            rep.errors += 1
            rep.error_kinds[res.error] = rep.error_kinds.get(res.error, 0) + 1
            continue
        rep.fetched += 1
        urls, nested = sitemap_urls(res.text)
        todo.extend(u for u in nested if src.url_allowed(u))
        pages.extend(u for u in urls if src.url_allowed(u) and src.is_product_url(u))
    return pages


async def crawl_source(src: Source, store: SpecStore, matcher: CatalogMatcher, fetcher: Fetcher, *,
                       max_pages: int | None = None) -> SourceReport:
    rep = SourceReport(source_id=src.id, started_at=now_iso())
    limit = int(max_pages or src.max_pages)
    if src.placeholder:
        rep.error = "namuna manba (haqiqiy sayt emas) — egasi manzilni tasdiqlasin"
        return await _finish(src, store, rep)
    run_id = None
    try:
        await _call(store.register_source, src)
        run_id = await _call(store.run_start, src.id)
        rep.robots_ok, _ = await fetcher.robots(src.base_url)
        product_q: deque[tuple[str, int]] = deque()       # (url, chuqurlik)
        other_q: deque[tuple[str, int]] = deque()
        for u in await _sitemap_seeds(src, fetcher, rep):
            product_q.append((u, 0))
        for u in src.start_urls:
            (product_q if src.is_product_url(u) and src.url_include else other_q).append((u, 0))
        visited: set[str] = set()
        while (product_q or other_q) and rep.pages < limit:
            url, depth = product_q.popleft() if product_q else other_q.popleft()
            if url in visited or not src.url_allowed(url):
                continue
            visited.add(url)
            await _crawl_page(url, depth, src, store, matcher, fetcher, rep, visited, product_q, other_q, limit)
    except Exception as e:                           # kutilmagan xato — manba muvaffaqiyatsiz, job davom etadi
        log.exception("manba %s: kutilmagan xato", src.id)
        rep.error = f"{type(e).__name__}: {e}"[:300]
    if not rep.error:
        if rep.robots_ok is False and rep.fetched == 0:
            rep.error = "robots.txt yig'ishga ruxsat bermadi"
        elif rep.pages and rep.fetched == 0 and rep.not_modified == 0:
            rep.error = f"hech bir sahifa olinmadi ({rep.error_kinds})"
        elif rep.pages and rep.errors > rep.pages * ERROR_RATIO_FAIL:
            rep.error = f"xatolar ko'p: {rep.errors}/{rep.pages} ({rep.error_kinds})"
    return await _finish(src, store, rep, run_id)


async def _crawl_page(url, depth, src, store, matcher, fetcher, rep, visited, product_q, other_q, limit) -> None:
    state = await _call(store.page_get, url) or {}
    was_product = state.get("kind") == "product"
    res = await fetcher.fetch(url, delay=src.delay_secs, allowed_hosts=src.allowed_hosts,
                              etag=state.get("etag", "") if was_product else "",
                              last_modified=state.get("last_modified", "") if was_product else "")
    rep.pages += 1
    ts = now_iso()
    if not res.ok:
        rep.errors += 1
        rep.error_kinds[res.error] = rep.error_kinds.get(res.error, 0) + 1
        await _call(store.page_set, url, {"checked_at": ts, "last_error": f"{res.error} {res.detail}".strip()})
        return
    if res.not_modified:
        rep.not_modified += 1
        await _call(store.page_set, url, {"checked_at": ts, "last_error": ""})
        return
    rep.fetched += 1
    if was_product and state.get("sha256") == res.sha256:
        rep.unchanged_pages += 1
        await _call(store.page_set, url, {"checked_at": ts, "last_error": "", "etag": res.etag,
                                          "last_modified": res.last_modified})
        return
    page = await asyncio.to_thread(extract, res.text, res.final_url, src.parser, src.lang)   # CPU — loop to'smasin
    kind = "product" if page.items and src.is_product_url(res.final_url) else "list"
    cap = limit * MAX_QUEUE_FACTOR
    for link in page.links:
        if link in visited or not src.url_allowed(link) or len(product_q) + len(other_q) >= cap:
            continue
        if src.url_include and src.is_product_url(link):
            product_q.append((link, 0))
        elif (kind == "list" or not src.url_include) and depth + 1 <= MAX_LIST_DEPTH:
            other_q.append((link, depth + 1))             # mahsulot sahifasidan "Yangiliklar"ga o'tilmaydi
    if kind == "product":
        rep.product_pages += 1
        for item in page.items:
            await process_item(item, src, store, matcher, rep, page_hash=res.sha256, fetched_at=ts)
    await _call(store.page_set, url, {
        "kind": kind, "etag": res.etag, "last_modified": res.last_modified, "sha256": res.sha256,
        "fetched_at": ts, "checked_at": ts, "final_url": res.final_url, "last_error": "", "source_id": src.id,
        "items": len(page.items)})


async def _finish(src: Source, store: SpecStore, rep: SourceReport, run_id=None) -> SourceReport:
    rep.finished_at = now_iso()
    rep.ok = not rep.error
    data = {"last_attempt": rep.finished_at, "last_error": rep.error, "robots_ok": rep.robots_ok,
            "last_report": {k: v for k, v in rep.to_dict().items() if k not in ("source_id",)}}
    if rep.ok:
        data["last_ok"] = rep.finished_at
    await _call(store.source_set, src.id, data)
    if run_id is not None:
        await _call(store.run_finish, run_id, src.id, rep.to_dict())
    return rep


def is_due(src: Source, store: SpecStore, now: datetime | None = None) -> bool:
    from .manbalar import due
    return due(src, store.source_get(src.id).get("last_ok"), now or datetime.now(timezone.utc))
