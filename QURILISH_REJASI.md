# Qurilish rejasi va kelishuvlar (Kumush Nur boti)

> **Maqsad:** botni bir necha ishchi (agent) parallel quradi; bu fayl ularning umumiy shartnomasi. Hamma ishchi shu fayldagi nom, format va API'larga AYNAN amal qiladi.
> **Holat:** 2026-10-16. Asos: Sun-Hightech `sunop` @ 23a8000 (commit `a67d822`).
> **Egasining qarorlari (2026-10-16):** ROP = AI agent; bot faqat savol-javob (buyurtma qabul qilmaydi); perechisleniye (shartnoma/bank o'tkazmasi) so'rovi → Telegram orqali menejerga; oddiy mijozlar so'rovi → dashboard (bizning CRM); server = Sun/Adamari serveri (alohida foydalanuvchi, port va servislar bilan); OX = API token (kelguncha Excel import).

## 0. Asosiy qoidalar

1. **Dvigatel o'zgarmaydi.** `sunop/voicelab.py`, `vl_call.py`, `vl_llm.py`, `guards.py`, `lang.py`, `xotira.py`, `audiosocket.py`, `rtp.py`, `nutq.py`, `text_utils.py`, `alert.py`, `jurnal.py` Sun bilan bir xil qoladi. Faqat zarur, kichik "ilgak" (hook) qo'shilishi mumkin: har biri `# KUMUSH:` izohi bilan belgilanadi va [docs/DVIGATEL_OZGARISHLARI.md](docs/DVIGATEL_OZGARISHLARI.md) ga yoziladi (keyin Sun'ga ham qaytarish uchun).
2. **Kompaniyaga xos narsa** faqat: `sunop/business.py`, `sunop/prompts.py`, `sunop/tools.py`, `sunop/personas.py`, `sunop/config.py` dagi standart qiymatlar, `.env`, yangi modullar.
3. **Qo'ng'iroq paytida baza yo'q.** Bot katalogni JSON snapshot'dan RAM'ga yuklaydi; Postgres'ga faqat `sync_ox`, `specs` va dashboard ulanadi. Qo'ng'iroq yo'lida bloklovchi I/O yo'q (`asyncio.to_thread`).
4. **Testlar internetsiz** (`python -m tests`; Sun runner'ining tarmoq bloki). Har yangi modulga test. Real OX, real Uztelecom, real VoiceLab chaqiruvi testda yo'q.
5. **Sirlar** faqat `.env` da; kodda, testda, logda, git'da yo'q. `.env.example` da faqat `<...>`.
6. **Bot o'ylab topmaydi:** narx, qoldiq, tarkib faqat katalogdan; bo'lmasa halol javob + murojaat.
7. Python 3.12 (Sun serveri bilan bir xil). Kod identifikatorlari Sun uslubida (o'zbekcha nomlar mumkin), izohlar o'zbekcha.

## 1. Katalog snapshot (`data/katalog.json`): yagona format

`sync_ox` har muvaffaqiyatli sinxrondan keyin (va `specs` tasdiqlangan fakt qo'shganda) **atomar** yozadi (`.tmp` + `os.replace`). Bot faqat shu faylni o'qiydi.

```json
{
  "version": 1,
  "generated_at": "2026-10-16T12:00:00+05:00",
  "source": "ox_api | ox_excel | fixture",
  "locations": [
    {"code": "hub", "name_uz": "Markaziy omborxona va 1-do'kon", "name_ru": "...", "address_uz": "...", "address_ru": "...", "hours": "08:00-21:00"}
  ],
  "products": [
    {
      "id": "ox:12345",
      "sku": "A-100", "barcode": "4780000000000",
      "name": "Труба ПП 20мм белая",
      "name_uz": "PP quvur 20 mm oq", "name_ru": "Труба ПП 20 мм белая",
      "category": "Quvurlar", "brand": "Kalde", "manufacturer": "Kalde",
      "color": "oq", "size_text": "20 mm",
      "unit": "dona | metr | kg | qop | m2 | m3 | rulon | litr | komplekt",
      "sold_by": "piece | pack | weight | meter | unknown",
      "price": 12000, "price_wholesale": null, "currency": "UZS",
      "active": true,
      "stock": {"hub": 340, "spoke2": 25},
      "aliases": ["polipropilen truba", "пп труба"],
      "specs": [{"field": "tarkib", "value_uz": "...", "value_ru": "...", "source": "site | manual", "url": "...", "fetched_at": "..."}]
    }
  ]
}
```

`specs` ichida faqat **tasdiqlangan** (`approved`) faktlar. `stock` kalitlari = `locations[].code`.

## 2. Qidiruv: `sunop/katalog.py` (sof modul, I/O yo'q)

```python
@dataclass(frozen=True)
class Hit:
    product: dict          # snapshot'dagi mahsulot
    score: float           # 0..1
    matched: tuple[str, ...]

class CatalogIndex:
    @classmethod
    def from_snapshot(cls, snap: dict) -> "CatalogIndex": ...
    def search(self, query: str, *, lang: str = "uz", size: str | None = None,
               color: str | None = None, location: str | None = None, limit: int = 3) -> list[Hit]: ...
    def get(self, product_id: str) -> dict | None: ...
    def locations(self) -> list[dict]: ...
    def stats(self) -> dict: ...          # mahsulotlar soni, generated_at, source

def normalize(text: str) -> str: ...      # kichik harf, kirill->lotin, o'/g' apostroflari, raqam so'zlari->son, birliklar
def extract_attrs(text: str) -> dict: ... # {"size": "20 mm", "color": "oq", "brand": ...}
```

`sunop/katalog_snapshot.py`: `load(path) -> CatalogIndex | None`; `class KatalogStore` (`current()`, `async start_watch(path, interval=60)`: fayl `mtime` o'zgarsa fonda qayta quradi va bir lahzada almashtiradi; xato bo'lsa eski indeks qoladi va alert).
Tezlik maqsadi: 5000 mahsulotda `search` p95 <= 5 ms, 50 000 da <= 15 ms (benchmark testi). Kutubxona: `rapidfuzz`.

## 3. Murojaatlar: `sunop/murojaat.py`

SQLite (jurnal bilan bir bazada, `config.DB_PATH`):

```sql
CREATE TABLE IF NOT EXISTS murojaatlar (
  id INTEGER PRIMARY KEY,
  call_id TEXT, created_at TEXT NOT NULL, phone TEXT, lang TEXT,
  turi TEXT NOT NULL CHECK (turi IN ('shikoyat','qaytarish','b2b','savol','hr','rop')),
  holat TEXT NOT NULL DEFAULT 'yangi' CHECK (holat IN ('yangi','jarayonda','hal_qilindi','yopildi')),
  mazmun TEXT NOT NULL,          -- JSON
  izoh TEXT                      -- dashboard'dagi xodim izohi
);
```

API: `saqla(turi, mazmun: dict, *, call_id, phone, lang) -> int` (sinxron; engine'dan `asyncio.to_thread` bilan); `royxat(...)`, `holat_ozgartir(id, holat, izoh)` (dashboard uchun); `async b2b_telegram(mazmun, phone)`: `B2B_TG_TOKEN`/`B2B_TG_CHAT` ga xabar (raqam to'liq; menejer qayta qo'ng'iroq qiladi), xatoda qayta urinish va alert, qo'ng'iroqni kuttirmaydi.

## 4. LLM tool'lari (`sunop/tools.py`)

| Tool | Turi | Kirish | Natija |
|---|---|---|---|
| `mahsulot_qidir` | lookup | `sorov`, `olcham?`, `rang?`, `filial?` | top-3: nom, narx (so'z bilan aytiladigan), birlik, qaysi joyda bor/yo'q |
| `mahsulot_tarkibi` | lookup | `mahsulot_id` | tasdiqlangan `specs`; bo'lmasa `{"ok": false, "how_to_say": "aniq ma'lumotni mutaxassisimiz aytadi"}` |
| `qaytarish_tekshir` | lookup | `mahsulot_id?`, `tavsif`, `sotilgan_usul?` (`piece/pack/weight/meter`), `nuqson_bor?`, `ishlatilgan?`, `qadoq_saqlangan?`, `chek_bor?`, `kun_otgan?` | qaysi qoida (10 kunlik almashtirish / metraj istisnosi / texnik murakkab tovar / nuqsonli tovar) va muloyim tushuntirish; yakuniy qaror do'konniki |
| `murojaat_saqla` | action | `turi` (`shikoyat/qaytarish/savol/hr`), `mazmun` (obyekt) | `{ok}` |
| `b2b_sorov` | action | `kompaniya`, `kontakt_ismi`, `mahsulotlar`, `hajm?`, `izoh?` | Telegram'ga menejerga + `murojaat(b2b)` |
| `rop_ulash` | action | `sabab` | ROP personasiga o'tish (5-bo'lim) + `murojaat(rop)` |
| `end_call` | terminal | (Sun'dagi) | |

HR so'rovi: prompt qoidasi bo'yicha javob (Eltuzar Kamolov, @else_kamolov, +998 93 529 14 33, avval Telegram'dan) + `murojaat_saqla(turi="hr")`.

## 5. ROP (AI agent)

- `rop_ulash` chaqirilganda: operator (Gulnoza) "Hozir sizni savdo bo'limimiz rahbariga ulayman" iborasini aytadi → ~1 s pauza → shu qo'ng'iroqning o'zida **persona almashadi**: ovoz `VL_TTS_VOICE_ROP` (standart `Lola`, egasi keyin tanlaydi), ism `ROP_ISMI` (standart: ism yo'q, "savdo bo'limi rahbari"), system prompt ROP rejimiga o'tadi (vakolat: shikoyatni to'liq qabul qilish, kechirim, keyingi qadamni va'da qilish faqat "rahbariyat bog'lanadi" darajasida; chegirma va qaytarishni va'da qilmaydi), suhbat tarixi saqlanadi; ROP keshdan salomlashadi.
- Bu dvigatelga kichik ilgak talab qiladi (`# KUMUSH:` belgisi bilan, minimal).
- Hamma ROP suhbati `murojaat(rop)` + shikoyat bo'lsa `murojaat(shikoyat)` sifatida dashboard'ga yoziladi.

## 6. Sozlamalar (`.env`, `config.py`)

`KOMPANIYA_NOMI=KUMUSH NUR`, `BRIDGE_PORT=9095`, `CALLS_DIR=/var/lib/asterisk/calls_kumush`, `DATA_DIR` (standart `data/`), DB fayli `data/kumush.db`, `KATALOG_SNAPSHOT=data/katalog.json`, `ROP_ISMI`, `VL_TTS_VOICE=Gulnoza`, `VL_TTS_VOICE_RU=Gulnoza`, `VL_TTS_VOICE_ROP=Lola`, `B2B_TG_TOKEN`, `B2B_TG_CHAT`, `ALERT_TG_TOKEN`, `ALERT_TG_CHAT`, `DATABASE_URL`, `OX_BASE_URL` (`https://<subdomen>.ox-sys.com`), `OX_API_TOKEN`, `OX_LOCATION_MAP` (JSON: `{"hub": "<ox_location_id>", "spoke2": "<...>"}`), `OX_EXCEL_DIR`, `DASHBOARD_HOST=127.0.0.1`, `DASHBOARD_PORT=8095`, `DASHBOARD_USER`, `DASHBOARD_PAROL_HASH`. Odoo, chiquvchi dialer va CRM_JONLI **o'chiq**.
To'liq ro'yxat (har modul o'qiydigan har kalit, standart qiymati bilan) — yagona [.env.example](.env.example); `tests/test_kumush_deploy.py` kod o'qiydigan kalit namunada borligini tekshiradi (integratsiya, 2026-10-16).

## 7. Modullar va egalari (parallel ish, fayllar kesishmaydi)

| Ishchi | Fayllar | Natija |
|---|---|---|
| **W1 bot** | `sunop/business.py`, `prompts.py`, `tools.py`, `personas.py`, `murojaat.py`, `qaytarish.py`, `config.py` (qo'shimchalar), engine ilgaklari (`vl_call.py`, `vl_llm.py` minimal), `.env.example`, `tests/test_kumush_*.py`, Sun'ga xos testlarni moslash | Kumush operatori, tool'lar, ROP, murojaatlar |
| **W2 katalog** | `sunop/katalog.py`, `sunop/katalog_snapshot.py`, `tests/test_katalog*.py`, `tests/katalog_fixture.py`, `tools_dev/katalog_bench.py` | tez qidiruv + sintetik 5000/50000 katalog |
| **W3 sync** | `oxsync/` (client, excel, db, snapshot), `sync_ox.py`, `sql/001_katalog.sql`, `tests/test_sync_ox.py` | OX → Postgres → snapshot, kamayish himoyasi, `sync_runs` |
| **W4 dashboard** | `dashboard/` (FastAPI + shablonlar), `tests/test_dashboard.py` | qo'ng'iroqlar, murojaatlar (shikoyat, qaytarish, B2B, ROP), mijozlar, mahsulot qidiruvi, tarkib tasdiqlash |
| **W5 tarkib** | `specs/` (manbalar, yig'uvchi, JSON-LD, moslash, qo'lda CSV), `specs_run.py`, `tests/test_specs.py` | saytlardan tarkib + tasdiqlash navbati |
| **W6 deploy** | `deploy/kumush/` (systemd, o'rnatish skripti, Asterisk PJSIP/dialplan shabloni Uztelecom uchun), `ORNATISH.md` | umumiy serverga ajratilgan o'rnatish |

Umumiy test buyrug'i: `python -m tests` (Sun runner'i; yangi test modullari `tests/` ga qo'shiladi va runner ularni topadi).
