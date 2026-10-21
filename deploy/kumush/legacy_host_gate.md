# Legacy-host gate: Kumush Nur umumiy serverda (Sun-Hightech va Adamari bilan)

> **Maqsad:** Kumush Nur, Sun-Hightech va Adamari bitta serverda bir-birining fayllari, parollari, portlari va qo'ng'iroqlariga kira olmasligini tekshirish va dalilini yozib qo'yish.
> **Holat:** 2026-10-16. Avtomatik tekshiruv: `sudo bash deploy/kumush/install.sh --tekshir` (faqat o'qiydi, hech narsa o'zgartirmaydi; muammo bo'lsa exit 1).
> **Qachon:** birinchi o'rnatishdan keyin, `--reload` dan keyin, Sun yoki Adamari yangilangandan keyin, va pilotdan oldin (natijani shu fayl oxiridagi jadvalga yozing).

## 1. Kim nimaga ega bo'lishi kerak

| Narsa | Kumush | Sun-Hightech | Adamari |
|---|---|---|---|
| Unix foydalanuvchi | `kumush` (shell yo'q, `/usr/sbin/nologin`) | `sunop` | o'zining (root bo'lmasin) |
| Guruhlar | faqat `kumush` | `sunop`, `sunspool` | o'zining (`asterisk` guruhida bo'lmasin) |
| Kod va `.env` | `/opt/kumushnur` (0750 kumush:kumush), `.env` 0600 | `/opt/sunhightech` (0750), `.env` 0600 | `/opt/adamari` |
| SIP sozlamasi | `/etc/asterisk/pjsip_kumush.conf` (egasi asterisk, **0400**) | `pjsip_sun.conf` (0640 root:asterisk) | asosiy `pjsip.conf` |
| Qo'ng'iroq ma'lumoti | `/var/lib/asterisk/calls_kumush` (2770 asterisk:kumush) | `calls_sun` (2770 asterisk:sunspool) | `calls` |
| AudioSocket porti | **9095**, faqat 127.0.0.1 | 9093 | 9092 (va AISHA 9093 yo'li) |
| Dashboard | **127.0.0.1:8095** (SSH tunnel yoki nginx+TLS) | yo'q | 127.0.0.1:8088 |
| SIP akkaunt | Uztelecom (o'ziniki) | o'ziniki | o'ziniki (utel) |
| Servislar | `kumush-*` | `sun-*` | `adamari-*` |
| Telegram ogohlantirish | o'z chati (`[KUMUSH NUR]`) | o'z chati | o'z chati |

`pjsip_kumush.conf` ataylab 0400 (faqat asterisk foydalanuvchisi): Adamari servis foydalanuvchisi `asterisk` guruhida bo'lsa ham (Adamari'ning `setup_vps.sh` shunday qilgan), Kumush SIP parolini o'qiy olmaydi. Sun'ning `pjsip_sun.conf` i esa 0640 root:asterisk: Adamari foydalanuvchisi `asterisk` guruhida bo'lsa Sun parolini o'qiy oladi. Bu Sun/Adamari muammosi (pastdagi 5-bo'lim), Kumush o'rnatish skripti unga tegmaydi.

Qo'shimcha himoya (fayl huquqlari buzilsa ham): Kumush servislarida systemd `InaccessiblePaths=` Sun, Adamari, `/etc/asterisk` va boshqa kompaniyalar qo'ng'iroq papkalarini umuman ko'rinmas qiladi; `ProtectSystem=strict` faqat `/opt/kumushnur` va `calls_kumush` ga yozishga ruxsat beradi; `ProtectProc=invisible` boshqa foydalanuvchilar jarayonlarini yashiradi.

## 2. Buyruqlar va kutilgan natija

Hammasi root sifatida (`sudo -i`). **Sir ekranga chiqmasin:** `cat` buyruqlarida chiqish `/dev/null` ga yo'naltirilgan, faqat xato xabari ko'rinadi. Izolyatsiya buzilgan bo'lsa ham parol ekranga tushmaydi.

| # | Buyruq | Kutilgan natija |
|---|---|---|
| 1 | `id kumush` | `uid=...(kumush) gid=...(kumush) groups=...(kumush)` — **faqat** kumush (asterisk, sunop, sunspool, adamari yo'q) |
| 2 | `getent passwd kumush` | oxirida `/usr/sbin/nologin` |
| 3 | `id sunop` va Adamari foydalanuvchisi uchun `id <user>` | hech birida `kumush` guruhi yo'q; Adamari'da `asterisk` bo'lmasa yaxshi |
| 4 | `ls -ld /opt/kumushnur /opt/kumushnur/.env` | `drwxr-x--- kumush kumush` va `-rw------- kumush kumush` |
| 5 | `ls -l /etc/asterisk/pjsip_kumush.conf /etc/asterisk/extensions_kumush.conf` | `-r-------- asterisk asterisk` va `-rw-r--r-- root root` |
| 6 | `ls -ld /var/lib/asterisk/calls_kumush` | `drwxrws--- asterisk kumush` |
| 7 | `ss -ltnp \| grep -E ':(9092\|9093\|9094\|9095\|8088\|8095)\b'` | 9095 va 8095 **faqat** `127.0.0.1:` da va `python` jarayoni kumush'niki; 9092/9093 Adamari/Sun'niki |
| 8 | `sudo -u kumush cat /opt/sunhightech/.env > /dev/null` | `Permission denied` (muvaffaqiyatli bo'lsa — ⛔ izolyatsiya yo'q) |
| 9 | `sudo -u kumush cat /etc/asterisk/pjsip_sun.conf > /dev/null` | `Permission denied` |
| 10 | `sudo -u kumush cat /etc/asterisk/pjsip.conf > /dev/null` | `Permission denied` (Adamari SIP paroli shu yerda bo'lishi mumkin) |
| 11 | `sudo -u kumush ls /var/lib/asterisk/calls_sun /var/lib/asterisk/calls` | `Permission denied` |
| 12 | `sudo -u sunop cat /opt/kumushnur/.env > /dev/null` | `Permission denied` |
| 13 | `sudo -u sunop cat /etc/asterisk/pjsip_kumush.conf > /dev/null` | `Permission denied` |
| 14 | `sudo -u <adamari_user> cat /etc/asterisk/pjsip_kumush.conf > /dev/null` | `Permission denied` (0400 tufayli, `asterisk` guruhida bo'lsa ham) |
| 15 | `sudo -u <adamari_user> ls /var/lib/asterisk/calls_kumush` | `Permission denied` |
| 16 | `grep -rn '127.0.0.1:9095' /etc/asterisk/*.conf` | faqat `extensions_kumush.conf` (boshqa dialplan Kumush portiga yo'naltirmaydi) |
| 17 | `asterisk -rx "pjsip show registrations"` | `kumush-in` bitta qator; Sun (`sun-in`) va Adamari (`provider`) o'z holatida |
| 18 | `sudo -u postgres psql -XtAc "SELECT rolsuper FROM pg_roles WHERE rolname='kumush_app'"` | `f` |
| 19 | `sudo -u postgres psql -XtAc "SHOW listen_addresses"` | `localhost` (yoki `127.0.0.1`) |
| 20 | `systemctl list-units 'kumush-*' 'sun-*' 'adamari-*' --no-pager` | uchala to'plam alohida; Kumush unitlari `sun-*` ga tegmaydi |

`install.sh --tekshir` 1, 2, 4-6, 8-15 (`test -r` bilan, mazmunni o'qimasdan), 7, 16 (to'qnashuv tekshiruvi), 18, 19 ni avtomatik bajaradi va Sun/Adamari foydalanuvchilarini `/opt/sunhightech`, `/opt/adamari` egalari va `sun-*`/`adamari-*` servislarining `User=` qiymatidan o'zi topadi.

## 3. Bitta SIP akkaunt, bitta registratsiya

Bitta Uztelecom akkaunti faqat **bir** joyda ro'yxatdan o'tadi. Agar shu login ofis IP-telefonida, softfonda (Zoiper, MicroSIP) yoki eski ATS'da ham ro'yxatdan o'tgan bo'lsa, qo'ng'iroqlar navbat bilan goh botga, goh u yerga tushadi.

- Server ichida: `install.sh` boshqa `pjsip*.conf` larda xuddi shu login va server bilan registratsiya bo'lsa **to'xtaydi**.
- Server tashqarisida: skript ko'ra olmaydi. Kompaniya va Uztelecom bilan tasdiqlang: bot ulanishidan oldin boshqa qurilmalardan o'chirilgan. [?] egasi tasdiqlaydi (SAVOLLAR.md T5)

## 4. Bitta softswitch IP'si ikki kompaniyada

Sun yoki Adamari ham Uztelecom softswitch'iga ulangan bo'lsa (bir xil IP), IP bo'yicha tanish (`identify`) xavfli: provayder `line` belgisini tashlab yuborsa, boshqa kompaniyaning qo'ng'irog'i Kumush botiga tushishi mumkin.

- `SIP_USUL=reg` (registratsiya): `install.sh` bunday to'qnashuvni topsa `identify` ni **o'chiradi** va ogohlantiradi; kiruvchi qo'ng'iroq faqat `line=yes` (registratsiya belgisi) orqali tanlanadi.
- `SIP_USUL=ip` (IP-auth): to'qnashuvda o'rnatish **to'xtaydi**, chunki qo'ng'iroqlarni IP bo'yicha ajratib bo'lmaydi.

## 5. Sun va Adamari tomonidagi ochiq masalalar (Kumush skripti tegmaydi)

Bular platforma runbook'idagi (`D:\callcenter_platform\docs\runbooks\legacy-host-safety.md`) gate bandlari. Kumush o'rnatishi ularni o'zgartirmaydi, faqat ko'rsatadi:

1. Adamari servis foydalanuvchisini `asterisk` guruhidan chiqarish (`gpasswd -d <adamari_user> asterisk`) va Adamari fayllarini o'z guruhiga ko'chirish. Aks holda Adamari Sun'ning `pjsip_sun.conf` (0640 root:asterisk) dagi parolni o'qiy oladi.
2. Adamari'ning 9093 ga yo'li (`extensions.conf` 40-43 qatorlar): 9093 ga faqat Sun dialplan'i ulansin. Kumush 9095 da, bu yo'lga bog'liq emas.
3. Adamari root sifatida ishlasa, undan hech narsani yashirib bo'lmaydi (root hamma narsani o'qiydi). Bu holatda `--tekshir` ogohlantiradi.
4. Hamma o'qiy oladigan `.env` nusxalari (masalan `/root/adamari.env` 0644): `/root` 0700 bo'lgani uchun kumush yeta olmaydi, lekin baribir o'chiring yoki 0600 qiling.
5. **Chiquvchi qo'ng'iroq yo'llari (toll-fraud).** Adamari `asterisk` guruhida bo'lsa, u Asterisk CLI soketi (`asterisk.ctl`) orqali istalgan trunk'dan, jumladan Kumush liniyasidan `Originate` qila oladi; `/var/spool/asterisk/outgoing` ga yoza oladigan har kim — call-file bilan. `--tekshir` ikkalasini `⛔` deb ko'rsatadi. Kumush trunk'ining o'zida chiquvchi yo'l yopilgan (aor yo'q, `SIP_BYE_AUTH=0`, `identify_by=ip`), lekin oxirgi to'siq — Uztelecom'da chiquvchi va xalqaro blok (SAVOLLAR T7).
6. **Journal.** Kumush bot logi (raqam, suhbat) alohida journal'da (`LogNamespace=kumush`, 30 kun), lekin uni root va `adm` / `systemd-journal` guruhlari o'qiy oladi: Sun/Adamari foydalanuvchilari bu guruhlarda bo'lmasin (`--tekshir` tekshiradi).
7. **AudioSocket portlari parolsiz** (Kumush 9095, Sun 9093): istalgan lokal foydalanuvchi soxta qo'ng'iroq ochib, VoiceLab kreditini sarflashi mumkin. Xost darajasidagi nftables qoidasi (faqat root, asterisk, kumush) — egasining qarori (ORNATISH.md §10).

## 6. Dalil (har tekshiruvdan keyin to'ldiring)

| Sana | Kim | `install.sh --tekshir` natijasi | `id kumush` | `ss -ltnp` (9095/8095) | Izoh |
|---|---|---|---|---|---|
| | | | | | |
