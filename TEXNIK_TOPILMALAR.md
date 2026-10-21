# Texnik topilmalar: OX-system va Uztelecom (2026-10-16)

> **Maqsad:** ulanish usullari bo'yicha internetdan tekshirilgan ma'lumot. Hech qayerga kirilmagan, hech narsa ro'yxatdan o'tkazilmagan.
> **Ishonch:** har band yonida (yuqori / o'rta / past). Tasdiqlanmagan joylar savollarga aylantirilgan ([SAVOLLAR.md](SAVOLLAR.md)).

## 1. Uztelecom: `vos.uztelecom.uz` SIP server EMAS (muhim)

- `vos.uztelecom.uz` bu Uztelecom'ning **intellektual tarmoq xizmatlari portali** (PROTEI platformasi): sahifa sarlavhasi "Услуги Интеллектуальной Сети Связи", kirishda faqat ikki xizmat tanlanadi: **FreePhone** va **PremiumRateNumber**. Portal intellektual raqamga kelgan qo'ng'iroqni **qayerga yo'naltirishni** (ssenariy) o'zgartirish uchun. (yuqori)
- Demak `5000808` + parol, ehtimol, shu **portal logini**, SIP akkaunt emas. SIP server sifatida bu manzil ishlamaydi. (o'rta: portalga kirilmagan)
- Foydali tomoni: kompaniyada FreePhone raqam bo'lsa, shu portalda raqamning yo'nalishini **botning SIP raqamiga** o'zgartirish mumkin, muammo bo'lsa bir zumda odam operatorlarga qaytarish mumkin. Portalda o'zgarishni kompaniya o'zi qiladi (shartnoma bo'yicha javobgarlik ularda). (past: tekshirilmagan)
- `5000808` ko'rinishi 9 xonali raqamning 7 xonali qismi: masalan **+998 55 500 08 08** (55 = Uztelecom IP-telefoniya diapazoni). (o'rta)

**Bot uchun Uztelecom'dan nima olish kerak (SIP ulanish varaqasi):** haqiqiy SIP server (softswitch) IP yoki hostname va port; login formati (5000808 / 555000808 / 998555000808); parol; ulanish usuli (registratsiya yoki IP orqali); qaysi IP'lardan INVITE va RTP keladi; kodeklar (G.711 A-law kutiladi); kanallar soni; **caller ID (raqamni ko'rsatish) yoqilganmi** (Uztelecom'da alohida so'ralmasa yoqilmaydi, bo'lmasa bot mijoz raqamini bilmaydi); chiquvchi va xalqaro qo'ng'iroqlarni bloklash (bot faqat kiruvchi).

**Server joyi:** integratorlar tajribasiga ko'ra Uztelecom SIP ko'pincha faqat **o'z tarmog'i ichidan** ishlaydi (VLAN, GPON yoki ichki IP'lar). Shuning uchun Asterisk Uztelecom'ga ulana oladigan joyda bo'lishi kerak: O'zbekistondagi data-markaz yoki kompaniya ofisidagi kompyuter/server. Chet el VPS ishlamasligi mumkin. (o'rta)

**PJSIP sozlamasi** (registratsiya varianti, faqat namunalar `<...>`; parol `.env` dan): `direct_media=no`, `rtp_symmetric=yes`, `rewrite_contact=yes`, `from_user=<SIP_LOGIN>`, `from_domain=<SOFTSWITCH>`, `allow=alaw,ulaw`, `dtmf_mode=rfc4733`, registratsiya `expiration=300`, `retry_interval=30`, `auth_rejection_permanent=no` (6 marta noto'g'ri parolda akkaunt 180 s bloklanishi mumkin, shuning uchun tez qayta urinish yo'q), `identify` softswitch IP bo'yicha, dialplan'da `_X.` va `s` ikkalasi, birinchi qo'ng'iroqlarda `${EXTEN}`, `To` va `CALLERID(num)` loglanadi. To'liq namuna tadqiqot xulosasida; haqiqiy qiymatlar kelgach `asterisk/` ga yoziladi.

**Bitta registratsiya:** akkaunt boshqa joyda (ofis IP-telefoni, softfon, eski ATS) ro'yxatdan o'tgan bo'lsa, bot ulanishidan oldin u yerdan o'chiriladi, aks holda qo'ng'iroqlar adashadi.

## 2. OX-system

| Nima | Topilma | Ishonch |
|---|---|---|
| Kimniki | OX System, OX Group, yuridik shaxs OOO "CREATIVE PEOPLE" (STIR 302410722), Toshkent. Sayt oxapp.io, kabinet `https://<subdomen>.ox-sys.com`. Qo'llab-quvvatlash: +998 78 113 61 11, Telegram bot (09:00-01:00), sotuv +998 78 113 76 96 | yuqori |
| Turi | bulutdagi (SaaS) chakana ERP/POS: ombor (WMS), kassa, CRM, onlayn do'kon, Telegram do'kon, yetkazish. 1C emas. Bazaga to'g'ridan kirish yo'q | yuqori |
| Ma'lumot modeli | mahsulot → variatsiyalar (rang/o'lcham matritsasi) → har lokatsiya (ombor/do'kon) bo'yicha qoldiq; narx ro'yxatlari, valyuta, birliklar, shtrix-kod, SKU, kategoriya, brend | yuqori |
| Ochiq API hujjati | faqat 5 ta tranzaksiya endpoint'i (`app.ox-sys.com/api/doc`); mahsulot/qoldiq uchun ochiq hujjat yo'q | yuqori |
| Rasmiy kalit | Sozlamalar → **"API token"** ("tashqi servislarni ulash kaliti", qayta yaratsa bo'ladi) | o'rta |
| Webhook'lar | Sozlamalar → Webhooks: `stock-qty-update`, `reprice`, `stock-information-update`, `location-information-update` va boshqalar. 30 daqiqalik to'liq sinxron oralig'ida o'zgarishlarni darhol olish mumkin (bizda ochiq HTTPS manzil kerak) | o'rta |
| Eksport | ombor qoldig'ini Excel'ga yuklash; Google Sheets'ga avtomatik eksport (eng tez ehtimol soatiga 1 marta) | o'rta |
| MCP (AI ulanish) | `mcp.oxapp.io`, OAuth, `ox:read` | yuqori (mavjudligi), past (5000 mahsulot sinxroni uchun yaroqliligi) |
| **Litsenziya** | ommaviy oferta 7.1.3: kompaniya login/parolni uchinchi shaxsga bera olmaydi; 7.1.1, 6.4.1: hujjatlanmagan foydalanish va "ichiga kirish" taqiqlangan. Demak OX login-parol bilan ichki API'ni o'qish **mumkin emas** | yuqori |

**To'g'ri yo'l (tartib bilan):**
1. Kompaniya (OX'dagi "owner") **API token** beradi + OX'dan yozma tasdiq: shu token bilan `/variations` (lokatsiya bo'yicha qoldiq bilan), `/locations`, `/price-lists`, `/categories` ni faqat o'qish mumkinmi. Har 30 daqiqada to'liq sinxron.
2. Qo'shimcha: webhook'lar (qoldiq va narx o'zgarishi darhol).
3. API bo'lmasa: Google Sheets'ga avtomatik hisobot eksporti (soatiga) yoki Excel eksporti.
4. Eslatma: OX'ning o'zi "OX AI" (mijozlarga javob beruvchi AI) qilmoqda; OX bilan gaplashganda buni hamkorlik/integratsiya sifatida taqdim qiling.

Hisob: ~5000 variatsiya, sahifasiga 100-500 tadan, har sinxronda 10-50 ta so'rov: yengil yuk (OX bilan tasdiqlash kerak).
