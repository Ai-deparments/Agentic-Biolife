"""
Mahsulot tarkibi (spec) ishlab chiqaruvchi saytlaridan: yig'ish, ajratish, katalogga bog'lash, tasdiqlash navbati.

Qo'ng'iroq yo'lida ISHLAMAYDI: alohida jarayon (specs_run.py, tunda 02:00-05:00 taymer bilan). Bot faqat
tasdiqlangan (approved) faktlarni katalog snapshot'idan (data/katalog.json -> products[].specs) o'qiydi.

  manbalar.py — saytlar ro'yxati (specs/manbalar.toml): parser turi, refresh_days 1..3, delay >= 1 s, enabled
  fetch.py    — httpx (async) yig'uvchi: robots.txt, SSRF himoyasi, hajm chegarasi, ETag/Last-Modified, sha256
  extract.py  — schema.org Product JSON-LD, OpenGraph/meta, "nom: qiymat" jadvallari (html.parser, yangi kutubxonasiz)
  match.py    — katalog mahsulotiga bog'lash: brend + gtin/sku/model + o'lcham tokenlari, ishonch 0..1
  store.py    — ombor API'si (open_store, JsonSpecStore: data/specs_*.json) va snapshot qayta qurish
  store_db.py — katalog bazasidagi ombor (W3 oxsync.db: spec_review_queue, product_specs, spec_sources)
  manual.py   — qo'lda CSV (ketmon, belkurak ...): source=manual, darhol tasdiqlangan
  crawl.py    — bitta manbani yig'ish (yuqoridagilarni birlashtiradi); CLI — specs_run.py

Qoidalar (KATALOG_ARXITEKTURA.md §6, POYDEVOR 11.1 #18): narx, qoldiq va aksiya saytdan OLINMAYDI; fakt faqat odam
tasdiqlagandan keyin botga chiqadi (auto_approve — har manba uchun egasi yoqadi, standart o'chiq).
"""

FIELDS = ("tarkib", "material", "ishlab_chiqaruvchi", "mamlakat", "standart", "qollanilishi", "kafolat",
          "ogirlik", "olcham")

__all__ = ["FIELDS"]
