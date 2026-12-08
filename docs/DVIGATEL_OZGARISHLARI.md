# Dvigatel o'zgarishlari (Biolife va Kumush Nur ilgaklari)

> **Biolife (2026-10-21):** dvigatel Kumush Nur'dan (`D:\kumush_nur` @ a63c761) o'zgarishsiz olindi; Biolife uchun faqat quyidagi §0 dagi uchta kichik ilgak qo'shildi (`# BIOLIFE:` izohi bilan, `getattr` uslubida — kompaniya moduli nomni bermasa dvigatel avvalgidek ishlaydi). Kumush'ning `# KUMUSH:` ilgaklari (§1-§3) saqlangan: ROP ilgaklari Biolife'da `personas.ROP` / `prompts.build_rop_prompt` / `business.rop_greeting` yo'qligi uchun o'z-o'zidan ishlamaydi; L1 (`NUDGE_NOTE`), L2 (`HANDOFF_TOOLS` — endi `operator_ulash`), L3, C2, C3, C8, C9, C11, C13, C14, T1 Biolife'da ham ishlatiladi.

## 0. BIOLIFE ilgaklari

| # | Joy | Nima | Nega | Kumush/Sun'ga qaytarish |
|---|---|---|---|---|
| B1 | `sunop/vl_call.py` `_finish()`: o'tkazish iborasi eshitilmay javob bekor bo'lgan shoxobcha | `tools.handoff_bekor(ctx)` (bo'lsa) chaqiriladi | bosh operatorga jonli ulashda (`operator_ulash`) tool `.next` faylini yozadi va `end_requested` qo'yadi; mijoz gapni davom ettirib ibora aytilmasa — fayl o'chishi va go'shak so'rovi qaytishi kerak, aks holda mijoz hech narsa eshitmay boshqa raqamga ulanib ketardi (QURILISH_REJASI §6.5) | o'zgarishsiz: Kumush/Sun tools.py da `handoff_bekor` yo'q — hech narsa |
| B2 | `sunop/vl_call.py` `private_text()` + `_fixed_greetings()` | kompaniyaning kiruvchi salomlari (hamma persona va til, jumlalari bilan) PII hisoblanmaydi — keshga yoziladi | anketadagi salom "…ismim Madina…" — `_NAME_RE` ("ismim", "меня зовут") uni mijoz ismi deb keshdan chiqarardi: har qo'ng'iroqda salom jonli sintez bo'lardi (POYDEVOR oltin qoida 5) va `startup_check` "zarur iboralar keshga yozilmadi" deb qutqaruv rejimiga o'tardi (`test_vl.test_startup_rescue_mode` ushladi) | o'zgarishsiz: Kumush/Sun salomida "ismim" yo'q — natija bir xil |
| B4 | `sunop/vl_llm.py`: `LOG_YASHIRIN`, `_args_log()` (`tools.LOG_YASHIRIN`) | `buyurtma_saqla`, `murojaat_saqla`, `operator_ulash` argumentlari journal'ga faqat kalit nomlari bilan yoziladi | manzil, telefon va shikoyat matni journal'ga tushmasin (to'liq qiymat — `biolife.db` da; tekshiruv topilmasi) | o'zgarishsiz: tools'da nom yo'q — avvalgidek 160 belgi |
| B5 | `sunop/vl_call.py` `run()` boshi | qo'ng'iroq boshlandi qatorida raqamning oxirgi 4 xonasi yashiriladi | journal'da to'liq raqam bo'lmasin (to'liq — jurnal bazasida) | Sun/Kumush uchun ham foydali |
| B6 | `sunop/dialer.py` `place()`: call-file `0o664` (avval `0o644`) | Asterisk (`asterisk` foydalanuvchisi) call-file'ga `StartRetry:`/`Status:` yozadi — yoza olmasa dialer 15 s da faylni o'chirib, jiringlayotgan qo'ng'iroqni "xato" deb belgilardi | deploy `tmp_biolife` ga `u:asterisk:rw` default ACL beradi (W3 topilmasi) | Sun dialerida ham xuddi shu muammo (VPS'da hech sinalmagan) |
| B3 | `sunop/dialer.py`: `CALL_CONTEXT`, `CALL_PREFIX` (`config.DIALER_CONTEXT`, `config.DIALER_PREFIKS`) | call-file `Context:` va fayl nomi prefiksi sozlanadi (Biolife: `biolife-chiquvchi`, `biolife_`) | umumiy serverda `/var/spool/asterisk/outgoing` bitta: Sun dialeri `sun_*.call` ni o'ziniki deb kutardi va Biolife qo'ng'iroqlari Sun'ning `sun-chiquvchi` kontekstiga (Sun boti) tushardi | o'zgarishsiz: config'da nom yo'q — `sun-chiquvchi` / `sun_` |

Boshqa dvigatelga tegishli o'zgarishlar: `sunop/business.py` da `COMPANY` endi og'zaki brend ("Biolayf") — dvigatel uni faqat ovozda (`xotira.RESUME_GREETING`) va bannerda ishlatadi. `sunop/config.py` dagi Kumush kalitlari (katalog, OX, B2B, PostgreSQL) olib tashlandi; dvigatel o'qiydigan `VL_TTS_VOICE_ROP`, `ROP_PAUZA_SECS`, `ROP_ISMI*` qoldirildi.

**Ochiq (dvigatel):** `xotira.known_line` (uzilgan qo'ng'iroq tiklanganda LLM'ga "ma'lum ma'lumot" qatori) Sun kalitlarini (viloyat, kVt) o'qiydi — Biolife'da bo'sh qatordir; buyurtma holatini ham tiklash kerak bo'lsa `ctx.buyurtma` ni xotiraga yozish ilgagi kerak. `xotira.RESUME_GREETING_RU` ruscha matn ichida lotincha "Biolayf" aytadi.

---

> **Maqsad (Kumush qismi):** Sun-Hightech dvigateliga (`sunop` @ 23a8000) Kumush Nur uchun qo'shilgan har bir kichik ilgakni (hook) bir joyda yozish: qaysi fayl, qaysi funksiya, nima uchun va Sun'ga qanday qaytariladi.
> **Qoida (QURILISH_REJASI.md §0.1):** dvigatel fayllari Sun bilan bir xil qoladi; ilgak minimal, kodda `# KUMUSH:` izohi bilan belgilangan. Hamma ilgak `getattr(..., default)` bilan yozilgan: kompaniya moduli (business / tools / prompts / personas) bu nomni bermasa, dvigatel Sun'dagidek ishlaydi. Shuning uchun ilgaklarni Sun'ga **o'zgartirmasdan** ko'chirish mumkin: Sun'ning business.py / tools.py da yangi nomlar yo'q, demak xatti-harakat o'zgarmaydi.
> **Holat:** 2026-10-16 (W1 bot; integratsiya: C13, §3a, §5 e2e; tekshiruv tuzatishlari: G1, C4-C7, C11, C14 — [TEKSHIRUV_NATIJALARI.md](TEKSHIRUV_NATIJALARI.md)).

## 1. `sunop/vl_llm.py`

| # | Joy | Nima | Nega | Sun'ga qaytarish |
|---|---|---|---|---|
| L1 | modul boshi: `NUDGE_NOTE = getattr(_tools, "NUDGE_NOTE", NUDGE_NOTE)` | "tool'siz va'da" eslatmasi kompaniya tool'lari nomi bilan | Sun matnida `hisobla / lid_saqla` bor — Kumush'da bunday tool yo'q, model yo'q tool'ni chaqirib, "Unknown tool" olardi | o'zgarishsiz ko'chiriladi; Sun tools.py da `NUDGE_NOTE` yo'q — eski matn qoladi |
| L2 | `HANDOFF_TOOLS`, `_handoff_text()`, `VoiceLabLLM.stream()` tool raundidan keyin | o'tkazish tool'i (`rop_ulash`) natijasida `"handoff"` bo'lsa — LLM'ning keyingi raundi **yo'q**: tayyor ibora (`tools.HANDOFF_TOOLS[nom][til]`) shu turnning oxirgi gapi bo'lib aytiladi va tarixga yoziladi | o'tkazish iborasi so'zma-so'z va keshdan bo'lishi kerak (§5: "Hozir sizni savdo bo'limimiz rahbariga ulayman"); LLM raundi ~1 s va matnni o'zgartirib yuborishi mumkin | umumiy "transfer" mexanizmi: Sun tools.py da `HANDOFF_TOOLS` yo'q — `{}`, kod ishlamaydi |
| L3 | `VoiceLabLLM._run_tool()`: `self.ctx.lang = self.lang` | tool har chaqiruvda suhbat tilini biladi | narx va nomlar tool'da **so'z bilan** tayyorlanadi — ruscha suhbatda ruscha so'zlar kerak ("двенадцать тысяч сумов") | zararsiz: Sun ToolContext'iga atribut qo'shiladi, Sun tool'lari o'qimaydi |

## 1a. `sunop/guards.py`

| # | Joy | Nima | Nega | Sun'ga qaytarish |
|---|---|---|---|---|
| G1 | `_UNIT_AFTER`: `so'm\w*\|сум\w*\|som\w*` (oldin `so'm\|сум\|сумов\|som`) | raqam-so'zlar qatoridan keyin so'm/сум qo'shimcha bilan kelsa ham ("сума", "so'mdan", "so'mga") — narx, telefon raqami emas | ruscha narx 2-4 bilan tugasa `narx_spoken` "сума" deydi; 7+ so'zli narx ("триста сорок пять тысяч шестьсот семьдесят два сума") raqam guard'ida BLOKLANIB, "Точный номер я сейчас назвать не могу" bilan almashardi, javobning qolgani tashlanardi. Bu **Sun xatosi ham** (Sun'ning ruscha narxlari) | o'zgarishsiz ko'chiriladi (Sun uchun ham tuzatish); `private_text` (kesh) ham shu qatordan foydalanadi — narx PII emas |

## 2. `sunop/vl_call.py`

| # | Joy | Nima | Nega | Sun'ga qaytarish |
|---|---|---|---|---|
| C1 | import: `personas as _personas, prompts as _prompts, tools as _tools`; `config.ROP_PAUZA_SECS, VL_TTS_VOICE_ROP` | ilgaklar uchun modullar | — | Sun config.py ga ikkita kalit qo'shiladi (standart qiymat bilan) |
| C2 | `greeting_text(persona, lang="uz")` va `run()` dagi chaqiruv | salom suhbat tilida: shu raqamning oxirgi tili ruscha bo'lsa (`jurnal.last_lang`) — ruscha salom | Kumush'da salom uz va ru (§P1); dvigatel tilni allaqachon oxirgi qo'ng'iroqdan oladi, salom esa doim o'zbekcha edi | `business.greeting_in` `lang` qabul qilmasa (Sun) — `TypeError` ushlanadi, o'zbekcha salom |
| C3 | `essential_phrases()` | ruscha/inglizcha salom va `business.ROP_TRANSFER_TEXTS` ham keshga | salom va o'tkazish iborasi hech qachon jonli sintez bo'lmasin (POYDEVOR: "no live synthesis at call start") | Sun'da `ROP_TRANSFER_TEXTS` yo'q — qo'shimcha keshlanmaydi; ru/en salom Sun'da o'zbekchaga teng — takror yozilmaydi (dedup) |
| C4 | `class _RopVoice(VoiceLabTTS)` (`MEMO = "voicelab_ovozlar_rop.json"`), `class _RopCache(TTSCache)` (`keep_phrases()` = `rop_phrases()`), `TTSCache.keep_phrases()` (`enforce_limit` shu ro'yxatni saqlaydi), `VoiceLabStack.__init__/start/close`: `voice_rop`, `tts_rop` — **faqat `personas.ROP` bo'lsa**, aks holda `None` | ROP uchun ikkinchi TTS (ovoz `VL_TTS_VOICE_ROP`, standart Lola, pool 1) va o'z keshi **alohida papkada** (`VL_CACHE_DIR/rop`); ishga tushmasa — ogohlantirish, ROP operator ovozida gapiradi | §5: persona almashganda ovoz ham almashadi. Alohida MEMO fayl — aks holda ROP ovozi asosiy ovozning ID xotirasini bosardi. Alohida papka va o'z saqlanadiganlari — aks holda ROP keshining tozalashi (300 MB) operator ovozining qutqaruv/xayrlashuv fayllarini (ROP kalitlari bilan "keep" hisoblab) o'chirib, VoiceLab o'lganda qutqaruv rejimi (`rescue_cached`) ishlamay qolardi | Sun'ga o'zgarishsiz: Sun personas.py da `ROP` yo'q — ROP ovozi umuman yaratilmaydi (katalog so'rovi, WS, pool ulanishi yo'q, ishga tushish Sun'dagidek); `keep_phrases` Sun'da = `essential_phrases()` (`rop_phrases()` bo'sh) |
| C5 | `VoiceLabCall.__init__`: `rop`, `rop_started`, `rop_persona`; `_tts()`; `_speaker()` va `_finish()` dagi `self._tts()` | joriy ovoz: ROP'ga o'tilgan bo'lsa — ROP keshi, **ROP ovozi o'lik bo'lsa (`tts.dead`) — operator ovozi** | yangi jumlalar ROP ovozida; ROP ovozi qo'ng'iroq o'rtasida ishlamay qolsa har ROP javobi xato → qutqaruv → go'shak bo'lardi (`stack.healthy` faqat asosiy ovozni ko'radi) | Sun'da `rop` doim False — `stack.tts` (avvalgidek) |
| C6 | `_finish()` boshida: `ctx.handoff` o'rnatilgan, tasdiqlangan LLM javobi tugadi → `_rop_handoff()` fonda (bir marta). **Javob ovozsiz bekor bo'lgan bo'lsa** (`cancelled_by` va `started` bo'sh — mijoz gapni davom ettirdi) — persona almashmaydi, `ctx.handoff = ""` | persona almashishi | `_finish` sinxron tanali — fon vazifa u tugagach ishlaydi: avval o'tkazish iborasi tarixga yoziladi, keyin ROP belgisi. Bekor bo'lgan javob tarixga yozilmaydi — mijoz "ulayman" ni eshitmay yangi ovozni eshitardi; belgi qaytarilgani uchun birlashgan gapga LLM yana `rop_ulash` chaqiradi va ibora aytiladi (`murojaat(rop)` o'sha yozuvni yangilaydi) | Sun ToolContext'ida `handoff` yo'q — `getattr` → "" |
| C7 | `_rop_handoff()` (yangi) | `llm.system` = `prompts.build_rop_prompt(personas.ROP, phone)`, tarixga `[SYSTEM: Mijoz savdo bo'limi rahbariga ulandi.]`; ibora chalinib bo'lgach `ROP_PAUZA_SECS` (1 s) pauza; ochiq `self.utt` (60 ms ovoz ham ochadi) tugashini **cheklangan** kutadi (`VL_END_SILENCE_MS` + 2 s); mijoz javobi boshlanmagan bo'lsa (`active` yo'q, yangi turn yo'q) — `business.rop_greeting(til)` (ROP keshidan); `alert.event("rop_ulandi", {murojaat})` (info, **raqamsiz** — call_id orqali bog'lanadi) | §5 talabi: o'sha qo'ng'iroqda, tarix saqlangan holda, ROP keshdan salomlashadi. Mijoz pauzada gapirsa — salom o'rniga ROP uning gapiga javob beradi; shovqin bo'lsa salom baribir aytiladi (aks holda IDLE_TIMEOUT 10 s gacha jimlik — "no dead air") | Sun'da `build_rop_prompt` / `ROP` / `rop_greeting` yo'q — funksiya hech narsa qilmaydi |
| C8 | `_allowed_numbers()` | `business.PHONES` raqamlari va `business.PHONES_SPOKEN` (ruscha og'zaki shakli) ham ruxsat etilgan | HR raqami (+998 93 529 14 33) ni bot aytishi kerak; raqam guard'i faqat `CONTACTS["telefon"]` ni bilardi va ruscha so'z bilan aytilgan raqamni bloklardi | Sun'da nomlar yo'q — `()` |
| C9 | `_rescue()` va `_settle_promise()` → `_callback_request(sabab)` → `tools.qayta_qongiroq(ctx, sabab, turns)` | qutqaruv yoki tool'siz va'da: "menejer qayta qo'ng'iroq qiladi" — murojaat(savol) fonda (oqimda) yoziladi | Sun'da bu Odoo lidi (`crm.on_save`) edi; Kumush'da Odoo yo'q — va'da dashboard'da ko'rinishi shart (POYDEVOR 4.3.8) | Sun tools.py da `qayta_qongiroq` yo'q — hech narsa (Odoo yo'li avvalgidek) |
| C10 | `metrics()`: `"rop": self.rop` | jurnalda (calls.metrics) qo'ng'iroq ROP'ga o'tganmi | dashboard: "ROP'ga o'tkazilganlar" (KOMPANIYA §10) | zararsiz (Sun'da doim false) |
| C11 | `prepare()` boshida `tools.startup()`; oxirida ROP salomlari `tts_rop.warm(rop_phrases())` va zaxira sifatida `stack.tts.warm(rop_phrases())` | katalog snapshot'i RAM'ga va fayl kuzatuvchisi (katalog_snapshot.KatalogStore); ROP salomi ROP ovozida va operator ovozida (C5 zaxirasi) keshga | qo'ng'iroq paytida bazaga so'rov yo'q (§0.3); salom jonli emas, ROP ovozi o'lganda ham | Sun'da `startup` / `rop_greeting` / `tts_rop` yo'q — o'tkaziladi |
| C12 | `serve()` banneri | `business.COMPANY.upper()` | "SUN-HIGHTECH" deb chiqmasin | Sun'da natija bir xil |
| C14 | `WRAP_UP_PROMPT = getattr(_tools, "WRAP_UP_PROMPT", WRAP_UP_PROMPT)` (modul boshi) | suhbat oxiridagi eslatma (`VL_MAX_CALL_SECS - 75 s`) kompaniya tool'i nomi bilan (Kumush: `murojaat_saqla (turi savol)`) | Sun matnida `lid_saqla` — Kumush'da yo'q; model oxirgi daqiqada "Unknown tool" olardi (L1 bilan bir xil muammo) | Sun tools.py da `WRAP_UP_PROMPT` yo'q — eski matn qoladi |
| C13 | `serve()` to'xtatishda (tahlil drenajidan keyin, `stack.close` dan oldin) | `await tools.shutdown(t)`: fondagi B2B Telegram xabarlari va fon murojaat yozuvlari tugashini kutadi (`murojaat.drain`), katalog kuzatuvchisini to'xtatadi (`KatalogStore.stop`) | POYDEVOR 3.7 drenaj: restart paytida menejerga ketayotgan perechisleniye xabari yo'qolmasin; vaqt `DRAIN_TOTAL_SECS` byudjetidan (3-20 s) | Sun tools.py da `shutdown` yo'q — o'tkaziladi |

## 3. `sunop/tahlil.py` (dvigatel ro'yxatida emas, lekin kompaniya matni bor edi)

| # | Joy | Nima | Nega | Sun'ga qaytarish |
|---|---|---|---|---|
| T1 | `PROMPT`, `SCHEMA` dan keyin: `SUN_PROMPT, SUN_SCHEMA = ...`; `PROMPT = getattr(business, "TAHLIL_PROMPT", PROMPT)`, `SCHEMA = getattr(business, "TAHLIL_SCHEMA", SCHEMA)` | qo'ng'iroqdan keyingi tahlil matni va sxemasi `business.py` dan (Kumush: mavzu, natija, topilmagan mahsulotlar, kayfiyat) | Sun matni "SUN-HIGHTECH (quyosh stansiyalari)" sifat nazoratchisi edi — Kumush qo'ng'iroqlariga noto'g'ri; §0.2: kompaniya matni faqat business/prompts/tools da | Sun business.py da bu nomlar yo'q — eski matn qoladi |

## 3a. `sunop/vl_matn.py` (matnli sinov — dvigatel ro'yxatida emas)

| # | Joy | Nima | Nega | Sun'ga qaytarish |
|---|---|---|---|---|
| M1 | `VLMatnSuhbat._rop_switch()`, `_vl_turn()` oxiri, `ROP_TRIGGER` | `rop_ulash` bajarilgan bo'lsa (o'tkazish iborasi shu javobda aytildi) — telefondagidek (C7): `llm.system` = `prompts.build_rop_prompt(personas.ROP, phone)` + `TEXT_MODE`, tarixga `ROP_TRIGGER`, keyin ROP salomi alohida navbat (`reply()` qaytargan matnda yangi qatordan) | `sun_chat.py` da ROP suhbatini telefonsiz sinash; `tests/test_kumush_e2e.py` shu yo'l bilan ishlaydi | Sun'da `build_rop_prompt` / `ROP` / `rop_greeting` yo'q — hech narsa qilmaydi |

`vl_matn.ROP_TRIGGER` matni `vl_call.ROP_TRIGGER` bilan bir xil (vl_call og'ir — import qilinmaydi); `tests/test_kumush_e2e.py` tekshiradi.

## 4. Kompaniya fayllari interfeysi (dvigatel nimani kutadi)

| Modul | Dvigatel ishlatadigan nomlar (Sun bilan bir xil) | Kumush qo'shimchasi (ilgaklar o'qiydi) |
|---|---|---|
| `business.py` | `COMPANY`, `CONTACTS`, `SEGMENTS`, `TASHKENT_TZ`, `now_tashkent`, `greeting_in(op, ai)`, `greeting_out`, `GOODBYE*`, `is_goodbye` | `greeting_in(..., lang)`, `PHONES`, `PHONES_SPOKEN`, `ROP_TRANSFER_TEXTS`, `rop_greeting(lang)`, `TAHLIL_PROMPT`, `TAHLIL_SCHEMA`, `NEXT_STEPS` |
| `tools.py` | `TOOLS`, `ToolContext` (call_id, direction, phone, lead_id, end_requested, lead, calc, saves, quote), `handle_tool_call`, `NEXT_STEPS`, `clean_lead` | `ToolContext.lang/handoff/murojaatlar`, `HANDOFF_TOOLS`, `NUDGE_NOTE`, `WRAP_UP_PROMPT`, `startup()`, `shutdown()`, `qayta_qongiroq()` |
| `prompts.py` | `build_prompt`, `static_prefix`, `call_context`, `CONTEXT_MARK` | `build_rop_prompt`, `ROP_MARK` |
| `personas.py` | `Persona`, `ALL`, `next_persona`, `parse`, `Rotator` | `ROP` |

`ctx.saves` — muvaffaqiyatli murojaat yozuvlari soni: dvigatelning "tool'siz va'da" tekshiruvi (`_settle_promise`) shuni ishlatadi. `ctx.lead["keyingi_qadam"]` — `qayta_qongiroq` / `menejer_boglanadi` / `rop` ...: jurnal `lead_data` va tahlil.

## 5. Sinovlar

- Dvigatel sinovlari o'zgarmagan mantiq bilan o'tadi: `test_vl` (20), `test_live`, `test_matn`, `test_asterisk`, `test_health`, `test_dialer`, `test_tarmoq`, `test_sozlash`, `test_odoo`, `test_crm_live`.
- Sun mazmuniga bog'liq qatorlar moslandi (dvigatel tekshiruvlari saqlangan): `test_vl`/`test_live`/`test_matn` da `hisobla` → `mahsulot_qidir` (sinov katalogi), `lid_saqla` → `murojaat_saqla`; `test_crm_live` — Odoo sinovlari Sun tahlil sxemasi bilan (`tahlil.SUN_SCHEMA`), КП narxi `LiveCRM.quote` orqali to'g'ridan-to'g'ri; `test_matn.test_avto_sinov_notogri_raqam` — `sun_avto_sinov.py` runner mexanikasi (Sun ssenariysining "✅" hukmi emas).
- Sun'ga xos `test_hisob.py`, `test_tools.py`, `test_prompt.py` o'chirildi; o'rniga `test_kumush_tools.py`, `test_kumush_prompt.py` (umumiy tekshiruvlar — statik prefiks, filler yo'q, so'rov hajmi, og'zaki raqamlar — ko'chirildi).
- ROP ilgaklari: `tests/test_kumush_rop.py` — soxta VoiceLab'da haqiqiy vaqtli qo'ng'iroq (o'tkazish iborasi operator ovozida, ROP salomi va javobi Lola ovozida, tarix saqlangan, LLM'ning qo'shimcha raundi yo'q, `metrics.rop`, `murojaat(rop)`); birlik sinovlari: pauzadagi shovqindan keyin ham salom (C7), ovozsiz bekor bo'lgan o'tkazishda persona almashmaydi (C6), ROP keshi alohida papkada va tozalashi asosiy fayllarga tegmaydi (C4).
- G1: `tests/test_kumush_tools.test_narx_guard_ruscha_va_qoshimcha`; C14: `test_kumush_tools.test_yakunlash_eslatmasi_kumush_tooli`, `test_kumush_prompt.test_sun_matnlari_yoq`.
- `tests/__main__.py`: `tests/test_*.py` modullari avtomatik topiladi (ishchilar ro'yxatni tahrirlamaydi), Kumush sozlamalari sinov papkasiga.
- Integratsiya: `tests/test_kumush_e2e.py` — butun zanjir bitta sinovda: OX Excel → `sync_ox` → snapshot → qo'lda tarkib (specs) → bot (`tools.startup`, W2 `KatalogStore` fonda yangi snapshot'ni oladi) → matnli suhbat `vl_matn` + `vl_llm` (ssenariyli soxta VoiceLab chat): narx, tugagan mol + o'xshashi, o'lcham yo'q, tarkib, HR, perechisleniye (soxta Telegram serveri), qaytarish (metraj), shikoyat → ROP (M1 va L2: qo'shimcha LLM raundi yo'q, prompt almashadi, tarix saqlanadi), ruscha → jurnal → dashboard (HTTP). `test_kumush_deploy.test_env_namuna_kod_oqiydigan_hamma_kalit` — kod o'qiydigan har sozlama `.env.example` da.

## 6. Ochiq masalalar (dvigatel)

- Uzilgan qo'ng'iroq xotirasi (`xotira.py`) ROP holatini saqlamaydi: ROP bilan gaplashayotganda aloqa uzilsa, qayta qo'ng'iroqda suhbatni operator (Gulnoza) davom ettiradi (tarix bor). Kerak bo'lsa: `_save_memory` ga `rop` belgisi va `_restore` da `_rop_handoff` (C7) chaqiruvi.
- ~~TTS kesh tozalash ROP salomini o'chirishi mumkin~~ — tuzatildi (C4): ROP keshi alohida papkada va o'z saqlanadiganlari bilan; asosiy kesh ham ROP salomini (zaxira) saqlaydi. Ikki kesh har biri `VL_TTS_CACHE_MAX_MB` gacha (jami 2x).
- `sun_avto_sinov.py` (AI-mijoz ssenariylari) Sun ssenariylari bilan qolgan — Kumush ssenariylari (narx, tugagan mol, qaytarish, shikoyat → ROP, HR, perechisleniye) alohida yozilishi kerak.
- ~~`sun_operator.py --tekshir` jonli tekshiruvda Sun gapi ("quyosh paneli")~~ — integratsiyada Kumush gapiga almashtirildi (sement narxi so'raladi; katalog snapshot'idan qidiriladi).
- Matnli sinovda (`vl_matn`) til avtomatik aniqlanmaydi (telefonda vl_call aniqlaydi): ruscha suhbatni sinash uchun `s.llm.lang = "ru"` (e2e sinovida shunday).
