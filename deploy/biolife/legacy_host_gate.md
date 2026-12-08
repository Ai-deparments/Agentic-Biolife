# Legacy-host gate: Biolife umumiy serverda (Adamari, Sun-Hightech va Kumush Nur bilan)

> **Maqsad:** Biolife, Sun-Hightech, Adamari va Kumush Nur bitta serverda bir-birining fayllari, parollari, qo'ng'iroq yozuvlari, portlari va qo'ng'iroqlariga kira olmasligini tekshirish va dalilini yozib qo'yish.
> **Holat:** 2026-10-21. Avtomatik tekshiruv: `sudo bash deploy/biolife/install.sh --tekshir` (faqat o'qiydi, hech narsa o'zgartirmaydi; muammo bo'lsa exit 1).
> **Qachon:** birinchi o'rnatishdan keyin, `--reload` dan keyin, Sun/Adamari/Kumush yangilangandan keyin, `DIALER_YOQIQ` yoki `OPERATOR_ULASH` o'zgargandan keyin va pilotdan oldin (natijani shu fayl oxiridagi jadvalga yozing).

## 1. Kim nimaga ega bo'lishi kerak

| Narsa | Biolife | Sun-Hightech | Kumush Nur | Adamari |
|---|---|---|---|---|
| Unix foydalanuvchi | `biolife` (shell yo'q, `/usr/sbin/nologin`) | `sunop` | `kumush` | o'zining (root bo'lmasin) |
| Guruhlar | faqat `biolife` | `sunop`, `sunspool` | faqat `kumush` | o'zining (`asterisk` guruhida bo'lmasin) |
| Kod va `.env` | `/opt/biolife` (0750 biolife:biolife), `.env` 0600 | `/opt/sunhightech` | `/opt/kumushnur` | `/opt/adamari` |
| SIP sozlamasi | `/etc/asterisk/pjsip_biolife.conf` (egasi asterisk, **0400**) | `pjsip_sun.conf` (0640 root:asterisk) | `pjsip_kumush.conf` (0400) | asosiy `pjsip.conf` |
| Qo'ng'iroq ma'lumoti | `/var/lib/asterisk/calls_biolife` (2770 asterisk:biolife, default ACL: `other::---`, `user:asterisk:rw`) | `calls_sun` | `calls_kumush` | `calls` |
| Qo'ng'iroq yozuvlari | `/var/spool/asterisk/monitor/biolife` (**2750** asterisk:biolife, default ACL `other::---`) | — | — | — |
| Chiquvchi spool | `tmp_biolife` (0700 biolife), `outgoing` ACL `user:biolife:rwx`, `outgoing_done` ACL `user:biolife:r-x` — faqat `DIALER_YOQIQ=1` da | `tmp_sun`, `outgoing` guruhi `sunspool` | yo'q | CLI orqali |
| AudioSocket porti | **9096**, faqat 127.0.0.1 | 9093 (WSS 9094) | 9095 | 9092 |
| Dashboard | **127.0.0.1:8096** (SSH tunnel yoki nginx+TLS) | yo'q | 127.0.0.1:8095 | 127.0.0.1:8088 |
| SIP akkaunt | utel `utc367.utel.uz` (o'ziniki) | o'ziniki | Uztelecom (o'ziniki) | utel `cc233.utel.uz` |
| Servislar | `biolife-*` | `sun-*` | `kumush-*` | `adamari-*` |
| Journal | `LogNamespace=biolife` (30 kun) | umumiy | `kumush` | umumiy |
| Telegram ogohlantirish | o'z chati (`[Biolife]`) | o'z chati | o'z chati | o'z chati |

`pjsip_biolife.conf` ataylab 0400 (faqat asterisk foydalanuvchisi): Adamari servis foydalanuvchisi `asterisk` guruhida bo'lsa ham, Biolife SIP parolini o'qiy olmaydi.

Qo'shimcha himoya (fayl huquqlari buzilsa ham), systemd:
- hamma Biolife unitlarida `InaccessiblePaths=` Sun, Adamari, Kumush, `/etc/asterisk` va boshqa kompaniyalarning qo'ng'iroq papkalari;
- `biolife-operator` (bot) — `/var/spool/asterisk` umuman ko'rinmaydi: bot yozuvlarga ham, call-file spool'iga ham tega olmaydi;
- `biolife-dashboard` — `/var/spool/asterisk` o'rniga bo'sh tmpfs, ichida faqat yozuvlar papkasi **faqat o'qish** uchun (`TemporaryFileSystem` + `BindReadOnlyPaths`);
- `biolife-dialer` — spool'ga yoza oladigan yagona unit (`monitor`, `voicemail`, `tmp_sun` yashirin);
- `biolife-yozuv-tozalash` — `asterisk` sifatida, faqat yozuvlar papkasiga yozadi, tarmoqsiz.

## 2. Buyruqlar va kutilgan natija

Hammasi root sifatida (`sudo -i`). **Sir ekranga chiqmasin:** `cat` buyruqlarida chiqish `/dev/null` ga yo'naltirilgan, faqat xato xabari ko'rinadi.

| # | Buyruq | Kutilgan natija |
|---|---|---|
| 1 | `id biolife` | `groups=...(biolife)` — **faqat** biolife (asterisk, sunop, sunspool, kumush, adamari, adm yo'q) |
| 2 | `getent passwd biolife` | oxirida `/usr/sbin/nologin` |
| 3 | `id sunop`, `id kumush`, Adamari foydalanuvchisi | hech birida `biolife` guruhi yo'q |
| 4 | `ls -ld /opt/biolife /opt/biolife/.env` | `drwxr-x--- biolife biolife` va `-rw------- biolife biolife` |
| 5 | `ls -l /etc/asterisk/pjsip_biolife.conf /etc/asterisk/extensions_biolife.conf` | `-r-------- asterisk asterisk` va `-rw-r--r-- root root` |
| 6 | `ls -ld /var/lib/asterisk/calls_biolife /var/spool/asterisk/monitor/biolife` | `drwxrws--- asterisk biolife` va `drwxr-s--- asterisk biolife` |
| 7 | `getfacl -p /var/spool/asterisk/monitor/biolife` | `default:other::---` (yangi yozuv boshqalarga yopiq) |
| 8 | `ls -l /var/spool/asterisk/monitor/biolife \| head` | fayllar `-rw-r----- asterisk biolife` |
| 9 | `ss -ltnp \| grep -E ':(9092\|9093\|9094\|9095\|9096\|8088\|8095\|8096)\b'` | 9096 va 8096 **faqat** `127.0.0.1:` da, jarayon biolife'niki |
| 10 | `sudo -u biolife cat /opt/sunhightech/.env /opt/kumushnur/.env > /dev/null` | `Permission denied` |
| 11 | `sudo -u biolife cat /etc/asterisk/pjsip_sun.conf /etc/asterisk/pjsip_kumush.conf /etc/asterisk/pjsip.conf > /dev/null` | `Permission denied` |
| 12 | `sudo -u sunop cat /opt/biolife/.env > /dev/null`; `sudo -u kumush ...` | `Permission denied` |
| 13 | `sudo -u sunop ls /var/spool/asterisk/monitor/biolife /var/lib/asterisk/calls_biolife` (va kumush, Adamari) | `Permission denied` (mijoz ovozi va raqami) |
| 14 | `grep -rn '127.0.0.1:9096\|biolife-' /etc/asterisk/*.conf` | faqat `*_biolife.conf` va ikkita `#include` qatori |
| 15 | `asterisk -rx "pjsip show registrations"` | `biolife-in` bitta qator Registered; Sun, Kumush, Adamari o'z holatida |
| 16 | `asterisk -rx "pjsip show contacts" \| grep biolife-in` | `Avail` (qualify) |
| 17 | `getfacl -p /var/spool/asterisk/outgoing` | `DIALER_YOQIQ=1`: `user:biolife:rwx`; `0`: biolife yozuvi yo'q |
| 18 | `systemctl list-units 'biolife-*' 'kumush-*' 'sun-*' 'adamari-*' --no-pager` | to'rtala to'plam alohida |

`install.sh --tekshir` 1, 2, 4-7, 9-13, 14 (to'qnashuv tekshiruvi), 17 ni avtomatik bajaradi va boshqa foydalanuvchilarni `/opt/sunhightech`, `/opt/adamari`, `/opt/kumushnur` egalari va `sun-*`/`adamari-*`/`kumush-operator` servislarining `User=` qiymatidan o'zi topadi.

## 3. Bitta SIP akkaunt, bitta registratsiya

Anketada: "bu liniya boshqa joyda ham ro'yxatdan o'tganmi: **Ha**" (SAVOLLAR T3). Bitta utel akkaunti faqat **bir** joyda ro'yxatdan o'tadi; aks holda qo'ng'iroqlar navbat bilan goh botga, goh u yerga tushadi.

- Server ichida: `install.sh` boshqa `pjsip*.conf` larda xuddi shu login va server bilan registratsiya bo'lsa **to'xtaydi**.
- Server tashqarisida: skript ko'ra olmaydi. Kompaniya va utel bilan tasdiqlang (T3: o'chirish, alohida akkaunt yoki fork). [?] egasi tasdiqlaydi

## 4. Bitta softswitch IP'si ikki kompaniyada

Adamari ham utel'da (`cc233.utel.uz`). Biolife'ning `utc367.utel.uz` i bilan bir IP'ga tushsa, IP bo'yicha tanish (`identify`) xavfli: provayder `line` belgisini tashlab yuborsa, Adamari qo'ng'irog'i Biolife botiga tushishi mumkin.

- `SIP_USUL=reg` (standart): `install.sh` bunday to'qnashuvni topsa `identify` ni **o'chiradi** va ogohlantiradi; kiruvchi faqat `line=yes` orqali.
- `SIP_USUL=ip`: to'qnashuvda o'rnatish **to'xtaydi**.

## 5. Chiquvchi qo'ng'iroq yo'llari (toll-fraud)

Kumush trunk'i faqat kiruvchi edi (aor yo'q). Biolife'da chiquvchi bor (lidlarga dialer va bosh operatorga ulash), shuning uchun trunk'da `aor` va `outbound_auth` **bor**. Himoya qatlamlari:

1. Dialplan: kiruvchi kontekstdan `Dial()` faqat bosh operatorga ulashda (`OPERATOR_ULASH=1`), raqam aniq 9 xona va `.env` dagi `BOSH_OPERATOR_RAQAM` bilan bir xil bo'lsagina. `biolife-chiquvchi` ga faqat call-file kiradi. `allow_transfer=no`, `identify_by=ip`, `max_contacts=0`.
2. Boshqa dialplan/trunk `biolife-in`, `biolife-bot`, `biolife-chiquvchi` ga havola qilsa `install.sh` to'xtaydi.
3. Spool: biolife'ga yozish huquqi faqat `DIALER_YOQIQ=1` da (ACL), faqat `biolife-dialer` unitida ko'rinadi.
4. **Qolgan ochiq yo'l (umumiy server tabiati):** Asterisk CLI soketi (`asterisk.ctl`) guruhidagi har kim va `/var/spool/asterisk/outgoing` ga yoza oladigan har kim (Sun dialeri: `sunspool` guruhi) **istalgan trunk'dan**, jumladan `biolife-in` dan qo'ng'iroq qila oladi. `--tekshir` CLI guruhini `⛔`, spool yozuvini `⚠` deb ko'rsatadi (Sun dialeri ataylab shunday qurilgan).
5. **Oxirgi to'siq — utel:** akkauntda xalqaro (va pullik qisqa) raqamlar bloklanganini utel **yozma** tasdiqlasin (SAVOLLAR T4). Bu `DIALER_YOQIQ=1` va `OPERATOR_ULASH=1` dan oldingi majburiy shart.

## 6. Sun va Adamari tomonidagi ochiq masalalar (Biolife skripti tegmaydi)

1. Adamari servis foydalanuvchisini `asterisk` guruhidan chiqarish (aks holda u Sun'ning `pjsip_sun.conf` paroli va CLI'ga ega).
2. Adamari root sifatida ishlasa, undan hech narsani yashirib bo'lmaydi (`--tekshir` ogohlantiradi).
3. Hamma o'qiy oladigan `.env` nusxalari (masalan `/root/adamari.env` 0644): o'chiring yoki 0600 qiling.
4. **Journal.** Biolife logi alohida (`LogNamespace=biolife`), lekin root va `adm` / `systemd-journal` guruhlari o'qiy oladi: boshqa foydalanuvchilar bu guruhlarda bo'lmasin (`--tekshir` tekshiradi).
5. **AudioSocket portlari parolsiz** (Biolife 9096, Kumush 9095, Sun 9093): istalgan lokal foydalanuvchi soxta qo'ng'iroq ochib VoiceLab kreditini sarflashi mumkin. Xost darajasidagi nftables qoidasi — egasining qarori (ORNATISH.md 13-bo'lim).

## 7. Dalil (har tekshiruvdan keyin to'ldiring)

| Sana | Kim | `install.sh --tekshir` natijasi | `id biolife` | `ss -ltnp` (9096/8096) | utel xalqaro blok (T4) | Izoh |
|---|---|---|---|---|---|---|
| | | | | | | |
