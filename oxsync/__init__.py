"""
OX-system -> baza -> bot snapshot sinxroni (Kumush Nur, QURILISH_REJASI.md §1, KATALOG_ARXITEKTURA.md §3-4).

  models.py     yagona mahsulot modeli (Product) va normallashtirish (birlik, valyuta, son, matn, kirill->lotin kalit)
  locations.py  joylar (KOMPANIYA.md §2: office, hub, spoke2) va OX lokatsiyasi -> bizning kod moslash
  client.py     OX API token bilan async o'qish (sahifalash, qayta urinish, 401/402/403 -> to'xtash)
  excel.py      OX eksporti (.xlsx) o'qish: ru/uz/en sarlavhalar, joy bo'yicha ustunlar, papkadagi eng yangi fayl
  db.py         CatalogDB: PgCatalogDB (asosiy) va SqliteCatalogDB (sinov va Postgres'siz zaxira)
  snapshot.py   data/katalog.json: §1 formatida, atomar yozish (.tmp + os.replace)

CLI: sync_ox.py (har 30 daqiqada systemd timer ishga tushiradi; ichki jadvallagich yo'q).
Qo'ng'iroq yo'lida bu paket ishlatilmaydi: bot faqat snapshot faylini o'qiydi.
"""

JOB = "ox_sync"                     # sync_runs.job / sync_state.job
