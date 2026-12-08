# Qurilish rejasi va kelishuvlar (Biolife boti)

> **Maqsad:** botni bir necha ishchi parallel quradi; bu fayl ularning umumiy shartnomasi. Hamma ishchi shu fayldagi nom, format va API'larga AYNAN amal qiladi.
> **Holat:** 2026-10-21. Asos: Kumush Nur (`D:\kumush_nur` @ a63c761 + 2026-10-17 ishchi o'zgarishlari), u esa Sun-Hightech `sunop` @ 23a8000 dvigateli. Biolife git'idagi birinchi commit — o'zgartirishsiz nusxa.
> **Kompaniya faktlari:** [KOMPANIYA.md](KOMPANIYA.md). Ochiq savollar: [SAVOLLAR.md](SAVOLLAR.md).

## Kumush'dan farqi (bir qarashda)

| | Kumush Nur | Biolife |
|---|---|---|
| Mahsulot | ~5000, OX katalogi, RAM qidiruv | **4 ta**, `kompaniya/mahsulotlar.json` (narx, eng kam miqdor, bonus) |
| Bot nima qiladi | faqat savol-javob | **buyurtma qabul qiladi** (mahsulot, miqdor, manzil, telefon, to'lov) |
| Yo'nalish | faqat kiruvchi | **kiruvchi + chiquvchi** (sayt/Instagram lidlariga) |
| Xabarlar | B2B → menejer Telegram | **hamma buyurtma va murojaat → Telegram guruh** |
| Eskalatsiya | ROP (AI persona) | **bosh operator (odam)**: jonli ulash (opsiya) yoki qayta qo'ng'iroq |
| Til | uz + ru | uz (ruscha — minimal, mijozni yo'qotmaslik uchun) |
| Yozuv | yo'q | **ha**: Asterisk MixMonitor, dashboard'da tinglash |
| Olib tashlangan | — | `oxsync/`, `specs/`, `sql/`, `katalog*.py`, `qaytarish.py`, ROP, PostgreSQL |

## 0. Asosiy qoidalar

1. **Dvigatel o'zgarmaydi.** `sunop/voicelab.py`, `vl_call.py`, `vl_llm.py`, `vl_matn.py`, `guards.py`, `lang.py`, `xotira.py`, `audiosocket.py`, `rtp.py`, `nutq.py`, `text_utils.py`, `alert.py`, `jurnal.py`, `dialer.py`, `tahlil.py`. Faqat zarur, kichik ilgak: `# BIOLIFE:` izohi bilan, `getattr(..., default)` uslubida (kompaniya moduli bermasa — avvalgidek) va [docs/DVIGATEL_OZGARISHLARI.md](docs/DVIGATEL_OZGARISHLARI.md) ga yoziladi. Kumush'ning `# KUMUSH:` ilgaklari saqlanadi (ROP ilgaklari Biolife'da `personas.ROP` yo'qligi uchun o'z-o'zidan ishlamaydi).
2. **Kompaniyaga xos narsa** faqat: `sunop/business.py`, `prompts.py`, `tools.py`, `personas.py`, `murojaat.py`, `buyurtma.py`, `guruh.py`, `config.py` (Biolife bo'limi), `kompaniya/`, `.env`.
3. **Qo'ng'iroq yo'lida bloklovchi I/O yo'q.** SQLite yozuv/o'qish — `asyncio.to_thread`; Telegram — fonda (`guruh.fonda`), qo'ng'iroqni kuttirmaydi.
4. **Testlar internetsiz** (`python -m tests`). Haqiqiy VoiceLab, Telegram, utel testda yo'q.
5. **Sirlar** faqat `.env` da. `.env.example` da faqat `<...>`. Shaxsiy ma'lumot (manzil, telefon, shikoyat matni) tool argumentlarida va qo'ng'iroq boshidagi qatorda journal'ga yozilmaydi (`# BIOLIFE:` B4, B5) — to'liq qiymat faqat `biolife.db` va Telegram guruhda. Eslatma: dvigatel suhbat matnini (mijoz va bot gaplari) journal'ga yozadi — journald `biolife` namespace'i faqat root o'qiydi va muddati cheklangan (deploy).
6. **Bot o'ylab topmaydi:** narx, jami, bonus faqat `hisobla` / `buyurtma_saqla` natijasidan; "yozib qo'ydim / qabul qilindi" faqat tool `ok` qaytargandan keyin (POYDEVOR 0.4/4).
7. Python 3.12, identifikatorlar Sun uslubida (o'zbekcha nomlar), izohlar o'zbekcha.

## 1. Mahsulotlar paketi: `kompaniya/mahsulotlar.json`

Egasi narx o'zgarganda faqat shu faylni tahrirlaydi (keyin `systemctl restart biolife-operator`). `business.py` ishga tushishda o'qiydi va tekshiradi; fayl buzuq bo'lsa — kod ichidagi standart qiymatlar + alert.

```json
{
  "version": 1,
  "valyuta": "UZS",
  "mahsulotlar": [
    {"kod": "s189", "nom": "Biolife 18,9 l", "ogzaki": "o'n sakkiz butun to'qqiz litrlik Biolife suvi",
     "ogzaki_qisqa": "o'n sakkiz butun to'qqiz litrlik", "narx": 22000, "birlik": "dona", "min": 2,
     "sinonimlar": ["18.9", "18,9", "19", "o'n to'qqiz", "katta", "kuler", "baklashka"]}
  ],
  "bonuslar": [
    {"shart": "s189", "har": 5, "bonus": "zamzam", "soni": 1}
  ]
}
```

Birliklar: `dona` | `blok`. `BONUS_KARRALI=0` (standart): shart bajarilsa `soni` marta (bir buyurtmada bir marta); `1`: har to'liq `har` uchun.

## 2. Buyurtmalar: `sunop/buyurtma.py` (SQLite, `config.DB_PATH`, WAL)

```sql
CREATE TABLE IF NOT EXISTS buyurtmalar (
  id INTEGER PRIMARY KEY,
  call_id TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
  yonalish TEXT NOT NULL DEFAULT 'in',          -- in | out (chiquvchi lid)
  phone TEXT,                                   -- qo'ng'iroq qilgan raqam (faqat raqamlar)
  telefon TEXT NOT NULL,                        -- buyurtma uchun raqam (faqat raqamlar)
  ism TEXT, manzil TEXT NOT NULL, moljal TEXT, qavat TEXT,
  mahsulotlar TEXT NOT NULL,                    -- JSON [{kod, nom, soni, birlik, narx, summa}]
  bonus TEXT NOT NULL DEFAULT '[]',             -- JSON [{kod, nom, soni, birlik, sabab}]
  jami INTEGER NOT NULL,                        -- so'm
  tolov TEXT, vaqt TEXT, kompaniya TEXT, izoh TEXT,
  ish_vaqtida INTEGER NOT NULL DEFAULT 1,       -- 0 — ish vaqtidan tashqari / dam olish kuni
  holat TEXT NOT NULL DEFAULT 'yangi' CHECK (holat IN ('yangi','tasdiqlandi','yetkazildi','bekor')),
  xodim_izoh TEXT,                              -- dashboard'dagi xodim izohi
  telegram TEXT                                 -- "yuborildi <vaqt>" | "xato <vaqt>" | NULL
);
```

API (hammasi sinxron; qo'ng'iroq yo'lida `asyncio.to_thread`):
`saqla(data, *, call_id="", phone="", yonalish="in", path=None) -> int`; `yangila(id, data, path=None) -> bool` (faqat berilgan ustunlar); `olish(id) -> dict | None` (`mahsulotlar`, `bonus` — list); `royxat(*, holat=None, phone=None, dan=None, gacha=None, limit=100, offset=0) -> list[dict]` (yangilari birinchi; `phone` — oxirgi 9 raqam bo'yicha `telefon` YOKI `phone`); `sanoq() -> {holat: n}`; `holat_ozgartir(id, holat, izoh=None) -> bool`; `oxirgi(phone) -> dict | None` (shu raqamning bekor qilinmagan oxirgi buyurtmasi — manzil taklifi uchun); `belgila_telegram(id, ok: bool)`; `HOLATLAR`.

## 3. Murojaatlar: `sunop/murojaat.py`

Jadval va API Kumush'dagidek (`saqla`, `yangila`, `olish`, `royxat`, `sanoq`, `holat_ozgartir`, `saqla_fonda`, `drain`). Faqat turlar:
`TURLAR = ("shikoyat", "savol", "qayta_qongiroq", "qaytarish", "operator")` (jadval CHECK ham shu). `b2b_*` funksiyalari olib tashlanadi (o'rniga `guruh.py`).

| turi | qachon |
|---|---|
| `shikoyat` | suv sifati, kuryer, kechikish, xodim |
| `savol` | bot javob bera olmagan savol (idish narxi, viloyat, ...) — menejer javob beradi |
| `qayta_qongiroq` | mijoz keyinroq gaplashmoqchi (chiquvchida "bandman"), dvigatel qutqaruvi, tool'siz va'da |
| `qaytarish` | qaytarish yoki almashtirish (24-48 soat) |
| `operator` | bosh operatorga ulash so'raldi (jonli ulandi yoki qayta qo'ng'iroq) |

## 4. Telegram guruh: `sunop/guruh.py`

`async yubor(matn, *, token=None, chat=None, api_url=None, timeout=None, urinish=None, pauza=1.0, log=print) -> bool` — Kumush `b2b_telegram` mantig'i (https majburiy, qayta urinish, 4xx'da to'xtash, token logga tushmaydi, alert). `fonda(matn, on_done=None) -> asyncio.Task` (natija `on_done(ok)` ga — masalan `buyurtma.belgila_telegram`); `async drain(timeout)`; `buyurtma_matn(b: dict) -> str`; `murojaat_matn(turi, mazmun, phone, murojaat_id) -> str`.
Sozlamalar: `GURUH_TG_TOKEN`, `GURUH_TG_CHAT` (vergul bilan bir nechta), `GURUH_TG_TIMEOUT_SECS=8`, `GURUH_TG_URINISH=4`, `TG_API_URL`.

## 5. LLM tool'lari (`sunop/tools.py`)

| Tool | Turi | Kirish | Natija |
|---|---|---|---|
| `hisobla` | lookup | `mahsulotlar: [{mahsulot, soni}]` | har qator narxi, jami, bonus, eng kam miqdor buzilgani — hammasi so'z bilan (`how_to_say`) |
| `buyurtma_saqla` | action | `mahsulotlar`, `manzil`, `moljal?`, `qavat?`, `telefon?`, `ism?`, `vaqt?`, `tolov?`, `kompaniya?`, `izoh?`, `tasdiqlandi?` | yetishmagan maydon → bitta savol; manzil yo'q va shu raqamning oldingi buyurtmasi bor → "oldingi manzilgami?"; `tasdiqlandi` yo'q → o'qib berish matni; `tasdiqlandi=true` → `buyurtma.saqla` + Telegram (fonda) + tasdiq matni (ish vaqti/dam olish kuniga qarab) |
| `murojaat_saqla` | action | `turi` (`shikoyat/savol/qayta_qongiroq/qaytarish`), `mazmun` | `{ok}` + Telegram (fonda) |
| `operator_ulash` | action | `sabab` | jonli ulash yoqiq va ish vaqti → o'tkazish iborasi + `.next` fayl (`handoff`); aks holda `murojaat(operator)` + "bosh operatorimiz qo'ng'iroq qiladi" |
| `end_call` | terminal | | |

Bir qo'ng'iroqda bitta buyurtma yozuvi (qayta chaqiruv o'shani yangilaydi va guruhga "o'zgardi" xabari ketadi). Dvigatel ilgaklari (Kumush'dagidek): `HANDOFF_TOOLS`, `NUDGE_NOTE`, `WRAP_UP_PROMPT`, `startup()`, `shutdown()`, `qayta_qongiroq()`; yangi: `handoff_bekor(ctx)` (§6).

## 6. Bosh operatorga jonli ulash (`OPERATOR_ULASH=1`)

1. `operator_ulash` → `ctx.handoff = "operator"`, `ctx.end_requested = True`, `{CALLS_DIR}/{call_id}.next` fayliga raqam (faqat 9 raqam, `BOSH_OPERATOR_RAQAM` dan) yoziladi, `murojaat(operator)`.
2. `vl_llm` (L2 ilgagi): LLM'ning keyingi raundi yo'q — `business.OPERATOR_TRANSFER_TEXTS` iborasi keshdan aytiladi.
3. Ibora chalinib bo'lgach dvigatel go'shak qo'yadi (bot AudioSocket'ni yopadi).
4. Dialplan: `TryExec(AudioSocket(...))` → `.next` fayli bo'lsa `Dial(PJSIP/<raqam>@<endpoint>,OPERATOR_JIRINGLASH_S)`; javob bo'lmasa — `Playback(biolife/operator_band)` (bo'lmasa jim) va go'shak. Murojaat allaqachon yozilgan, guruhga xabar ketgan — operator qayta qo'ng'iroq qiladi.
5. Mijoz ibora aytilishidan oldin gapni davom ettirsa (javob ovozsiz bekor) — `# BIOLIFE:` ilgagi `tools.handoff_bekor(ctx)`: `.next` o'chiriladi, `end_requested` qaytariladi; LLM qayta chaqiradi.
6. `OPERATOR_ULASH=0` (standart, sinalguncha) yoki ish vaqtidan tashqari yoki raqam yo'q → faqat `murojaat(operator)` + guruh xabari + "bosh operatorimiz siz bilan bog'lanadi".

POYDEVOR 2.5: Asterisk 20.6 da `TryExec` AudioSocket yopilgandan keyin davom ettirishi **gipoteza** — test raqamida, tunda sinaladi (ORNATISH.md).

## 7. Chiquvchi qo'ng'iroqlar (lidlar)

- Dvigatel `dialer.py` (Sun): navbat `jurnal.dial_jobs`, bitta liniyada bir vaqtda bitta qo'ng'iroq, qayta urinish, ish vaqti.
- **Lid manbalari:** (a) dashboard "Lidlar" sahifasi (qo'lda qo'shish, CSV yuklash) → `jurnal.add_job(phone, name, None, context)`; (b) `POST /api/lid` (dashboard, `X-Lid-Token: LID_API_TOKEN`, JSON `{telefon, ism?, manba?, sorov?, izoh?}`) — sayt formasi yoki Instagram integratsiyasi uchun; (c) `DIALER_MANBA=csv` (`data/chiquvchi.csv`).
- `context` kalitlari: `ism`, `manba` (`sayt` | `instagram` | `telegram` | `boshqa`), `sorov`, `izoh`, `sana` — `prompts.call_context` o'qiydi (ma'lumot, ko'rsatma emas).
- **Dvigatel ilgaklari (`# BIOLIFE:`, `dialer.py` + `config.py`):** call-file `Context:` — `DIALER_CONTEXT` (standart `sun-chiquvchi`, Biolife `biolife-chiquvchi`); call-file nomi prefiksi — `DIALER_PREFIKS` (standart `sun_`, Biolife `biolife_`): umumiy `/var/spool/asterisk/outgoing` da Sun dialeri bilan aralashmasin.
- Biolife standartlari: `DIALER_SOAT=09:00-17:00`, `DIALER_KUNLAR=1-7`, `DIAL_FORMAT={raqam9}` (utel'da 998... boshqa abonentga tushgan — POYDEVOR 2.9), `SIP_OUT_ENDPOINT=biolife-in`, `SPOOL_TMP_DIR=/var/spool/asterisk/tmp_biolife`. `DIALER_YOQIQ=0` sinov qo'ng'iroqlarigacha.

## 8. Yozuv (qo'ng'iroqni yozib olish)

Dialplan `MixMonitor(${YOZUV_DIR}/${CALL_UUID}.wav)` — AudioSocket'dan oldin (kiruvchi va chiquvchi). `YOZUV_DIR=/var/spool/asterisk/monitor/biolife` (asterisk:biolife 2750). Dashboard `GET /qongiroqlar/{id}/yozuv` faylni beradi (bo'lsa). `biolife-tozalash.timer` `YOZUV_SAQLASH_KUN` (standart 30) dan eskilarini o'chiradi. Bot jarayoni yozuvga tegmaydi.

## 9. Sozlamalar (`.env`, `config.py`)

`KOMPANIYA_NOMI=Biolife`, `BRAND_OGZAKI=Biolayf`, `OPERATOR_ISMI=Madina`, `TILLAR=uz`, `MAHSULOTLAR_JSON=kompaniya/mahsulotlar.json`, `BONUS_KARRALI=0`, `ISH_SOAT=08:00-17:00`, `DAM_OLISH_KUNLARI=` (YYYY-MM-DD, vergul bilan), `GURUH_TG_TOKEN`, `GURUH_TG_CHAT`, `OPERATOR_ULASH=0`, `BOSH_OPERATOR_RAQAM`, `BOSH_OPERATOR_SOAT=08:00-17:00`, `OPERATOR_JIRINGLASH_S=25`, `LID_API_TOKEN`, `YOZUV_DIR`, `YOZUV_SAQLASH_KUN=30`, `BIOLIFE_MAX_CALLS=3`, `BRIDGE_PORT=9096`, `CALLS_DIR=/var/lib/asterisk/calls_biolife`, DB `data/biolife.db`, `DASHBOARD_PORT=8096`, `ALERT_TAG=Biolife`, dialer kalitlari (§7). To'liq ro'yxat — yagona [.env.example](.env.example).

Umumiy serverdagi portlar: Adamari 9092 / 8088, Sun 9093, Kumush 9095 / 8095, **Biolife 9096 / 8096**.

## 10. Modullar va egalari (parallel ish, fayllar kesishmaydi)

| Ishchi | Fayllar | Natija |
|---|---|---|
| **W1 bot** | `sunop/business.py`, `prompts.py`, `tools.py`, `personas.py`, `config.py`, `murojaat.py`, `buyurtma.py`, `guruh.py`, dvigatel ilgaklari, `kompaniya/`, `.env.example`, `tests/__main__.py`, `tests/test_biolife_*.py` (deploy'dan tashqari), `test_vl/test_live/test_matn/test_dialer` moslash, `sun_chat.py`, `sun_operator.py`, `docs/DVIGATEL_OZGARISHLARI.md` | Madina operatori, buyurtma, murojaat, guruh, operatorga ulash |
| **W2 dashboard** | `dashboard/`, `dashboard_run.py`, `tests/test_dashboard.py` | buyurtmalar, murojaatlar, qo'ng'iroqlar (+ yozuv), mijozlar, lidlar (+ `/api/lid`) |
| **W3 deploy** | `deploy/biolife/`, `ORNATISH.md`, `tests/test_biolife_deploy.py` (eski `deploy/kumush/` va `tests/test_kumush_deploy.py` o'rniga) | umumiy serverga o'rnatish: kiruvchi + chiquvchi, ulash, yozuv, `BIOLIFE_MAX_CALLS` |

Umumiy test buyrug'i: `venv\Scripts\python.exe -m tests` (Windows) / `python -m tests`.
