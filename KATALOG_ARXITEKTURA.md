# Katalog arxitekturasi: OX-system → baza → juda tez qidiruv

> **Maqsad:** 5000+ (keyin 50 000 gacha) mahsulotni qo'ng'iroq paytida 10 ms ichida topish; OX'dan har 30 daqiqada sinxronlash; ishlab chiqaruvchi saytlaridan mahsulot tarkibini yig'ish.
> **Holat:** taklif (2026-10-16), egasi tasdiqlashi kerak. Ochiq savollar: [SAVOLLAR.md](SAVOLLAR.md) "Katalog" bo'limi.

## 1. Qisqa javob

**PostgreSQL**, lekin qo'ng'iroq paytida bot bazaga umuman so'rov yubormaydi.

- **Baza (manba):** PostgreSQL. Bir vaqtda uch xil yozuvchi bo'ladi: OX sinxroni (har 30 daqiqa), sayt yig'uvchi (scraper) va dashboard. SQLite bir vaqtda bitta yozuvchini ko'taradi, Postgres esa ko'pini. Bundan tashqari Postgres'da `pg_trgm` (xato yozilgan so'zni topish), full-text qidiruv va `jsonb` (har xil xususiyatlar) bor, va keyin platformaga ko'chishda baza o'zgarmaydi: platforma ham Postgres 18.
- **Tezlik:** 5000 qatorda Postgres ham, SQLite ham indeks bilan 1 ms dan tez ishlaydi. Tezlikni bazaning nomi emas, **algoritm** beradi. Shuning uchun bot ishga tushganda va har sinxrondan keyin butun katalogni **xotiraga** (RAM) yuklaydi va shu yerda qidiradi: **1-5 ms**. 50 000 mahsulotda ham ~20-60 MB RAM va bir necha ms.
- **Saytlardan olingan tarkib:** OX jadvaliga emas, **alohida jadvalga** (`product_specs`) yoziladi. Sabablari: OX sinxroni ustidan yozib yubormasligi kerak; yangilanish tezligi boshqacha (OX 30 daqiqa, sayt 1-3 kun); har faktning manbasi (qaysi sayt, qachon) saqlanishi kerak; noto'g'ri bog'langan ma'lumotni sinxronga tegmasdan o'chirish mumkin bo'lishi kerak.

## 2. Umumiy sxema

```text
 OX-system ──(har 30 daq, API yoki eksport)──> sync_ox ──> PostgreSQL: products, stock, prices
                                                   │                 │
 Ishlab chiqaruvchi saytlari ──(1-3 kunda)──> scrape_specs ──> product_specs (+ ko'rib chiqish navbati)
                                                   │                 │
 Qo'lda (ketmon va h.k.) ──(dashboard / CSV)──────────────────> product_specs (source = manual)
                                                                     │
                                       sinxron tugadi → NOTIFY catalog_changed
                                                                     v
                         bot jarayoni: CatalogIndex (RAM) ──> tool'lar: mahsulot_qidir, qoldiq, tarkib
                                (qo'ng'iroq paytida faqat RAM, bazaga so'rov yo'q)
```

## 3. Jadvallar (PostgreSQL)

| Jadval | Asosiy ustunlar | Vazifasi |
|---|---|---|
| `locations` | `id`, `code` (`hub`, `spoke2`, `office`), `name_uz`, `name_ru`, `address_uz`, `address_ru`, `landmark`, `hours`, `lat`, `lon` | ofis, omborxona, do'konlar |
| `products` | `ox_id` (PK), `sku`, `barcode`, `name_raw` (OX'dagi nom), `name_uz`, `name_ru`, `category`, `brand`, `manufacturer`, `color`, `size_text`, `unit` (dona, metr, kg, qop, m², m³ ...), `sold_by` (`piece`/`pack`/`weight`/`meter`), `price`, `price_wholesale`, `currency`, `active`, `ox_updated_at`, `row_hash`, `synced_at` | OX'dagi mahsulot (har 30 daqiqada yangilanadi) |
| `stock` | `ox_id`, `location_id`, `qty`, `reserved`, `synced_at`; PK (`ox_id`, `location_id`) | qaysi do'konda/omborda nechta bor |
| `product_aliases` | `ox_id`, `alias`, `lang`, `source` (`manual`, `translit`, `stt_miss`, `slang`) | sinonimlar: "armatura" / "арматура" / "temir", STT tez-tez xato eshitadigan shakllar |
| `spec_sources` | `id`, `manufacturer`, `base_url`, `parser` (`jsonld`, `css`, `pdf`), `refresh_days`, `robots_ok`, `last_ok`, `last_error` | ishlab chiqaruvchi saytlari ro'yxati |
| `product_specs` | `ox_id`, `field` (`tarkib`, `ishlab_chiqaruvchi`, `mamlakat`, `material`, `standart`, `qollanilishi`, `kafolat` ...), `value_uz`, `value_ru`, `source` (`site`/`manual`), `source_id`, `url`, `fetched_at`, `confidence`, `approved` | mahsulot tarkibi va xususiyatlari (manbasi bilan) |
| `spec_review_queue` | `ox_id`, `candidate_url`, `extracted`, `confidence`, `status` | ishonch past bo'lsa odam tasdiqlaydi |
| `sync_runs` | `job`, `started_at`, `finished_at`, `ok`, `rows_in`, `rows_changed`, `error` | har sinxron natijasi (alert va "ma'lumot eskirdi" uchun) |

Indekslar: `products(name_raw gin_trgm_ops)`, `product_aliases(alias gin_trgm_ops)`, `products(category)`, `products(brand)`, `stock(location_id)`. Bular admin/dashboard qidiruvi va zaxira yo'l uchun; bot RAM'dagi indeksdan foydalanadi.

## 4. OX sinxroni (har 30 daqiqa)

- **Qanday tortamiz:** OX API bo'lsa API orqali, bo'lmasa avtomatik eksport (Excel/CSV) orqali. Bu OX bilan aniqlanadi ([SAVOLLAR.md](SAVOLLAR.md) K1-K5).
- **Jadvallash:** siz "DAG" dedingiz. Agar Airflow allaqachon ishlab turgan bo'lsa, shu yerda DAG qilamiz. Bo'lmasa bitta job uchun Airflow og'ir: `systemd timer` yoki `cron` + `sync_ox.py` yetarli va ishonchliroq. Qaysi biri ishlatiladi, egasi hal qiladi.
- **POYDEVOR qoidalari (7-oltin qoida):**
  1. Xato bo'lsa jarayon nol bo'lmagan exit kod bilan tugaydi va alert yuboriladi.
  2. `last_ok` alohida saqlanadi; 2 soatdan eski bo'lsa "katalog eskirdi" alerti.
  3. **Kamayish himoyasi (shrink guard):** yangi ro'yxat oldingisining 60 % idan kam bo'lsa, eski ma'lumot saqlanadi va job xato bilan tugaydi. OX yarim javob qaytarsa, katalog yarmi o'chib ketmaydi.
  4. Faqat o'zgargan qatorlar yoziladi (`row_hash`), hammasi bitta tranzaksiyada.
- Sinxron tugagach `NOTIFY catalog_changed` yuboriladi; bot indeksni fonda qayta quradi va tayyor bo'lgach bir lahzada almashtiradi. Davom etayotgan qo'ng'iroq to'xtamaydi.

## 5. Juda tez qidiruv algoritmi (bot ichida, RAM)

Mijoz gapiradi → STT matn beradi (xatoli bo'lishi mumkin: "armatura o'n ikki", "цемент м500", "plastik truba yigirma"). Qidiruv bosqichlari:

1. **Normallashtirish:** kichik harf; kirill → lotin (OX nomlari kirillcha bo'lsa ham); `o'`/`g'` turli apostroflari bir xil; tinish belgilari olib tashlanadi; so'z bilan aytilgan raqam → son ("o'n ikki" → 12, "двадцать" → 20); birliklar bir xil shaklga ("millimetr", "мм", "mm" → `mm`; "metr", "м" → `m`).
2. **Atributlarni ajratish:** o'lcham (12 mm, 20x20, M500), rang ("oq", "kulrang", "белый"), brend, filial ("Cho'lpondagi do'konda bormi") → filtr sifatida.
3. **Nomzodlarni topish** (bir vaqtda uch usul):
   - so'zlar bo'yicha teskari indeks (token → mahsulotlar ro'yxati);
   - harf uchliklari (trigram) bo'yicha xatoga chidamli moslik (RapidFuzz, C tilida, juda tez);
   - `product_aliases` sinonimlari.
4. **Baho:** so'z mosligi + xatoga chidamli o'xshashlik + atribut mosligi (o'lcham, rang) + omborda bor bo'lsa qo'shimcha ball + mashhurlik (ko'p so'raladigan). Eng yaxshi 3 tasi qaytariladi.
5. **Aniqlashtirish:** natijalar yaqin bo'lsa, bot savol beradi: "12 millimetrli armatura bor, 10 yoki 14 kerakmi?". Taxmin qilib noto'g'ri mahsulotni aytmaydi.

Taxminiy tezlik: 5000 mahsulotda 1-3 ms, 50 000 da 5-15 ms. POYDEVOR §5.4 dagi qidiruv byudjeti (10-25 ms) bilan yaxshi sig'adi.

**LLM uchun tool'lar:**

| Tool | Kirish | Chiqish |
|---|---|---|
| `mahsulot_qidir` | so'rov matni, ixtiyoriy o'lcham/rang/filial | top-3: nom, narx, birlik, qayerda nechta bor |
| `qoldiq` | mahsulot id, filial | aniq soni va qaysi do'konda |
| `mahsulot_tarkibi` | mahsulot id | tasdiqlangan `product_specs` (manbasi bilan); bo'lmasa "aniq ma'lumot yo'q" |

Muhim qoida: tarkib topilmasa, bot **o'ylab topmaydi** ("bu haqda aniq ma'lumotni mutaxassisimiz aytadi", lead yoziladi). Omborda 0 bo'lsa, "mavjud emas" deb kesib qo'ymaydi: "hozir omborda tugagan, keltirish muddatini menejer aytadi yoki o'xshashini taklif qilaman" deydi (Adamari saboqi).

## 6. Mahsulot tarkibini saytlardan yig'ish

1. **Saytlar ro'yxati** (`spec_sources`): OX'dagi brend/ishlab chiqaruvchi maydonidan avtomatik ro'yxat chiqariladi, keyin egasi har brendning rasmiy saytini tasdiqlaydi (masalan plastik quvur ishlab chiqaruvchisi, sement zavodi, bo'yoq brendi).
2. **Yig'ish** (har sayt uchun `refresh_days` = 1 yoki 2-3 kun, tunda 02:00-05:00):
   - avval sahifadagi tuzilgan ma'lumot (`schema.org Product`, JSON-LD) olinadi; yo'q bo'lsa sayt uchun yozilgan CSS-parser yoki PDF texnik varaqa;
   - `robots.txt` va sayt shartlari hurmat qilinadi, so'rovlar sekin (har saytga sekundiga 1 tadan oshmaydi);
   - mahsulot OX'dagi mahsulotga brend + model/artikul + o'lcham bo'yicha bog'lanadi.
3. **Tuzilgan maydonlarga ajratish:** matn LLM yordamida (qo'ng'iroqdan tashqarida, fonda) `tarkib`, `material`, `mamlakat`, `standart` kabi maydonlarga ajratiladi va o'zbek/rus tiliga keltiriladi.
4. **Ishonch:** bog'lanish ishonchi past bo'lsa → `spec_review_queue` ga tushadi, dashboard'da odam tasdiqlaydi. Bot faqat `approved = true` faktlarni aytadi.
5. **Qo'lda yasalgan va brendsiz mollar** (ketmon, belkurak, oddiy asboblar): sayti yo'q. Ular uchun dashboard'da yoki CSV orqali qo'lda qisqa tavsif yoziladi (material, qayerda yasalgan, qo'llanilishi). Bot shuni aytadi.
6. **Yangilanish:** har yig'ishda o'zgargan faktlar yangi versiya sifatida yoziladi; saytdan yo'qolgan fakt darhol o'chirilmaydi, "eskirgan" deb belgilanadi va dashboard'da ko'rsatiladi.

## 7. Qayerda ishlaydi va platformaga ko'chish

- Hozir: eski usulda (Sun'ning `sunop` dvigateli nusxasi) + yangi `catalog/` va `specs/` modullari + Postgres. Dvigatel fayllari Sun bilan bir xil qoladi; Kumush Nur'ga xos narsalar faqat konfiguratsiya, kompaniya matni va katalog modulida bo'ladi.
- Keyin platformaga ko'chganda: jadval tuzilmasi platformadagi `inventory_items` / `kb_facts` / `sync_runs` ga mos qilib tanlangan; `sync_ox` platformada `inventory_ox` plaginiga, `scrape_specs` esa `specs_web` plaginiga aylanadi. Kod bir marta yoziladi va keyin OX ishlatadigan boshqa do'konlarga ham ishlaydi.
