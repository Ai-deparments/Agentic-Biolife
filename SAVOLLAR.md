# Biolife: savollar (javobni har savol ostidagi "Javob:" qatoriga yozing)

> **Holat:** 2026-10-21, anketa (66/72 maydon) asosida. **(A)** = ishga tushirishdan oldin kerak, **(B)** = birinchi sinov qo'ng'iroqlaridan oldin, **(C)** = keyinroq ham bo'ladi.
> Har savolda: nima uchun kerak va javob bo'lguncha bot nima qiladi (xavfsiz standart). Parol va kalitlarni bu faylga yozmang.

## T. Telefoniya (SIP)

**T1 (A). MUHIM.** Reklamadagi raqam **55 500 25 55**, anketadagi SIP login va CallerID esa boshqa raqam (55 514 …). Mijoz 55 500 25 55 ga qo'ng'iroq qilsa, u SIP liniyaga yo'naltirilganmi? Yoki bot uchun berilgan liniya boshqa raqammi?
*Nega:* bot faqat SIP liniyaga kelgan qo'ng'iroqni eshitadi. *Hozircha:* bot salomda raqam aytmaydi; "shu raqamga qo'ng'iroq qiling" degan joyda 55 500 25 55 aytiladi.
Javob:

**T2 (A).** Anketada "auth user" maydonida e-mail yozilgan. Odatda utel'da SIP auth username = SIP login (raqam), e-mail esa shaxsiy kabinet logini. Utel bergan SIP varaqasining rasmini yuboring (parolni yopib).
Javob:

**T3 (A). MUHIM.** Anketada "bu liniya boshqa joyda ham ro'yxatdan o'tganmi: Ha". Bitta akkaunt ikki joyda (ofisdagi IP-telefon yoki dastur va bizning server) ro'yxatdan o'tsa, qo'ng'iroqlar ikkiga bo'linadi va bot ba'zan umuman eshitmaydi (POYDEVOR 10-bo'lim). Variantlar: (a) u yerdagi registratsiyani o'chirish; (b) utel'dan bot uchun alohida SIP akkaunt (yoki raqam) olish va reklama raqamini unga yo'naltirish; (c) utel'da "parallel qo'ng'iroq" (fork) yoqish. Qaysi biri?
Javob:

**T4 (A).** Chiquvchi qo'ng'iroq (lidlarga) shu SIP akkauntda ochiqmi? Mijozga anketadagi CallerID ko'rinadimi (yoki reklama raqami 55 500 25 55 ko'rinsinmi)? Xalqaro qo'ng'iroqlar bloklanganini utel yozma tasdiqlasin (toll-fraud'ga qarshi).
Javob:

**T5 (B).** Transport: UDP 5060 (standart)mi yoki TCP? Utel qaysi IP'lardan qo'ng'iroq yuboradi (firewall uchun)?
Javob:

**T6 (B).** Bot qaysi serverda ishlaydi: Sun/Adamari/Kumush bilan umumiy Toshkentdagi VPS'dami yoki alohida? Utel bizning server IP'sidan registratsiyani qabul qiladimi (ba'zan IP ro'yxatga qo'shish kerak)?
Javob:

## M. Mahsulot, narx va aksiya

**M1 (A). ENG MUHIM.** 18,9 litrlik idish (baklashka, tara): 22 000 so'mga faqat suv kiradimi (bo'sh idish almashtiriladi)? Yangi mijozda bo'sh idish bo'lmasa, idish narxi qancha? 10 va 5 litrlik bir martalik idishdami?
*Hozircha:* bot "idish bo'yicha aniq ma'lumotni operatorimiz aytadi" deydi va buyurtma izohiga "idish masalasi" deb yozadi.
Javob:

**M2 (A).** Zam-zam 0,33 l: bir blokda nechta shisha? 25 000 so'm bitta blok narximi? Eng kam buyurtma 6 blok, "2+1" aksiyasi esa 2 blokdan boshlanadi: qaysi biri to'g'ri (masalan, eng kam 2 blokmi)?
*Hozircha:* eng kam 6 blok; bonus hisoblanadi, operator guruhda tasdiqlaydi.
Javob:

**M3 (A).** Eng kam buyurtma har mahsulotga alohidami? Masalan 1 ta 18,9 l + 5 ta 10 l bo'ladimi yoki 18,9 dan kamida 2 ta shartmi?
*Hozircha:* har mahsulotga alohida.
Javob:

**M4 (A).** Bonus karralimi: 10 ta 18,9 l olsa 1 blokmi yoki 2 blok Zam-zam? Har xil mahsulot bonuslari qo'shiladimi (5 ta 18,9 l + 12 ta 5 l = 2 blok)?
*Hozircha:* har shartga bitta blok (kam va'da); xabarda "operator tasdiqlasin".
Javob:

**M5 (B).** Narxlar qanchalik tez-tez o'zgaradi? O'zgarganda kim bizga aytadi (yoki narxni Linko'dan avtomatik olaylikmi, K1)?
Javob:

**M6 (B).** Kuler (suv apparati), pompa, stakan kabi boshqa mahsulot sotasizmi? Mijoz so'rasa bot nima desin?
*Hozircha:* "bu bo'yicha operatorimiz aytadi" va savol murojaati yoziladi.
Javob:

## Y. Yetkazib berish, to'lov, qaytarish

**Y1 (A).** Yetkazish hududi: faqat Toshkent shahrimi yoki viloyatning yaqin joylari ham (Qibray, Yangiyo'l, Chirchiq ...)? Shahardan tashqariga so'rashsa bot nima desin?
*Hozircha:* "hozircha faqat Toshkent shahri bo'yicha yetkazamiz", savol murojaati yoziladi.
Javob:

**Y2 (B).** "24 soat ichida": aniq vaqt oralig'i tanlanadimi (ertalab / tushdan keyin)? Yakshanba va kechqurun yetkazasizmi? Kuryer borishdan oldin qo'ng'iroq qiladimi?
Javob:

**Y3 (B).** To'lov qachon: kuryerga yetkazilganda (naqd yoki Click/Payme/Uzum) yoki oldindan? Perechisleniye uchun nima kerak (kompaniya nomi, STIR, shartnoma)?
Javob:

**Y4 (B).** Mijoz Bektemirdagi omborga kelib o'zi olib keta oladimi? Qaysi soatlarda?
Javob:

**Y5 (B).** Qaytarish va almashtirish (24-48 soat): qaysi holatda (plomba ochilmagan, ta'mi yoki rangi o'zgargan, idish shikastlangan)? Pul qaytariladimi yoki faqat almashtiriladi?
Javob:

## P. Operator (persona)

**P1 (A).** Brend talaffuzi: "Biolayf" deb aytsinmi yoki "Bio-layf", "Biolife" (inglizcha)? Birinchi sinovdan keyin salomning ovozli faylini sizga yuboramiz.
Javob:

**P2 (B).** Anketada faqat o'zbek tili. Toshkentda ruschada gapiradigan mijoz ko'p: bot ruschaga to'liq o'tsinmi yoki faqat qisqa ruscha javob berib, operator qayta qo'ng'iroq qilsinmi?
*Hozircha:* qisqa, sodda ruscha javob (buyurtmani ham qabul qiladi).
Javob:

**P3 (B).** Ovoz: VoiceLab'dagi ayol ovozlaridan tanlaysizmi? Hozir sinalgani "Gulnoza" ovozi, ism "Madina".
Javob:

**P4 (B).** Qo'ng'iroqlar yoziladi (anketa: ha). Necha kun saqlansin (hozir 30)? Boshida "suhbat sifat uchun yozib olinadi" deb aytilsinmi?
Javob:

## O. Bosh operator va eskalatsiya

**O1 (A).** "Noodatiy savollarda bosh operatorga": bosh operatorning ismi va telefon raqami? Qaysi soatlarda javob beradi? Bot qo'ng'iroqni unga **jonli ulasinmi** (mijoz kutib turadi; utel'da chiquvchi qo'ng'iroq ochiq bo'lishi kerak) yoki faqat guruhga yozib, **bosh operator o'zi qayta qo'ng'iroq qilsinmi**?
*Hozircha:* faqat qayta qo'ng'iroq (jonli ulash tayyor, lekin sinalguncha o'chiq).
Javob:

**O2 (B).** Ish vaqtidan tashqarida kelgan buyurtmani ertalab kim tasdiqlaydi va mijozga qo'ng'iroq qiladimi?
Javob:

**O3 (B).** Shikoyat (suv sifati, kuryer) kelganda kim javob beradi va qancha vaqtda (masalan 1 soat)? Bot shu muddatni aytsinmi?
Javob:

## L. Lidlar va xabarlar

**L1 (A).** Chiquvchi qo'ng'iroq: sayt va Instagram'dagi arizalar hozir qayerga tushadi (sayt formasi e-mail'gami, Telegram'gami, Instagram Direct'gami, Linko'gami)? Biz ularni avtomatik olishimiz uchun: sayt formasi bizning `/api/lid` manzilimizga yuborilishi mumkin (dasturchingizga namunasini beramiz), qolganlari dashboard'ga qo'lda yoki CSV bilan qo'shiladi.
Javob:

**L2 (B).** @Biolife24_bot nima qiladi (mijozlar buyurtma beradimi)? Undan lidlar olsak bo'ladimi?
Javob:

**L3 (A).** Telegram guruh `@biolife24_Support`: bu guruhmi (kanal emas)? Bizning xabar botimizni (masalan @biolife24_ai_bot) guruhga qo'shib, xabar yozishga ruxsat berasizmi? Guruhda kimlar bor (shaxsiy ma'lumot — mijoz raqami va manzili — guruhga tushadi)?
Javob:

**L4 (B).** Chiquvchi qo'ng'iroq soatlari: 09:00-17:00 har kuni to'g'rimi? Bitta lidga necha marta urinish (hozir 3 marta, 1 soat oraliq)?
Javob:

## K. Katalog va tizimlar

**K1 (C).** "Linko" dasturi: API bormi (narx va buyurtma)? Buyurtmalarni Linko'ga ham yozish kerakmi yoki faqat Telegram guruh yetarlimi?
Javob:

**K2 (C).** Doimiy mijozlar bazasi bormi (raqam → manzil)? Bo'lsa, bot qo'ng'iroq qilgan mijozning manzilini oldindan bilib "shu manzilgami?" deb so'raydi (hozir faqat biz orqali berilgan oldingi buyurtmadan).
Javob:

## D. Dashboard va ishga tushirish

**D1 (B).** Dashboard'ga kimlar kiradi (menejer va operatorlar)? Nechta login kerak?
Javob:

**D2 (B).** Ishga tushirish sanasi (anketada bo'sh)? Avval faqat 3 ta test raqamdan sinaymiz, keyin hammaga.
Javob:

**D3 (C).** Hayit kunlarining aniq sanalari (har yil): Ramazon va Qurbon hayitining birinchi kunimi ikkalasi ham?
Javob:

**D4 (C).** Anketaga yuklangan rasm (`photo_2026-09-04_16-22-08.jpg`): bu narxnoma yoki reklama bo'lsa, botga kerakli ma'lumot bormi?
Javob:
