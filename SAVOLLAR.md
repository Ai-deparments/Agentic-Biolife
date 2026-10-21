# Kumush Nur: savollar (javobni har savol ostidagi "Javob:" qatoriga yozing)

> **Holat:** 2026-10-16. **(A)** = ishni boshlashdan oldin kerak, **(B)** = birinchi sinov qo'ng'iroqlaridan oldin, **(C)** = keyinroq ham bo'ladi.
> Javob bilmasangiz "bilmayman, kompaniyadan so'rayman" deb yozing, shuning o'zi ham yordam beradi.

## T. Telefoniya va server

**T1 (A). MUHIM.** Tekshirdim: `vos.uztelecom.uz` SIP server emas, bu Uztelecom'ning **FreePhone / intellektual raqamlar portali** (raqamga kelgan qo'ng'iroqni qayerga yo'naltirishni boshqarish). Demak `5000808` + parol, ehtimol, shu portalga kirish logini ([TEXNIK_TOPILMALAR.md](TEXNIK_TOPILMALAR.md) §1).
Kompaniyadan so'rang: (a) bu ma'lumotlar yozilgan Uztelecom hujjatining rasmi (ustida "SIP server" deb yozilganmi yoki "личный кабинет / IN-услуги"?); (b) mijozlar hozir qaysi raqamga qo'ng'iroq qiladi (to'liq, masalan +998 55 500 08 08 yoki 71 ...); (c) hozir qo'ng'iroqlarni kim va qanday qabul qiladi (operatorlar telefoni, IP-telefon, mobil raqamga yo'naltirish?).
Javob:

**T2 (A).** Bot uchun Uztelecom'dan **SIP ulanish varaqasi** olish kerak: SIP server IP/host va port, login formati, parol, registratsiya yoki IP orqali ulanish, qaysi IP'lardan qo'ng'iroq keladi, kanallar soni, **caller ID (mijoz raqamini ko'rsatish) yoqilsin**, chiquvchi/xalqaro qo'ng'iroqlar bloklansin. Buni kim so'raydi: siz yoki kompaniya? (Parollarni bu faylga yozmang.)
Javob:

**T3 (A).** Uztelecom bitta liniyada bir vaqtda nechta qo'ng'iroq beradi (kanallar soni)? Bir vaqtda eng ko'p nechta mijoz qo'ng'iroq qiladi?
Javob:

**T4 (A).** Bot qaysi serverda ishlaydi: Sun yoki Adamari bilan bir serverdami, yangi VPS'dami? Server Uztelecom'ga qanday IP bilan chiqadi (statik IP bormi)? Uztelecom bizning server IP'sidan registratsiyani qabul qiladimi?
Javob:

**T5 (B).** Bu liniya hozir boshqa joyda (masalan ofisdagi IP-telefon yoki boshqa dasturda) ro'yxatdan o'tganmi? Bitta akkaunt ikki joyda ro'yxatdan o'tsa qo'ng'iroqlar adashadi, shuning uchun bot ulanganda u yerdan o'chirish kerak.
Javob:

**T6 (B).** Ish vaqtidan tashqari (masalan kechasi) qo'ng'iroq kelsa, bot javob beraversinmi (24/7) yoki "ish vaqtimiz 08:00-21:00" deb lead yozsinmi?
Javob:

**T7 (B). MAJBURIY, `--reload` dan oldin.** Uztelecom bu SIP akkauntda **chiquvchi va xalqaro qo'ng'iroqlarni bloklaganini** yozma tasdiqlasin. Bot faqat kiruvchi; serverda ham chiquvchi yo'l yopilgan (aor yo'q, provayder so'roviga javob yo'q), lekin server Sun va Adamari bilan umumiy — provayder tomonidagi blok toll-fraud'ga qarshi oxirgi to'siq. Kim so'raydi va tasdiq qachon keladi?
Javob:

## P. Operator (persona) va til

**P1 (A).** Operator o'zini qanday ism bilan tanishtiradi (masalan "Gulnoza")? Salomlashish so'zma-so'z qanday bo'lsin, o'zbekcha va ruscha (masalan: "Assalomu alaykum, KUMUSH NUR stroy market, Gulnoza tinglayman")?
Javob:

**P2 (A).** "Ikki xil operator, bittasi ishlaydi" degan gapingizni aniqlashtiraylik:
- (a) bitta operator (Gulnoza), u o'zbekcha ham, ruscha ham gapiradi;
- (b) ikkita operator: o'zbekchasi va ruschasi alohida ism bilan, ikkalasi ham Gulnoza ovozida;
- (c) boshqa variant.
Javob:

**P3 (A).** Qo'ng'iroq birinchi qaysi tilda boshlanadi: o'zbekchami? Mijoz ruscha gapirsa, bot ruschaga o'tadi (Sun'dagidek). Shu to'g'rimi?
Javob:

**P4 (B).** Bot "men virtual (AI) operatorman" deb o'zini tanishtirsinmi? (Sun'da tanishtirmaydi, lekin so'rashsa hech qachon "odamman" demaydi.)
Javob:

**P5 (B).** Qo'ng'iroqlar yozib olinsinmi (dashboard'da tinglash uchun)? Ha bo'lsa, necha kun saqlansin va boshida "suhbat yozib olinadi" deb aytilsinmi?
Javob:

## R. ROP agenti va eskalatsiya

**R1 (A).** "ROP" (savdo bo'limi boshlig'i) qanday bo'ladi?
- (a) **AI agent**: boshqa ism va ovoz bilan (masalan erkak ovozi), vakolati kattaroq, shikoyatni to'liq qabul qiladi, xotirjam qiladi, yechim taklif qiladi; qo'ng'iroq shu botning ichida o'tadi;
- (b) **real odam**: bot qo'ng'iroqni ROP'ning telefon raqamiga o'tkazadi (ROP javob bermasa nima bo'ladi?);
- (c) avval AI ROP, u ham hal qila olmasa real odamga.
Javob:

**R2 (A).** ROP'ning ismi nima bo'ladi (masalan "Farrux Yangiboev" yoki boshqa)? Real odamga o'tkazilsa, raqami va qaysi soatlarda javob beradi?
Javob:

**R3 (B).** ROP nimalarni qila oladi: chegirma va'da qila oladimi (masalan 3-5 %)? Qaytarishni qabul qilishga va'da bera oladimi? Yoki faqat "shikoyatingiz yozildi, rahbariyat 1 soat ichida bog'lanadi" deydimi?
Javob:

**R4 (B).** Shikoyat yoki ROP'ga o'tkazilgan qo'ng'iroq haqida kimga darhol xabar ketsin (Telegram guruh yoki odam)? Javob qaytarish muddati (SLA) qancha?
Javob:

## S. Sotuv, buyurtma va to'lov

**S1 (A).** Bot telefonda **buyurtma qabul qiladimi** (mahsulot, miqdor, manzil, vaqt) yoki faqat ma'lumot berib, **lead** (so'rov) yozadimi va menejer qayta qo'ng'iroq qiladimi? Nizomda "so'rov qoldirgan mijozga 15 daqiqa ichida qayta aloqa" deyilgan.
Javob:

**S2 (A).** Lead va buyurtmalar qayerga tushadi: CRM bormi? Yo'riqnomada "CRM (Hub) tizimi" deyilgan: bu qaysi dastur (amoCRM, Bitrix24, OX ichidagi CRM, boshqa)? Yoki faqat bizning dashboard va Telegram?
Javob:

**S3 (A).** Perechisleniye (shartnoma bo'yicha bank o'tkazmasi): mijoz raqami **qaysi menejerga** va qanday yuborilsin (Telegram username, guruh yoki SMS)? Bot qaysi ma'lumotlarni so'rasin: kompaniya nomi, STIR (INN), kontakt ismi, kerakli mollar, hajm?
Javob:

**S4 (B).** To'lov usullari: naqd, karta (Uzcard/Humo), Click/Payme, perechisleniye, muddatli to'lov bormi?
Javob:

**S5 (B).** Yetkazib berish: 10 mln so'mdan kam xaridda narxi qancha? Toshkentdan tashqariga (viloyatlarga) yetkazasizmi? Qaysi do'kon/ombordan jo'natiladi?
Javob:

**S6 (B).** Chegirma: bot qanday javob bersin? Masalan: "chegirma hajmga qarab beriladi, aniq foizni menejerimiz aytadi" (bot o'zi foiz aytmaydi). Hozir aksiyalar bormi?
Javob:

**S7 (B).** "Bozordagi raqobatchilardan arzon", "15 yildan ortiq bozorda", "har bir molga sifat sertifikati bor": bot shu gaplarni aytaversinmi?
Javob:

**S8 (C).** Kafolat muddatlari kategoriyalar bo'yicha qanday (elektr asboblar, quvurlar, bo'yoq ...)?
Javob:

## K. Katalog va OX-system

**K1 (A).** OX-system (oxapp.io) bilan ulanishning to'g'ri yo'li ([TEXNIK_TOPILMALAR.md](TEXNIK_TOPILMALAR.md) §2): kompaniya OX'dagi **Sozlamalar → "API token"** ni beradi va OX qo'llab-quvvatlashidan (+998 78 113 61 11) yozma tasdiq olinadi: shu token bilan mahsulotlar, lokatsiya bo'yicha qoldiq va narxlarni faqat o'qish mumkinmi, so'rovlar limiti qancha. **OX login-parolini bizga berish litsenziyaga zid** (oferta 7.1.3), shuning uchun bunday qilmaymiz. Kompaniya OX'dagi "owner" kim va OX menejeri bilan kim gaplashadi? Kompaniyaning OX subdomeni nima (`<subdomen>.ox-sys.com`)?
Javob:

**K2 (A).** OX'dan **10-20 ta mahsulotning namunaviy eksportini** (Excel) yubora olasizmi? Unda qaysi ustunlar borligini ko'rishim kerak: nom, artikul, shtrix-kod, kategoriya, brend, rang, o'lcham, birlik, narx (chakana/ulgurji), qoldiq.
Javob:

**K3 (A).** Qoldiq **har bir do'kon va ombor bo'yicha alohida** (Hub, Spoke-2) ko'rinadimi yoki faqat umumiy son?
Javob:

**K4 (A).** OX'dagi mahsulot nomlari qaysi tilda va yozuvda: ruscha, o'zbekcha kirill, o'zbekcha lotin yoki aralash?
Javob:

**K5 (B).** Bitta mahsulotning har rangi alohida mahsulot (alohida artikul) bo'lib turadimi yoki bitta mahsulotda ranglar ro'yxati bormi?
Javob:

**K6 (B).** OX'da "metrlab sotiladi" (metraj) belgisi bormi? Bu qaytarish qoidasi uchun muhim (metrajli mol sifatli bo'lsa qaytarilmaydi).
Javob:

**K7 (B).** Bot mijozga **aniq qoldiq sonini** aytsinmi ("Cho'lpondagi do'konda 34 qop bor") yoki faqat "bor / tugagan"?
Javob:

**K9 (B).** OX webhook'lari (qoldiq va narx o'zgarganda darhol xabar) yoqilsinmi? Buning uchun bizning serverda ochiq HTTPS manzil kerak bo'ladi.
Javob:

**K8 (B).** "DAG" deganingiz: sizda Airflow allaqachon ishlab turibdimi? Bo'lmasa oddiy taymer (har 30 daqiqa) ham ishonchli, men shuni tavsiya qilaman.
Javob:

## M. Mahsulot tarkibi (saytlardan)

**M1 (B).** Asosiy brendlar va ishlab chiqaruvchilar ro'yxati bormi (masalan plastik quvur, sement, bo'yoq, elektr asbob brendlari)? Yo'q bo'lsa, OX'dagi brend maydonidan ro'yxat chiqarib, sizga tasdiqlashga yuboraman.
Javob:

**M2 (B).** Tarkib qanchalik tez yangilansin: hammasi kuniga 1 marta yoki saytga qarab 2-3 kunda 1 marta?
Javob:

**M3 (B).** Qo'lda yasalgan va brendsiz mollar (ketmon, belkurak va h.k.) uchun tavsifni kim yozadi: siz, kompaniya, yoki men namunasini tayyorlab beraman va kompaniya tasdiqlaydimi?
Javob:

**M4 (C).** Mijoz "plastik qayerda ishlab chiqarilgan, qanday yasalgan" desa, bot faqat tasdiqlangan ma'lumotni aytadi, yo'q bo'lsa "mutaxassisimiz aytib beradi" deydi. Shu sizga to'g'rimi?
Javob:

## Q. Qaytarish va shikoyat

**Q1 (A).** Qaytarish bo'yicha bot faqat tushuntiradimi va so'rovni yozadimi (yakuniy qarorni do'kon chiqaradi)? Yoki ba'zi holatlarda o'zi "ha, olib keling, almashtirib beramiz" deyishi mumkinmi?
Javob:

**Q2 (B).** Siz va'da qilgan "vozvrat bo'yicha hamma ma'lumot va O'zbekiston qonunlari": `ВОЗВРАТ ТОВАРА.docx` shuning o'zimi yoki yana hujjat bormi? Do'konning ichki qaytarish qoidasi (necha kun, chek shartmi, qaysi do'konga olib kelish) bormi?
Javob:

**Q3 (B).** Xodim ustidan shikoyatda bot qaysi ma'lumotlarni so'rasin: qaysi do'kon, qachon, xodimning ismi yoki tashqi ko'rinishi, nima bo'ldi, mijoz nima kutadi?
Javob:

## D. Dashboard va xabarlar

**D1 (B).** Dashboard'ni kimlar ko'radi (siz, ROP, direktor)? Kirish login-parol bilan bo'lsinmi?
Javob:

**D2 (B).** Darhol Telegram xabarlari kerakmi: (a) har shikoyat, (b) har ROP'ga o'tkazish, (c) har perechisleniye lead'i, (d) kunlik hisobot? Qaysi guruh yoki odamlarga?
Javob:

**D3 (C).** Kunlik hisobotda nima bo'lsin: qo'ng'iroqlar soni, eng ko'p so'ralgan mahsulotlar, topilmagan mahsulotlar, shikoyatlar?
Javob:

## O. Umumiy

**O1 (A).** Ishga tushirish muddati qachon kerak? Avval faqat test raqamlardan (sizning va kompaniyaning telefonlari) sinaymizmi?
Javob:

**O2 (B).** VoiceLab: Sun bilan bir akkauntdanmi yoki Kumush Nur uchun alohida akkaunt/kalit bo'ladimi? (Bir akkauntda bir vaqtdagi so'rovlar limiti umumiy bo'ladi.)
Javob:

**O3 (C).** 40 ta skript (`СКРИПТЛАР.docx` dagi ro'yxat) hali yozilmaganmi? Botning suhbat qoidalari shu ro'yxat asosida tayyorlanadi: men qoralamasini yozib, kompaniyaga tasdiqlashga beraymi?
Javob:
