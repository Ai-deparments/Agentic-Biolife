"""
KUMUSH NUR AI operatori: sozlamalar. Hamma qiymat .env orqali o'zgartiriladi (namuna: .env.example).

Dvigatel Sun-Hightech'dan (sunop @ 23a8000: VoiceLab STT/LLM/TTS + Asterisk AudioSocket), biznes qismi Kumush Nur'niki
(QURILISH_REJASI.md §6): faqat KIRUVCHI qo'ng'iroqlar, o'zbek + rus, katalog JSON snapshot'dan (RAM), murojaatlar
SQLite'da (dashboard o'qiydi). Odoo, chiquvchi dialer va jonli CRM standart bo'yicha O'CHIQ.
"""

import json
import os

from dotenv import load_dotenv

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_PATH = os.path.join(BASE_DIR, ".env")
SOZLAMALAR_PATH = os.path.join(BASE_DIR, "sozlamalar.env")
# .env — kalitlar va ulanish (faqat o'zingiz yozasiz). sozlamalar.env — kalitsiz sozlamalar (bosqich, mas'ul, model):
# 1_SOZLASH.bat va Claude yozadi; undagi qiymat .env dagidan ustun. Tizim o'zgaruvchilari ikkalasidan ham ustun.
if os.getenv("SUN_ENV_YUKLAMA", "1") != "0":          # python -m tests — fayllarga bog'liq bo'lmasin
    load_dotenv(SOZLAMALAR_PATH)
    load_dotenv(ENV_PATH)


def _s(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip().strip('"').strip("'")


def _b(name: str, default: str) -> bool:
    return _s(name, default).lower() in ("1", "true", "yes", "ha")


def _i(name: str, default: str) -> int:
    try:
        return int(_s(name, default))
    except ValueError:
        return int(default)


def _f(name: str, default: str) -> float:
    try:
        return float(_s(name, default).replace(",", "."))
    except ValueError:
        return float(default)


def _p(name: str, default: str) -> str:
    """Fayl yo'li: nisbiy berilsa (data/katalog.json) — loyiha papkasiga nisbatan (servis qaysi papkadan ishga
    tushsa ham bir xil fayl)."""
    v = _s(name) or default                      # .env dagi bo'sh qator — standart yo'l
    return v if not v or os.path.isabs(v) else os.path.join(BASE_DIR, v)


def _j(name: str, default: str = "{}") -> dict:
    try:
        v = json.loads(_s(name) or default)
        return v if isinstance(v, dict) else {}
    except json.JSONDecodeError:
        return {}


# ── Gemini ──
GOOGLE_API_KEY = _s("GOOGLE_API_KEY")
LIVE_MODEL = _s("LIVE_MODEL", "gemini-3.8-live")
LIVE_THINKING_BUDGET = _i("LIVE_THINKING_BUDGET", "0")          # -1 = yubormaslik
LIVE_SILENCE_MS = _i("LIVE_SILENCE_MS", "300")                  # Gemini VAD: shuncha jimlik = gap tugadi
LIVE_START_SENSITIVITY = _s("LIVE_START_SENSITIVITY").upper()   # HIGH / LOW / bo'sh (Adamari: LOW sekinlashtiradi)
LIVE_BARGE_IN = _b("LIVE_BARGE_IN", "1")
LIVE_BARGE_IN_MS = _i("LIVE_BARGE_IN_MS", "500")                # SUN-HIGHTECH liniya sinovi: 200 ms da "ha" ham bo'lardi
LIVE_INPUT_RATE = _i("LIVE_INPUT_RATE", "8000")                 # telefon ovozi o'zgartirilmasdan yuboriladi
ANALYSIS_MODEL = _s("ANALYSIS_MODEL", "gemini-3.5-flash-lite")  # qo'ng'iroqdan keyingi tahlil (matn)
CHAT_MODEL = _s("CHAT_MODEL", "gemini-3.5-flash")               # sun_chat.py — telefonsiz matnli sinov
SINOV_DIR = _s("SINOV_DIR", os.path.join(BASE_DIR, "sinov_natijalari"))  # matnli sinov suhbatlari (.md)

# ── VoiceLab (2026-10-13): STT, LLM va TTS — hammasi api.voicelab.uz, realtime (sunop/voicelab.py, sunop/vl_call.py).
# VOICELAB_API_KEY bo'lsa operator VoiceLab'da ishlaydi (OPERATOR=auto), bo'lmasa — avvalgidek Gemini Live.
# Kalit ruxsatlari (voicelab.uz → API keys): LLM — Access, Speech to text — Access, Realtime STT — Access,
# Text to speech — Access, Realtime TTS — Access, Voices — Read. Qiymatlar Adamari Aisha operatorida sinalgan.
VOICELAB_API_KEY = _s("VOICELAB_API_KEY")
VOICELAB_BASE_URL = _s("VOICELAB_BASE_URL", "https://api.voicelab.uz").rstrip("/")
OPERATOR = _s("OPERATOR", "auto").lower()                       # auto | voicelab | gemini
OPERATOR = OPERATOR if OPERATOR in ("voicelab", "gemini") else ("voicelab" if VOICELAB_API_KEY else "gemini")
VL_LANGUAGE = _s("VL_LANGUAGE", "uz").lower()
VL_LLM_MODEL = _s("VL_LLM_MODEL", "aisha-comet")               # eng tez (birinchi so'z ~164 ms, Adamari o'lchovi)
VL_LLM_MODEL_FALLBACK = _s("VL_LLM_MODEL_FALLBACK", "aisha-comet")
VL_LLM_THINKING = _i("VL_LLM_THINKING", "0")                    # 0 — thinking:false (fikrlash o'chiq, tezroq)
VL_LLM_REASONING = _s("VL_LLM_REASONING").lower()               # thinking:false | effort:none | effort:minimal ...
VL_LLM_TTFT_MAX_MS = _f("VL_LLM_TTFT_MAX_MS", "1000")
VL_LLM_TEMPERATURE = _f("VL_LLM_TEMPERATURE", "0.4")
VL_LLM_MAX_TOKENS = _i("VL_LLM_MAX_TOKENS", "300")              # javob 1-2 gap
# VoiceLab hujjati (2026-10-13): hisobga bir vaqtda 70 ta generatsiya. Bitta qo'ng'iroq ko'pi bilan 2 tasini oladi
VL_LLM_CONCURRENCY = _i("VL_LLM_CONCURRENCY", "4")
VL_LLM_ON_CANCEL = _s("VL_LLM_ON_CANCEL", "drain").lower()     # bekor qilingan javob oxirigacha o'qiladi
VL_LLM_TIMEOUT_SECS = _f("VL_LLM_TIMEOUT_SECS", "8")            # shuncha javobsiz — uzr
VL_LLM_HTTP_READ_SECS = _f("VL_LLM_HTTP_READ_SECS", "130")
VL_LLM_MAX_INPUT_BYTES = _i("VL_LLM_MAX_INPUT_BYTES", "60000")  # hujjat: xabarlar + tool'lar 64 KiB gacha
VL_LLM_HOLD_SECS = _f("VL_LLM_HOLD_SECS", "1.5")                # birinchi so'z kechiksa "Bir soniya..." (0 — o'chiq)
VL_LLM_RESUME = _b("VL_LLM_RESUME", "1")                        # javob o'rtasida uzilsa — aytilgan joyidan davom
VL_LLM_RESUME_MAX_SECS = _f("VL_LLM_RESUME_MAX_SECS", "12")
VL_ANALYSIS_MODEL = _s("VL_ANALYSIS_MODEL", "aisha-comet")      # qo'ng'iroqdan keyingi tahlil va jonli CRM
VL_KEEPALIVE_SECS = _f("VL_KEEPALIVE_SECS", "20")               # jim tursa ulanish bepul so'rov bilan isitiladi
VL_STT_MODE = _s("VL_STT_MODE", "segments").lower()
VL_STT_TIMEOUT_SECS = _f("VL_STT_TIMEOUT_SECS", "3")
VL_TTS_VOICE_STRICT = bool(_s("VL_TTS_VOICE"))
VL_TTS_VOICE = _s("VL_TTS_VOICE") or "Gulnoza"                 # KUMUSH: operator Gulnoza (nom yoki voice_...)
# KUMUSH: ruscha ham Gulnoza ovozida (Sun'da sinalgan). .env da bo'sh qiymat — ruscha katalogdagi ovoz (Sun'dagidek)
VL_TTS_VOICE_RU = _s("VL_TTS_VOICE_RU", "Gulnoza")
# KUMUSH: ROP (savdo bo'limi rahbari, AI) ovozi — egasi keyin tanlaydi; katalogda yo'q bo'lsa birinchi ovoz (QURILISH §5)
VL_TTS_VOICE_ROP = _s("VL_TTS_VOICE_ROP") or "Lola"
VL_TTS_VOICE_EN = _s("VL_TTS_VOICE_EN")                        # bo'sh — Jane, Maya, Claire Sterling (birinchi topilgani)
VL_TTS_SPEED = _f("VL_TTS_SPEED", "1.0")
VL_SALOM_TEZLIK = min(1.5, max(0.5, _f("VL_SALOM_TEZLIK", "0.85")))   # salom sekinroq va aniq
VL_SALOM_PAUZA_MS = min(1500, max(0, _i("VL_SALOM_PAUZA_MS", "350")))
VL_SALOM_BOSH_MS = min(1000, max(0, _i("VL_SALOM_BOSH_MS", "300")))
VL_TTS_POOL = _i("VL_TTS_POOL", "3")                            # oldindan ochiq TTS ulanishlari
VL_WS_CONNECT_SECS = _f("VL_WS_CONNECT_SECS", "8")
VL_TTS_GAIN_DB = _f("VL_TTS_GAIN_DB", "0")
VL_TTS_TIMEOUT_SECS = _f("VL_TTS_TIMEOUT_SECS", "8")
VL_MEDIA_RETRY_SECS = _f("VL_MEDIA_RETRY_SECS", "90")
VL_CACHE_DIR = _s("VL_CACHE_DIR", os.path.join(BASE_DIR, "tts_cache_voicelab"))   # TTS kesh (jumla → PCM)
VL_TTS_CACHE_MAX_MB = _i("VL_TTS_CACHE_MAX_MB", "300")
# Gap chegarasi (Silero VAD bo'lmasa — energiya): pauzada STT+LLM oldindan boshlanadi, jimlikda javob chaladi
VL_SPEC_PAUSE_MS = _i("VL_SPEC_PAUSE_MS", "250")
VL_END_SILENCE_MS = _i("VL_END_SILENCE_MS", "600")
VL_MIN_UTTERANCE_MS = _i("VL_MIN_UTTERANCE_MS", "150")
VL_BARGE_IN_MS = _i("VL_BARGE_IN_MS", "500")                    # mijoz bot ustidan shuncha gapirsa — bot to'xtaydi
VL_MAX_CALL_SECS = _i("VL_MAX_CALL_SECS", "900")                # VoiceLab'da sessiya chegarasi yo'q (Gemini: ~10 daq)
VL_QUTQARUV_XATO = max(1, _i("VL_QUTQARUV_XATO", "2"))          # ketma-ket shuncha xato javob — uzr, qayta qo'ng'iroq
# Suhbat xotirasi keshi (sunop/xotira.py): uzilgan qo'ng'iroq shu raqamdan qayta kelsa — o'sha joyidan davom etadi
VL_XOTIRA = _b("VL_XOTIRA", "1")
VL_XOTIRA_DAQIQA = _f("VL_XOTIRA_DAQIQA", "30")
VL_XOTIRA_SAQLASH_KUN = _f("VL_XOTIRA_SAQLASH_KUN", "2")
# voicelab.py ichki nomlari (Adamari'dan): Space ishlatilmaydi
VL_API_KEY = ""
VL_BASE_URL = ""
VL_TTS_WS_URL = ""
VL_TTS_SPEAKER = VL_TTS_MODEL = VL_TTS_MOOD = ""
VL_TTS_MAX_CONNS = 8
HTTP2 = _b("HTTP2", "1")
INPUT_RATE = 16000                                              # VoiceLab STT: PCM 16 kHz
MAX_UTTERANCE_SECS = 30
TTS_LEAD_MS = 15

# ── Ogohlantirish va sog'liq (POYDEVOR 0.4/3, 3.8, 6.1): hodisalar data/events.jsonl ga, muhimlari Telegram'ga ──
ALERT_TG_TOKEN = _s("ALERT_TG_TOKEN")                           # @BotFather bot tokeni
ALERT_TG_CHAT = _s("ALERT_TG_CHAT")                             # chat ID (vergul bilan bir nechta)
ALERT_MIN_INTERVAL_SECS = _i("ALERT_MIN_INTERVAL_SECS", "600")  # bitta kalit bo'yicha takror ogohlantirish oralig'i
ALERT_TAG = _s("ALERT_TAG", "Kumush Nur")
HEALTH_POLL_SECS = _f("HEALTH_POLL_SECS", "5")                  # bot ichida VoiceLab sog'ligi tekshiruvi
HEARTBEAT_SECS = _f("HEARTBEAT_SECS", "5")                      # event loop tirikligi: data/heartbeat (health o'qiydi)
VL_START_RECHECK_SECS = _f("VL_START_RECHECK_SECS", "30")       # qutqaruv rejimida VoiceLab'ni qayta tekshirish
VL_RESTART_DELAY_SECS = _f("VL_RESTART_DELAY_SECS", "60")       # ishga tushmasa shuncha uxlab chiqadi (crash-loop yo'q)
VL_STT_HOLD_SECS = _f("VL_STT_HOLD_SECS", "2.5")                # commit'dan keyin matn kelmasa — "Bir soniya" (0 — o'chiq)
VL_TTS_AUDIO_VER = _s("VL_TTS_AUDIO_VER", "a2")                 # TTS ovoz ishlovi versiyasi (kesh kalitida)
VL_LANG_SWITCH_SENTENCES = _i("VL_LANG_SWITCH_SENTENCES", "2")  # mijoz shuncha ketma-ket to'liq gapda boshqa tilda — almashadi
VL_MAX_SENTENCES = _i("VL_MAX_SENTENCES", "3")                  # bitta javobda ko'pi bilan shuncha gap (raqam bo'lsa +1)
VL_RAQAM_QORIQCHI = _b("VL_RAQAM_QORIQCHI", "1")                # noma'lum telefon raqami aytilmaydi
VL_TAIL_DROP = _b("VL_TAIL_DROP", "1")                          # "Yana qanday yordam..." dumi tashlanadi
VL_STT_FOLLOW_LANG = _b("VL_STT_FOLLOW_LANG", "1")              # STT suhbat tilida taniydi (0 — doim VL_LANGUAGE)
VL_LLM_PRIME = _b("VL_LLM_PRIME", "1")                          # salom paytida prefiks keshini isitish (1 tokenli so'rov)
DRAIN_TOTAL_SECS = _f("DRAIN_TOTAL_SECS", "150")                # to'xtatishda hamma kutishlar jami (TimeoutStopSec dan kam)

# ── Operator (ism va ovoz). "Ism:Ovoz:jins", bir nechta bo'lsa — vergul bilan, og'irlik PERSONA_WEIGHTS da ──
# KUMUSH: bitta ayol operator. Ism OPERATOR_ISMI bilan (standart Gulnoza [?] egasi tasdiqlaydi, SAVOLLAR P1);
# PERSONAS berilsa — u ustun. Ovoz VoiceLab'da VL_TTS_VOICE (Persona.voice faqat eski Gemini Live uchun)
OPERATOR_ISMI = _s("OPERATOR_ISMI", "Gulnoza")
OPERATOR_ISMI_RU = _s("OPERATOR_ISMI_RU")                      # bo'sh — o'zi o'giriladi (Gulnoza -> Гульноза)
PERSONAS = _s("PERSONAS", f"{OPERATOR_ISMI}:Kore:ayol")
PERSONA_WEIGHTS = _s("PERSONA_WEIGHTS", "1")
# 1 — bot salomlashishda o'zini "virtual operator" deb tanishtiradi. 0 — aytmaydi, lekin so'rashsa HECH QACHON
# odamman demaydi (bu qoida promptda doim bor). KUMUSH: standart 0 [?] (SAVOLLAR P4)
AI_OSHKOR = _b("AI_OSHKOR", "0")
UCHRASHUV_VAQTI = _s("UCHRASHUV_VAQTI", "")                    # eski (Sun) kalit: Kumush promptida ishlatilmaydi

# ── Audio va liniya (Adamari'da sinalgan qiymatlar) ──
PHONE_RATE = 8000
OUTPUT_RATE = 24000
PHONE_VAD_THRESHOLD = _f("PHONE_VAD_THRESHOLD", "300")
VAD_NOISE_RATIO = _f("VAD_NOISE_RATIO", "2.5")
PHONE_PLAYOUT_LATENCY = 0.06
ECHO_TAIL_SECS = 0.25
FLUSH_AFTER_SECS = _f("FLUSH_AFTER_SECS", "0.6")      # 0,45 da so'zlar orasidagi pauzada gap kesilardi
FLUSH_MIN_VOICE_MS = 200
NO_REPLY_SECS = _f("NO_REPLY_SECS", "4")
NO_REPLY_MIN_VOICE_MS = 400
NO_REPLY_PROMPT = ("Mijoz hozir gapirdi, lekin sen javob bermading. Eshitgan bo'lsang — qisqa javob ber. Eshitmagan "
                   "bo'lsang, faqat shuni ayt: \"Kechirasiz, yaxshi eshitmadim, qaytarib aytib yuborasizmi?\" "
                   "(ruscha suhbatda — ruscha).")
IDLE_TIMEOUT = _f("IDLE_TIMEOUT", "10")
MAX_IDLE_RETRIES = 3
IDLE_PROMPTS = {
    1: "Mijoz 10 soniyadan beri jim. Iliq ohangda qisqa so'ra: meni eshityapsizmi? Faqat bitta qisqa gap.",
    2: "Mijoz yana javob bermadi. Oxirgi savolni sodda qilib qayta ber. Bitta gap.",
    3: ("Mijoz javob bermadi. Muloyim xayrlash: aloqa yaxshi emasga o'xshaydi, o'zimiz qayta qo'ng'iroq qilamiz. "
        "Bitta gap. Keyin end_call chaqir."),
}
# Gemini Live sessiyasi ~10 daqiqa yashaydi — 9,5 daqiqa (oxirgi 75 s da bot suhbatni yakunlashga o'tadi)
MAX_CALL_SECS = _i("MAX_CALL_SECS", "570")
HANGUP_AFTER_GOODBYE_SECS = 0.6
OUT_OPENER_WAIT_SECS = _f("OUT_OPENER_WAIT_SECS", "2.5")   # chiquvchi: mijoz "alo" demasa, shuncha kutib o'zi boshlaydi

# ── Asterisk ko'prigi ──
BRIDGE_HOST = _s("BRIDGE_HOST", "127.0.0.1")
BRIDGE_PORT = _i("BRIDGE_PORT", "9095")               # KUMUSH: Adamari 9092, Sun 9093 — umumiy serverda alohida port
CALLS_DIR = _s("CALLS_DIR", "/var/lib/asterisk/calls_kumush")   # KUMUSH: Sun/Adamari'nikidan alohida

# ── Fayllar ──
DATA_DIR = _p("DATA_DIR", os.path.join(BASE_DIR, "data"))
DB_PATH = os.path.join(DATA_DIR, "kumush.db")                   # KUMUSH: jurnal + murojaatlar (bitta baza, WAL)
LOG_DIR = _s("LOG_DIR", os.path.join(BASE_DIR, "timing_logs"))
LIVE_CACHE_DIR = _s("LIVE_CACHE_DIR", os.path.join(BASE_DIR, "tts_cache_live"))
NARXLAR_CSV = _s("NARXLAR_CSV", os.path.join(DATA_DIR, "narxlar.csv"))   # eski (Sun) kalit, Kumush'da ishlatilmaydi
# (Sun'ning quyosh stansiyasi hisob-kitobi kalitlari — YILLIK_KVTSOAT_1KVT, OYLIK_ULUSH, TAVSIYA_KOEF ... — olib
# tashlandi: Kumush'da hisobla tool'i yo'q)

# ══ KUMUSH NUR (QURILISH_REJASI.md §6) ═══════════════════════════════════════════════════════════════════════
KOMPANIYA_NOMI = _s("KOMPANIYA_NOMI", "KUMUSH NUR")
# Tillar: "uz,ru" — inglizcha minimal (bot inglizcha qisqa javob beradi va o'zbek/rus tilini taklif qiladi);
# "uz,ru,en" — inglizcha to'liq. Tilni dvigatel o'zi aniqlaydi (vl_call) — bu kalit faqat prompt qoidasini o'zgartiradi
TILLAR = [t.strip() for t in _s("TILLAR", "uz,ru").lower().split(",") if t.strip() in ("uz", "ru", "en")] or ["uz", "ru"]
# Katalog snapshot (sync_ox yozadi, bot faqat o'qiydi): fayl o'zgarsa fonda qayta yuklanadi (katalog_snapshot)
KATALOG_SNAPSHOT = _p("KATALOG_SNAPSHOT", os.path.join(DATA_DIR, "katalog.json"))
KATALOG_KUZATISH_SECS = _f("KATALOG_KUZATISH_SECS", "60")
KATALOG_ESKIRISH_SOAT = _f("KATALOG_ESKIRISH_SOAT", "24")      # snapshot shundan eski — narx "taxminiy" + alert
# Bot aniq qoldiq sonini aytsinmi ("34 qop bor") yoki faqat bor/tugagan: [?] egasi tasdiqlaydi (SAVOLLAR K7) — 0
QOLDIQ_SONI = _b("QOLDIQ_SONI", "0")
# ROP (savdo bo'limi rahbari, AI agent): ism bo'sh — "savdo bo'limi rahbari" (ismsiz) [?] (SAVOLLAR R2)
ROP_ISMI = _s("ROP_ISMI")
ROP_ISMI_RU = _s("ROP_ISMI_RU")
ROP_JINS = _s("ROP_JINS", "ayol").lower()                      # Lola — ayol ovozi
ROP_PAUZA_SECS = min(3.0, max(0.0, _f("ROP_PAUZA_SECS", "1.0")))   # o'tkazish iborasi va ROP salomi orasidagi pauza
# Perechisleniye / korporativ so'rov — menejerga Telegram (raqam to'liq: menejer qayta qo'ng'iroq qiladi)
B2B_TG_TOKEN = _s("B2B_TG_TOKEN")
B2B_TG_CHAT = _s("B2B_TG_CHAT")                                # chat ID (vergul bilan bir nechta)
B2B_TG_TIMEOUT_SECS = _f("B2B_TG_TIMEOUT_SECS", "8")
B2B_TG_URINISH = max(1, _i("B2B_TG_URINISH", "4"))
TG_API_URL = _s("TG_API_URL", "https://api.telegram.org").rstrip("/")
# Boshqa ishchilar (sync_ox, dashboard) uchun umumiy kalitlar — bot o'zi ishlatmaydi
DATABASE_URL = _s("DATABASE_URL")
OX_BASE_URL = _s("OX_BASE_URL").rstrip("/")                    # https://<subdomen>.ox-sys.com
OX_API_TOKEN = _s("OX_API_TOKEN")
OX_LOCATION_MAP = _j("OX_LOCATION_MAP")                        # {"hub": "<ox_location_id>", "spoke2": "<...>"}
OX_EXCEL_DIR = _p("OX_EXCEL_DIR", os.path.join(DATA_DIR, "ox_excel"))
DASHBOARD_HOST = _s("DASHBOARD_HOST", "127.0.0.1")
DASHBOARD_PORT = _i("DASHBOARD_PORT", "8095")
DASHBOARD_USER = _s("DASHBOARD_USER")
DASHBOARD_PAROL_HASH = _s("DASHBOARD_PAROL_HASH")

# ── Odoo CRM ──
ODOO_URL = _s("ODOO_URL").rstrip("/")                  # https://getgreen.biznesim.uz
ODOO_DB = _s("ODOO_DB")                                # bo'sh bo'lsa — aniqlashga urinadi
ODOO_USER = _s("ODOO_USER")                            # login (email) — XML-RPC uchun kerak
ODOO_API_KEY = _s("ODOO_API_KEY")                      # Sozlamalar -> Foydalanuvchi -> Xavfsizlik -> API kalitlar
ODOO_API = _s("ODOO_API", "auto").lower()              # auto | json2 | xmlrpc
ODOO_LANG = _s("ODOO_LANG", "ru_RU")                   # bosqich/jamoa nomlarini qaysi tilda qidirish
ODOO_TIMEOUT = _f("ODOO_TIMEOUT", "20")
# Segment bo'yicha qayerga tushadi: bosqich (stage), jamoa (sales team), mas'ul (login yoki ID). Nom yoki raqamli ID.
ODOO_BOSQICH = {seg: _s(f"ODOO_BOSQICH_{seg}") for seg in ("B2C", "B2B", "B2G", "NOANIQ")}
ODOO_JAMOA = {seg: _s(f"ODOO_JAMOA_{seg}") for seg in ("B2C", "B2B", "B2G", "NOANIQ")}
ODOO_MASUL = {seg: _s(f"ODOO_MASUL_{seg}") for seg in ("B2C", "B2B", "B2G", "NOANIQ")}
ODOO_BOSQICH_YANGILASH = _b("ODOO_BOSQICH_YANGILASH", "1")   # mavjud lidni ham segment bosqichiga o'tkazish
# opportunity — Pipeline (voronka) kanbanida bosqich bilan ko'rinadi; lead — "Lidlar" menyusi yoqilgan bo'lsa
ODOO_LID_TURI = _s("ODOO_LID_TURI", "opportunity").lower()
ODOO_TEG = _s("ODOO_TEG", "AI operator")                    # bot tegan har lidga qo'yiladi
ODOO_TEG_SEGMENT = _b("ODOO_TEG_SEGMENT", "1")              # B2C / B2B / B2G va On-Grid / Hybrid teglari
ODOO_FAOLIYAT = _b("ODOO_FAOLIYAT", "1")                    # keyingi qadam uchun menejerga "faoliyat" (activity)
ODOO_SUHBAT_MATNI = _b("ODOO_SUHBAT_MATNI", "1")            # to'liq suhbat matni chatter'ga
try:                                                        # qo'lda moslash: {"oylik_kvtsoat": "x_studio_oylik_sarf"}
    ODOO_MAYDONLAR = json.loads(_s("ODOO_MAYDONLAR") or "{}")
except json.JSONDecodeError:
    ODOO_MAYDONLAR = {}
# Pipeline "holati" (masalan Kanban ustuni) — ba'zi Odoo'larda bu crm.stage emas, alohida selection maydon bo'ladi.
ODOO_HOLAT_MAYDONI = _s("ODOO_HOLAT_MAYDONI")              # shu maydon nomi (masalan x_studio_selection_field_...)
try:                                                        # keyingi_qadam -> shu maydonning kodi: {"shartnoma": "status5"}
    ODOO_HOLAT = json.loads(_s("ODOO_HOLAT") or "{}")
except json.JSONDecodeError:
    ODOO_HOLAT = {}

# ── Suhbat DAVOMIDA CRM'ga operator kabi yozish (crm_live.py) ──
CRM_JONLI = _b("CRM_JONLI", "0")                             # KUMUSH: o'chiq (Odoo yo'q)
CRM_JONLI_INTERVAL = _f("CRM_JONLI_INTERVAL", "12")          # soniya: tahlil + yozuv shundan tez-tez emas
ODOO_MANBA = _s("ODOO_MANBA", "База")                       # Источник (utm.source) — yangi lidga
# КП: tarif aytilmagan bo'lsa shu tarif bo'yicha narx olinadi; narx yaxlitlash qadami (so'm)
KP_TARIF = _s("KP_TARIF", "Премиум")
KP_USTAMA = _f("KP_USTAMA", "150000")                      # "1 кВт учун белгиланган нарх" ustiga (so'm)
KP_YAXLITLASH = _f("KP_YAXLITLASH", "50000")
CRM_NARX = _b("CRM_NARX", "0")                              # KUMUSH: o'chiq (Sun КП narxi)
try:                                                        # {"Премиум": {"Panel": ["Jinko"], ...}} (crm_live)
    KP_KOMPLEKT = json.loads(_s("KP_KOMPLEKT") or "{}")
except json.JSONDecodeError:
    KP_KOMPLEKT = {}
try:                                                        # operator maydonlari texnik nomi (crm_live.DEFAULT_FIELDS)
    ODOO_OPERATOR_MAYDONLAR = json.loads(_s("ODOO_OPERATOR_MAYDONLAR") or "{}")
except json.JSONDecodeError:
    ODOO_OPERATOR_MAYDONLAR = {}

# ── Chiquvchi qo'ng'iroqlar (sun_dialer.py) ──
# 1 bo'lmaguncha bot HECH KIMGA o'zi qo'ng'iroq qilmaydi (sozla.sh dialer servisini ham faqat shunda yoqadi).
# KUMUSH: faqat kiruvchi qo'ng'iroqlar — o'chiq qoladi
DIALER_YOQIQ = _b("DIALER_YOQIQ", "0")
DIALER_MANBA = _s("DIALER_MANBA", "odoo").lower()          # odoo | csv
DIALER_CSV = _s("DIALER_CSV", os.path.join(DATA_DIR, "chiquvchi.csv"))
ODOO_CHIQUVCHI_BOSQICH = _s("ODOO_CHIQUVCHI_BOSQICH")       # shu bosqichdagi lidlarga qo'ng'iroq qilinadi
ODOO_CHIQUVCHI_TEG = _s("ODOO_CHIQUVCHI_TEG")               # yoki shu tegi borlarga (ikkalasi bo'lsa — ikkalasi ham)
ODOO_CHIQUVCHI_KUN = _i("ODOO_CHIQUVCHI_KUN", "14")         # faqat oxirgi N kunda yaratilgan lidlar
ODOO_TEG_QONGIROQ_QILINDI = _s("ODOO_TEG_QONGIROQ_QILINDI", "AI qo'ng'iroq qilindi")
ODOO_JAVOBSIZ_BOSQICH = _s("ODOO_JAVOBSIZ_BOSQICH")         # hamma urinishda javob bo'lmasa (ixtiyoriy)
DIALER_SOAT = _s("DIALER_SOAT", "09:00-20:00")              # Toshkent vaqti
DIALER_KUNLAR = _s("DIALER_KUNLAR", "1-6")                  # 1 = dushanba ... 7 = yakshanba
DIALER_URINISH = _i("DIALER_URINISH", "3")
DIALER_ORALIQ_DAQIQA = _i("DIALER_ORALIQ_DAQIQA", "60")
DIALER_JIRINGLASH_S = _i("DIALER_JIRINGLASH_S", "40")
DIALER_PAUZA_S = _i("DIALER_PAUZA_S", "20")
DIALER_YANGILASH_S = _i("DIALER_YANGILASH_S", "120")        # Odoo'dan yangi lidlarni har necha soniyada olish
DIAL_FORMAT = _s("DIAL_FORMAT", "998{raqam9}")              # provayder raqamni qanday kutadi: {raqam9} / 998{raqam9}
SIP_OUT_ENDPOINT = _s("SIP_OUT_ENDPOINT")                   # bo'sh — .env dagi SIP_OUT_* bo'yicha o'zi tanlanadi
CALLERID = _s("CALLERID")                                   # ixtiyoriy: '"Sun-Hightech" <998555067888>'
OUTGOING_DIR = _s("OUTGOING_DIR", "/var/spool/asterisk/outgoing")
OUTGOING_DONE_DIR = _s("OUTGOING_DONE_DIR", "/var/spool/asterisk/outgoing_done")
SPOOL_TMP_DIR = _s("SPOOL_TMP_DIR", "/var/spool/asterisk/tmp_kumush")   # outgoing bilan bir diskda (atomar ko'chirish)


def out_endpoint() -> str:
    """Chiquvchi qo'ng'iroq qaysi PJSIP endpoint orqali ketadi (asterisk_conf.py bilan bir xil qoida)."""
    if SIP_OUT_ENDPOINT:
        return SIP_OUT_ENDPOINT
    separate = _s("SIP_OUT_USER") and _s("SIP_OUT_USER") != _s("SIP_IN_USER")
    return "sun-out" if separate else "sun-in"
