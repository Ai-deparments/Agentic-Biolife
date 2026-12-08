# BIOLIFE AI operatori (Madina): serverga o'rnatish

> **Maqsad:** egasi Biolife botini Adamari, Sun-Hightech va Kumush Nur ishlab turgan umumiy serverga, ularga tegmasdan, qadamma-qadam o'rnatishi, test raqamlaridan sinab ko'rishi, chiquvchi qo'ng'iroqlarni va (ixtiyoriy) bosh operatorga jonli ulashni xavfsiz yoqishi, kerak bo'lsa orqaga qaytarishi.
> **Holat:** 2026-10-21, qoralama (anketa asosida). SIP login va parol `manba/anketa_2026-10-21.json` da (git'ga kirmaydi) — serverda faqat `.env` ga yoziladi. `[?] egasi tasdiqlaydi` = hali javob kutilayotgan savol ([SAVOLLAR.md](SAVOLLAR.md)).
> **Asosiy fayllar:** [deploy/biolife/install.sh](deploy/biolife/install.sh) (yagona o'rnatish buyrug'i), [.env.example](.env.example) (`.env` namunasi — yagona: bot, dialer, dashboard va install.sh), [deploy/biolife/legacy_host_gate.md](deploy/biolife/legacy_host_gate.md) (izolyatsiya tekshiruvi), [QURILISH_REJASI.md](QURILISH_REJASI.md) §6-§8 (ulash, chiquvchi, yozuv).

**MUHIM:** shu repodagi `deploy/sozla.sh`, `deploy/sun-*.service` va `yangilash.sh` — Sun-Hightech'niki: ular `/opt/sunhightech` ga yozadi va **Sun'ni buzadi**. Biolife uchun FAQAT `deploy/biolife/install.sh` (u ularni serverdagi `/opt/biolife` ga umuman ko'chirmaydi).

## 1. Nima o'rnatiladi va nimaga tegilmaydi

```text
 Mijoz -> 55 500 25 55 -> (utel yo'naltirish, T1) -> utel utc367.utel.uz ──SIP/RTP (UDP 5060, 10000-20000)──> Asterisk 20.6 (umumiy)
                                                                     │  biolife-in (pjsip_biolife.conf: registratsiya + aor)
                                                                     │  biolife-kiruvchi -> biolife-bot (extensions_biolife.conf)
                                                                     │     MixMonitor -> /var/spool/asterisk/monitor/biolife/<uuid>.wav
                                                                     v
                                           AudioSocket 127.0.0.1:9096 ──> biolife-operator (Madina, biolife foydalanuvchisi)
                                                                            │ buyurtma -> data/biolife.db + Telegram guruh
 Lidlar (dashboard, /api/lid, CSV) -> biolife-dialer -> call-file -> Asterisk -> utel -> mijoz ko'taradi -> biolife-chiquvchi -> bot
 Bot "bosh operatorga ulayman" (OPERATOR_ULASH=1) -> <uuid>.next -> dialplan Dial(PJSIP/<9 raqam>@biolife-in) -> bosh operator
 Siz (brauzer) ──SSH tunnel──> 127.0.0.1:8096 biolife-dashboard (buyurtmalar, murojaatlar, qo'ng'iroqlar + yozuv, lidlar)
```

| Biolife'niki (yangi) | Boshqalarniki (tegilmaydi) |
|---|---|
| foydalanuvchi `biolife` (shell yo'q), `/opt/biolife` (0750), `.env` (0600) | `sunop`, `kumush`, Adamari; `/opt/sunhightech`, `/opt/kumushnur`, `/opt/adamari` |
| port 9096 (bot), 8096 (dashboard) — faqat 127.0.0.1 | 9092/8088 (Adamari), 9093/9094 (Sun), 9095/8095 (Kumush) |
| `/etc/asterisk/pjsip_biolife.conf` (0400), `extensions_biolife.conf`, `/var/lib/asterisk/calls_biolife`, `/var/spool/asterisk/monitor/biolife`, `/var/spool/asterisk/tmp_biolife`, `/var/lib/asterisk/sounds/biolife` | `pjsip_sun.conf`, `pjsip_kumush.conf`, Adamari `pjsip.conf`, transport (UDP 5060), `modules.conf`, `rtp.conf` |
| asosiy `pjsip.conf` va `extensions.conf` ga **bittadan** `#include` qatori (zaxira bilan) | ularning qolgan mazmuni |
| `outgoing` / `outgoing_done` ga **ACL yozuvi** `user:biolife` (faqat `DIALER_YOQIQ=1` da) | Sun'ning `sunspool` guruhi va huquqlari |
| servislar `biolife-*`, journal `--namespace=biolife`, zaxira `/var/backups/biolife`, `/root/zaxira/biolife_*` | `sun-*`, `kumush-*`, `adamari-*` |
| — | swap, sysctl, needrestart, ufw siyosati, SSH sozlamasi |

Bot kiruvchi qo'ng'iroqqa javob beradi, buyurtma qabul qiladi (narx va bonus faqat `kompaniya/mahsulotlar.json` dan), hamma buyurtma va murojaatni Telegram guruhga yozadi. Chiquvchi (lidlarga) — `DIALER_YOQIQ=1` bo'lgandagina. Bosh operatorga jonli ulash — `OPERATOR_ULASH=1` va 9-bo'limdagi tungi sinovdan keyingina; standart: murojaat + guruh xabari + "bosh operatorimiz siz bilan bog'lanadi". Har qo'ng'iroq yoziladi.

## 2. Oldindan kerak (SAVOLLAR T1-T6)

Hammasi ✅ bo'lmaguncha `--reload` qilmang (bot liniyaga ulanmaydi, boshqa tizimlar ishlayveradi).

| # | Nima | Kim / qayerdan | Tekshiruv | Hozircha |
|---|---|---|---|---|
| T1 | Reklama raqami **55 500 25 55** ga kelgan qo'ng'iroq bot SIP liniyasiga (anketadagi 55 514 … login) yo'naltirilgan | utel / kompaniya | 7-bo'lim, 1-sinov: test telefondan **55 500 25 55** ga qo'ng'iroq botga tushadi | `[?]` — bot salomda raqam aytmaydi |
| T2 | SIP auth login (anketadagi e-mail — kabinet logini bo'lsa kerak) | utel SIP varaqasi (parol yopilgan rasm) | `pjsip show registrations` → Registered | `SIP_IN_AUTH_USER` bo'sh (= login); e-mail yozilsa install.sh rad etadi |
| T3 | **MUHIM:** akkaunt boshqa joyda ham ro'yxatda ("Ha") — u yerdan o'chirish, yoki alohida akkaunt/raqam olib reklama raqamini unga yo'naltirish, yoki utel'da parallel qo'ng'iroq (fork) | kompaniya + utel | 10 ta sinov qo'ng'irog'ining hammasi botga tushadi (birortasi ham ofis telefoniga emas) | `[?]` — hal bo'lmaguncha `--reload` YO'Q |
| T4 | Chiquvchi qo'ng'iroq shu akkauntda **ochiq**; mijozga ko'rinadigan raqam (`CALLERID`); **xalqaro (va pullik qisqa) raqamlar bloklangan — yozma** | utel | 10-bo'lim `--sinov`; utel xati yoki kabinet skrinshoti legacy_host_gate.md jadvaliga | `DIALER_YOQIQ=0`, `OPERATOR_ULASH=0` |
| T5 | Transport (UDP 5060 standart) va utel INVITE/RTP keladigan IP'lar (firewall) | utel | `asterisk -rx "pjsip show endpoint biolife-in"`; ufw/hosting firewall | mavjud `transport-udp` |
| T6 | Server: shu umumiy Toshkent VPS (public IP, NAT yo'q); utel registratsiyani bizning server IP'sidan qabul qiladimi (IP ro'yxatga qo'shish) | egasi + utel (server IP: `curl -4 ifconfig.me`) | `Registered`; `No response` bo'lsa — IP ruxsat etilmagan | — |

Yana kerak:

| Nima | Qayerdan | Izoh |
|---|---|---|
| Server | Ubuntu 24.04 (Python 3.12), Asterisk 20.6 (AudioSocket va MixMonitor modullari bilan), root SSH | `free -m`: bot ~300-500 MB; disk: yozuvlar ~1 MB/daqiqa (8 kHz wav), 30 kun |
| Texnik ogohlantirish boti va chati (`ALERT_TG_*`) | @BotFather | **MAJBURIY**: bo'lmasa install.sh o'rnatmaydi (POYDEVOR oltin qoida 3). Sun/Kumush'nikidan alohida chat (`[Biolife]` belgisi) |
| Kompaniya Telegram guruhi (`GURUH_TG_*`) | @biolife24_Support `[?]` L3 | bot guruhga qo'shilgan bo'lsin. Bo'sh bo'lsa install.sh **ogohlantiradi**: buyurtmalar faqat dashboard'da |
| VoiceLab API kaliti | voicelab.uz → API keys | ruxsatlar: LLM, Speech to text, Realtime STT, Text to speech, Realtime TTS, Voices (read) |
| Zaxira shifrlash kaliti (age) | o'z kompyuteringizda | 12-bo'lim. Bo'lmasa install.sh o'tmaydi |
| 3 ta test raqami | anketa | `.env`: `SINOV_RAQAMLARI=` (faqat sizning ma'lumotingiz uchun) |

## 3. Telegram: texnik ogohlantirish va kompaniya guruhi

1. `ALERT_TG_TOKEN`, `ALERT_TG_CHAT` — biz uchun (liniya, VoiceLab, xatolar, zaxira). Token: @BotFather → `/newbot`. Chat ID: botga yozing, keyin `https://api.telegram.org/bot<TOKEN>/getUpdates` dagi `"chat":{"id": ...}` (guruh: `-100...`).
2. `GURUH_TG_TOKEN`, `GURUH_TG_CHAT` — kompaniya guruhi (har buyurtma va murojaat: raqam va manzil to'liq — guruhda kimlar borligini egasi biladi, `[?]` L3).

## 4. Kodni olish va `.env`

```bash
ssh root@<server>
git clone <biolife repo manzili> ~/biolife      # yoki: cd ~/biolife && git pull
cd ~/biolife
cp .env.example .env
chmod 600 .env
nano .env
```

Faqat `~/biolife/.env` ni tahrirlang: `/opt/biolife/.env` ni install.sh har safar shundan yozadi. To'ldiring: `ALERT_TG_*`, `GURUH_TG_*`, `VOICELAB_API_KEY`, `SIP_IN_USER` (anketadagi login, `<...>` namunani o'chirib), `SIP_IN_PASS`, `BIOLIFE_BACKUP_AGE_RECIPIENT`. **Tegmang** (sinovgacha xavfsiz standart): `DIALER_YOQIQ=0`, `OPERATOR_ULASH=0`, `DIAL_FORMAT={raqam9}`, `SIP_OUT_ENDPOINT=biolife-in`. Kerak bo'lmagan kalitni bo'sh yozmang, qatorni umuman olib tashlang (`DATA_DIR=` bo'sh standartni bekor qiladi — install.sh xato deydi).

Dashboard paroli (birinchi o'rnatishdan keyin, venv paydo bo'lgach):

```bash
sudo -u biolife /opt/biolife/venv/bin/python /opt/biolife/dashboard_run.py --parol-hash
# chiqqan qatorni .env ga: DASHBOARD_PAROL_HASH=...   va  DASHBOARD_USER=<login>
```

Kodni Windows'dan nusxa qilsangiz, `git clone` afzal: install.sh commit qilinmagan o'zgarishlar bo'lsa to'xtaydi (serverda qo'lda tahrir yo'q, POYDEVOR oltin qoida 9).

## 5. O'rnatish

### 5.1. Avval quruq ishga tushirish (hech narsa o'zgarmaydi)

```bash
sudo bash deploy/biolife/install.sh --dry-run
```

Ko'rsatadi: `.env` xatolari (⛔) va ogohlantirishlar (⚠: guruh bo'sh, SIP login hali namuna, ...), 9092-9095/8088/8095 kimniki, 9096/8096 bo'shmi, paketlar (python3-venv, rsync, acl, age), qaysi fayllar o'zgaradi, Asterisk fayllari (parol `******`). Sir ekranga chiqmaydi.

### 5.2. O'rnatish

```bash
sudo bash deploy/biolife/install.sh
```

10 qadam: `.env` va Telegram → portlar → paketlar → `biolife` foydalanuvchisi → zaxira (`/root/zaxira/biolife_<vaqt>`) va kod (`/opt/biolife`) → venv va **tarmoqsiz sinovlar** (o'tmasa eski kod qaytariladi, servislarga tegilmaydi) → Asterisk fayllari, `#include`, qo'ng'iroq va yozuv papkalari (SIP to'ldirilgan bo'lsa) → chiquvchi spool (faqat `DIALER_YOQIQ=1`) → servislar va timerlar → salom keshi, bot, dashboard, dialer.

Asterisk fayllari yoziladi, lekin **yuklanmaydi**: Asterisk'ni qayta yuklashni siz sokin paytda qilasiz (6-bo'lim).

### 5.3. Telegram sinovi va izolyatsiya tekshiruvi

```bash
sudo -u biolife /opt/biolife/venv/bin/python /opt/biolife/deploy/biolife/biolife_health.py --sinov "salom"
sudo bash deploy/biolife/install.sh --tekshir
```

Telegram'ga `[Biolife] Sinov xabari` kelishi kerak. `--tekshir` hammasi ✅ bo'lsin (Sun dialeri spool'ga yoza olishi haqidagi ⚠ — kutilgan, 13-bo'lim); natijani [legacy_host_gate.md](deploy/biolife/legacy_host_gate.md) oxiridagi jadvalga yozing.

## 6. Asterisk'ni yuklash (sokin paytda, o'zingiz)

**Oldin:** 2-bo'limdagi T1-T3 va T6 hal bo'lgan.

```bash
sudo bash deploy/biolife/install.sh --reload
```

Serverdagi **hamma** faol qo'ng'iroqlar (Sun, Adamari, Kumush, Biolife) tugashini 10 daqiqagacha kutadi, keyin `asterisk -rx "core reload"`. Faol qo'ng'iroqlar uzilmaydi, lekin baribir kechqurun yoki erta tongda qiling. Keyin:

```bash
asterisk -rx "pjsip show registrations"     # biolife-in ... Registered  (Sun, Kumush, Adamari qatorlari ham joyida)
asterisk -rx "pjsip show contacts" | grep biolife-in     # Avail (qualify)
asterisk -rx "pjsip show endpoint biolife-in" | grep -iE 'identify_by|context|outbound_auth'
asterisk -rx "dialplan show biolife-kiruvchi"
asterisk -rx "dialplan show biolife-chiquvchi"
```

`Rejected` bo'lsa: login/parol (`SIP_IN_USER`, `SIP_IN_AUTH_USER`, `SIP_IN_PASS`, T2). Ketma-ket noto'g'ri parolda akkaunt ~180 s bloklanishi mumkin — tez-tez urinmang. `No response` / `Unregistered`: firewall, utel server IP'ni ruxsat etganmi (T6).

## 7. Birinchi sinov qo'ng'iroqlari (3 ta test raqamidan)

Ikkita terminal:

```bash
journalctl --namespace=biolife -u biolife-operator -f
tail -f /var/log/asterisk/messages.log /var/log/asterisk/messages 2>/dev/null | grep --line-buffered BIOLIFE
```

| # | Nima qilasiz (qaysi raqamdan) | Nima bo'lishi kerak |
|---|---|---|
| 0 | Qo'ng'iroqdan oldin | `biolife-in` Registered; `ss -ltnp \| grep 9096`: `127.0.0.1:9096`, python; Telegram sinov xabari kelgan |
| 1 | **Salom** — 1-test raqamidan **55 500 25 55** ga (T1) | 1-2 gudokda javob; "Assalomu alaykum ... Biolayf ... Madina" (talaffuz `[?]` P1). messages.log: `BIOLIFE kiruvchi: EXTEN=... To=... CALLERID=99890123**** (12 xona)`. CALLERID bo'sh bo'lsa — utel'da caller ID yoqilmagan |
| 2 | **Narx** — 2-test raqamidan: "18,9 litrlik suv qancha?" | 22 000 so'm, eng kam 2 ta (faqat `mahsulotlar.json` dan, o'ylab topilmaydi) |
| 3 | **Buyurtma (to'liq)** — 3-test raqamidan: 2 ta 18,9 l, manzil, mo'ljal, telefon | bot jami va bonusni aytadi, o'qib beradi, tasdiqlaysiz → "qabul qilindi" faqat shundan keyin. **Telegram guruhga** buyurtma xabari (raqam, manzil); dashboard → Buyurtmalar (`yangi`); `ls -l /var/spool/asterisk/monitor/biolife/` da shu qo'ng'iroqning `.wav` i (11-bo'lim) |
| 4 | **Ish vaqtidan tashqari buyurtma** — 17:00 dan keyin (yoki kechqurun) istalgan test raqamidan | buyurtma qabul qilinadi, bot "ertalab tasdiqlanadi" deydi; guruh xabarida ish vaqtidan tashqari belgisi |
| 5 | "Bosh operator bilan gaplashmoqchiman" (`OPERATOR_ULASH=0`) | "bosh operatorimiz siz bilan bog'lanadi"; guruhga `operator` murojaati; qo'ng'iroq hech qayerga ULANMAYDI |
| 6 | Go'shakni qo'ying | dashboard'da qo'ng'iroq, transkript, yozuv; `ls /var/lib/asterisk/calls_biolife` bo'sh (yoki 60 daqiqada tozalanadi) |
| 7 | 4 ta qo'ng'iroq bir vaqtda (3 ta test + 1) | 4-chisi `band` iborasini (8-bo'lim) yoki band signalini eshitadi (`BIOLIFE_MAX_CALLS=3`) |
| 8 | **Sun, Kumush va Adamari raqamlariga** ham qo'ng'iroq qiling | ular odatdagidek javob beradi (umumiy server: Biolife ularni buzmagan) |
| 9 | 10 ta ketma-ket qo'ng'iroq (T3) | hammasi botga tushadi |

Bir necha qo'ng'iroqdan keyin, DID va caller ID aniq bo'lgach: `.env` da `SIP_LOG_BIRINCHI=0`, keyin `install.sh` va `--reload`.

## 8. Ovoz fayllari: `band` va `operator_band`

Dialplan ikki iborani Asterisk'ning o'zidan chaladi (bot ulanmagan paytda): `band` — `BIOLIFE_MAX_CALLS` to'lganda, `operator_band` — bosh operator javob bermaganda. Fayl yo'q bo'lsa: band signali / jimlik (install.sh ogohlantiradi). Botning o'z TTS'i (o'sha ovoz) bilan, **qo'lda** yasaladi (tarmoq va VoiceLab kaliti kerak):

```bash
cd /opt/biolife && sudo -u biolife venv/bin/python deploy/biolife/ovoz_yasash.py data/ovoz --korsat   # matnlar
cd /opt/biolife && sudo -u biolife venv/bin/python deploy/biolife/ovoz_yasash.py data/ovoz
# tinglang (ixtiyoriy): sox -t raw -r 24000 -e signed -b 16 -c 1 data/ovoz/band.sln24 /tmp/band.wav
sudo install -d -o root -g asterisk -m 755 /var/lib/asterisk/sounds/biolife
sudo install -o root -g asterisk -m 644 /opt/biolife/data/ovoz/band.sln24 /opt/biolife/data/ovoz/operator_band.sln24 /var/lib/asterisk/sounds/biolife/
```

Format: 24 kHz, 16-bit, mono xom PCM (VoiceLab TTS keshi bilan bir xil) = Asterisk `sln24`; reload kerak emas. Matnni o'zgartirish: `--matn band="..."`. Iboralar va'da bermaydi: `band-*` fayllarini hozircha hech kim o'qimaydi, shuning uchun "o'zimiz qayta qo'ng'iroq qilamiz" deyilmaydi.

## 9. Bosh operatorga jonli ulash — TUNGI SINOV (POYDEVOR 2.5)

**Nega sinov:** Asterisk 20.6 da bot AudioSocket ulanishini yopganda ilova -1 qaytaradi va kanal uziladi — oddiy `AudioSocket()` dan keyingi qator hech qachon ishlamaydi (975 qo'ng'iroqda tekshirilgan). `TryExec(AudioSocket(...))` dan keyin dialplan davom etishi — **GIPOTEZA**, hali hech qayerda sinalmagan. Shuning uchun `OPERATOR_ULASH=0` standart; `1` faqat shu sinov o'tgandan keyin. Sinov **tunda, 02:00-05:00 (Toshkent)**, o'zingizning test telefoningizga (haqiqiy bosh operatorga emas).

`OPERATOR_ULASH=1` da dialplan (`biolife-bot` va `biolife-chiquvchi`): `TryExec(AudioSocket)` → `<uuid>.next` bo'lsa → faqat raqamlar, aniq 9 xona **va** `.env` dagi `BOSH_OPERATOR_RAQAM` bilan bir xil → fayl o'chiriladi → CallerID → `Dial(PJSIP/<raqam>@biolife-in, OPERATOR_JIRINGLASH_S)` → javob bo'lmasa `operator_band` → go'shak. Boshqa raqamga (xalqaro ham) ulanib bo'lmaydi.

**Oldin:** T4 (chiquvchi ochiq, xalqaro blok — yozma), 10-bo'limdagi `--sinov` o'tgan (chiquvchi ishlaydi), `operator_band.sln24` qo'yilgan (8-bo'lim).

1. `.env` (vaqtincha, sinov uchun):
   ```
   OPERATOR_ULASH=1
   BOSH_OPERATOR_RAQAM=<sizning test telefoningiz, 9 raqam, masalan 901234567>
   BOSH_OPERATOR_SOAT=00:00-23:59
   ```
   `sudo bash deploy/biolife/install.sh` (⚠ "GIPOTEZA" ogohlantirishi kutilgan), keyin `--reload`. Bot tunda "bosh operatorimiz bog'lanadi" deb ulamasa — u ish vaqtini ham tekshiryapti: vaqtincha `ISH_SOAT=00:00-23:59` ham qo'ying (sinovdan keyin qaytaring).
2. Uchta terminal:
   ```bash
   asterisk -rvvv                                   # dialplan qadamlari (tunda boshqa qo'ng'iroqlar kam)
   journalctl --namespace=biolife -u biolife-operator -f
   watch -n1 'ls -l /var/lib/asterisk/calls_biolife/'
   ```
3. **A. Ulash (asosiy):** 1-test raqamidan qo'ng'iroq qiling → "bosh operator bilan gaplashmoqchiman". Bot o'tkazish iborasini aytadi → test telefoningiz jiringlaydi (CallerID — kompaniya raqami) → oling → ikkala tomon bir-birini eshitadi → go'shak.
   Konsolda **kutilgan**:
   - `Executing [s@biolife-bot:N] TryExec("PJSIP/biolife-in-…", "AudioSocket(…)")`;
   - bot yopgach: `app_audiosocket.c: Failed to receive frame …` (POYDEVOR 2.5 — kutilgan), keyin **davom etadi**: `GotoIf(…STAT(e,…next)…)`, `Set(NEXT=…)`, `Set(BIOLIFE_RM=…)`, `Dial("PJSIP/biolife-in-…", "PJSIP/<raqam>@biolife-in,25")`, `Called PJSIP/<raqam>@biolife-in`, `… answered …`;
   - `calls_biolife` da `.next` fayli Dial'dan **oldin** yo'qoladi.
   **Gipoteza RAD ETILDI** belgisi: `TryExec` dan keyin darhol `Spawn extension (biolife-bot, s, N) exited non-zero` yoki faqat `h` extension (`.cause` yozildi), Dial qatori yo'q, test telefoni jiringlamaydi. Unda: `OPERATOR_ULASH=0`, `install.sh`, `--reload` va natijani yozing (ulash AMI `Redirect` bilan qayta loyihalanadi, POYDEVOR 2.10).
4. **B. Javob yo'q:** yana qo'ng'iroq, ulashni so'rang, test telefonini **olmang** → `OPERATOR_JIRINGLASH_S` (25 s) dan keyin mijoz `operator_band` iborasini eshitadi va qo'ng'iroq tugaydi; guruhda `operator` murojaati bor.
5. **C. Mijoz ibora paytida go'shak qo'yadi:** ulashni so'rang va ibora boshlanishi bilan go'shakni qo'ying → test telefoni **jiringlamaydi** (konsolda Dial yo'q, `h` ishladi).
6. **D. Mijoz gapni davom ettiradi** (ibora aytilmay turib yana gapiring) → bot suhbatni davom ettiradi, `.next` o'chiriladi (`watch` oynasida yo'qoladi; QURILISH_REJASI §6.5), keyin oddiy xayrlashuvda Dial **yo'q**.
7. **E. Oddiy qo'ng'iroq** (ulash so'ralmaydi) → bot xayrlashib yopadi, konsolda `GotoIf(…STAT…)` → `tugadi` → `Hangup()`; Dial yo'q. Bu `OPERATOR_ULASH=1` hamma qo'ng'iroqqa ta'sir qilishini tekshiradi.
8. **F. Chiquvchi qo'ng'iroqda ulash** (`DIALER_YOQIQ=1` bo'lsa): `sun_dialer.py --sinov <test raqam>` → ko'targach ulashni so'rang → xuddi A kabi, faqat `biolife-chiquvchi` kontekstida.
9. Natija jadvali (shu yerga yozing): sana, A-F natijasi, Asterisk versiyasi (`asterisk -rx "core show version"`).
10. O'tgan bo'lsa: `.env` da haqiqiy `BOSH_OPERATOR_RAQAM` va `BOSH_OPERATOR_SOAT=08:00-17:00` (yoki egasi aytgan soat, `[?]` O1), `install.sh`, sokin paytda `--reload`. Bosh operator bilan bir marta kunduzi qisqa sinov.

| Sana | A ulash | B javob yo'q | C mijoz qo'ydi | D davom etdi | E oddiy | F chiquvchi | Kim |
|---|---|---|---|---|---|---|---|
| | | | | | | | |

Eslatma: ulashda yozuv davom etadi (bosh operator bilan suhbat ham yoziladi). Ulangan qo'ng'iroq trunk'da 2 kanal oladi (3 tadan).

## 10. Chiquvchi qo'ng'iroqlar (lidlar): sinov va yoqish

**Oldin:** T4 (chiquvchi ochiq, xalqaro blok **yozma**), 7-bo'limdagi kiruvchi sinovlar o'tgan.

**Ma'lum muammo (dvigatel, `sunop/dialer.py`):** call-file `0644` bilan yoziladi. Asterisk bu serverda `asterisk` foydalanuvchisi sifatida ishlaydi va boshqa egadagi faylga `StartRetry:`/`Status:` qatorini yoza olmaydi → dialer 15 s dan keyin (mijoz hali jiringlayotganda) "xato" deydi va javobsizni ajrata olmaydi; keyin o'sha lidga 10 daqiqadan keyin qayta qo'ng'iroq qilishi mumkin. Tuzatish — dvigatelda bitta qator (`os.chmod(tmp_path, 0o664)`; deploy `tmp_biolife` ga `default:user:asterisk:rw` ACL qo'yadi). install.sh eski variantni ko'rsa ⚠ beradi. Tuzatilmaguncha `DIALER_YOQIQ=1` qilmang.

1. Dialerni **pauzada** yoqish (navbatdagi lidlarga darhol qo'ng'iroq ketmasin):
   ```bash
   sudo -u biolife touch /opt/biolife/data/dialer_pauza
   # .env: DIALER_YOQIQ=1   (CALLERID kerak bo'lsa — faqat raqam)
   sudo bash deploy/biolife/install.sh          # spool ACL; dialer --reload dan keyin yoqiladi
   sudo bash deploy/biolife/install.sh --reload # biolife-chiquvchi yuklanadi, biolife-dialer ishga tushadi (pauzada)
   journalctl --namespace=biolife -u biolife-dialer -n 20     # "pauza (data/dialer_pauza bor)"
   ```
2. **Sinov qo'ng'irog'i** (ish vaqtidan qat'i nazar, bitta, qayta urinishsiz) — test raqamingizga:
   ```bash
   cd /opt/biolife && sudo -u biolife venv/bin/python sun_dialer.py --sinov 901234567 Sinov
   ```
   Kutilgan: telefoningiz jiringlaydi, ekranda kompaniya raqami (`CALLERID`); olasiz → bot o'zi gap boshlaydi (lid konteksti bilan); suhbat; go'shak → chiqishda `natija: gaplashildi`. `ls -l /var/spool/asterisk/outgoing_done/biolife_*` → oxirgi qator `Status: Completed`; dashboard → Qo'ng'iroqlar (`out`), yozuv bor.
   Muammo belgilari: `natija: xato` ~15 s da, telefon hali jiringlayapti → yuqoridagi `0644` muammosi; `asterisk -rvvv` da `603 Decline` → CallerID (T4, `CALLERID`); `404`/`484` → raqam formati (`DIAL_FORMAT={raqam9}`, 998... utel'da boshqa abonentga ketadi — POYDEVOR 2.9); `403` → utel'da chiquvchi yopiq (T4); telefon jiringlamaydi, `outgoing` da fayl qolib ketdi → `getfacl /var/spool/asterisk/outgoing` (biolife rwx) va Asterisk ishlayaptimi.
3. Javob bermaslik sinovi: yana `--sinov`, telefonni olmang → `natija: javobsiz` (`DIALER_JIRINGLASH_S`=40 s dan keyin).
4. Haqiqiy lidlar: dashboard → Lidlar (qo'lda yoki CSV) yoki sayt formasi `POST /api/lid`. Ish vaqti `DIALER_SOAT=09:00-17:00` `[?]` L4. Pauzani olib tashlang:
   ```bash
   sudo -u biolife rm /opt/biolife/data/dialer_pauza
   ```
5. To'xtatish: `touch .../dialer_pauza` (darhol, servis ishlab turadi) yoki `.env` da `DIALER_YOQIQ=0` + `install.sh` (servis o'chadi, spool ACL olib tashlanadi).

## 11. Qo'ng'iroq yozuvlari

- Har qo'ng'iroq (kiruvchi va chiquvchi): `/var/spool/asterisk/monitor/biolife/<uuid>.wav` (ikkala tomon bitta faylda, 8 kHz). Papka `asterisk:biolife 2750`, default ACL `other::---`: fayllar `-rw-r----- asterisk biolife`. Bot yozuvga tegmaydi; dashboard faqat o'qiydi (`systemd`: faqat shu papka, faqat o'qish uchun).
- Tekshiruv: `ls -l /var/spool/asterisk/monitor/biolife | tail`; dashboard → Qo'ng'iroqlar → tinglash; `sudo -u sunop ls /var/spool/asterisk/monitor/biolife` → `Permission denied` (Kumush/Adamari foydalanuvchilari ham).
- Saqlash: `YOZUV_SAQLASH_KUN` (standart 30) dan eskilari har kuni 04:50 o'chiriladi (`biolife-yozuv-tozalash`, `asterisk` sifatida; o'chira olmasa — Telegram ogohlantirish). Yozuvlar tungi zaxiraga **kirmaydi**. Muddatni o'zgartirish: `.env` → `install.sh`.
- **Ochiq savol (SAVOLLAR P4):** mijozga "suhbat sifat uchun yozib olinadi" deb aytilishi kerakmi (qonun va kompaniya siyosati) va necha kun saqlanadi — egasi hal qiladi. Hozir bot buni aytmaydi; kerak bo'lsa salom matniga qo'shiladi (bot tomoni, W1).
- `MixMonitor` yozuvi ulashda ham davom etadi (bosh operator ovozi ham yoziladi).

## 12. Zaxira va tiklash

Har kuni 03:45 (Toshkent): `data/biolife.db` (qo'ng'iroqlar jurnali, buyurtmalar, murojaatlar, lidlar navbati) va `data/chiquvchi.csv` (bo'lsa) → `/var/backups/biolife/biolife_YYYYmmdd_HHMM.tar.age` (0600, 14 kun). Yozuvlar kirmaydi.

Zaxirada raqamlar, manzillar va transkriptlar bor — **shifrlash majburiy**: `BIOLIFE_BACKUP_AGE_RECIPIENT` bo'sh bo'lsa `install.sh` o'tmaydi va zaxira yozilmaydi (ongli istisno: `BIOLIFE_BACKUP_SHIFRSIZ=1`, tavsiya etilmaydi). Zaxira skripti (root) sozlamani biolife yoza oladigan `.env` dan emas, `install.sh` yozgan `/etc/biolife/backup.env` (root 0600) dan oladi; biolife fayllarini biolife sifatida o'qiydi.

**Shifrlash kaliti (bir marta, o'z kompyuteringizda, serverda EMAS):**

```bash
age-keygen -o biolife_zaxira.key        # "Public key: age1..." qatorini .env ga: BIOLIFE_BACKUP_AGE_RECIPIENT=age1...
```

`biolife_zaxira.key` ni xavfsiz joyda saqlang (va ikkinchi nusxa). Kalitsiz zaxirani ochib bo'lmaydi. Shifrlangan zaxiraga `.env` ham kiradi.

**Serverdan tashqariga nusxa**, boshqa kompyuterdan har kuni: `rsync -a root@<server>:/var/backups/biolife/ ~/biolife_zaxira/`

**Tiklash** (bir marta sinab ko'ring; yopiq kalit serverga ko'chirilmaydi):

```bash
# o'z kompyuteringizda:
ssh root@<server> cat /var/backups/biolife/biolife_20261021_0345.tar.age \
  | age -d -i biolife_zaxira.key \
  | ssh root@<server> 'umask 077; mkdir -p /root/tiklash && tar -x -C /root/tiklash'
# serverda:
cd /root/tiklash
systemctl stop biolife-dialer biolife-operator biolife-dashboard
rm -f /opt/biolife/data/biolife.db-wal /opt/biolife/data/biolife.db-shm     # eski bazaning WAL fayllari aralashmasin
install -o biolife -g biolife -m 640 biolife.db /opt/biolife/data/biolife.db
systemctl start biolife-operator biolife-dashboard
systemctl is-enabled --quiet biolife-dialer && systemctl start biolife-dialer
```

## 13. Legacy-host gate (umumiy server izolyatsiyasi)

`sudo bash deploy/biolife/install.sh --tekshir` va [legacy_host_gate.md](deploy/biolife/legacy_host_gate.md): `id biolife` (faqat biolife guruhi), huquqlar (kod, `.env`, SIP fayli 0400, qo'ng'iroq va yozuv papkalari), 9096/8096 faqat 127.0.0.1 da, biolife Sun/Kumush/Adamari `.env` va SIP parollarini o'qiy olmaydi va aksincha (yozuvlar ham), boshqa foydalanuvchilar `adm`/`systemd-journal` va Asterisk CLI guruhida emas. Har o'rnatishdan, `--reload` dan va boshqa tenant yangilanishidan keyin.

**Toll-fraud:** Biolife trunk'ida chiquvchi bor. Asterisk CLI soketi va `/var/spool/asterisk/outgoing` ga yoza oladigan har kim (Sun dialeri `sunspool` guruhi orqali — `--tekshir` ⚠ ko'rsatadi) `biolife-in` dan ham qo'ng'iroq qila oladi: bu umumiy Asterisk'ning tabiati. Oxirgi to'siq — utel'dagi xalqaro blok (T4, yozma).

AudioSocket porti (127.0.0.1:9096) parolsiz: shu serverdagi istalgan lokal foydalanuvchi soxta "qo'ng'iroq" ochib VoiceLab kreditini sarflashi mumkin. Tavsiya (egasining qarori, `[?]`):

```bash
nft add table inet biolife
nft add chain inet biolife out '{ type filter hook output priority 0; }'
nft add rule inet biolife out ip daddr 127.0.0.1 tcp dport 9096 meta skuid != '{ 0, asterisk, biolife }' reject
```

## 14. Loglar va kundalik tekshiruv

| Nima | Buyruq |
|---|---|
| bot logi | `journalctl --namespace=biolife -u biolife-operator -f` (alohida journal, 30 kun / 500 MB: raqam, manzil va suhbat umumiy journal'ga tushmaydi) |
| dialer | `journalctl --namespace=biolife -u biolife-dialer -n 50` |
| sog'liq (hozir) | `sudo -u biolife /opt/biolife/venv/bin/python /opt/biolife/deploy/biolife/biolife_health.py --dry-run` |
| sog'liq (oxirgi) | `cat /opt/biolife/data/health.json` |
| timerlar | `systemctl list-timers 'biolife-*'` |
| SIP kuzatuvchi | `journalctl -u biolife-watchdog -n 20`; `asterisk -rx "pjsip show registrations"` |
| Asterisk | `grep BIOLIFE /var/log/asterisk/messages*`; `asterisk -rx "core show channels"` |
| yozuvlar tozalash | `journalctl -u biolife-yozuv-tozalash -n 5` |
| zaxira | `journalctl -u biolife-backup -n 20`; `ls -l /var/backups/biolife` |
| dashboard | `journalctl --namespace=biolife -u biolife-dashboard -n 50` |

Avtomatik ogohlantirishlar (Telegram, `[Biolife]`): bot porti yopiq, bot qotgan (restart), crash-loop, `biolife-in` 270 s dan ko'p ro'yxatdan o'tmagan, SIP login/parol rad etildi, VoiceLab ishlamayapti, RAM/disk, dialer to'xtadi (yoqilgan bo'lsa), zaxira yoki yozuv tozalash xato bilan tugadi, guruhga xabar yuborilmadi.

`biolife-watchdog` umumiy serverda **hech qachon** Asterisk'ni restart qilmaydi (u Sun, Kumush va Adamari qo'ng'iroqlarini ham uzadi): faqat `pjsip send register biolife-in` va ogohlantirish.

### Dashboard'ga kirish (SSH tunnel)

```bash
ssh -N -L 8096:127.0.0.1:8096 <foydalanuvchi>@<server>
# brauzerda: http://localhost:8096
```

nginx + TLS (boshqa xodimlarga, `[?]` D1): Kumush'dagidek alohida `server` bloki (`proxy_pass http://127.0.0.1:8096;`, faqat ofis IP'lari, HSTS), keyin `.env` ga `DASHBOARD_COOKIE_SECURE=1` va `DASHBOARD_PROXY=1` (faqat shu nginx bloki bo'lsa), `install.sh`.

## 15. Yangilash, orqaga qaytarish, ajratish

**Yangilash** (kod yoki `.env` o'zgargach):

```bash
cd ~/biolife && git pull
sudo bash deploy/biolife/install.sh --dry-run
sudo bash deploy/biolife/install.sh
```

Tartib: zaxira (`/root/zaxira/biolife_<vaqt>`, oxirgi 10 ta) → kod → sinovlar (o'tmasa eski kod qaytadi) → salom keshi (eski bot hali ishlayapti) → dialer to'xtaydi → faol Biolife qo'ng'iroqlari tugashini kutish (10 daqiqagacha) → restart. Asterisk fayllari o'zgargan bo'lsa, oxirida `--reload` ni eslatadi (dialer ham o'shanda yoqiladi).

| Holat | Buyruq | Nima bo'ladi |
|---|---|---|
| Yangi versiya yomon | `sudo bash deploy/biolife/install.sh --orqaga` | oxirgi zaxiradagi kod, `/opt/biolife/.env`, unitlar, root skriptlari va Asterisk biolife fayllari qaytadi; bot, dashboard (va yoqilgan bo'lsa dialer) qayta ishga tushadi. Ma'lumotlar (biolife.db) va yozuvlar qaytmaydi (12-bo'lim). Asterisk fayllari qaytgan bo'lsa — `--reload` |
| Bot liniyadan butunlay uzilsin | `sudo bash deploy/biolife/install.sh --ajratish`, keyin sokin paytda `--reload` | avval dialer to'xtaydi va spool ACL olinadi, `#include` qatorlari izohga olinadi (zaxira bilan), Biolife servislari va timerlari to'xtaydi. Sun, Kumush va Adamari'ga tegilmaydi. Qayta ulash: `install.sh` |
| Mijozlar darhol odamga tushsin | utel / kompaniya | reklama raqami yo'nalishini odam operatorlarga qaytarish (T1) |

To'liq olib tashlash (faqat qaror qilinsa, qo'lda): `--ajratish` va `--reload`, keyin `systemctl disable --now 'biolife-*'`, `rm /etc/systemd/system/biolife-*` (va `biolife-yozuv-tozalash.service.d`), `rm /usr/local/sbin/biolife-* /etc/sudoers.d/biolife-health /etc/systemd/journald@biolife.conf`, `/etc/asterisk/*_biolife.conf` va `#include` qatorlari, `setfacl -x u:biolife /var/spool/asterisk/outgoing /var/spool/asterisk/outgoing_done`, `userdel biolife`, `/opt/biolife`, `/etc/biolife`, `/var/lib/asterisk/calls_biolife`, `/var/spool/asterisk/tmp_biolife`, yozuvlar papkasi. Oldin zaxirani o'zingizga ko'chirib oling.

## 16. Muammolar

| Belgi | Sabab | Nima qilish |
|---|---|---|
| `ALERT_TG_TOKEN va ALERT_TG_CHAT yo'q` | Telegram sozlanmagan | 3-bo'lim; chetlab o'tish yo'q |
| `⚠ GURUH_TG_TOKEN/GURUH_TG_CHAT bo'sh` | guruh sozlanmagan | buyurtmalar faqat dashboard'da; 3-bo'lim |
| `⚠ SIP_IN_USER hali namuna` | `.env` da `<...>` qolgan | anketadagi loginni yozing |
| `port 9096 band` | boshqa dastur | `ss -ltnp \| grep 9096`; `.env` da boshqa `BRIDGE_PORT` (9092-9095 emas) |
| `DIAL_FORMAT=998{raqam9} — utel'da faqat {raqam9}` | utel'da 998... boshqa abonentga tushgan (POYDEVOR 2.9) | `DIAL_FORMAT={raqam9}` |
| `CallerID raqami yo'q ... 603` | `CALLERID` bo'sh va login raqam emas | `CALLERID=<raqam>` (T4) |
| `BOSH_OPERATOR_RAQAM aniq 9 raqam` | 998..., + yoki bo'sh joy | 9 raqam, masalan `901234567` |
| `[transport-udp] transport topilmadi` | transport boshqa nomda | `grep -n 'type=transport' -B3 /etc/asterisk/pjsip*.conf`, nomini `SIP_TRANSPORT` ga |
| `shu SIP akkauntni allaqachon ro'yxatdan o'tkazmoqda` | xuddi shu login boshqa trunk'da | bitta akkaunt — bitta joy (T3) |
| `identify o'chirildi` | utel softswitch IP'si Adamari/Kumush bilan umumiy | normal (kiruvchi `line` orqali); `SIP_USUL=ip` bu holatda ishlamaydi |
| `biolife-in Rejected` | login/parol | `.env` (T2), keyin `install.sh` va `--reload`; tez-tez urinmang |
| qo'ng'iroqlar goh botga, goh boshqa joyga | ikkinchi registratsiya | T3 |
| qo'ng'iroq kelmaydi, registratsiya bor | 55 500 25 55 yo'naltirilmagan, firewall | T1, T5; `asterisk -rx "pjsip set logger on"` (qisqa vaqt) |
| bot javob beradi, raqam bo'sh | caller ID yoqilmagan | utel |
| ulandi va darhol uzildi | bot porti yopiq | `systemctl status biolife-operator`, `journalctl --namespace=biolife -u biolife-operator -n 50` |
| yozuv yo'q | `app_mixmonitor` yo'q yoki papka huquqi | `asterisk -rx "module show like mixmonitor"`; `ls -ld /var/spool/asterisk/monitor/biolife` (asterisk:biolife 2750) |
| dashboard yozuvni ochmaydi | fayl `other` bilan, guruh o'qiy olmaydi | `getfacl -p /var/spool/asterisk/monitor/biolife` (`default:group::r--`); `install.sh` |
| dialer: `natija: xato` ~15 s da | call-file 0644 (10-bo'lim) | dvigatel tuzatishi; `getfacl /var/spool/asterisk/tmp_biolife` |
| ulash: test telefoni jiringlamaydi | gipoteza rad etildi (9-bo'lim) yoki raqam mos emas | konsol; `BOSH_OPERATOR_RAQAM` = bot yozgan raqam |
| `sinovlar o'tmadi` | kod xatosi | install.sh eski kodni qaytargan; log yo'li chiqishda. Favqulodda: `sudo BIOLIFE_SINOVSIZ=1 bash deploy/biolife/install.sh` |
| `commit qilinmagan o'zgarishlar bor` | serverda qo'lda tahrir | commit/stash; favqulodda `BIOLIFE_MAJBUR=1` |
| `sozlamalar.env bor` | Sun usulidagi fayl | hammasi `.env` da: qiymatlarni ko'chirib, faylni o'chiring |

## 17. Ochiq savollar (o'rnatishga ta'siri)

| Savol | Hozirgi xavfsiz standart |
|---|---|
| T1-T6 (2-bo'lim) | T1-T3, T6 hal bo'lmaguncha `--reload` yo'q |
| T4: chiquvchi, CallerID, xalqaro blok | `DIALER_YOQIQ=0`, `OPERATOR_ULASH=0` |
| O1: bosh operator raqami, soati, jonli ulashmi | `OPERATOR_ULASH=0` (murojaat + guruh); ulash faqat 9-bo'limdagi sinovdan keyin |
| P4: yozuv necha kun, mijozga aytiladimi | 30 kun; aytilmaydi (egasi qarori) |
| L3: Telegram guruh, unda kimlar bor | `GURUH_TG_*` bo'sh bo'lsa — faqat dashboard |
| L4: chiquvchi soatlari, urinishlar | 09:00-17:00 har kuni, 3 urinish, 1 soat oraliq |
| D1: dashboard'ni kim ko'radi | faqat SSH tunnel; nginx+TLS ixtiyoriy |
| AudioSocket porti parolsiz (13-bo'lim) | nftables — egasining qarori |
