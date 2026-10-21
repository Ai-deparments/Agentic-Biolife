# KUMUSH NUR: kompaniya profili (AI operator uchun)

> **Maqsad:** AI operator biladigan va aytadigan hamma fakt bir joyda. Bot faqat shu fayl, katalog va tasdiqlangan hujjatlardagi narsani aytadi; bu yerda yo'q narsani o'ylab topmaydi.
> **Holat:** qoralama (2026-10-16). `[?]` belgisi = egasidan tasdiq kerak ([SAVOLLAR.md](SAVOLLAR.md)).
> **Manba:** egasining xabari (2026-10-16) va `manba/` dagi 8 ta hujjat.

## 1. Kompaniya

| | |
|---|---|
| Nomi | **"KUMUSH NUR" MChJ**, savdo belgisi "KUMUSH NUR stroy market" |
| Faoliyati | qurilish va xo'jalik mollari savdosi (chakana + korporativ mijozlar) |
| Rahbari | N.N. Rahimova (nizom va yo'riqnomada); skriptda "rahbar Yangiboev X.X." `[?]` |
| Savdo bo'limi boshlig'i (ROP) | Yangiboev F.D., "rahbarning birinchi o'rinbosari - savdo bo'limi boshlig'i" (skriptdan) `[?]` |
| Yuriskonsult | E.S. Kamolov (nizomdan) |
| HR direktori | **Eltuzar Kamolov**, Telegram **@else_kamolov**, tel. **+998 93 529 14 33** (avval Telegram'dan yozish kerak) |
| Bozorda | 15 yildan ortiq (skriptdan) `[?]` |
| Ish vaqti (do'konlar) | haftada 7 kun, **08:00-21:00**, dam olish kunisiz (e'tirozlar hujjatidan) `[?]` |
| Call-markaz ish vaqti | nizomda "masalan 09:00-18:00"; yo'riqnomada "6/1, 08:00 dan" `[?]` |

## 2. Manzillar

| Joy | Turi | O'zbekcha | Ruscha |
|---|---|---|---|
| Ofis | ofis | Toshkent shahri, Yashnobod tumani, Cho'lpon ko'chasi, 18A-uy | г. Ташкент, Яшнабадский район, ул. Чулпон, дом 18А |
| Hub + Spoke-1 | markaziy omborxona va 1-sonli savdo shoxobchasi | Toshkent shahri, Yashnobod tumani, Cho'lpon ko'chasi, 15A-uy | г. Ташкент, Яшнабадский район, ул. Чулпон, дом 15А |
| Spoke-2 | 2-sonli savdo shoxobchasi | Toshkent shahri, Yashnobod tumani, Amir Temur MFY, Ohangaron shoh ko'chasi, 55/2-uy | г. Ташкент, Яшнабадский район, МСГ Амир Темур, ул. Ахангарон шох, дом 55/2 |

Atamalar: **ofis** = ofis, **hub** = omborxona (va 1-do'kon), **spoke** = do'kon. Mo'ljal (landmark) va xarita nuqtasi kerak `[?]`.

## 3. Telefoniya

| | |
|---|---|
| Yo'nalish | **faqat kiruvchi qo'ng'iroqlar** |
| Provayder | Uztelecom, SIP server `vos.uztelecom.uz` (VOS) |
| Akkaunt / raqam | `5000808` (login yoki raqam ekanini tasdiqlash kerak `[?]`) |
| Parol | faqat `.env` da (git'ga kirmaydi); bu yerda yozilmaydi |
| Bir vaqtdagi kanallar | `[?]` |
| Mijozlar teradigan ommaviy raqam(lar) | `[?]` |

## 4. Operator (persona)

- Tillar: **o'zbek** va **rus**; mijoz qaysi tilda gapirsa, shu tilda (Sun'dagi 2 gap qoidasi).
- Bitta ayol operator, ovozi **Gulnoza** (VoiceLab). Ruscha ham Gulnoza ovozida (Sun'da sinalgan). Operator o'zini qanday ism bilan tanishtiradi `[?]`.
- **ROP agenti** (savdo bo'limi boshlig'i darajasi): mijoz jahl qilsa, "kattangni chaqir / direktoringni chaqir" desa yoki xodim ustidan shikoyat qilsa, operator: "Hozir sizni savdo bo'limimiz rahbariga ulayman" deydi va qo'ng'iroqni ROP'ga o'tkazadi. ROP AI agentmi yoki real odammi `[?]`.

## 5. Mahsulotlar va narxlar

- ~**5000** ta mahsulot **OX-system** da: narx, rang, qoldiq soni, o'lchov birligi. Har **30 daqiqada** bizning bazaga tortiladi (arxitektura: [KATALOG_ARXITEKTURA.md](KATALOG_ARXITEKTURA.md)).
- **Mahsulot tarkibi** so'ralsa: ishlab chiqaruvchining rasmiy saytidan yig'ilgan ma'lumot (kuniga 1 marta yoki 2-3 kunda 1 marta yangilanadi). Qo'lda yasalgan yoki brendsiz mollar (masalan ketmon) uchun ma'lumot qo'lda to'ldiriladi.
- Bot narxni faqat katalogdan aytadi; katalogda yo'q bo'lsa, "aniq narxni menejerimiz aytadi" deydi va lead yozadi.
- Chegirma: "sotib olingan mollar turi va hajmiga qarab beriladi"; bot chegirma va'da qilmaydi, menejerga yo'naltiradi (e'tirozlar hujjati) `[?]`.
- Sifat: "har bir molning sifat sertifikati bor va kafolat beramiz" (e'tirozlar hujjati) `[?]` (S7: tasdiqlanguncha bot sertifikat haqida faqat "aniq ma'lumotni do'konimiz beradi" deydi; nuqsonli tovar kafolat muddati ichida qabul qilinadi — aytiladi).
- Narx: "bozordagi raqobatchilardan arzon" (e'tirozlar hujjati) `[?]`: bot buni aytsinmi?

## 6. Yetkazib berish (e'tirozlar hujjatidan)

| Holat | Javob |
|---|---|
| 10 mln so'mdan ortiq xarid | Toshkent shahrining barcha joyiga **bepul** yetkazib berish |
| 10 tonna sement | 2 kun ichida, o'z transportimizda |
| Plastik quvurlar buyurtmasi | hajm va o'lchamga qarab 5-7 kunda tayyor, o'sha kuniyoq yetkaziladi |
| Transport | yuk tashuvchi transportning barcha turlari bor |
| Pul o'tkazilgandan keyin | shartnomadagi muddatda yoki undan tezroq |
| Telefon orqali buyurtma | mumkin |
| 10 mln dan kam xarid, Toshkentdan tashqari | narx va shartlar `[?]` |

## 7. Maxsus yo'nalishlar (routing)

| Mijoz nima desa | Bot nima qiladi |
|---|---|
| Ish izlayapman / HR | "HR direktorimiz Eltuzar Kamolovga Telegram orqali yozing: @else_kamolov yoki +998 93 529 14 33 raqamiga, avval Telegram'dan yozing." |
| Perechisleniye (shartnoma bo'yicha bank o'tkazmasi) bilan to'lamoqchi, korporativ xarid | kompaniya nomi, kontakt, kerakli mollar va hajmni so'raydi; **raqamini menejerga yuboradi** (kimga va qanday `[?]`) |
| Jahl qilgan / xafa, qaytarish (vozvrat) | xotirjam tinglaydi, qonun va do'kon qoidasi bo'yicha tushuntiradi (8-bo'lim); kerak bo'lsa ROP'ga ulaydi; hammasini dashboard'ga yozadi |
| Xodim (kassir, sotuvchi) ustidan shikoyat | shikoyatni to'liq yozib oladi (kim, qayerda, qachon, nima bo'ldi), dashboard'ga yozadi, ROP'ga ulaydi |
| "Kattangni / direktoringni chaqir" | "Hozir sizni savdo bo'limimiz rahbariga ulayman" → ROP |

## 8. Qaytarish (vozvrat) qoidalari (`manba/ВОЗВРАТ ТОВАРА.md` dan, qisqacha)

- **Umumiy qoida:** "Iste'molchilar huquqlarini himoya qilish to'g'risida"gi qonun 18-modda va FK 433-modda: sifatli nooziq-ovqat tovarni **10 kun ichida** o'xshash tovarga almashtirish mumkin; o'xshashi bo'lmasa pul qaytariladi. Shart: ishlatilmagan, shikastlanmagan, tovar ko'rinishi, xususiyatlari, qadog'i, yorliqlari saqlangan, chek bor.
- **Istisno (VM 75-son qaror, 13.02.2003, 1-ilova):** sifatli bo'lsa qaytarilmaydi/almashtirilmaydi:
  - 4-band: **metrlab sotiladigan** qurilish va pardozlash materiallari (linoleum, plyonka, gilam qoplamalari va boshqalar), **kabel mahsulotlari** (simlar, shnurlar, kabellar), matolar;
  - 7-band: maishiy kimyo;
  - 11-band: kafolat muddati belgilangan **texnik murakkab maishiy tovarlar** (drel, perforator, bolgarka kabi elektr asboblar, agar kafolat muddati belgilangan bo'lsa).
- **Ehtiyot:** "hamma qurilish moli qaytarilmaydi" deyish **noto'g'ri**. Sement (qopda), fanera (listda), mix, elektrod, mahkamlagich, quruq aralashmalar: alohida baholanadi, avtomatik rad etilmaydi.
- **Bot tartibi:** (1) nima sotib olindi; (2) qanday sotilgan (dona / qadoq / og'irlik / metraj); (3) nuqson bormi; (4) ishlatilganmi; (5) qadoq, yorliq, tovar ko'rinishi saqlanganmi; (6) chek bormi. Keyin tegishli qoidani muloyim tushuntiradi. Yakuniy qarorni do'kon (ROP) qabul qiladi. Bot "hech qachon qabul qilmaymiz" demaydi.
- **Nuqsonli tovar:** kafolat muddati ichida, albatta qabul qilinadi va javob beriladi (e'tirozlar hujjati).

## 9. Sotuv uslubi (skriptlardan)

- Salomlashish va kompaniyani tanishtirish majburiy (nizom 6.1).
- Ehtiyojni aniqlash → mahsulot → narx → kerak bo'lsa o'xshash yoki qo'shimcha mahsulot (cross-sell, up-sell) → buyurtma yoki lead → xayrlashish.
- Mijoz kutib qolsa, 40 soniyadan oshmasin va uzr so'ralsin (nizom 6.1); AI'da "bir soniya" iborasi engine tomonidan.
- Mijoz yo'li (sxema `manba/rasm/mijozning_yonalishi.png`): ehtiyoj → yechim izlash → reklama → birinchi tanishuv (do'kon, telefon, onlayn) → sotib olish → ishlatish → ijobiy taassurot → do'stlarga tavsiya; rad etganlar va negativ bilan ishlash, sodiqlik tizimi.
- Taqiqlar (nizom 8.2): bahslashish, ovozni ko'tarish, kompaniya siyosatini tanqid qilish yo'q.
- Tijorat siri (nizom XI): ichki skriptlar, mijozlar bazasi, narxnomalar tashqariga berilmaydi; bot ichki hujjatlarni o'qib bermaydi.

## 10. Dashboard'ga nima yoziladi

- Har qo'ng'iroq: vaqt, raqam, til, mavzu, natija, transkript.
- **Shikoyatlar** (xodim, kassir, sifat, yetkazib berish): mijoz aytgan hamma narsa, kim/qayerda/qachon, ROP'ga ulanganmi.
- **Qaytarish so'rovlari:** tovar, sotilish usuli, sana, chek, nuqson, bot bergan tushuntirish.
- **Perechisleniye / korporativ lead'lar:** kompaniya, kontakt, mollar, hajm, menejerga yuborilgan vaqt.
- **ROP'ga o'tkazilganlar** va sababi.
- HR'ga yo'naltirilganlar (faqat hisob uchun).
