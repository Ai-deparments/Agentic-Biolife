"""
Tarmoqsiz sinovlar:  python -m tests   (loyiha papkasidan). Haqiqiy Odoo, Gemini va Asterisk'ga tegmaydi:
Odoo — soxta server (tests/fake_odoo.py), Gemini — soxta sessiya, Asterisk — vaqtinchalik papkalar.
Tashqi tarmoq bloklangan (faqat 127.0.0.1/::1/localhost) — tasodifiy haqiqiy so'rov xato beradi. Import qilinmagan
modul — xato (SINOV_SKIP_OK=1 bo'lsa o'tkazib yuboriladi). Hammasi o'tsa oxirgi qator: HAMMASI OK.
"""

import importlib
import os
import socket
import sys
import tempfile
import traceback


# ── Tarmoq bloki (POYDEVOR 7.4): sinov hech qachon tashqi serverga chiqmasin (haqiqiy Gemini'ga 402 olgan sinov
# bo'lgan). Faqat 127.0.0.1 / ::1 / localhost va AF_UNIX. Ruxsatsiz manzil — RuntimeError (OSError emas: kod uni
# "tarmoq xatosi" deb jimgina yutib yubormasin).
ALLOWED_HOSTS = {"127.0.0.1", "::1", "localhost", ""}
BIND_HOSTS = {None, "0.0.0.0", "::"}                    # getaddrinfo: server bind uchun (ulanish emas)


def _host(address):
    if isinstance(address, (tuple, list)) and address:
        h = address[0]
        return h.decode() if isinstance(h, bytes) else str(h)
    return None                                         # AF_UNIX yo'li (str/bytes)


def _check(host):
    if host is not None and host.lower() not in ALLOWED_HOSTS:
        raise RuntimeError(f"tarmoq taqiqlangan (sinov): {host}")


def _block_network():
    orig_connect, orig_connect_ex = socket.socket.connect, socket.socket.connect_ex
    orig_create, orig_gai = socket.create_connection, socket.getaddrinfo
    af_unix = getattr(socket, "AF_UNIX", None)

    def connect(self, address):
        if self.family != af_unix:
            _check(_host(address))
        return orig_connect(self, address)

    def connect_ex(self, address):
        if self.family != af_unix:
            _check(_host(address))
        return orig_connect_ex(self, address)

    def create_connection(address, *a, **k):
        _check(_host(address))
        return orig_create(address, *a, **k)

    def getaddrinfo(host, *a, **k):
        h = host.decode() if isinstance(host, bytes) else host
        if h not in BIND_HOSTS:
            _check(str(h))
        return orig_gai(host, *a, **k)

    socket.socket.connect, socket.socket.connect_ex = connect, connect_ex
    socket.create_connection, socket.getaddrinfo = create_connection, getaddrinfo


_block_network()

TMP = tempfile.mkdtemp(prefix="sun_sinov_")
with socket.socket() as _s:                          # soxta VoiceLab serveri porti (tests/test_vl.py)
    _s.bind(("127.0.0.1", 0))
    VL_PORT = _s.getsockname()[1]
# .env dagi haqiqiy qiymatlar sinovga tushmasin (load_dotenv mavjud o'zgaruvchini almashtirmaydi)
os.environ.update({
    "SUN_ENV_YUKLAMA": "0",
    "DATA_DIR": os.path.join(TMP, "data"), "CALLS_DIR": os.path.join(TMP, "calls"),
    "LIVE_CACHE_DIR": os.path.join(TMP, "cache"), "LOG_DIR": os.path.join(TMP, "logs"),
    "NARXLAR_CSV": os.path.join(TMP, "data", "narxlar.csv"),
    "SINOV_DIR": os.path.join(TMP, "sinov"),
    "ODOO_URL": "", "ODOO_API_KEY": "", "ODOO_USER": "", "ODOO_DB": "", "GOOGLE_API_KEY": "",
    "DIALER_YOQIQ": "1", "DIALER_SOAT": "00:00-23:59", "DIALER_KUNLAR": "1-7", "DIAL_FORMAT": "998{raqam9}",
    "SIP_IN_USER": "", "SIP_OUT_USER": "", "SIP_OUT_ENDPOINT": "", "AI_OSHKOR": "0",
    "PERSONAS": "Dilnoza:Kore:ayol", "PERSONA_WEIGHTS": "1", "MAX_CALL_SECS": "300",
    "ODOO_BOSQICH_B2C": "", "ODOO_BOSQICH_B2B": "", "ODOO_BOSQICH_B2G": "", "ODOO_BOSQICH_NOANIQ": "",
    "ODOO_CHIQUVCHI_BOSQICH": "", "ODOO_CHIQUVCHI_TEG": "", "ODOO_MAYDONLAR": "", "TAVSIYA_KOEF": "1.5",
    # VoiceLab: soxta server (haqiqiy api.voicelab.uz ga tegmaydi)
    "VOICELAB_API_KEY": "vlk_sinov_kalit", "VOICELAB_BASE_URL": f"http://127.0.0.1:{VL_PORT}",
    "SUN_SINOV_VL_PORT": str(VL_PORT), "VL_CACHE_DIR": os.path.join(TMP, "vl_cache"), "VL_KEEPALIVE_SECS": "0",
    "HTTP2": "0", "VL_SALOM_TEZLIK": "1", "VL_SALOM_PAUZA_MS": "0", "VL_SALOM_BOSH_MS": "0", "VL_TTS_POOL": "2",
    "VL_TTS_VOICE": "", "VL_TTS_VOICE_RU": "", "VL_XOTIRA": "1", "VL_XOTIRA_DAQIQA": "30",
    "OPERATOR": "gemini",          # eski sinovlar soxta Gemini bilan; test_vl VoiceLab dvigatelini o'zi chaqiradi
    # BIOLIFE: buyurtma, murojaat, guruh va bosh operator sozlamalari — sinov papkasida, haqiqiy Telegram'siz
    "GURUH_TG_TOKEN": "", "GURUH_TG_CHAT": "", "OPERATOR_ULASH": "0", "BOSH_OPERATOR_RAQAM": "",
    "LID_API_TOKEN": "", "OPERATOR_ISMI_RU": "", "TILLAR": "uz", "KOMPANIYA_NOMI": "Biolife",
    "BRAND_OGZAKI": "Biolayf", "BRAND_OGZAKI_RU": "Биолайф", "BONUS_KARRALI": "0", "ISH_SOAT": "08:00-17:00",
    "ISH_KUNLARI": "1-7", "BOSH_OPERATOR_SOAT": "08:00-17:00", "DAM_OLISH_KUNLARI": "", "ROP_PAUZA_SECS": "0.3",
    "MAHSULOTLAR_JSON": "", "YOZUV_DIR": os.path.join(TMP, "yozuv"),
    "BUYURTMA_TASDIQ_SECS": "0",   # ssenariyli sinovlar tasdiqni darhol yuboradi; himoyaning o'zi alohida sinaladi
})
for d in ("data", "calls", "cache", "logs"):
    os.makedirs(os.path.join(TMP, d), exist_ok=True)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

MODULES = ["test_tarmoq", "test_matn", "test_sozlash", "test_asterisk", "test_odoo", "test_dialer", "test_health",
           "test_live", "test_crm_live", "test_vl"]
# tests/ dagi boshqa test_*.py modullari ham (biolife, deploy, dashboard ...) — ro'yxatga qo'lda yozish shart emas
MODULES += sorted(n[:-3] for n in os.listdir(os.path.dirname(os.path.abspath(__file__)))
                  if n.startswith("test_") and n.endswith(".py") and n[:-3] not in MODULES)
MODULES += ["test_dashboard"]                         # W2: dashboard (alohida qator — to'qnashuvsiz)
MODULES = list(dict.fromkeys(MODULES))                # avto-topilgan + qo'lda yozilgan — har biri bir marta
SKIP_OK = os.getenv("SINOV_SKIP_OK", "0") == "1"      # 1 — import qilinmagan modul xato hisoblanmaydi


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    passed = failed = 0
    for name in (sys.argv[1:] or MODULES):              # python -m tests test_vl — faqat shu modul
        try:
            mod = importlib.import_module(f"tests.{name}")
        except ImportError as e:            # masalan soxr o'rnatilmagan — telefon qismi sinalmaydi
            if SKIP_OK:
                print(f"  ⏭  {name}: o'tkazib yuborildi ({e}) — SINOV_SKIP_OK=1")
            else:
                failed += 1
                print(f"  ❌ {name}: import qilinmadi ({e}). Kutubxonani o'rnating yoki SINOV_SKIP_OK=1")
            continue
        tests = [(n, f) for n, f in vars(mod).items() if n.startswith("test_") and callable(f)]
        for n, f in tests:
            try:
                f()
                passed += 1
            except Exception:
                failed += 1
                print(f"  ❌ {name}.{n}")
                traceback.print_exc()
        print(f"  {'✅' if not failed else '•'} {name}: {len(tests)} ta")
    print(f"\n  Jami: {passed} o'tdi, {failed} xato")
    if not failed:
        print("HAMMASI OK")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
