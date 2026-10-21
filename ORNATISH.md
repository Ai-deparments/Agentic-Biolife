# KUMUSH NUR AI operatori: serverga o'rnatish

> **Maqsad:** egasi Kumush Nur botini Sun-Hightech (va Adamari) ishlab turgan serverga, ularga tegmasdan, qadamma-qadam o'rnatishi, birinchi sinov qo'ng'irog'ini qilishi, kerak bo'lsa orqaga qaytarishi.
> **Holat:** 2026-10-16, qoralama. Uztelecom SIP varaqasi va OX API token hali kelmagan: ular kelguncha bot va dashboard o'rnatiladi, telefon liniyasi keyin ulanadi. `[?] egasi tasdiqlaydi` = hali javob kutilayotgan savol ([SAVOLLAR.md](SAVOLLAR.md)).
> **Asosiy fayllar:** [deploy/kumush/install.sh](deploy/kumush/install.sh) (yagona o'rnatish buyrug'i), [.env.example](.env.example) (`.env` namunasi — yagona: bot, sync, specs, dashboard va install.sh), [deploy/kumush/legacy_host_gate.md](deploy/kumush/legacy_host_gate.md) (izolyatsiya tekshiruvi).

**MUHIM:** shu repodagi `deploy/sozla.sh` va `yangilash.sh` — Sun-Hightech'niki: ular `/opt/sunhightech` ga yozadi va **Sun'ni buzadi**. Kumush uchun FAQAT `deploy/kumush/install.sh`. (install.sh ularni serverdagi `/opt/kumushnur` ga umuman ko'chirmaydi.)

## 1. Nima o'rnatiladi va nimaga tegilmaydi

```text
 Uztelecom softswitch ──SIP/RTP (UDP 5060, 10000-20000)──> Asterisk (Sun'niki, umumiy)
                                                            │  kumush-in (pjsip_kumush.conf)
                                                            │  kumush-kiruvchi -> kumush-bot (extensions_kumush.conf)
                                                            v
                                AudioSocket 127.0.0.1:9095 ──> kumush-operator (bot, kumush foydalanuvchisi)
                                                                 │ katalog: data/katalog.json (RAM)
 OX-system ──(har 30 daq, API token)──> kumush-sync ──> PostgreSQL kumush_nur ──> data/katalog.json
 Ishlab chiqaruvchi saytlari ──(03:00)──> kumush-specs ──> tasdiqlash navbati
 Siz (brauzer) ──SSH tunnel──> 127.0.0.1:8095 kumush-dashboard (murojaatlar, qo'ng'iroqlar)
```

| Kumush'niki (yangi) | Sun/Adamari'niki (tegilmaydi) |
|---|---|
| foydalanuvchi `kumush` (shell yo'q), `/opt/kumushnur` (0750), `.env` (0600) | `sunop`, `/opt/sunhightech`, Adamari fayllari |
| port 9095 (bot), 8095 (dashboard) — faqat 127.0.0.1 | 9093 (Sun), 9092 (Adamari), 9094 (Sun WSS), 8088 (Adamari dashboard) |
| `/etc/asterisk/pjsip_kumush.conf`, `extensions_kumush.conf`, `/var/lib/asterisk/calls_kumush` | `pjsip_sun.conf`, Adamari `pjsip.conf`, transport (UDP 5060), `modules.conf`, `rtp.conf` |
| asosiy `pjsip.conf` va `extensions.conf` ga **bittadan** `#include` qatori (zaxira bilan) | ularning qolgan mazmuni |
| servislar `kumush-*`, PostgreSQL rol `kumush_app` va baza `kumush_nur` | `sun-*`, `adamari-*` |
| — | swap, sysctl, needrestart, ufw siyosati, SSH sozlamasi (Sun'ning `sozla.sh` qilgan) |

Bot **faqat kiruvchi** qo'ng'iroqlarga javob beradi: dialplan'da `Dial()` yo'q, chiquvchi kontekst yo'q, REFER (o'tkazish) o'chiq. Bot faqat savol-javob qiladi, buyurtma qabul qilmaydi. Narx va qoldiqni faqat katalogdan aytadi, o'ylab topmaydi.

## 2. Oldindan kerak

| Nima | Qayerdan | Izoh |
|---|---|---|
| Server | Sun ishlab turgan server (egasining qarori, 2026-10-16) | Ubuntu 24.04 (Python 3.12), Asterisk 18+ (AudioSocket moduli bilan), root SSH. Uztelecom SIP ko'pincha faqat O'zbekiston ichidagi tarmoqdan ishlaydi (TEXNIK_TOPILMALAR.md §1) |
| Bo'sh resurs | `free -m`, `df -h` | bot ~300-500 MB RAM, PostgreSQL ~100 MB; disk 2 GB+ |
| Telegram ogohlantirish boti va chati | @BotFather | **MAJBURIY**: bo'lmasa install.sh o'rnatmaydi (POYDEVOR oltin qoida 3). Sun'nikidan alohida chat tavsiya etiladi |
| Telegram: perechisleniye so'rovlari uchun menejer chati | kompaniya | `B2B_TG_TOKEN`, `B2B_TG_CHAT`. Qaysi menejer: `[?] egasi tasdiqlaydi` (S3) |
| VoiceLab API kaliti | voicelab.uz → API keys | ruxsatlar: LLM, Speech to text, Realtime STT, Text to speech, Realtime TTS, Voices (read). Sun bilan bir akkauntmi: `[?] egasi tasdiqlaydi` (O2; bir akkauntda bir vaqtdagi limit umumiy) |
| Uztelecom SIP ulanish varaqasi | Uztelecom (kompaniya so'raydi) | 3-bo'lim. Kelguncha Asterisk qismi o'tkaziladi |
| OX-system API token | kompaniyaning OX "owner"i | 4-bo'lim. Kelguncha Excel eksport |
| Zaxira shifrlash kaliti (age) | o'z kompyuteringizda | 9-bo'lim. Bo'lmasa zaxira shifrlanmaydi (ogohlantirish beriladi) |

## 3. Uztelecom'dan nima olish va ularga nima berish

`vos.uztelecom.uz` — SIP server **emas**, FreePhone / intellektual raqamlar portali; `5000808` + parol, ehtimol, portal logini ([TEXNIK_TOPILMALAR.md](TEXNIK_TOPILMALAR.md) §1). Bot uchun Uztelecom'dan alohida **SIP ulanish varaqasi** kerak:

| Olish kerak | `.env` kaliti |
|---|---|
| softswitch IP yoki host va port | `SIP_IN_SERVER` (masalan `10.20.30.40:5060`) |
| login formati (5000808 / 555000808 / 998555000808) | `SIP_IN_USER` (auth login farq qilsa `SIP_IN_AUTH_USER`) |
| parol | `SIP_IN_PASS` (faqat `.env` da; `\` belgisi bo'lmasin; `#` yoki bo'sh joy bo'lsa qo'shtirnoqqa oling) |
| ulanish usuli: registratsiya yoki IP orqali | `SIP_USUL=reg` yoki `SIP_USUL=ip` |
| INVITE va RTP qaysi IP'lardan keladi | `SIP_MATCH` (vergul bilan) |
| From/To domeni (softswitch hostidan farq qilsa) | `SIP_IN_DOMAIN` |
| kodek: G.711 A-law (alaw) | o'zgartirish kerak emas (`allow=alaw,ulaw`) |
| bir vaqtdagi kanallar soni | `[?] egasi tasdiqlaydi` (T3) |

Uztelecom'dan **so'rash**: caller ID (mijoz raqamini ko'rsatish) yoqilsin (alohida so'ralmasa yoqilmaydi, bot mijoz raqamini bilmaydi); **chiquvchi va xalqaro qo'ng'iroqlar akkaunt darajasida bloklansin** — bu `--reload` dan OLDINGI majburiy shart (`[?] egasi tasdiqlaydi`, SAVOLLAR T7). Sabab: umumiy serverda Kumush trunk'i faqat kiruvchi qilib sozlangan (aor/contact yo'q, endpoint'da `outbound_auth` yo'q, `identify_by=ip`), lekin boshqa tizim (Sun call-file'lari, Asterisk CLI, boshqa dialplan) baribir urinib ko'rishi mumkin; provayder tomonidagi blok — oxirgi to'siq (toll-fraud).
Uztelecom'ga **berish**: serverning tashqi IP manzili (`curl -4 ifconfig.me` yoki hosting panelidan): registratsiya yoki INVITE shu IP'dan/ga bo'ladi.

**Bitta akkaunt — bitta registratsiya.** Shu login ofis IP-telefonida, softfonda yoki eski ATS'da ro'yxatdan o'tgan bo'lsa, botni ulashdan **oldin** u yerdan o'chiring, aks holda qo'ng'iroqlar adashadi (`[?] egasi tasdiqlaydi`, T5).

Kompaniyaning ommaviy raqami FreePhone/intellektual raqam bo'lsa, uni bot raqamiga yo'naltirish va muammo bo'lsa odam operatorlarga qaytarish o'sha portalda kompaniyaning o'zi tomonidan qilinadi (TEXNIK_TOPILMALAR.md §1, tekshirilmagan).

## 4. OX-system'dan nima olish

1. Kompaniyaning OX'dagi "owner"i: Sozlamalar → **API token** → `OX_API_TOKEN`; kabinet manzili `https://<subdomen>.ox-sys.com` → `OX_BASE_URL`.
2. OX qo'llab-quvvatlashidan (+998 78 113 61 11) yozma tasdiq: shu token bilan mahsulotlar, lokatsiya bo'yicha qoldiq va narxlarni faqat o'qish mumkinmi, so'rovlar limiti qancha (`[?] egasi tasdiqlaydi`, K1).
3. Lokatsiyalar ID'si: Hub (Cho'lpon 15A) va Spoke-2 (Ohangaron shoh 55/2) → `OX_LOCATION_MAP={"hub": "<id>", "spoke2": "<id>"}`.
4. **OX login-parolini bermang va so'ramang**: bu OX litsenziyasiga zid (oferta 7.1.3).
5. Token kelguncha: OX'dan Excel eksport → `.env`: `KUMUSH_SYNC_SOURCE=excel` (papka standarti `/opt/kumushnur/data/ox_excel`, eng yangi fayl olinadi), faylni serverga: `scp eksport.xlsx root@<server>:/opt/kumushnur/data/ox_excel/ && ssh root@<server> chown kumush:kumush /opt/kumushnur/data/ox_excel/eksport.xlsx`.

## 5. O'rnatish qadamlari

### 5.1. Kodni serverga olish

```bash
ssh root@<server>
git clone <kumush_nur repo manzili> ~/kumush_nur      # yoki: cd ~/kumush_nur && git pull
cd ~/kumush_nur
```

Kodni Windows'dan nusxa qilsangiz, `git clone` afzal: install.sh commit qilinmagan o'zgarishlar bo'lsa to'xtaydi (serverda qo'lda tahrir yo'q, POYDEVOR oltin qoida 9).

### 5.2. `.env` ni to'ldirish

```bash
cp .env.example .env
chmod 600 .env
nano .env
```

Faqat `~/kumush_nur/.env` ni tahrirlang: `/opt/kumushnur/.env` ni install.sh har safar shundan yozadi. Majburiy: `ALERT_TG_TOKEN`, `ALERT_TG_CHAT`, `VOICELAB_API_KEY`. `DATABASE_URL` ni bo'sh qoldiring: install.sh `kumush_app` uchun parol yaratib o'zi yozadi. Kerak bo'lmagan kalitni bo'sh yozmang, qatorni umuman olib tashlang: `DATA_DIR=` (bo'sh) standart papkani bekor qiladi, install.sh buni xato deydi.

Dashboard paroli (birinchi o'rnatishdan keyin, venv paydo bo'lgach):

```bash
sudo -u kumush /opt/kumushnur/venv/bin/python /opt/kumushnur/dashboard_run.py --parol-hash
# chiqqan qatorni .env ga: DASHBOARD_PAROL_HASH=...   va  DASHBOARD_USER=<login>
```

### 5.3. Avval quruq ishga tushirish (hech narsa o'zgarmaydi)

```bash
sudo bash deploy/kumush/install.sh --dry-run
```

Ko'rsatadi: `.env` xatolari (⛔) va ogohlantirishlar (⚠), port 9095/8095 bo'shmi, Sun (9093) va Adamari (9092) kimniki, qaysi paketlar o'rnatiladi, qaysi fayllar o'zgaradi, Asterisk fayllari (parol `******`). Sir ekranga chiqmaydi.

### 5.4. O'rnatish

```bash
sudo bash deploy/kumush/install.sh
```

10 qadam: `.env` va Telegram tekshiruvi → portlar → paketlar (python3-venv, rsync, postgresql, age) → `kumush` foydalanuvchisi → zaxira va kod (`/opt/kumushnur`) → venv va **tarmoqsiz sinovlar** (o'tmasa eski kod qaytariladi) → PostgreSQL (`kumush_app`, `kumush_nur`, `pg_trgm`, sxema) → Asterisk fayllari va `#include` (SIP to'ldirilgan bo'lsa) → servislar va timerlar → salom keshi, bot va dashboard.

Asterisk fayllari yoziladi, lekin **yuklanmaydi**: Asterisk'ni qayta yuklashni siz sokin paytda qilasiz (5.6).

### 5.5. Telegram sinovi va izolyatsiya tekshiruvi

```bash
sudo -u kumush /opt/kumushnur/venv/bin/python /opt/kumushnur/deploy/kumush/kumush_health.py --sinov "salom"
sudo bash deploy/kumush/install.sh --tekshir
```

Telegram'ga `[KUMUSH NUR] Sinov xabari` kelishi kerak. `--tekshir` hammasi ✅ bo'lishi kerak; natijani [legacy_host_gate.md](deploy/kumush/legacy_host_gate.md) oxiridagi jadvalga yozing.

### 5.6. Asterisk'ni yuklash (sokin paytda, o'zingiz)

```bash
sudo bash deploy/kumush/install.sh --reload
```

Serverdagi **hamma** faol qo'ng'iroqlar (Sun, Adamari, Kumush) tugashini 10 daqiqagacha kutadi, keyin `asterisk -rx "core reload"`. Faol qo'ng'iroqlar uzilmaydi, lekin baribir kechqurun yoki erta tongda qiling. Keyin tekshiring:

```bash
asterisk -rx "pjsip show registrations"     # kumush-in  ...  Registered  (Sun va Adamari qatorlari ham joyida)
asterisk -rx "pjsip show endpoint kumush-in"
asterisk -rx "dialplan show kumush-kiruvchi"
```

`Rejected` bo'lsa: login/parol (`SIP_IN_USER`, `SIP_IN_AUTH_USER`, `SIP_IN_PASS`). Ketma-ket noto'g'ri parolda akkaunt ~180 s bloklanishi mumkin, shuning uchun tez-tez qayta urinmang. `No response` / `Unregistered` bo'lsa: softswitch IP, firewall, Uztelecom server IP'sini ruxsat etganmi.

## 6. Birinchi sinov qo'ng'irog'i (o'z telefoningizdan)

Avval faqat o'zingizning va kompaniyaning test telefonlaridan (`[?] egasi tasdiqlaydi`, O1). Ikkita terminal oching:

```bash
journalctl --namespace=kumush -u kumush-operator -f
tail -f /var/log/asterisk/messages.log /var/log/asterisk/messages 2>/dev/null | grep --line-buffered KUMUSH
```

**Oldin (majburiy):** Uztelecom chiquvchi va xalqaro qo'ng'iroqlarni blokladimi (3-bo'lim, T7) — tasdiq yozma bo'lsin. `--reload` dan keyin: `asterisk -rx "pjsip show endpoint kumush-in" | grep -i identify_by` → `ip`.

| # | Nima qilasiz | Nima bo'lishi kerak |
|---|---|---|
| 0 | Qo'ng'iroqdan oldin | `pjsip show registrations`: `kumush-in` Registered (IP usulida registratsiya yo'q); `ss -ltnp \| grep 9095`: `127.0.0.1:9095`, python; Telegram sinov xabari kelgan |
| 1 | Bot raqamiga qo'ng'iroq qiling | 1-2 gudokda javob, o'zbekcha salom (kompaniya nomi bilan; aniq matni `[?] egasi tasdiqlaydi`, P1) |
| 2 | messages.log ga qarang | `KUMUSH kiruvchi: EXTEN=... To=... CALLERID=99890123**** (12 xona)`. EXTEN = raqam yoki `s` (DID To'da). CALLERID bo'sh bo'lsa: Uztelecom'da caller ID yoqilmagan (3-bo'lim) |
| 3 | Ruscha 2 ta to'liq gap gapiring | bot ruschaga o'tadi (Gulnoza ovozi) |
| 4 | Mahsulot so'rang (masalan "sement M500 bormi, narxi qancha?") | narx va qoldiq faqat katalogdan; katalog bo'sh yoki mahsulot yo'q bo'lsa: "aniq narxni menejerimiz aytadi" (o'ylab topilgan narx YO'Q) |
| 5 | "Ishga kirmoqchiman" deng | HR: Eltuzar Kamolov, Telegram @else_kamolov, +998 93 529 14 33, avval Telegram'dan yozish |
| 6 | "Perechisleniye bilan olmoqchiman" deng | kompaniya, kontakt, mollar, hajm so'raladi; menejer chatiga Telegram xabari keladi (raqamingiz bilan) |
| 7 | "Rahbaringizni chaqiring" yoki shikoyat qiling | "Hozir sizni savdo bo'limimiz rahbariga ulayman", ovoz almashadi (ROP), chegirma va qaytarish va'da qilinmaydi |
| 8 | Go'shakni qo'ying | dashboard'da qo'ng'iroq, transkript va murojaatlar (shikoyat, rop, b2b) ko'rinadi; `ls /var/lib/asterisk/calls_kumush` bo'sh |
| 9 | **Sun raqamiga ham** qo'ng'iroq qiling | Sun boti odatdagidek javob beradi (umumiy server: Kumush Sun'ni buzmagan) |
| 10 | Adamari test qo'ng'irog'i (bo'lsa) | Adamari odatdagidek |

Bir necha qo'ng'iroqdan keyin, DID va caller ID aniq bo'lgach: `.env` da `SIP_LOG_BIRINCHI=0`, keyin `sudo bash deploy/kumush/install.sh` va `--reload`.

**Bot go'shakni qo'yganda (BYE) provayder 401 qaytarsa** (`asterisk -rx "pjsip set logger on"` bilan birinchi qo'ng'iroqda ko'rinadi; mijoz tomonda qo'ng'iroq bot xayrlashgandan keyin ham uzilmaydi): `.env` da `SIP_BYE_AUTH=1`, keyin `install.sh` va `--reload`. Standart `0` — endpoint provayder so'roviga javob bermaydi, ya'ni shu liniyadan chiquvchi INVITE autentifikatsiyadan o'tolmaydi.

**Soxta INVITE sinovi** (ixtiyoriy, xavfsizlik): softswitch bo'lmagan IP'dan `From: sip:kumush-in@...` bilan INVITE (masalan `sipsak`/`sipp`) — 401/403/404 bilan rad etilishi kerak; haqiqiy kiruvchi qo'ng'iroq esa botga yetadi.

## 7. Loglar va kundalik tekshiruv

| Nima | Buyruq |
|---|---|
| bot logi | `journalctl --namespace=kumush -u kumush-operator -f` (yoki `-n 100`). Alohida journal (`LogNamespace=kumush`, 30 kun / 500 MB): raqam va suhbat matni Sun/Adamari bilan umumiy journal'ga tushmaydi |
| sog'liq (hozir) | `sudo -u kumush /opt/kumushnur/venv/bin/python /opt/kumushnur/deploy/kumush/kumush_health.py --dry-run` |
| sog'liq (oxirgi) | `cat /opt/kumushnur/data/health.json` |
| timerlar | `systemctl list-timers 'kumush-*'` |
| OX sinxroni | `journalctl --namespace=kumush -u kumush-sync -n 50` |
| mahsulot tarkibi | `journalctl --namespace=kumush -u kumush-specs -n 50` |
| SIP kuzatuvchi | `journalctl -u kumush-watchdog -n 20`; `asterisk -rx "pjsip show registrations"` |
| Asterisk | `grep KUMUSH /var/log/asterisk/messages*`; `asterisk -rx "core show channels"` |
| zaxira | `journalctl -u kumush-backup -n 20`; `ls -l /var/backups/kumushnur` |
| dashboard | `journalctl --namespace=kumush -u kumush-dashboard -n 50` |

Avtomatik ogohlantirishlar (Telegram, `[KUMUSH NUR]`): bot porti yopiq, bot qotgan (restart), crash-loop, `kumush-in` 270 s dan ko'p ro'yxatdan o'tmagan, VoiceLab ishlamayapti (qutqaruv rejimi), RAM/disk, katalog 3 soatdan eski, OX sinxroni / tarkib / zaxira xato bilan tugadi, SIP login/parol rad etildi.

`kumush-watchdog` umumiy serverda **hech qachon** Asterisk'ni restart qilmaydi (bu Sun va Adamari qo'ng'iroqlarini ham uzadi): faqat `pjsip send register kumush-in` va ogohlantirish. Asterisk restart kerak bo'lsa, siz qarorni o'zingiz qilasiz.

### Dashboard'ga kirish (SSH tunnel)

```bash
ssh -N -L 8095:127.0.0.1:8095 <foydalanuvchi>@<server>      # root emas: tunnel uchun oddiy SSH foydalanuvchisi yetadi
# brauzerda: http://localhost:8095
```

Eslatma: shu serverdagi istalgan lokal jarayon ham 127.0.0.1:8095 ga ulana oladi. Login cheklovi (15 daqiqada 5/20 xato urinish) parol terishni to'xtatadi, lekin boshqa tenant ataylab xato urinib, kirishni 15 daqiqaga yopib qo'yishi mumkin (`[?] egasi tasdiqlaydi`: kerak bo'lsa dashboard'ni unix soketga o'tkazish — TEKSHIRUV_NATIJALARI.md).

### Ixtiyoriy: nginx + TLS (dashboard'ni boshqa xodimlarga ochish)

Faqat kerak bo'lsa (kim ko'radi: `[?] egasi tasdiqlaydi`, D1). Serverda nginx Adamari uchun allaqachon bo'lishi mumkin: alohida fayl qo'shiladi, boshqalariga tegilmaydi.

```nginx
# /etc/nginx/sites-available/kumush-dashboard   (keyin: ln -s ../sites-available/kumush-dashboard /etc/nginx/sites-enabled/)
server {
    listen 443 ssl http2;
    server_name kumush.<domen>;
    ssl_certificate     /etc/letsencrypt/live/kumush.<domen>/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/kumush.<domen>/privkey.pem;
    # faqat ofis IP'laridan (tavsiya)
    allow <ofis_IP>;
    deny all;
    location / {
        proxy_pass http://127.0.0.1:8095;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
    add_header Strict-Transport-Security "max-age=31536000" always;
}
```

```bash
certbot certonly --nginx -d kumush.<domen>
nginx -t && systemctl reload nginx
```

TLS orqali ochilganda `.env` ga `DASHBOARD_COOKIE_SECURE=1` va `DASHBOARD_PROXY=1` yozing (sessiya cookie faqat HTTPS orqali; mijoz IP'si nginx'ning `X-Forwarded-For` idan), keyin `install.sh`. `DASHBOARD_PROXY=1` FAQAT shu nginx bloki bo'lsa: aks holda shu serverdagi istalgan jarayon soxta IP bilan kirish cheklovini aylanib o'tadi. Dashboard porti 8095 baribir 127.0.0.1 da qoladi (unit majburlaydi).

## 8. Yangilash va orqaga qaytarish

**Yangilash** (kod yoki `.env` o'zgargach):

```bash
cd ~/kumush_nur && git pull
sudo bash deploy/kumush/install.sh --dry-run
sudo bash deploy/kumush/install.sh
```

Tartib: zaxira (`/root/zaxira/kumush_<vaqt>`, oxirgi 10 ta) → kod → sinovlar (o'tmasa eski kod qaytadi) → salom keshi (eski bot hali ishlayapti) → faol Kumush qo'ng'iroqlari tugashini kutish (10 daqiqagacha) → restart. Asterisk fayllari o'zgargan bo'lsa, oxirida `--reload` ni eslatadi.

| Holat | Buyruq | Nima bo'ladi |
|---|---|---|
| Yangi versiya yomon | `sudo bash deploy/kumush/install.sh --orqaga` | oxirgi zaxiradagi kod, `/opt/kumushnur/.env`, unitlar, root skriptlari va Asterisk kumush fayllari qaytadi; bot qayta ishga tushadi. Ma'lumotlar (kumush.db, PostgreSQL) qaytmaydi (9-bo'lim) |
| Bot liniyadan butunlay uzilsin | `sudo bash deploy/kumush/install.sh --ajratish`, keyin sokin paytda `--reload` | `#include` qatorlari izohga olinadi (zaxira bilan), Kumush servislari to'xtaydi. Sun va Adamari'ga tegilmaydi. Qayta ulash: `install.sh` |
| Mijozlar darhol odamga tushsin | FreePhone portali (kompaniya) | ommaviy raqam yo'nalishini odam operatorlarga qaytarish (agar raqam shu portal orqali bo'lsa) |

To'liq olib tashlash (faqat qaror qilinsa, qo'lda): `install.sh --ajratish` va `--reload`, keyin `systemctl disable --now 'kumush-*'`, `rm /etc/systemd/system/kumush-*`, `rm /usr/local/sbin/kumush-* /etc/sudoers.d/kumush-health`, `/etc/asterisk/*_kumush.conf` va `#include` qatorlari, `sudo -u postgres dropdb kumush_nur && sudo -u postgres dropuser kumush_app`, `userdel kumush`, `/opt/kumushnur`. Oldin zaxirani o'zingizga ko'chirib oling.

## 9. Zaxira va tiklash

Har kuni 03:30 (Toshkent): `data/kumush.db` (qo'ng'iroqlar, murojaatlar), PostgreSQL `kumush_nur` (katalog, tarkib), `data/katalog.json` va `specs_*.json` (ichki `data_json.tar` da) → `/var/backups/kumushnur/kumush_YYYYmmdd_HHMM.tar.age` (0600, 14 kun).

Zaxirada transkriptlar, mijoz raqamlari va murojaatlar bor — **shifrlash majburiy**: `KUMUSH_BACKUP_AGE_RECIPIENT` bo'sh bo'lsa `install.sh` o'tmaydi va zaxira yozilmaydi (ongli istisno: `KUMUSH_BACKUP_SHIFRSIZ=1`, tavsiya etilmaydi). Zaxira skripti (root) sozlamani kumush yoza oladigan `.env` dan emas, `install.sh` yozgan `/etc/kumushnur/backup.env` (root 0600) dan oladi; kumush fayllarini kumush sifatida o'qiydi.

**Shifrlash kaliti (bir marta, o'z kompyuteringizda, serverda EMAS):**

```bash
age-keygen -o kumush_zaxira.key        # "Public key: age1..." qatorini .env ga: KUMUSH_BACKUP_AGE_RECIPIENT=age1...
```

`kumush_zaxira.key` ni xavfsiz joyda saqlang (va ikkinchi nusxa, masalan USB). Kalitsiz zaxirani ochib bo'lmaydi. Shifrlangan zaxiraga `.env` ham kiradi; shifrsiz zaxiraga kirmaydi.

**Serverdan tashqariga nusxa** (server o'chsa zaxira ham yo'qolmasin), boshqa kompyuterdan har kuni:

```bash
rsync -a root@<server>:/var/backups/kumushnur/ ~/kumush_zaxira/
```

**Tiklash** (bir marta sinab ko'ring):

Yopiq kalit serverga **ko'chirilmaydi**: shifrlangan fayl o'z kompyuteringizda ochiladi va ochilgan mazmun SSH orqali serverga oqib boradi:

```bash
# o'z kompyuteringizda (kumush_zaxira.key shu yerda):
ssh root@<server> cat /var/backups/kumushnur/kumush_20261016_0330.tar.age \
  | age -d -i kumush_zaxira.key \
  | ssh root@<server> 'umask 077; mkdir -p /root/tiklash && tar -x -C /root/tiklash'
# serverda:
cd /root/tiklash
[ -f data_json.tar ] && tar -xf data_json.tar        # katalog.json, specs_*.json
systemctl stop kumush-operator kumush-dashboard kumush-sync.timer
rm -f /opt/kumushnur/data/kumush.db-wal /opt/kumushnur/data/kumush.db-shm     # eski bazaning WAL fayllari aralashmasin
install -o kumush -g kumush -m 640 kumush.db /opt/kumushnur/data/kumush.db
sudo -u postgres pg_restore --clean --if-exists -d kumush_nur kumush_nur.pgdump
install -o kumush -g kumush -m 640 katalog.json /opt/kumushnur/data/katalog.json
systemctl start kumush-operator kumush-dashboard kumush-sync.timer
```

## 10. Legacy-host gate (umumiy server izolyatsiyasi)

`sudo bash deploy/kumush/install.sh --tekshir` va [deploy/kumush/legacy_host_gate.md](deploy/kumush/legacy_host_gate.md): `id kumush` (faqat kumush guruhi), `ls -l` (huquqlar), `ss -ltnp` (9095 va 8095 faqat 127.0.0.1 da), `sudo -u kumush cat /opt/sunhightech/.env > /dev/null` → `Permission denied` bo'lishi shart va aksincha (Sun/Adamari foydalanuvchisi Kumush `.env` va SIP parolini o'qiy olmaydi). Qo'shimcha: Sun/Adamari foydalanuvchilari `adm` / `systemd-journal` guruhida emas (Kumush journal'i), Asterisk CLI soketi guruhida emas va `/var/spool/asterisk/outgoing` ga yoza olmaydi (Kumush liniyasidan chiquvchi qo'ng'iroq yo'li); ufw'da 5060 hammaga ochiq emas. Har o'rnatishdan, `--reload` dan va Sun/Adamari yangilanishidan keyin.

AudioSocket porti (127.0.0.1:9095) parolsiz: shu serverdagi istalgan lokal foydalanuvchi soxta "qo'ng'iroq" ochib VoiceLab kreditini sarflashi mumkin (Sun'ning 9093 porti ham shunday). Xost siyosati — egasining qarori (`[?] egasi tasdiqlaydi`); tavsiya (nftables, faqat root, asterisk va kumush ulana oladi):

```bash
nft add table inet kumush
nft add chain inet kumush out '{ type filter hook output priority 0; }'
nft add rule inet kumush out ip daddr 127.0.0.1 tcp dport 9095 meta skuid != '{ 0, asterisk, kumush }' reject
```

## 11. Muammolar

| Belgi | Sabab | Nima qilish |
|---|---|---|
| install.sh: `ALERT_TG_TOKEN va ALERT_TG_CHAT yo'q` | Telegram sozlanmagan | 2-bo'lim; chetlab o'tish yo'q |
| `port 9095 band` | boshqa dastur | `ss -ltnp \| grep 9095`; `.env` da boshqa `BRIDGE_PORT` (9092-9094 emas) |
| `[transport-udp] transport topilmadi` | Sun/Adamari transporti boshqa nomda | `grep -n 'type=transport' -B3 /etc/asterisk/pjsip*.conf`, nomini `SIP_TRANSPORT` ga |
| `shu SIP akkauntni allaqachon ro'yxatdan o'tkazmoqda` | xuddi shu login boshqa trunk'da | bitta akkaunt — bitta joy; Uztelecom'dan alohida akkaunt |
| `identify o'chirildi` | softswitch IP Sun/Adamari bilan umumiy | normal (kiruvchi `line` belgisi orqali); `SIP_USUL=ip` bu holatda ishlamaydi |
| `kumush-in Rejected` | login/parol | `.env`, keyin install.sh va `--reload`; tez-tez urinmang |
| qo'ng'iroq kelmaydi, registratsiya bor | Uztelecom INVITE'ni boshqa joyga yuboryapti, firewall, ikkinchi registratsiya | `asterisk -rx "pjsip set logger on"` (qisqa vaqt), ufw/hosting firewall, boshqa qurilmalar |
| bot javob beradi, lekin raqam bo'sh | caller ID yoqilmagan | Uztelecom (3-bo'lim) |
| ulandi va darhol uzildi | bot porti yopiq | `systemctl status kumush-operator`, `journalctl --namespace=kumush -u kumush-operator -n 50` |
| narx aytmaydi | katalog bo'sh yoki eski | `journalctl --namespace=kumush -u kumush-sync -n 50`, `ls -l /opt/kumushnur/data/katalog.json` |
| `kamayish himoyasi` (sync xato) | OX ro'yxati keskin qisqardi (yarim javob yoki haqiqatan ko'p mol o'chirildi) | eski katalog saqlanadi; haqiqiy bo'lsa: `sudo -u kumush /opt/kumushnur/venv/bin/python sync_ox.py --force` (crit alert keladi). Bot keyingi snapshot ham shu hajmda bo'lsa uni oladi |
| `sinovlar o'tmadi` | kod xatosi | install.sh eski kodni qaytargan; log yo'li chiqishda. Favqulodda: `sudo KUMUSH_SINOVSIZ=1 bash deploy/kumush/install.sh` |
| `commit qilinmagan o'zgarishlar bor` | serverda qo'lda tahrir | commit/stash; favqulodda `KUMUSH_MAJBUR=1` |
| `sozlamalar.env bor` | Sun usulidagi fayl | Kumush'da hammasi `.env` da: qiymatlarni ko'chirib, faylni o'chiring |

## 12. Ochiq savollar (o'rnatishga ta'siri)

| Savol | Hozirgi xavfsiz standart |
|---|---|
| T1-T5: Uztelecom SIP varaqasi, kanallar, server IP, boshqa registratsiyalar | SIP bo'sh: Asterisk qismi o'tkaziladi; varaqa kelgach `.env` → install.sh → `--reload` |
| T6: ish vaqtidan tashqari | o'rnatish tomonida cheklov yo'q: Asterisk har kiruvchi qo'ng'iroqni botga beradi; bot nima deyishi — bot sozlamasi `[?] egasi tasdiqlaydi` |
| K1: OX token | `kumush-sync.timer` o'chiq; Excel rejimi mumkin |
| M1: tarkib manbalari | `KUMUSH_SPECS_YOQIQ=0` (timer o'chiq) |
| O2: VoiceLab akkaunti | `.env` dagi kalit; Sun bilan bir akkaunt bo'lsa limit umumiy |
| D1: dashboard'ni kim ko'radi | faqat SSH tunnel; nginx+TLS ixtiyoriy |
| T7: Uztelecom chiquvchi/xalqaro blok | `--reload` dan oldin majburiy; trunk'da aor yo'q, `SIP_BYE_AUTH=0`, `identify_by=ip` |
| S3, D2: Telegram chatlar | ogohlantirish chati majburiy; menejer chati bo'sh bo'lsa so'rovlar faqat dashboard'da |
