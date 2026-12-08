# Linko (RITM) — o'rganish natijasi va imkoniyatlar

> **Sana:** 2026-10-29. **Manba:** `https://biolife.linko.uz` API (token Aziz akadan), RITM'ning 1C integratsiya hujjati, Biolife serveridagi logistika kodi (`core/linko.py`). Hamma tekshiruv **faqat o'qish** (GET/OPTIONS) bilan qilingan, Linko'da hech narsa o'zgartirilmagan. Shaxsiy ma'lumot bu hujjatda yo'q, faqat sonlar.

## 1. Linko nima

- **Linko = RITM** (`biolife.linko.uz` = `biolife.ritm.uz`). Bu Biolife'ning asosiy savdo tizimi: savdo agentlari, operatorlar, buyurtmalar, omborlar, to'lovlar, kuryerlar shu yerda yuritiladi. 1C bilan integratsiya qilingan.
- Biolife'ning boshqa tizimlari (logistika, kuzatuv) Linko'dan **faqat o'qiydi**.
- **Kirish:** `Authorization: Token <token>`. API Django REST ko'rinishida, `/ru/api/v1/...`, sahifalab (`page`, `page_size`) ishlaydi.

## 2. Token bilan ochiq bo'limlar

| Bo'lim | Yo'l | Soni / mazmuni |
|---|---|---|
| Filiallar | `main/branch/` | 34 ta; **19 — Онлайн Доставка** (B2C) |
| Buyurtmalar | `sales/order/` (+ `?branch=`, `?search=`, `/<id>/`) | jami 1 070 763 ta; **19-filialda 2 896 ta** |
| Mijozlar | `sales/client/` (+ `?search=`) | 72 387 ta (ism, manzil) |
| Mahsulotlar | `main/product/` | 149 ta |
| Narxlar ro'yxati | `sales/price_list/` | 50 ta |
| Aksiyalar | `sales/promotions/` | 3 ta faol (masalan "10 taga 12 bonus", Juze filiallari) |
| To'lovlar | `sales/client_transaction/` | 1,74 mln yozuv |
| Lavozimlar, bo'limlar, o'lchov birliklari, mahsulot turlari | `main/position/`, `main/division/`, `main/measurement/`, `main/product_type/` | 42 / 2 / 4 / 44 |

(Shartnomalar, transport va qaytarishlar ham bor, lekin bizga kerak emas — egasi 2026-10-29.)

**Yozish ruxsati ham bor** (token keng ruxsatli):
- `POST sales/client/` — yangi mijoz: `name`, `address`, `client: [{name, position, email, telephone}]`;
- `POST sales/order/` — yangi buyurtma: `client`, `contact`, `products: [{product, amount}]`, `date_delivery`, `delivery_type` (0 konsignatsiya / 1 yetkazish), `delivery_price`, `discount_price`, `comment`, `request_deadline`;
- 1C kanali (`integration/onec/...`): `add_market`, `change_order`, `add_user`, `add_price` va boshqalar.

⚠️ **Buyurtma yaratishda filial, ombor, narx ro'yxati va holatni berib bo'lmaydi**: ular token egasining sozlamasidan qo'yiladi. Logistika yangi buyurtmani 5 daqiqada reysga olishi mumkin. Shuning uchun yozishni avval **RITM test serverida** sinash kerak.

## 3. Onlayn filial (19) — B2C statistikasi

| Ko'rsatkich | Qiymat |
|---|---|
| Buyurtmalar | **2 896 ta**: sentabr 991, oktabr 1 891 (kuniga ~60). Aprel-may oylarida sinov sifatida 14 ta |
| Kim kiritadi | **hammasini bitta foydalanuvchi**, "Тошкент Оператор +", ya'ni call-markaz operatori. **Bot aynan shu ishni oladi** |
| Holatlar | **bekor qilingan (4): 2 544 (88%)**, yetkazilgan (3): 251, tasdiqlanmagan (5): 59, kuryerda (2): 28, omborda (1): 14 |
| To'lov | naqd 2 562, perechisleniye 334 |
| Mijoz turi | "Розница" 2 880, ofis/ta'lim 12 |
| Tumanlar | Yunusobod 273, Olmazor 247, Shayxontohur 229, Sergeli 219, Chilonzor 204, Yashnobod 170 … (1 064 tasida tuman yo'q) |
| Buyurtma summasi | median **110 000 so'm**, o'rtacha 145 558 so'm |
| Telefon | buyurtmalarning **40%** ida (1 165 ta) mijoz nomi yoki izohida telefon bor: **950 ta noyob raqam**. Alohida telefon maydoni (`contact`) to'ldirilmagan |
| Takroriy mijozlar | telefon bo'yicha 186 ta, market bo'yicha 678 ta (2+ buyurtma) |
| Mahsulot tarkibi (300 buyurtma) | Zam-zam 0,33 l — 3 900 dona, 18,9 l — 1 497, **bo'sh kapsula 18,9 l — 1 334**, 10 l — 641, 0,5 l — 360, 5 l — 130 |

### Eng muhim savol: nega 88% bekor qilingan?
Ehtimol, operator buyurtmani onlayn filialda ochadi, keyin uni tuman filialiga **qayta ochib**, onlayn filialdagisini bekor qiladi. Yana bir ehtimol: mijozlar haqiqatan ham ko'p bekor qiladi. Buni Aziz akadan aniqlash kerak, chunki bot buyurtmani **qaysi filialga va qanday holatda** yozishi shunga bog'liq.

### "Bo'sh kapsula" (Пустой Капсула 18,9 l)
Bu idish (tara) alohida mahsulot sifatida sotiladi: yangi mijoz 18,9 l olganda idish ham qo'shiladi. Bu bizning SAVOLLAR.md dagi **M1 (idish narxi)** savolining javobi bo'lishi mumkin. Narxini Linko'dagi narx ro'yxatidan olish kerak.

## 3a. B2C doirasi: faqat Toshkent shahri, faqat dostavka (egasi 2026-10-31)

**Qoida:** bot Linko'da faqat B2C mijozlar bilan ishlaydi: faqat Toshkent shahri va faqat yetkazib berish. Do'konlar, opt, diller, maktab, HoReCa, viloyat filiallari va 1C bot uchun yopiq.

Hamma bo'limlar ko'rib chiqildi (2026-10-31, faqat o'qish):

| Bo'lim | Bot ishlatadimi | Sabab |
|---|---|---|
| Filial **19 "Онлайн Доставка"** | **ha, faqat shu** | Hamma onlayn B2C buyurtmalar shu yerda: 100% "Розница", 100% `delivery` |
| Filial 2 "Тошкент Шахри" | yo'q | 225 405 buyurtma, 97% ini savdo agentlari kiritgan (do'kon, apteka, maktab, HoReCa, opt) — B2B |
| Filial 5 "Тошкент Вил." va boshqa 31 filial | yo'q | Toshkent shahri emas yoki B2B |
| Narx ro'yxati **48 "Онлайн Доставка"** | **ha, faqat shu** | Oktabrdagi 120 ta onlayn buyurtmaning hammasi shu ro'yxatda |
| Qolgan 49 ta narx ro'yxati | yo'q | Boshqa kanallar (opt, maktab, diller, Evos…) |
| Ombor "Онлайн24" (Bektemir zavod) | Linko o'zi qo'yadi | Onlayn buyurtma qatorlarining hammasi shu ombordan |
| Mijozlar (`sales/client`) | ha | Faqat 19-filial buyurtmalaridagi mijozlar (ism, manzil) |
| Mahsulotlar | 4 ta + idish | 18,9 l, 10 l, 5 l, Zam-zam 0,33 (blok) + "Пустой Капсула 18,9 л" |
| Aksiyalar | yo'q | 3 ta faol aksiya — hammasi "Команда 2 / Жузе" (B2B) |
| To'lovlar | ixtiyoriy, keyin | Faqat 19-filial mijozining qarzi uchun |
| Shartnoma, transport, qaytarish, 1C | **yo'q** | Kerak emas |

### Haqiqiy onlayn buyurtma (oktabr, 120 ta)
- **Narxlar:** 18,9 l — 22 000, 10 l — 13 000, 5 l — 8 000. Botdagi narxlar bilan **bir xil**.
- ⚠️ 48-ro'yxatning o'zida esa boshqa sonlar turibdi (18,9 l = 20 000, 10 l = 12 000, 5 l = 7 500; 2026-03-31 dan beri o'zgarmagan). Operator narxni qo'lda to'g'rilayotgan ko'rinadi. Bot buyurtma yozganda narx ro'yxatdan olinsa, noto'g'ri narx tushadi → Aziz akadan so'rash kerak.
- **Bo'sh kapsula** 18,9 l bilan qo'shiladi va **0 so'm** (89 tadan 89 tasida).
- **Zam-zam** ko'pincha 0 so'm — bu bonus (har 5 ta 18,9 l ga 1 blok).
- **Yetkazish bepul**, to'lov asosan naqd.
- **Tuman:** 1/3 buyurtmada bo'sh, qolganlari Toshkentning 12 tumani.

### Bot onlayn buyurtmani qanday qabul qiladi (reja)
1. **Hudud:** faqat Toshkent shahri tumanlari; viloyat bo'lsa — "hozircha faqat Toshkent shahri" (bu qoida botda allaqachon bor). Tuman majburiy so'raladi.
2. **Mijozni tanish:** raqam bo'yicha faqat 19-filial buyurtmalari ichidan qidiriladi. Topilsa, ism va manzil qayta so'ralmaydi.
3. **Buyurtma:** 4 ta mahsulot, bot narxlari; 18,9 l bilan idish 0 so'm; bonus Zam-zam 0 so'm.
4. **Linko'ga yozish** (test serverdan keyin): mijoz `Розница`, telefon `contact` ga, tuman `border` ga; buyurtma 19-filialga, 48-ro'yxat, `delivery`, yetkazish 0, holat **"tasdiqlanmagan" (5)** — operator tasdiqlaydi.
5. **Kuzatish:** "buyurtmam qayerda" va "yetkazildi, lekin kelmadi → 100-operator" (4-bo'lim, 5–6-bandlar).

**Himoya:** kodda Linko so'rovlari `branch=19` ga qattiq bog'lanadi. Boshqa filial kelsa, so'rov yuborilmaydi. Token keng ruxsatli bo'lsa ham bot boshqa bo'limga tegolmaydi.

## 4. Imkoniyatlar (keyinroq birga rejalashtiramiz)

| # | Imkoniyat | Nima beradi | Linko'ga yozish kerakmi |
|---|---|---|---|
| 1 | **Mijozni qo'ng'iroqda tanish**: kelgan raqam bo'yicha Linko'da qidirish (`?search=98 588 58 77`) | Bot mijozni ismi bilan kutib oladi, oxirgi manzili va odatdagi buyurtmasini biladi, qayta so'ramaydi | yo'q |
| 2 | **Qaytgan mijozlar ro'yxatini Linko'dan olish** (logistika o'rniga, to'liq tarix) | Ro'yxat to'liqroq bo'ladi, Linko holatlari bilan aniq | yo'q |
| 3 | **Narx, mahsulot va aksiyalarni Linko'dan sinxronlash** | Bot aytgan narx har doim Linko bilan bir xil bo'ladi; idish (kapsula) narxi qo'shiladi | yo'q |
| 4 | **Bot buyurtmasini Linko'ga yozish** (mijoz bo'lmasa yaratadi, telefonni kontaktga yozadi) | Operator qo'lda kiritmaydi, buyurtma darhol tizimda paydo bo'ladi | **ha**, avval test serverda |
| 5 | **"Buyurtmam qayerda?"** — mijoz so'rasa, bot Linko'dan uning oxirgi buyurtmasi holatini aytadi (qabul qilindi / omborda / kuryerda / yetkazildi, yetkazish sanasi) | Operatorga savol bilan qo'ng'iroq kamayadi | yo'q |
| 6 | **"Yetkazildi" deb turibdi, mijoz "kelmadi" deydi** → bot uzr so'raydi, qisqa aniqlaydi (qaysi buyurtma, qachon kutgan) va **mijozni 100-raqamli operatorga jonli ulaydi**; operator olmasa — murojaat (shikoyat) yoziladi va operator qayta qo'ng'iroq qiladi | Muammoli holat darhol odamga o'tadi | yo'q |
| 7 | **Buyurtma holatini kuzatish** (yetkazildi yoki bekor) | Kechki hisobotga "bot olgan N ta buyurtmadan M tasi yetkazildi" qo'shiladi | yo'q |
| 8 | **Qarz va to'lov holati** (`client_transaction`) | Bot "oldingi buyurtmangiz uchun to'lov qolgan" deya oladi (ixtiyoriy) | yo'q |

### 6-band uchun texnik eslatma (operatorga ulash)
- Dvigatelda jonli ulash bor (`OPERATOR_ULASH=1`, `operator_ulash` tool): bot ibora aytadi, Asterisk mijozni operator raqamiga `Dial` qiladi; operator 25 s da olmasa — "bosh operatorimiz bog'lanadi" iborasi va murojaat.
- Hozir u faqat **9 xonali tashqi raqam**ga ulaydi. 100 — utel ichki raqami, shuning uchun dialplan va `biolife_conf` ga **ichki raqam (3–4 xona) ruxsati** qo'shiladi (faqat .env dagi aniq raqamga, boshqa raqam yo'q — toll-fraud himoyasi saqlanadi).
- Ichki qo'ng'iroq (103 → 100) utel'ning tashqi kanalini band qilmaydi.
- POYDEVOR 2.5: AudioSocket'dan keyin dialplan davom etishi (TryExec) — gipoteza, birinchi marta tungi sinovda tekshiriladi.

## 5. Ochiq savollar (Aziz aka / RITM)

1. Onlayn buyurtmalarning **88% nega bekor qilinadi**? Operator ularni boshqa filialga ko'chiradimi?
2. Bot buyurtmasi **qaysi filialga** va **qaysi holatda** tushishi kerak: 19-filialga "tasdiqlanmagan" holatdami?
3. **RITM test serveri** va test token; ishchi server uchun **19-filialga cheklangan** alohida "AI operator" foydalanuvchisi.
4. Mijozning telefoni qayerga yozilishi kerak: mijoz nomiga (hozirgidek) yoki kontaktga (`contact`)? To'g'risi — kontaktga.
5. Bo'sh kapsula (idish) yangi mijozga **majburiymi**? Linko'da u **0 so'm** — demak, bepulmi?
6. 48-narx ro'yxatida 18,9 l = 20 000, buyurtmalarda esa 22 000. Ro'yxat yangilanadimi?

## 6. Xavfsizlik

- Token **hamma filiallarni ko'radi va yoza oladi**, u chatda ochiq yozilgan. Ish boshlanishidan oldin cheklangan token olib, bu tokenni almashtirish kerak.
- Bot hech qachon buyurtmani **o'chirmaydi** va boshqa filiallarga tegmaydi. Faqat 19-filial o'qiladi va yoziladi.
