# BIOLIFE: AI call-markaz (operator Madina)

> **Maqsad:** "Biolife 24" ("DANDY FOOD" MChJ, Toshkent — ichimlik suvi yetkazib berish) uchun telefonda gaplashadigan AI operator: kiruvchi qo'ng'iroqlarga javob beradi, **buyurtma qabul qiladi** (mahsulot, miqdor, manzil, telefon, to'lov) va sayt / Instagram lidlariga **o'zi qo'ng'iroq qiladi**. Har buyurtma va murojaat kompaniyaning **Telegram guruhiga** va dashboard'ga tushadi.
> **Asos:** Kumush Nur (`D:\kumush_nur`) — Sun-Hightech `sunop` dvigateli (VoiceLab STT + LLM + TTS, Asterisk AudioSocket). TZ: kompaniya to'ldirgan anketa (2026-10-21) → [KOMPANIYA.md](KOMPANIYA.md).
> **Holat (2026-10-21):** kod yozilgan, lokal sinovlardan o'tgan (`python -m tests` — internetsiz). Haqiqiy utel liniyasi, VoiceLab va Telegram guruh bilan hali **sinalmagan**: SIP sozlamalari, guruh chat ID va egasining javoblari kutilmoqda ([SAVOLLAR.md](SAVOLLAR.md), ayniqsa (A) belgililari).

## Bot nima qiladi

| Mijoz | Bot (Madina) |
|---|---|
| "Katta baklashka qancha?" | narxni aniq aytadi (`kompaniya/mahsulotlar.json`), miqdor bo'lsa jamini `hisobla` bilan, aksiya bonusini aytadi; bonusgacha oz qolsa bir marta yumshoq taklif |
| "Beshta suv kerak" | buyurtma: nima va nechta → manzil (oldingi buyurtmasi bo'lsa "oldingi manzilingizgami?") → kuryer uchun telefon → to'lov (naqd, Click, Payme, Uzum, perechisleniye) → **o'qib berib tasdiqlatadi** → yozadi va guruhga yuboradi |
| eng kam miqdordan kam so'rasa | eng kam miqdorni aytadi (18,9 l — 2, 10 l — 5, 5 l — 10, Zam-zam — 6 blok), kamini qabul qilmaydi |
| kechasi / bayramda | baribir buyurtma oladi: "ertalab operatorimiz qo'ng'iroq qilib tasdiqlaydi"; guruh xabarida 🌙 belgisi |
| shikoyat, qaytarish, "keyinroq qo'ng'iroq qiling" | murojaat yozadi, guruhga yuboradi |
| noodatiy savol, "operator bilan gaplashmoqchiman" | bosh operatorga: jonli ulash (`OPERATOR_ULASH=1`, sinalgach) yoki qayta qo'ng'iroq murojaati |
| "Robotmisiz?" | faqat so'ralganda AI ekanini aytadi, hech qachon "odamman" demaydi |
| (chiquvchi) lid | sotuv skripti: ruxsat → ehtiyoj → qiymat → narx → e'tiroz → buyurtma → tasdiq; "bandman" → qayta qo'ng'iroq vaqti |

Bot hech qachon aytmaydi: ombordagi qoldiq, o'ylab topilgan narx/bonus/muddat, noma'lum telefon raqami. Narx va jami faqat tool'dan (dvigatel raqam guard'i ham bor).

## Tuzilma

| Qism | Fayllar | Holat |
|---|---|---|
| Kompaniya qatlami: faktlar, salom, hisob (narx, eng kam miqdor, bonus), ish vaqti | `sunop/business.py`, `kompaniya/mahsulotlar.json` | tayyor |
| Prompt (kiruvchi + chiquvchi skript), tool'lar | `sunop/prompts.py`, `sunop/tools.py`, `sunop/personas.py` | tayyor, VoiceLab bilan sinalmagan |
| Buyurtmalar, murojaatlar (SQLite `data/biolife.db`) | `sunop/buyurtma.py`, `sunop/murojaat.py` | tayyor |
| Telegram guruh (qayta urinish, alert, token logga tushmaydi) | `sunop/guruh.py` | tayyor; guruh chat ID kutilmoqda |
| Dvigatel (o'zgarishsiz + 3 ta `# BIOLIFE:` ilgagi) | `sunop/vl_call.py`, `vl_llm.py`, `dialer.py` … | [docs/DVIGATEL_OZGARISHLARI.md](docs/DVIGATEL_OZGARISHLARI.md) |
| Dashboard: buyurtmalar, qo'ng'iroqlar (+ yozuv), murojaatlar, lidlar, `/api/lid` | `dashboard/`, `dashboard_run.py` | tayyor |
| Serverga o'rnatish: utel SIP (kiruvchi + chiquvchi), yozib olish, bosh operatorga ulash, dialer | `deploy/biolife/`, [ORNATISH.md](ORNATISH.md) | yozilgan, serverda ishga tushirilmagan |
| Sozlamalar namunasi (yagona) | [.env.example](.env.example) | tayyor |

Ishchilar shartnomasi (formatlar, API'lar, portlar, fayl egalari): [QURILISH_REJASI.md](QURILISH_REJASI.md).

## Ishga tushirish (lokal, Windows)

```bat
:: 1. Sozlash (birinchi marta): venv, kutubxonalar, .env (VoiceLab kaliti so'raladi), sinovlar
1_SOZLASH.bat

:: 2. Sinovlar (internetsiz, bir necha daqiqa; oxirgi qator "HAMMASI OK")
venv\Scripts\python.exe -m tests
::    bitta modul:  venv\Scripts\python.exe -m tests test_biolife_tools

:: 3. Bot bilan matnda gaplashish (haqiqiy VoiceLab LLM, telefondagi prompt va tool'lar)
venv\Scripts\python.exe sun_chat.py
::    "/tugat" — chiqish; buyurtmalar data\biolife.db ga, suhbat sinov_natijalari\ ga .md

:: 4. Dashboard: http://127.0.0.1:8096
venv\Scripts\python.exe dashboard_run.py --parol-hash
::    chiqqan qatorni .env ga: DASHBOARD_PAROL_HASH=...  va  DASHBOARD_USER=<login>
venv\Scripts\python.exe dashboard_run.py

:: 5. VoiceLab haqiqatan ishlaydimi (ovoz, LLM, STT)
venv\Scripts\python.exe sun_operator.py --tekshir
```

Eslatmalar:
- `GURUH_TG_TOKEN` to'ldirilgan bo'lsa `sun_chat.py` dagi buyurtma kompaniya guruhiga **haqiqatan** ketadi — lokal sinovda bo'sh qoldiring.
- Narx o'zgarsa: `kompaniya/mahsulotlar.json` (keyin serverda `systemctl restart biolife-operator`). Fayl buzilsa bot anketadagi narxlarni aytadi va texnik alert keladi.
- `data\`, `.env`, `manba\` (anketa javoblari, telefonlar) git'ga kirmaydi.
- Telefon orqali ishga tushirish faqat serverda: [ORNATISH.md](ORNATISH.md). Repodagi `deploy/sozla.sh` va `yangilash.sh` — Sun-Hightech'niki (bu nusxada o'zi to'xtaydi); Biolife uchun FAQAT `deploy/biolife/install.sh`.

## Fayllar

| Fayl | Nima |
|---|---|
| [KOMPANIYA.md](KOMPANIYA.md) | kompaniya profili: mahsulotlar, aksiya, manzil, yetkazish, to'lov, operator, e'tirozlar, telefoniya |
| [SAVOLLAR.md](SAVOLLAR.md) | egasiga savollar (anketadagi bo'shliq va ziddiyatlar: idish narxi, Zam-zam minimumi, raqamlar, guruh ...) |
| [QURILISH_REJASI.md](QURILISH_REJASI.md) | ishchilar shartnomasi |
| [ORNATISH.md](ORNATISH.md) | serverga o'rnatish, sinov qo'ng'iroqlari, orqaga qaytarish |
| [docs/DVIGATEL_OZGARISHLARI.md](docs/DVIGATEL_OZGARISHLARI.md) | dvigateldagi har ilgak va nega |
| `manba/` | anketa javoblari (git'ga kirmaydi) |

## Keyingi qadamlar

1. SAVOLLAR.md dagi (A) savollarga javob: idish (tara) narxi, Zam-zam minimumi va "2+1", bonus karraliligi, reklama raqami → SIP liniya, liniya boshqa joyda ro'yxatdaligi, guruh, bosh operator raqami, lidlar manbai.
2. VoiceLab kaliti bilan `sun_chat.py` da 10-15 ta suhbat (buyurtma, e'tirozlar, kechasi, chiquvchi skript) — matnlarni egasiga ko'rsatish.
3. Serverda `sudo bash deploy/biolife/install.sh --dry-run`, keyin o'rnatish ([ORNATISH.md](ORNATISH.md)).
4. 3 ta test raqamdan sinov qo'ng'iroqlari: salom, narx, buyurtma → guruh, kechasi buyurtma, shikoyat; keyin chiquvchi (`sun_dialer.py --sinov`), keyin jonli ulash (tunda).
5. Pilot: test raqamlar → reklama raqami → lidlar (`DIALER_YOQIQ=1`).

Bog'liq: kelajakdagi platforma `D:\callcenter_platform` (Biolife keyin unga ko'chiriladi, anketa — company pack).
