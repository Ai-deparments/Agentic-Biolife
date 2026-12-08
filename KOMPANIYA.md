# BIOLIFE 24: kompaniya profili (AI operator uchun)

> **Maqsad:** AI operator biladigan va aytadigan hamma fakt bir joyda. Bot faqat shu fayldagi (kodda: `sunop/business.py`, `kompaniya/mahsulotlar.json`) va tool natijasidagi narsani aytadi; bu yerda yo'q narsani o'ylab topmaydi.
> **Holat:** 2026-10-21, qoralama. **Manba:** kompaniya to'ldirgan anketa (`anketa…/f/<yashirilgan>`, yuborilgan 2026-10-21 13:11, oxirgi tahrir 17:17, 66/72 maydon). `[?]` = egasidan tasdiq kerak ([SAVOLLAR.md](SAVOLLAR.md)); tasdiqlanmagan joyda bot xavfsiz javob beradi.
> **Maxfiylik:** SIP parol anketa serverida maxfiy maydonda (`secrets_set: sip_password`), bu yerda va git'da yo'q. Faqat serverdagi `.env` ga yoziladi.

## 1. Kompaniya

| | |
|---|---|
| Savdo belgisi | **Biolife 24** (salomda: "Biolife kompaniyasi") |
| Yuridik nomi | **"DANDY FOOD" MChJ** |
| Faoliyati | ichimlik suvini uylarga va ofislarga yetkazib berish |
| Bozorda | **24 yil** (2002 yildan) |
| Afzalliklari (egasining so'zi) | 1) sifat yuqori; 2) o'z vaqtida: **24 soat ichida** yetkazamiz; 3) Toshkent shahri bo'yicha **bepul** yetkazish; kuryerlar kerakli qavatga olib chiqib berishadi; suv kerakli minerallarga boy |
| Sifat | har bir mahsulotda **sifat sertifikati** bor; firma davlat ro'yxatidan o'tgan; mahsulot sifatiga javob beramiz |
| Aloqa (kompaniya tomonidan) | Aziz, IT mutaxassis (SIP bo'yicha ham u); telefon va Telegram — `manba/anketa_2026-10-21.json` da (git'ga kirmaydi) |
| Kompaniya Telegram boti | @Biolife24_bot `[?]` nima uchun ishlatiladi (SAVOLLAR L2) |
| Katalog qayerda | "Linko" dasturida (onlayn) `[?]` API bormi (SAVOLLAR K1) |

Sayt va Instagram manzili anketada berilmagan `[?]`.

## 2. Mahsulotlar va narxlar

Narx aniq aytiladi (anketa: "Ha, aniq narxni aytsin"). Kodda: [kompaniya/mahsulotlar.json](kompaniya/mahsulotlar.json).

| Kod | Mahsulot | Narx | Birlik | Eng kam buyurtma |
|---|---|---|---|---|
| `s189` | Biolife suvi, 18,9 litr | **22 000 so'm** | dona | **2 ta** |
| `s10` | Biolife suvi, 10 litr | **13 000 so'm** | dona | **5 ta** |
| `s5` | Biolife suvi, 5 litr | **8 000 so'm** | dona | **10 ta** |
| `zamzam` | Zam-zam suvi, 0,33 litr | **25 000 so'm** | blok `[?]` (blokda nechta shisha) | **6 blok** |

- 18,9 litrlik idish (tara, baklashka) narxga kiradimi, bo'sh idish almashtiriladimi, yangi mijoz uchun idish narxi: **anketada yo'q** `[?]` (SAVOLLAR M1, eng muhim savol). Tasdiqlanguncha bot "Idish bo'yicha aniq ma'lumotni operatorimiz aytadi" deydi va buyurtma izohiga yozadi.
- Eng kam buyurtma har mahsulotga alohidami yoki jami buyurtmagami `[?]` (M3). Tasdiqlanguncha: har mahsulotga alohida (anketadagidek).
- Ombordagi qoldiq **hech qachon aytilmaydi** (anketa: "aytilmasin: ombordagi qoldiqlar").
- Muddatli to'lov (bo'lib to'lash) **yo'q**: "faqat naqd yoki pul o'tkazish orqali".

## 3. Aksiyalar (bonus)

| Shart | Bonus |
|---|---|
| 5 ta 18,9 litrlik | 1 blok Zam-zam (0,33 l) |
| 10 ta 10 litrlik | 1 blok Zam-zam |
| 12 ta 5 litrlik | 1 blok Zam-zam |
| 2 blok Zam-zam ("2+1") | 1 blok Zam-zam |

- `[?]` (M4) Bonus karralimi: 10 ta 18,9 litr uchun 1 blokmi yoki 2 blok? Tasdiqlanguncha bot **bitta** blok deydi (kam va'da qilish xavfsizroq); guruhdagi xabarda avtomatik hisob ko'rsatiladi, operator tasdiqlaydi. `.env` da `BONUS_KARRALI=1` qilinsa, har to'liq shart uchun bonus hisoblanadi.
- `[?]` (M2) Zam-zam'da eng kam buyurtma 6 blok, lekin "2+1" aksiyasi 2 blokdan boshlanadi: bu ikkisi bir-biriga zid.

## 4. Manzil va ish vaqti

| | |
|---|---|
| Manzil | **Toshkent shahri, Bektemir tumani, Husayn Boyqaro ko'chasi, 92-uy** |
| Mo'ljal | Bektemir tuman soliq inspeksiyasi ("nalogoviy") yonida |
| Telefon (reklamadagi) | **55 500 25 55** |
| Ish vaqti | **har kuni 08:00-17:00** (dushanbadan yakshanbagacha) |
| Dam olish | **Hayitning birinchi kuni** va **1-yanvar** `[?]` (ikkala hayitmi; aniq sanalar har yil `.env` dagi `DAM_OLISH_KUNLARI` ga yoziladi) |
| Bot | **doim javob beradi**; ish vaqtidan tashqarida buyurtma va arizani yozadi, ertalab menejer qo'ng'iroq qiladi |

Xaritadagi nuqta (lokatsiya havolasi) anketada bo'sh `[?]`. Omborga kelib o'zi olib ketish mumkinmi, anketada aniq emas `[?]` (Y4); skriptda "do'konga kelib ko'raman → manzil" bor, shuning uchun bot manzil va ish vaqtini aytadi.

## 5. Yetkazib berish va to'lov

| | |
|---|---|
| Hudud | **faqat Toshkent shahri** `[?]` (viloyatning yaqin tumanlari?) |
| Narxi | **bepul** (Toshkent shahri bo'yicha) |
| Muddat | buyurtma berilgan vaqtdan **24 soat ichida** |
| Qavat | kuryerlar kerakli qavatga olib chiqib berishadi |
| Kuryer | borishdan oldin qo'ng'iroq qiladi (skriptdan) `[?]` |
| To'lov | **naqd**, **Click**, **Payme**, **Uzum**, **bank o'tkazmasi (perechisleniye)** |
| Bo'lib to'lash | yo'q |
| Qaytarish yoki almashtirish | **24 soatdan 48 soatgacha** `[?]` (shartlari: plomba, sifat muammosi) |

## 6. AI operator (persona)

| | |
|---|---|
| Ism | **Madina**, ayol |
| Til | **o'zbekcha** (anketada faqat o'zbekcha). Mijoz faqat ruscha gapirsa, bot qisqa, sodda ruscha javob beradi, mijozni yo'qotmaydi `[?]` (P2; `.env` da `TILLAR=uz,ru` qilinsa ruscha to'liq) |
| Ohang | samimiy va do'stona, rasmiy va hurmat bilan, xotirjam |
| Murojaat | rasmiy: "hurmatli mijoz", doim "siz"; jinsni taxmin qilmaydi (aka/opa yo'q) |
| AI ekanini | **faqat mijoz so'rasa** aytadi; hech qachon "odamman" demaydi |
| Aytilmasin | ombordagi qoldiqlar; ichki ma'lumotlar |
| Talaffuz | "BIOLIFE" ovozda **"Biolayf"** deb o'qiladi `[?]` (P1: TTS'ni tinglab tasdiqlash) |
| Ovoz | VoiceLab **Gulnoza** (sinalgan ayol ovozi); ism Madina `[?]` (P3) |

**Salom (kiruvchi, anketadan):** "Assalomu alaykum, Biolife kompaniyasi, ismim Madina. Sizga qanday yordam bera olaman?"

**Xayrlashuv (anketadan):** "Qo'ng'irog'ingiz uchun rahmat! Biolife'ni tanlaganingiz uchun minnatdormiz. Sog' bo'ling, kuningiz xayrli o'tsin!"

**Chiquvchi qo'ng'iroq boshi (skriptdan; ismsiz, chunki keshdan chalinadi):** "Assalomu alaykum! Men Biolife kompaniyasidan Madina bo'laman. Biolife suviga qiziqish bildirgan ekansiz, shu bo'yicha qo'ng'iroq qilyapman. Hozir ikki daqiqa gaplashsak bo'ladimi?"

## 7. Qo'ng'iroq maqsadi va yo'nalishlar

- **Kiruvchi:** mijoz o'zi qo'ng'iroq qiladi: ma'lumot (narx, manzil, yetkazish, aksiya) va **buyurtma qabul qilish**.
- **Chiquvchi:** sayt yoki Instagram'dagi arizalarga bot qo'ng'iroq qiladi `[?]` (L1: arizalar qayerdan olinadi).
- **Buyurtmada albatta so'raladi (anketa):** buyurtma beradigan **telefon raqami** va yetkazish **manzili**. Qo'shimcha: nima va nechta, mo'ljal, qavat, qulay vaqt, to'lov turi, ism.
- **Buyurtma va arizalar qayerga:** **faqat Telegram guruhga** (`@biolife24_Support` `[?]` guruhmi, bizning bot qo'shiladimi: L3) va bizning dashboard (menejer va operatorlar ko'radi).
- **Noodatiy savollar:** bosh operatorga o'tkaziladi (anketa: "transfer: noodatiy savollar bo'lganida", "callback: bosh operatorga") `[?]` (O1: bosh operatorning raqami va ish vaqti; jonli ulashmi yoki qayta qo'ng'iroqmi).
- **Qo'ng'iroqlar yoziladi:** ha (anketa) `[?]` (necha kun saqlansin, mijozga aytilsinmi: P4).

## 8. Telefoniya (SIP)

| | |
|---|---|
| Provayder | **Uztelecom (utel)** |
| SIP server | `utc367.utel.uz` |
| Ulanish | registratsiya (login va parol bilan); transportni kompaniya bilmaydi, shuning uchun UDP 5060 (Adamari'da utel bilan shunday ishlaydi) `[?]` |
| SIP login, auth user, CallerID | `manba/anketa_2026-10-21.json` da (git'ga kirmaydi); serverda faqat `.env` ga |
| Auth user (anketada) | e-mail ko'rinishida: ehtimol utel shaxsiy kabineti logini, SIP auth emas `[?]` (T2) |
| Kanallar | **3** |
| Reklamadagi raqam | **55 500 25 55**, SIP login va CallerID raqami bilan **bir xil emas** `[?]` (T1: reklama raqamiga kelgan qo'ng'iroq SIP liniyaga yo'naltirilganmi) |
| Boshqa joyda ro'yxatdanmi | **Ha**: bitta akkaunt ikki joyda ro'yxatdan o'tsa qo'ng'iroqlar bo'linib ketadi `[?]` (T3, MUHIM) |
| Test raqamlar | 3 ta (anketada; `.env` dagi `SINOV_RAQAMLARI`) |

## 9. E'tirozlar (anketadan; botda ma'nosi saqlanadi)

| E'tiroz | Javob |
|---|---|
| Qimmat ekan / boshqa joyda arzonroq | Suvimiz kerakli minerallarga boy, yetkazish bepul va kuryerlarimiz kerakli qavatga olib chiqib berishadi. |
| O'ylab ko'raman / maslahatlashay | Tushundim, qo'ng'irog'ingiz uchun tashakkur. Qo'ng'irog'ingizni kutamiz. |
| Sifatiga ishonmayman | Firmamiz bozorda yigirma to'rt yildan beri ishlaydi, sertifikatimiz bor, davlat ro'yxatidan o'tgan; mahsulot sifatiga javob beramiz. |
| Menga kerak emas | Tushunarli, qimmatli vaqtingizni ajratganingiz uchun rahmat; qo'ng'irog'ingizni kutib qolamiz. |
| Hozir pulim yo'q | anketada bo'sh, bot: "Hech qisi yo'q, qulay paytda qo'ng'iroq qiling, buyurtmangizni yigirma to'rt soat ichida yetkazamiz." `[?]` |
| Hozir vaqtim yo'q (chiquvchi) | anketada bo'sh, skriptdan: "Tushundim, ko'p vaqtingizni olmayman. Qachon qo'ng'iroq qilsam qulay?" va qayta qo'ng'iroq yoziladi |

## 10. Dashboard va xabarlar

- **Telegram guruhga (darhol):** har buyurtma (ism, telefon, manzil, mo'ljal, qavat, mahsulotlar, jami, bonus, to'lov, qulay vaqt, ish vaqtidan tashqaridami), har shikoyat, har qayta qo'ng'iroq yoki bosh operator so'rovi, qaytarish so'rovi.
- **Dashboard (menejer va operatorlar):** buyurtmalar (holat: yangi → tasdiqlandi → yetkazildi yoki bekor), murojaatlar, qo'ng'iroqlar (matn, yozuv), lidlar (chiquvchi qo'ng'iroq navbati).
