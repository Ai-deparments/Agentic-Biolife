# KUMUSH NUR: AI call-markaz

> **Maqsad:** "KUMUSH NUR" MChJ (qurilish mollari do'konlari) uchun kiruvchi qo'ng'iroqlarga javob beradigan AI operator (o'zbek va rus tilida).
> **Holat:** 2026-10-16, kod yozilgan va lokal sinovdan o'tgan (`python -m tests` — hammasi yashil, internetsiz). Haqiqiy liniya, OX va VoiceLab bilan hali sinalmagan: Uztelecom SIP varaqasi, OX API token va egasining javoblari kutilmoqda ([SAVOLLAR.md](SAVOLLAR.md)). Tasdiqlanmagan joylarda xavfsiz standart olingan va `[?] egasi tasdiqlaydi` deb belgilangan.

## Holat

| Qism | Holat | Fayllar |
|---|---|---|
| Bot (operator Gulnoza, ROP agenti, tool'lar, murojaatlar) | tayyor, lokal sinalgan; haqiqiy VoiceLab bilan sinalmagan | `sunop/business.py`, `prompts.py`, `tools.py`, `personas.py`, `murojaat.py`, `qaytarish.py` |
| Dvigatel (Sun-Hightech `sunop` @ 23a8000) | o'zgarmagan, faqat `# KUMUSH:` ilgaklari | [docs/DVIGATEL_OZGARISHLARI.md](docs/DVIGATEL_OZGARISHLARI.md) |
| Katalog qidiruvi (RAM, 5000 da p95 < 1 ms) | tayyor | `sunop/katalog.py`, `sunop/katalog_snapshot.py` |
| OX sinxroni (API yoki Excel) → baza → `data/katalog.json` | tayyor; OX API shakli tasdiqlanmagan (K1) | `oxsync/`, `sync_ox.py`, `sql/001_katalog.sql` |
| Mahsulot tarkibi (saytlardan + qo'lda CSV, tasdiqlash navbati) | tayyor; manba saytlari yo'q (M1), o'chiq | `specs/`, `specs_run.py` |
| Dashboard (qo'ng'iroqlar, murojaatlar, mahsulotlar, tarkib, sinxron) | tayyor | `dashboard/`, `dashboard_run.py` |
| Serverga o'rnatish (Sun/Adamari bilan umumiy xost) | yozilgan, haqiqiy serverda ishga tushirilmagan | `deploy/kumush/`, [ORNATISH.md](ORNATISH.md) |
| Sozlamalar namunasi (yagona) | tayyor | [.env.example](.env.example) |

Ishchi qismlar bir-biriga [QURILISH_REJASI.md](QURILISH_REJASI.md) shartnomasi bo'yicha ulangan; butun zanjir (Excel → sync → snapshot → tarkib → bot suhbati → Telegram → dashboard) `tests/test_kumush_e2e.py` da bir sinovda tekshiriladi.

## Ishga tushirish (lokal)

Windows, Python 3.12, loyiha papkasida (`venv` bor bo'lsa — `venv\Scripts\python.exe`):

```bat
:: 1. Sozlamalar (birinchi marta): .env yaratiladi, kalitlarni so'raydi
1_SOZLASH.bat
::    yoki qo'lda: copy .env.example .env   (VOICELAB_API_KEY — matnli suhbat uchun kerak)

:: 2. Sinovlar (internetsiz, ~7 daqiqa; oxirgi qator "HAMMASI OK")
venv\Scripts\python.exe -m tests
::    bitta modul:  venv\Scripts\python.exe -m tests test_kumush_e2e

:: 3. Lokal katalog: 5000 ta sintetik mahsulot, sync bilan bir xil yo'l (data\katalog.db -> data\katalog.json)
venv\Scripts\python.exe tools_dev\dev_katalog.py
::    haqiqiy OX Excel eksporti bo'lsa:  venv\Scripts\python.exe sync_ox.py --source excel --file <fayl.xlsx>

:: 4. Bot bilan matnda gaplashish (haqiqiy VoiceLab LLM, xuddi telefondagi prompt va tool'lar)
venv\Scripts\python.exe sun_chat.py
::    "/tugat" — chiqish; murojaatlar data\kumush.db ga yoziladi, suhbat sinov_natijalari\ ga .md

:: 5. Dashboard: http://127.0.0.1:8095
venv\Scripts\python.exe dashboard_run.py --parol-hash
::    chiqqan qatorni .env ga: DASHBOARD_PAROL_HASH=...  va  DASHBOARD_USER=<login>
venv\Scripts\python.exe dashboard_run.py
```

Eslatmalar:
- `data\` git'ga kirmaydi (baza, snapshot, jurnal). `.env` ham git'ga kirmaydi; namunasi `.env.example`.
- `sun_chat.py` haqiqiy VoiceLab'ga so'rov yuboradi (balans sarflanadi). `B2B_TG_TOKEN` to'ldirilgan bo'lsa perechisleniye so'rovi menejerga haqiqatan Telegram'da ketadi: lokal sinovda bo'sh qoldiring.
- Telefon orqali (Asterisk) ishga tushirish faqat serverda: [ORNATISH.md](ORNATISH.md). Repodagi `deploy/sozla.sh` va `yangilash.sh` — Sun-Hightech'niki (bu nusxada o'zi to'xtaydi); Kumush uchun FAQAT `deploy/kumush/install.sh`.

## Fayllar

| Fayl | Nima |
|---|---|
| [QURILISH_REJASI.md](QURILISH_REJASI.md) | ishchilar shartnomasi: snapshot formati, API'lar, tool'lar, sozlamalar, fayl egalari |
| [KOMPANIYA.md](KOMPANIYA.md) | kompaniya profili: manzillar, operator, routing (HR, perechisleniye, ROP), yetkazish, qaytarish qoidalari, dashboard |
| [KATALOG_ARXITEKTURA.md](KATALOG_ARXITEKTURA.md) | OX-system → PostgreSQL → xotiradagi tez qidiruv; mahsulot tarkibini saytlardan yig'ish |
| [TEXNIK_TOPILMALAR.md](TEXNIK_TOPILMALAR.md) | OX-system va Uztelecom VOS bo'yicha internetdan tekshirilgan ma'lumotlar |
| [SAVOLLAR.md](SAVOLLAR.md) | egasiga savollar (javoblar shu faylga yoziladi) |
| [ORNATISH.md](ORNATISH.md) | serverga o'rnatish (Sun/Adamari bilan umumiy xost), orqaga qaytarish |
| [docs/DVIGATEL_OZGARISHLARI.md](docs/DVIGATEL_OZGARISHLARI.md) | Sun dvigateliga qo'shilgan har ilgak va uni Sun'ga qaytarish |
| `tools_dev/` | dasturchi asboblari: `dev_katalog.py` (lokal katalog), `katalog_bench.py` (qidiruv tezligi) |
| `manba/` | kompaniya bergan hujjatlar va ularning matni (git'ga kirmaydi, tijorat siri) |
| `.env` | SIP va boshqa maxfiy sozlamalar (git'ga kirmaydi); namunasi `.env.example` |

## Keyingi qadamlar

1. Savollarga javob olish (ayniqsa (A) belgililari: T1-T4, P1, R1-R2, S1-S3, K1-K4).
2. OX'dan namunaviy eksport → `sync_ox.py --source excel --dry-run` bilan ustunlarni tekshirish; token kelgach `--source api --dry-run`.
3. Serverda `sudo bash deploy/kumush/install.sh --dry-run`, keyin o'rnatish (ORNATISH.md).
4. Uztelecom SIP liniyasi → test raqamlardan sinov qo'ng'iroqlari (salom, narx, ROP, perechisleniye).
5. Pilot: test raqamlar → qisman → to'liq.

Bog'liq: kelajakdagi platforma `D:\callcenter_platform` (Kumush Nur keyin unga ko'chiriladi).
