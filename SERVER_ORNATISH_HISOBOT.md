# Biolife call-markaz: serverga o'rnatish va shifrlash

**Sana:** 2026-10-27
**Server:** Biolife Windows 11 kompyuteri, WSL Ubuntu 24.04. Ulanish: AnyDesk `<yashirilgan>`, Tailscale `<yashirilgan>`.
**TZ:** `D:\server\opt\anketa\data\answers\biolife.json`. U `manba/anketa_2026-10-21.json` bilan aynan bir xil.

## Bajarildi

| Nima | Holat |
|---|---|
| Kod (`D:\biolife`, 137 fayl, sirlarsiz) | serverda `/root/biolife_src` → `/opt/biolife`; SHA-256 mos |
| `/opt/biolife` shifrlash | gocryptfs (AES-256-GCM). Shifrlangan ombor `/var/lib/biolife_shifr`. Kalit `/root/.biolife/kalit` (root 0400) |
| Avtomatik ochilish | `biolife-shifr.service` (enabled). Hamma `biolife-*` servislar `Requires/After=biolife-shifr` bilan. Sinovdan o'tdi: papka yopilganda bo'sh ko'rinadi, servis qayta ochadi |
| `install.sh` | 10/10 bosqich, **191 ta testning hammasi o'tdi**, exit 0 |
| Tungi zaxira | `biolife-backup.timer` har kuni 03:45. Zaxira age bilan shifrlanadi, keyin `biolife-zaxira-tg` uni @Biolife001_bot orqali chat `<yashirilgan>` ga yuboradi (45 MB dan katta bo'lsa qismlarga bo'linadi, 3 marta urinadi, yuborilmasa ogohlantirish keladi). Sinov fayli yuborildi |
| Zaxira maxfiy kaliti | **faqat shu kompyuterda:** `D:\biolife_zaxira_kalit\biolife_age_maxfiy.txt`. Ochiq kalit `age13ee8my88…xrxza` |
| Tozalash | shifrlanmagan joydagi `.env` nusxasi `shred` qilindi; Windows'dagi vaqtinchalik arxiv o'chirildi |
| Kodda tuzatish | `tests/test_live.py::test_sigterm_bilan_toxtash` Kumush'dan eskirgan holda qolgan edi (faqat Linux'da ishlaydi): `recover_stuck_calls` holatiga moslandi |

## To'xtatib qo'yilgan (kalit kelguncha)

- `biolife-operator`, `biolife-health.timer`, `biolife-watchdog.timer` **disabled**. Sababi: `.env` da `VOICELAB_API_KEY` yo'q, bot har 6 soniyada yiqilib, Telegram'ga ogohlantirish yog'dirardi.
- Dashboard ishga tushmagan: `DASHBOARD_USER` va `DASHBOARD_PAROL_HASH` bo'sh.
- Asterisk o'rnatilmagan. SIP login yo'q (`.env` da hali namuna turibdi).

## Keyingi qadamlar

1. **VoiceLab API kaliti** → `/opt/biolife/.env` dagi `VOICELAB_API_KEY`, so'ng `systemctl enable --now biolife-operator biolife-health.timer biolife-watchdog.timer`.
2. **Telefon liniyasi.** POYDEVOR 1-qoida: server WSL ichida va router ortida (NAT). Variantlar: routerda UDP 5060 va 10000–20000 portlarini ochish va WSL'ni `mirrored` rejimga o'tkazish, yoki Asterisk'ni VPS'ga qo'yish. Keyin `apt install asterisk`, `.env` ga SIP ma'lumotlari, `install.sh` va `--reload`.
3. **Qo'ng'iroq yozuvlari** (`/var/spool/asterisk/monitor/biolife`) hozir shifrlangan papkadan tashqarida. Asterisk o'rnatilganda ularni ham alohida gocryptfs omboriga olish kerak.
4. **Yangilash.** `SRC/.env` o'chirilgan. `install.sh` ni qayta ishga tushirishdan oldin: `install -m 600 /opt/biolife/.env /root/biolife_src/.env`, ishdan keyin yana `shred -u`.
5. SAVOLLAR.md dagi (A) savollar: T3 (liniya ikki joyda ro'yxatda), M1 (idish narxi), O1 (bosh operator).

## Himoya chegarasi

Papka avtomatik ochilishi uchun kalit WSL diskining ichida turadi. Shuning uchun bu himoya `/var/lib/biolife_shifr` nusxalansa yoki boshqa foydalanuvchilar o'qimoqchi bo'lsa ishlaydi. Windows administratori va WSL root'idan, shuningdek butun `ext4.vhdx` diskining nusxasidan (unda kalit ham bor) himoya qilmaydi.
