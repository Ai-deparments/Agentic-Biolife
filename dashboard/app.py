"""
Biolife dashboard: FastAPI ilovasi (sahifalar o'zbekcha, oddiy HTML, tashqi CDN yo'q).

Sahifalar: kirish, bosh sahifa, buyurtmalar (+CSV), qo'ng'iroqlar (+yozuv), murojaatlar, lidlar (chiquvchi navbat),
mijozlar. Hammasi kirishni talab qiladi (/login, /static, /healthz va token bilan /api/lid dan tashqari); har POST —
CSRF token bilan; chiqish Jinja autoescape bilan; javoblar keshlanmaydi (Cache-Control no-store): telefon raqamlari
brauzer keshida qolmaydi.

    from dashboard.app import create_app, Sozlama
    app = create_app()                       # .env (sunop.config) dan
"""

import csv
import hmac
import io
import json
import logging
import os
import re
import secrets
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated
from urllib.parse import urlencode

from fastapi import FastAPI, File, Form, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader
from starlette.exceptions import HTTPException as StarletteHTTPException

from sunop import buyurtma as sunop_buyurtma
from sunop import jurnal as sunop_jurnal
from sunop.text_utils import local9, phone_pretty

from . import auth
from .data import (BUYURTMA_HOLATLARI, HOLATLAR, LID_HOLATLARI, OTISHLAR, QONGIROQ_HOLATLARI, TASHKENT_TZ, TILLAR,
                   TURLAR, Buyurtmalar, Jurnal, Lidlar, MavjudEmas, Murojaatlar, bugun, hozir, iso,
                   mazmun_qatorlari, qiymat_matni, raqamlar, sana, yozuv_yol)

log = logging.getLogger("dashboard")
kirish_log = logging.getLogger("dashboard.kirish")

PAPKA = os.path.dirname(os.path.abspath(__file__))
COOKIE = "bl_sessiya"
LOGIN_COOKIE = "bl_kirish"                 # login formasi CSRF'i (sessiyadan oldin, double-submit)
SAHIFA = 50

MENYU = (("/buyurtmalar", "Buyurtmalar"), ("/", "Bosh sahifa"), ("/qongiroqlar", "Qo'ng'iroqlar"),
         ("/murojaatlar", "Murojaatlar"), ("/lidlar", "Lidlar"), ("/kampaniya", "Kampaniyalar"),
         ("/mijozlar", "Mijozlar"), ("/skript", "Skript"), ("/claude", "Claude"))
# chap menyu (12-08 dizayn): (guruh, [(havola, nom, belgi)])
MENYU_GURUH = (("Asosiy", (("/buyurtmalar", "Buyurtmalar", "savat"), ("/", "Bosh sahifa", "uy"),
                           ("/qongiroqlar", "Qo'ng'iroqlar", "telefon"), ("/murojaatlar", "Murojaatlar", "xat"))),
               ("Sotuv", (("/lidlar", "Lidlar", "odamlar"), ("/kampaniya", "Kampaniyalar", "karnay"),
                          ("/mijozlar", "Mijozlar", "kontakt"))),
               ("Sozlash", (("/skript", "Bot skripti", "hujjat"), ("/claude", "Claude (MCP)", "uchqun"))))
MCP_BAYT = 64_000                   # /mcp so'rov tanasi chegarasi
MCP_MISOLLAR = ("Bugun nechta buyurtma bo'ldi va umumiy summasi qancha?",
                "Oxirgi hafta mijozlar qaysi e'tirozlarni ko'p aytdi? Bot qayerda adashgan?",
                "Javobsiz qolgan murojaatlarni ro'yxat qilib ber.",
                "Kompaniyalarga qo'ng'iroqlar natijasi: nechtasi gaplashdi, nechtasi buyurtma berdi?",
                "Bot skriptini oxirgi 20 ta qo'ng'iroq bilan solishtirib, nimani yaxshilash kerakligini ayt.")
TUR_NOMI = {"shikoyat": "Shikoyat", "savol": "Savol (javob kerak)", "qayta_qongiroq": "Qayta qo'ng'iroq",
            "qaytarish": "Qaytarish", "operator": "Bosh operator"}
HOLAT_NOMI = {"yangi": "Yangi", "jarayonda": "Jarayonda", "hal_qilindi": "Hal qilindi", "yopildi": "Yopildi",
              "ochiq": "Ochiq (yangi + jarayonda)"}
BUYURTMA_HOLAT_NOMI = {"yangi": "Yangi", "tasdiqlandi": "Tasdiqlandi", "yetkazildi": "Yetkazildi",
                       "bekor": "Bekor qilindi"}
LID_HOLAT_NOMI = {"navbatda": "Navbatda", "qayta": "Qayta urinish", "terilmoqda": "Terilmoqda",
                  "gaplashildi": "Gaplashildi", "javobsiz": "Javobsiz", "xato": "Xato"}
LID_MANBALAR = ("sayt", "instagram", "telegram", "boshqa")
QONGIROQ_HOLAT_NOMI = {"tugadi": "Tugadi", "jim": "Jim (mijoz gapirmadi)", "xato": "Xato (tizim)",
                       "jarayonda": "Davom etmoqda"}
TUGATDI_NOMI = {"mijoz": "mijoz", "bot": "bot (xayrlashdi)", "jim": "jimlik", "uzildi": "aloqa uzildi",
                "qutqaruv": "qutqaruv (tizim xatosi)"}
TIL_NOMI = {"uz": "o'zbekcha", "ru": "ruscha", "en": "inglizcha"}
LID_CSV_MAX = 2000                  # CSV yuklashda eng ko'p qator
LID_CSV_BAYT = 1_000_000
LID_API_BAYT = 8_000                # /api/lid so'rov tanasi chegarasi

CSP = ("default-src 'self'; style-src 'self'; img-src 'self' data:; script-src 'self'; object-src 'none'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


@dataclass
class Sozlama:
    db_path: str
    user: str = ""
    parol_hash: str = ""
    cookie_secure: bool = False
    sessiya_soat: float = 8.0
    yozuv_dir: str | None = None    # None — sunop.config.YOZUV_DIR (har so'rovda o'qiladi)
    lid_token: str | None = None    # None — sunop.config.LID_API_TOKEN (bo'sh bo'lsa /api/lid o'chiq: 404)

    @property
    def sozlangan(self) -> bool:
        return bool(self.user) and auth.hash_formati_togri(self.parol_hash)

    @classmethod
    def muhitdan(cls) -> "Sozlama":
        """sunop.config .env ni yuklaydi; DASHBOARD_* lar config'da bo'lmasa — to'g'ridan muhitdan."""
        from sunop import config

        def s(nom: str, default: str = "") -> str:
            v = getattr(config, nom, None)
            v = v if isinstance(v, str) and v else os.getenv(nom, default)
            return (v or "").strip().strip('"').strip("'")

        try:
            soat = float(s("DASHBOARD_SESSIYA_SOAT", "8") or 8)
        except ValueError:
            soat = 8.0
        return cls(db_path=config.DB_PATH, user=s("DASHBOARD_USER"), parol_hash=s("DASHBOARD_PAROL_HASH"),
                   cookie_secure=s("DASHBOARD_COOKIE_SECURE", "0").lower() in ("1", "true", "yes", "ha"),
                   sessiya_soat=max(0.25, min(soat, 72.0)))


# ── shablon yordamchilari ──
def _dt(v):
    if isinstance(v, datetime):
        return v if v.tzinfo else v.replace(tzinfo=TASHKENT_TZ)
    try:
        d = datetime.fromisoformat(str(v))
        return d if d.tzinfo else d.replace(tzinfo=TASHKENT_TZ)
    except (TypeError, ValueError):
        return None


def f_vaqt(v, sekund: bool = False) -> str:
    if not v:
        return "—"
    d = _dt(v)
    if d is None:
        return str(v)[:19]
    return d.astimezone(TASHKENT_TZ).strftime("%Y-%m-%d %H:%M:%S" if sekund else "%Y-%m-%d %H:%M")


def f_davomiylik(s) -> str:
    try:
        s = int(round(float(s or 0)))
    except (TypeError, ValueError):
        return "—"
    return f"{s // 60}:{s % 60:02d}"


def f_pul(v) -> str:
    if v is None or v == "":
        return "—"
    try:
        x = float(v)
    except (TypeError, ValueError):
        return str(v)
    n = f"{x:,.2f}".rstrip("0").rstrip(".") if x != int(x) else f"{int(x):,}"
    return n.replace(",", " ")


def f_yosh(daq) -> str:
    if daq is None:
        return "—"
    daq = max(0.0, float(daq))
    if daq < 1:
        return "hozirgina"
    if daq < 60:
        return f"{int(daq)} daqiqa oldin"
    if daq < 48 * 60:
        return f"{int(daq // 60)} soat oldin"
    return f"{int(daq // 1440)} kun oldin"


def f_tashqi_url(v) -> str:
    """Faqat http(s) havola (javascript: va boshqalar — bo'sh: havola chizilmaydi)."""
    s = str(v or "").strip()
    return s if re.match(r"^https?://", s, re.I) else ""


def _xavfsiz_keyin(p: str | None) -> str:
    """Login'dan keyin qaytish: faqat shu saytdagi yo'l (ochiq redirect yo'q)."""
    p = (p or "").strip()
    if not p.startswith("/") or p.startswith("//") or "\\" in p or "\r" in p or "\n" in p:
        return "/"
    return p


class _KirishKerak(Exception):
    pass


class _Xato(Exception):
    def __init__(self, status: int, matn: str):
        super().__init__(matn)
        self.status, self.matn = status, matn


def _sahifa_raqami(v) -> int:
    try:
        return max(1, min(int(v or 1), 10_000))
    except (TypeError, ValueError):
        return 1


def _toza(v, n: int = 200) -> str:
    """Bir qatorli matn: boshqaruv belgilari olib tashlanadi, bo'shliqlar yig'iladi, n belgigacha."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", str(v if v is not None else "")).split())[:n]


def _toza_kop(v, n: int = 2000) -> str:
    """Ko'p qatorli matn (izoh): qator o'tishi saqlanadi, boshqa boshqaruv belgilari olib tashlanadi."""
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", str(v or "")).replace("\r\n", "\n").strip()[:n]


def _real_suhbatlar(db_path: str, sid: str, n: int = 40, jami: int = 24_000) -> list[str]:
    """AI uchun shu turdagi oxirgi real qo'ng'iroqlar matni (M — mijoz, O — operator). Faqat o'qish."""
    from sunop import senariy as SN
    yon = SN.YONALISH.get(sid, "in")
    try:
        con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=5)
    except sqlite3.Error:
        return []
    try:
        sql = ("SELECT c.turns, COALESCE(j.context, '{}') FROM calls c LEFT JOIN dial_jobs j ON j.id = c.job_id "
               "WHERE c.status = 'tugadi'" + ("" if yon == "hammasi" else " AND c.direction = ?") +
               " ORDER BY c.started_at DESC LIMIT ?")
        rows = con.execute(sql, ((yon, n * 3) if yon != "hammasi" else (n * 3,))).fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        con.close()
    out, uzun = [], 0
    for turns, ctx in rows:
        if yon == "out":
            try:
                m = str((json.loads(ctx or "{}") or {}).get("manba") or "").lower()
            except ValueError:
                m = ""
            tur = "qayta" if m == "qayta" else "kompaniya" if m == "kompaniya" else "ariza"
            if tur != sid:
                continue
        try:
            tl = json.loads(turns or "[]")
        except ValueError:
            continue
        q = []
        for t in tl if isinstance(tl, list) else []:
            if isinstance(t, dict) and t.get("user_text"):
                q.append("M: " + str(t["user_text"])[:300])
            if isinstance(t, dict) and t.get("bot_text"):
                q.append("O: " + str(t["bot_text"])[:300])
        matn = "\n".join(q)[:2500]
        if len(q) < 2 or uzun + len(matn) > jami:
            continue
        out.append(f"--- qo'ng'iroq {len(out) + 1} ---\n{matn}")
        uzun += len(matn)
        if len(out) >= n:
            break
    return out


def _ai_yarat_standart(db_path: str):
    """AI bilan senariyni yaxshilash: real qo'ng'iroqlar + joriy senariy -> LLM (bot ishlatadigan nutq API) -> JSON."""
    def yarat(sid: str, joriy_s: dict) -> tuple[dict, str]:
        import asyncio
        from sunop import business
        from sunop import senariy as SN
        from sunop.vl_llm import VoiceLabText
        from sunop.voicelab import VoiceLab, VoiceLabChat
        sorov = SN.ai_sorov(sid, joriy_s, _real_suhbatlar(db_path, sid), business.FACTS)

        async def ish():
            vl = VoiceLab()
            try:
                await vl.start()
                t = VoiceLabText(VoiceLabChat(vl, concurrency=1, live=False))
                return await asyncio.wait_for(t.json(sorov, SN.AI_SXEMA, max_tokens=8000), 170)
            finally:
                await vl.close()
        natija = asyncio.run(ish())
        toza, xato = SN.tozala(natija)
        if xato:
            raise ValueError("; ".join(xato))
        if not toza["nom"]:
            toza["nom"] = SN.NOMI[sid]
        return toza, re.sub(r"\s+", " ", str(natija.get("izoh") or "")).strip()[:800]
    return yarat


def create_app(sozlama: Sozlama | None = None, *, w1: bool = True) -> FastAPI:
    """sozlama — None bo'lsa .env dan. w1=False — murojaat holati sunop.murojaat o'rniga o'z SQL'i bilan (zaxira)."""
    s = sozlama or Sozlama.muhitdan()
    app = FastAPI(title="Biolife dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.sozlama = s
    app.state.sessiyalar = auth.Sessiyalar(bosh_turish_s=s.sessiya_soat * 3600,
                                           umumiy_s=max(s.sessiya_soat * 3, 24) * 3600)
    app.state.cheklov = auth.KirishCheklov()
    app.state.api_cheklov = auth.TezlikCheklov(max=30, oyna_s=60)
    app.state.mcp_holat = {}                                # oxirgi MCP so'rovi (Claude sahifasida holat)
    jurnal = Jurnal(s.db_path)
    murojaat = Murojaatlar(s.db_path, w1=w1)
    buyurtma = Buyurtmalar(s.db_path)
    lidlar = Lidlar(s.db_path)
    app.state.jurnal, app.state.murojaat, app.state.buyurtma, app.state.lidlar = jurnal, murojaat, buyurtma, lidlar

    def yozuv_papka() -> str:
        if s.yozuv_dir is not None:
            return s.yozuv_dir
        from sunop import config
        return getattr(config, "YOZUV_DIR", "") or ""

    def lid_token() -> str:
        if s.lid_token is not None:
            return s.lid_token
        from sunop import config
        return getattr(config, "LID_API_TOKEN", "") or ""

    def dialer_yoqiq() -> bool:
        from sunop import config
        return bool(getattr(config, "DIALER_YOQIQ", False))

    env = Environment(loader=FileSystemLoader(os.path.join(PAPKA, "templates")), autoescape=True,
                      trim_blocks=True, lstrip_blocks=True)
    env.filters.update(vaqt=f_vaqt, davomiylik=f_davomiylik, pul=f_pul, yosh=f_yosh, tashqi_url=f_tashqi_url,
                       qiymat=qiymat_matni, tel=lambda v: phone_pretty(str(v or "")) or "—")
    statik = os.path.join(PAPKA, "static")
    versiya = str(int(max((os.path.getmtime(os.path.join(statik, f)) for f in os.listdir(statik)), default=0)))
    env.globals.update(MENYU=MENYU, MENYU_GURUH=MENYU_GURUH, V=versiya, TURLAR=TURLAR, HOLATLAR=HOLATLAR,
                       TUR_NOMI=TUR_NOMI, HOLAT_NOMI=HOLAT_NOMI,
                       QONGIROQ_HOLAT_NOMI=QONGIROQ_HOLAT_NOMI, TUGATDI_NOMI=TUGATDI_NOMI, TIL_NOMI=TIL_NOMI,
                       TILLAR=TILLAR, QONGIROQ_HOLATLARI=QONGIROQ_HOLATLARI, BUYURTMA_HOLATLARI=BUYURTMA_HOLATLARI,
                       BUYURTMA_HOLAT_NOMI=BUYURTMA_HOLAT_NOMI, LID_HOLATLARI=LID_HOLATLARI,
                       LID_HOLAT_NOMI=LID_HOLAT_NOMI, LID_MANBALAR=LID_MANBALAR,
                       mazmun_qatorlari=mazmun_qatorlari, urlencode=urlencode)

    app.mount("/static", StaticFiles(directory=os.path.join(PAPKA, "static")), name="static")

    def render(request: Request, nom: str, *, status: int = 200, bolim: str = "", **ctx) -> HTMLResponse:
        sess = getattr(request.state, "sessiya", None)
        html = env.get_template(nom).render(user=sess.user if sess else "", csrf=sess.csrf if sess else "",
                                            bolim=bolim, **ctx)
        return HTMLResponse(html, status_code=status)

    def joriy(request: Request) -> auth.Sessiya:
        sess = app.state.sessiyalar.ol(request.cookies.get(COOKIE))
        if sess is None:
            raise _KirishKerak()
        request.state.sessiya = sess
        return sess

    def csrf_tekshir(sess: auth.Sessiya, token: str) -> None:
        if not auth.teng(sess.csrf, token):
            raise _Xato(403, "Xavfsizlik tokeni (CSRF) noto'g'ri yoki eskirgan. Sahifani yangilab qayta urining.")

    def ip_of(request: Request) -> str:
        return request.client.host if request.client else "?"

    # ── xatolar ──
    @app.exception_handler(_KirishKerak)
    async def _kirish_kerak(request: Request, exc: _KirishKerak):
        keyin = request.url.path if request.method == "GET" and request.url.path != "/" else ""
        url = "/login" + (f"?{urlencode({'keyin': keyin})}" if keyin else "")
        return RedirectResponse(url, status_code=303)

    @app.exception_handler(_Xato)
    async def _xato(request: Request, exc: _Xato):
        return render(request, "xato.html", status=exc.status, sarlavha="Xato", xabar=exc.matn)

    @app.exception_handler(StarletteHTTPException)
    async def _http_xato(request: Request, exc: StarletteHTTPException):
        matn = {404: "Sahifa topilmadi.", 405: "Bu amal ruxsat etilmagan."}.get(exc.status_code, "Xato.")
        return render(request, "xato.html", status=exc.status_code, sarlavha="Xato", xabar=matn)

    # ── xavfsizlik sarlavhalari va kirish logi (raqamlar yashirilgan) ──
    @app.middleware("http")
    async def _sarlavhalar(request: Request, call_next):
        t0 = time.perf_counter()
        resp = await call_next(request)
        resp.headers.setdefault("Content-Security-Policy", CSP)
        resp.headers.setdefault("X-Content-Type-Options", "nosniff")
        resp.headers.setdefault("X-Frame-Options", "DENY")
        resp.headers.setdefault("Referrer-Policy", "same-origin")
        if not request.url.path.startswith("/static/"):
            resp.headers["Cache-Control"] = "no-store"
        yol = request.url.path + (f"?{request.url.query}" if request.url.query else "")
        yol = re.sub(r"kalit=[^&]*", "kalit=***", re.sub(r"^/mcp/[^/?]+", "/mcp/***", yol))   # MCP kaliti logga tushmaydi
        kirish_log.info("%s %s %s %.0fms ip=%s", request.method, auth.raqam_yashir(yol)[:300], resp.status_code,
                        (time.perf_counter() - t0) * 1000, ip_of(request))
        return resp

    @app.get("/healthz", response_class=PlainTextResponse)
    def healthz():
        return "ok"

    # ── kirish / chiqish ──
    def _login_sahifa(request: Request, *, status: int = 200, xabar: str = "", keyin: str = "") -> HTMLResponse:
        token = secrets.token_urlsafe(24)
        resp = render(request, "login.html", status=status, sarlavha="Kirish", login_csrf=token, xabar=xabar,
                      keyin=_xavfsiz_keyin(keyin) if keyin else "", sozlangan=s.sozlangan)
        resp.set_cookie(LOGIN_COOKIE, token, max_age=1800, path="/login", httponly=True, samesite="strict",
                        secure=s.cookie_secure or request.url.scheme == "https")
        return resp

    @app.get("/login")
    def login_get(request: Request, keyin: str = ""):
        if app.state.sessiyalar.ol(request.cookies.get(COOKIE)):
            return RedirectResponse(_xavfsiz_keyin(keyin), status_code=303)
        return _login_sahifa(request, keyin=keyin)

    @app.post("/login")
    def login_post(request: Request, user: Annotated[str, Form()] = "", parol: Annotated[str, Form()] = "",
                   csrf: Annotated[str, Form()] = "", keyin: Annotated[str, Form()] = ""):
        ip = ip_of(request)
        kut = app.state.cheklov.kutish_s(ip)
        if kut:
            log.warning("dashboard login bloklangan ip=%s (%s s)", ip, kut)
            return _login_sahifa(request, status=429, keyin=keyin,
                                 xabar=f"Juda ko'p xato urinish. {max(1, kut // 60)} daqiqadan keyin urinib ko'ring.")
        if not auth.teng(request.cookies.get(LOGIN_COOKIE), csrf):
            return _login_sahifa(request, status=403, keyin=keyin,
                                 xabar="Forma eskirgan (CSRF). Sahifa yangilandi, qayta kiriting.")
        if not s.sozlangan:
            return _login_sahifa(request, status=503, keyin=keyin, xabar="Dashboard sozlanmagan.")
        user = (user or "").strip()[: auth.MAX_LOGIN_UZUNLIGI]
        parol_ok = auth.parol_tekshir(parol or "", s.parol_hash)    # login noto'g'ri bo'lsa ham (vaqt bir xil)
        if not (auth.teng(user, s.user) and parol_ok):
            app.state.cheklov.xato(ip)
            log.warning("dashboard login xato ip=%s", ip)            # fail2ban shu qatorni ushlay oladi
            return _login_sahifa(request, status=401, keyin=keyin, xabar="Login yoki parol noto'g'ri.")
        app.state.cheklov.muvaffaqiyat(ip)
        sess = app.state.sessiyalar.yarat(s.user)
        log.info("dashboard login ok ip=%s", ip)
        resp = RedirectResponse(_xavfsiz_keyin(keyin), status_code=303)
        resp.set_cookie(COOKIE, sess.token, max_age=int(s.sessiya_soat * 3600), path="/", httponly=True,
                        samesite="lax", secure=s.cookie_secure or request.url.scheme == "https")
        resp.delete_cookie(LOGIN_COOKIE, path="/login")
        return resp

    @app.post("/chiqish")
    def chiqish(request: Request, csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        app.state.sessiyalar.ochir(sess.token)
        resp = RedirectResponse("/login", status_code=303)
        resp.delete_cookie(COOKIE, path="/")
        return resp

    # ── bosh sahifa ──
    @app.get("/")
    def bosh(request: Request):
        joriy(request)
        bu_kun = bugun()
        kun_bosh, hafta_bosh = bu_kun.isoformat(), (bu_kun - timedelta(days=6)).isoformat()
        ogohlar = []
        try:
            q_bugun, q_hafta = jurnal.hisob(kun_bosh), jurnal.hisob(hafta_bosh)
            xato_24 = jurnal.hisob(iso(hozir() - timedelta(hours=24)))["xato"]
        except MavjudEmas as e:
            q_bugun = q_hafta = None
            xato_24 = 0
            ogohlar.append(str(e))
        try:
            b_bugun, b_sanoq = buyurtma.bugun(kun_bosh), buyurtma.sanoq()
        except MavjudEmas as e:
            b_bugun, b_sanoq = {"soni": 0, "summa": 0, "bekor": 0, "kutadi": 0}, {}
            ogohlar.append(str(e))
        try:
            m_bugun, m_hafta, m_ochiq = murojaat.hisob(kun_bosh), murojaat.hisob(hafta_bosh), murojaat.ochiq_hisob()
        except MavjudEmas as e:
            m_bugun = m_hafta = m_ochiq = {}
            ogohlar.append(str(e))
        try:
            l_sanoq = lidlar.sanoq()
        except MavjudEmas as e:
            l_sanoq = {}
            ogohlar.append(str(e))
        return render(request, "bosh.html", bolim="/", sarlavha="Bosh sahifa", q_bugun=q_bugun, q_hafta=q_hafta,
                      xato_24=xato_24, b_bugun=b_bugun, b_sanoq=b_sanoq, m_bugun=m_bugun, m_hafta=m_hafta,
                      m_ochiq=m_ochiq, l_sanoq=l_sanoq, dialer_yoqiq=dialer_yoqiq(), ogohlar=ogohlar, bugun=kun_bosh)

    # ── buyurtmalar ──
    def _buyurtma_filtr(holat: str, tel: str, sana_dan: str, sana_gacha: str) -> dict:
        dan, gacha = sana(sana_dan), sana(sana_gacha)
        return {"holat": holat if holat in BUYURTMA_HOLATLARI else "", "tel": raqamlar(tel),
                "sana_dan": dan.isoformat() if dan else "", "sana_gacha": gacha.isoformat() if gacha else ""}

    @app.get("/buyurtmalar")
    def buyurtmalar(request: Request, holat: str = "", tel: str = "", sana_dan: str = "", sana_gacha: str = "",
                    sahifa: str = "1"):
        joriy(request)
        filtr = _buyurtma_filtr(holat, tel, sana_dan, sana_gacha)
        n = _sahifa_raqami(sahifa)
        xabar = ""
        try:
            rows, jami, summa = buyurtma.royxat(holat=filtr["holat"], tel=filtr["tel"], dan=sana(sana_dan),
                                                gacha=sana(sana_gacha), limit=SAHIFA, offset=(n - 1) * SAHIFA)
            sanoq = buyurtma.sanoq()
            kutadi = buyurtma.bugun(iso(hozir()))["kutadi"]
        except MavjudEmas as e:
            rows, jami, summa, sanoq, kutadi, xabar = [], 0, 0, {}, 0, str(e)
        return render(request, "buyurtmalar.html", bolim="/buyurtmalar", sarlavha="Buyurtmalar", rows=rows,
                      jami=jami, summa=summa, sanoq=sanoq, kutadi=kutadi, filtr=filtr, sahifa=n,
                      sahifalar=max(1, -(-jami // SAHIFA)), qs={k: v for k, v in filtr.items() if v}, xabar=xabar)

    @app.get("/buyurtmalar/eksport.csv")
    def buyurtma_csv(request: Request, holat: str = "", tel: str = "", sana_dan: str = "", sana_gacha: str = "",
                     ajratgich: str = "nuqtali_vergul"):
        joriy(request)
        filtr = _buyurtma_filtr(holat, tel, sana_dan, sana_gacha)
        try:
            matn = buyurtma.csv(holat=filtr["holat"], tel=filtr["tel"], dan=sana(sana_dan), gacha=sana(sana_gacha),
                                ajratgich="," if ajratgich == "vergul" else ";")
        except MavjudEmas as e:
            raise _Xato(503, str(e)) from None
        nom = f"buyurtmalar_{filtr['holat'] or 'hammasi'}_{bugun().isoformat()}.csv"
        return Response(matn.encode("utf-8"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{nom}"'})

    def _buyurtma_sahifa(request: Request, bid: int, *, status: int = 200, xabar: str = "", ok: bool = False):
        try:
            b = buyurtma.ol(bid)
        except MavjudEmas as e:
            raise _Xato(503, str(e)) from None
        if b is None:
            raise _Xato(404, "Buyurtma topilmadi.")
        qong = None
        if b.get("call_id"):
            try:
                qong = jurnal.ol(b["call_id"])
            except MavjudEmas:
                qong = None
        farqli = bool(b.get("phone")) and raqamlar(b["phone"])[-9:] != raqamlar(b.get("telefon"))[-9:]
        return render(request, "buyurtma.html", status=status, bolim="/buyurtmalar", sarlavha=f"Buyurtma #{bid}",
                      b=b, qong=qong, farqli=farqli, xabar=xabar, ok=ok)

    @app.get("/buyurtmalar/{bid:int}")
    def buyurtma_bitta(request: Request, bid: int, ok: str = ""):
        joriy(request)
        return _buyurtma_sahifa(request, bid, ok=ok == "1")

    @app.post("/buyurtmalar/{bid:int}/holat")
    def buyurtma_holat(request: Request, bid: int, holat: Annotated[str, Form()] = "",
                       izoh: Annotated[str, Form()] = "", csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        try:
            b = buyurtma.ol(bid)
        except MavjudEmas as e:
            raise _Xato(503, str(e)) from None
        if b is None:
            raise _Xato(404, "Buyurtma topilmadi.")
        if holat not in BUYURTMA_HOLATLARI:
            return _buyurtma_sahifa(request, bid, status=400, xabar="Noto'g'ri holat.")
        if len(izoh or "") > 2000:
            return _buyurtma_sahifa(request, bid, status=400, xabar="Izoh 2000 belgidan uzun bo'lmasin.")
        try:
            sunop_buyurtma.holat_ozgartir(bid, holat, _toza_kop(izoh), path=s.db_path)
        except sqlite3.Error as e:
            raise _Xato(503, f"buyurtma yozilmadi ({type(e).__name__})") from None
        log.info("buyurtma #%s holati: %s -> %s (%s)", bid, b["holat"], holat, sess.user)
        return RedirectResponse(f"/buyurtmalar/{bid}?ok=1", status_code=303)

    # ── qo'ng'iroqlar ──
    @app.get("/qongiroqlar")
    def qongiroqlar(request: Request, sana_dan: str = "", sana_gacha: str = "", til: str = "", holat: str = "",
                    tel: str = "", sahifa: str = "1"):
        joriy(request)
        dan, gacha = sana(sana_dan), sana(sana_gacha)
        til = til if til in TILLAR else ""
        holat = holat if holat in QONGIROQ_HOLATLARI else ""
        tel = raqamlar(tel)
        n = _sahifa_raqami(sahifa)
        filtr = {"sana_dan": dan.isoformat() if dan else "", "sana_gacha": gacha.isoformat() if gacha else "",
                 "til": til, "holat": holat, "tel": tel}
        xabar = ""
        try:
            rows, jami = jurnal.royxat(dan=dan, gacha=gacha, til=til, holat=holat, tel=tel, limit=SAHIFA,
                                       offset=(n - 1) * SAHIFA)
            msoni = murojaat.call_soni([r["id"] for r in rows])
        except MavjudEmas as e:
            rows, jami, msoni, xabar = [], 0, {}, str(e)
        return render(request, "qongiroqlar.html", bolim="/qongiroqlar", sarlavha="Qo'ng'iroqlar", rows=rows,
                      jami=jami, msoni=msoni, filtr=filtr, sahifa=n, sahifalar=max(1, -(-jami // SAHIFA)),
                      qs={k: v for k, v in filtr.items() if v}, xabar=xabar)

    @app.get("/qongiroqlar/{call_id}")
    def qongiroq(request: Request, call_id: str):
        joriy(request)
        if not re.fullmatch(r"[\w\-.:]{1,80}", call_id):
            raise _Xato(404, "Qo'ng'iroq topilmadi.")
        try:
            c = jurnal.ol(call_id)
        except MavjudEmas as e:
            raise _Xato(503, str(e)) from None
        if c is None:
            raise _Xato(404, "Qo'ng'iroq topilmadi.")
        try:
            mlar, _, _ = murojaat.royxat(call_id=call_id, limit=100)
            blar, _, _ = buyurtma.royxat(call_id=call_id, limit=100)
        except MavjudEmas:
            mlar, blar = [], []
        yozuv = yozuv_yol(yozuv_papka(), call_id) is not None
        return render(request, "qongiroq.html", bolim="/qongiroqlar", sarlavha="Qo'ng'iroq", c=c, mlar=mlar,
                      blar=blar, yozuv=yozuv, tel=raqamlar(c.get("phone")))

    @app.get("/qongiroqlar/{call_id}/yozuv")
    def qongiroq_yozuv(request: Request, call_id: str):
        joriy(request)
        yol = yozuv_yol(yozuv_papka(), call_id)
        if yol is None:
            raise _Xato(404, "Yozuv topilmadi.")
        return FileResponse(yol, media_type="audio/wav",
                            headers={"Content-Disposition": f'inline; filename="{call_id}.wav"'})

    # ── murojaatlar ──
    @app.get("/murojaatlar")
    def murojaatlar(request: Request, turi: str = "", holat: str = "", sahifa: str = "1"):
        joriy(request)
        turi = turi if turi in TURLAR else ""
        holat = holat if holat in HOLATLAR or holat == "ochiq" else ""
        n = _sahifa_raqami(sahifa)
        xabar = ""
        try:
            rows, jami, jadval = murojaat.royxat(turi=turi, holat=holat, limit=SAHIFA, offset=(n - 1) * SAHIFA)
            ochiq = murojaat.ochiq_hisob()
        except MavjudEmas as e:
            rows, jami, jadval, ochiq, xabar = [], 0, True, {}, str(e)
        return render(request, "murojaatlar.html", bolim="/murojaatlar", sarlavha="Murojaatlar", rows=rows,
                      jami=jami, jadval=jadval, ochiq=ochiq, turi=turi, holat=holat, sahifa=n,
                      sahifalar=max(1, -(-jami // SAHIFA)), qs={k: v for k, v in (("turi", turi), ("holat", holat))
                                                                   if v}, xabar=xabar)

    @app.get("/murojaatlar/eksport.csv")
    def murojaat_csv(request: Request, turi: str = "", holat: str = "", ajratgich: str = "nuqtali_vergul"):
        joriy(request)
        turi = turi if turi in TURLAR else ""
        holat = holat if holat in HOLATLAR or holat == "ochiq" else ""
        try:
            matn = murojaat.csv(turi=turi, holat=holat, ajratgich="," if ajratgich == "vergul" else ";")
        except MavjudEmas as e:
            raise _Xato(503, str(e)) from None
        nom = f"murojaatlar_{turi or 'hammasi'}_{bugun().isoformat()}.csv"
        return Response(matn.encode("utf-8"), media_type="text/csv; charset=utf-8",
                        headers={"Content-Disposition": f'attachment; filename="{nom}"'})

    def _murojaat_sahifa(request: Request, mid: int, *, status: int = 200, xabar: str = "", ok: bool = False):
        try:
            m = murojaat.ol(mid)
        except MavjudEmas as e:
            raise _Xato(503, str(e)) from None
        if m is None:
            raise _Xato(404, "Murojaat topilmadi.")
        qong = None
        if m.get("call_id"):
            try:
                qong = jurnal.ol(m["call_id"])
            except MavjudEmas:
                qong = None
        return render(request, "murojaat.html", status=status, bolim="/murojaatlar", sarlavha=f"Murojaat #{mid}",
                      m=m, qong=qong, otishlar=OTISHLAR.get(m.get("holat"), ()), xabar=xabar, ok=ok,
                      tel=raqamlar(m.get("phone")))

    @app.get("/murojaatlar/{mid:int}")
    def murojaat_bitta(request: Request, mid: int, ok: str = ""):
        joriy(request)
        return _murojaat_sahifa(request, mid, ok=ok == "1")

    @app.post("/murojaatlar/{mid:int}/holat")
    def murojaat_holat(request: Request, mid: int, holat: Annotated[str, Form()] = "",
                       izoh: Annotated[str, Form()] = "", csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        try:
            murojaat.holat_ozgartir(mid, holat, izoh, sess.user)
        except LookupError:
            raise _Xato(404, "Murojaat topilmadi.") from None
        except ValueError as e:
            return _murojaat_sahifa(request, mid, status=400, xabar=str(e))
        except MavjudEmas as e:
            raise _Xato(503, str(e)) from None
        return RedirectResponse(f"/murojaatlar/{mid}?ok=1", status_code=303)

    # ── mijozlar ──
    @app.get("/mijozlar")
    def mijozlar(request: Request, tel: str = ""):
        joriy(request)
        tel = raqamlar(tel)
        xabar = ""
        qlar, mlar, blar, royxat = [], [], [], []
        try:
            if len(tel) >= 5:
                qlar, _ = jurnal.royxat(tel=tel, limit=500)
                mlar, _, _ = murojaat.royxat(tel=tel, limit=500)
                blar, _, _ = buyurtma.royxat(tel=tel, limit=500)
            else:
                royxat = jurnal.mijozlar()
        except MavjudEmas as e:
            xabar = str(e)
        return render(request, "mijozlar.html", bolim="/mijozlar", sarlavha="Mijozlar", tel=tel, qlar=qlar,
                      mlar=mlar, blar=blar, royxat=royxat, xabar=xabar)

    # ── kampaniyalar: kompaniyalar (Excel ro'yxat) va qaytgan mijozlar bo'yicha natija ──
    @app.get("/kampaniya")
    def kampaniya(request: Request):
        joriy(request)
        from sunop import ledbot
        xabar, d = "", {"rows": [], "baza": [], "bugun": {}}
        try:
            d = ledbot.kampaniya_jadvali(s.db_path)
        except (sqlite3.Error, OSError) as e:
            xabar = f"ma'lumot o'qilmadi ({type(e).__name__})"
        return render(request, "kampaniya.html", bolim="/kampaniya", sarlavha="Kampaniyalar", xabar=xabar, **d)

    # ── lidlar: chiquvchi qo'ng'iroq navbati ──
    def lid_qosh(telefon, ism, manba, sorov, izoh, *, manba_standart: str = "boshqa") -> tuple[str, str | None]:
        """(natija, job_id). natija: 'ok' | 'takror' | 'raqam_notogri'. Raqam 9 xonali mahalliy ko'rinishda
        saqlanadi (dialer shuni kutadi). add_job takrorni (navbatda bor / 30 kunda gaplashgan) None bilan qaytaradi."""
        l9 = local9(_toza(telefon, 40))
        if not l9:
            return "raqam_notogri", None
        ism = _toza(ism, 100)
        manba = _toza(manba, 30).lower()
        ctx = {"ism": ism.split()[0] if ism else "", "manba": manba if manba in LID_MANBALAR else manba_standart,
               "sorov": _toza(sorov, 300), "izoh": _toza(izoh, 300), "sana": bugun().isoformat()}
        try:
            job_id = sunop_jurnal.add_job(l9, ism, None, ctx, path=s.db_path)
        except sqlite3.Error as e:
            raise MavjudEmas(f"lid yozilmadi ({type(e).__name__})") from None
        return ("ok", job_id) if job_id else ("takror", None)

    def _lidlar_sahifa(request: Request, *, status: int = 200, xabar: str = "", ok: bool = False, holat: str = "",
                       sahifa: int = 1):
        holat = holat if holat in LID_HOLATLARI else ""
        try:
            rows, jami = lidlar.royxat(holat=holat, limit=SAHIFA, offset=(sahifa - 1) * SAHIFA)
            sanoq = lidlar.sanoq()
        except MavjudEmas as e:
            rows, jami, sanoq, xabar, ok = [], 0, {}, str(e), False
        return render(request, "lidlar.html", status=status, bolim="/lidlar", sarlavha="Lidlar", rows=rows,
                      jami=jami, sanoq=sanoq, holat=holat, sahifa=sahifa, sahifalar=max(1, -(-jami // SAHIFA)),
                      qs={"holat": holat} if holat else {}, xabar=xabar, ok=ok, dialer_yoqiq=dialer_yoqiq(),
                      lid_max=LID_CSV_MAX)

    @app.get("/lidlar")
    def lidlar_royxat(request: Request, holat: str = "", sahifa: str = "1"):
        joriy(request)
        return _lidlar_sahifa(request, holat=holat, sahifa=_sahifa_raqami(sahifa))

    @app.post("/lidlar")
    def lidlar_qosh(request: Request, telefon: Annotated[str, Form()] = "", ism: Annotated[str, Form()] = "",
                    manba: Annotated[str, Form()] = "", sorov: Annotated[str, Form()] = "",
                    izoh: Annotated[str, Form()] = "", csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        try:
            natija, job_id = lid_qosh(telefon, ism, manba, sorov, izoh)
        except MavjudEmas as e:
            return _lidlar_sahifa(request, status=503, xabar=str(e))
        if natija == "raqam_notogri":
            return _lidlar_sahifa(request, status=400, xabar="Telefon raqami noto'g'ri. Masalan: 90 123 45 67 yoki "
                                                              "+998 90 123 45 67.")
        if natija == "takror":
            return _lidlar_sahifa(request, xabar="Bu raqam qo'shilmadi: u navbatda allaqachon bor yoki oxirgi 30 "
                                                 "kunda o'zi qo'ng'iroq qilib gaplashgan.")
        log.info("lid qo'shildi (dashboard, %s) job=%s", sess.user, job_id)
        return _lidlar_sahifa(request, ok=True, xabar="Lid navbatga qo'shildi.")

    def _lid_csv_oqi(raw: bytes) -> dict:
        matn = raw.decode("utf-8-sig")
        birinchi = matn.split("\n", 1)[0]
        ajr = ";" if birinchi.count(";") > birinchi.count(",") else ("\t" if "\t" in birinchi else ",")
        rd = csv.reader(io.StringIO(matn), delimiter=ajr)
        sarlavha = next(rd, None)
        if not sarlavha:
            raise ValueError("fayl bo'sh")
        ust = {(h or "").strip().lower(): i for i, h in enumerate(sarlavha)}

        def ol(qator, *nomlar):
            for nom in nomlar:
                i = ust.get(nom)
                if i is not None and i < len(qator):
                    return qator[i]
            return ""
        if not any(k in ust for k in ("telefon", "phone", "tel")):
            raise ValueError("'telefon' (yoki 'phone') ustuni topilmadi — birinchi qatorda ustun nomlari bo'lsin")
        natija = {"qoshildi": 0, "takror": 0, "notogri": 0, "otkazildi": 0}
        for i, q in enumerate(rd):
            if not any((x or "").strip() for x in q):
                continue
            if i >= LID_CSV_MAX:
                natija["otkazildi"] += 1
                continue
            r, _ = lid_qosh(ol(q, "telefon", "phone", "tel"), ol(q, "ism", "name"), ol(q, "manba"),
                            ol(q, "sorov"), ol(q, "izoh"))
            natija[{"ok": "qoshildi", "takror": "takror", "raqam_notogri": "notogri"}[r]] += 1
        return natija

    @app.post("/lidlar/csv")
    def lidlar_csv(request: Request, fayl: Annotated[UploadFile | None, File()] = None,
                   csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        if fayl is None or not fayl.filename:
            return _lidlar_sahifa(request, status=400, xabar="CSV fayl tanlanmadi.")
        raw = fayl.file.read(LID_CSV_BAYT + 1)
        if len(raw) > LID_CSV_BAYT:
            return _lidlar_sahifa(request, status=413, xabar="Fayl juda katta (1 MB gacha).")
        try:
            n = _lid_csv_oqi(raw)
        except UnicodeDecodeError:
            return _lidlar_sahifa(request, status=400, xabar="Fayl UTF-8 kodlashda bo'lishi kerak.")
        except ValueError as e:
            return _lidlar_sahifa(request, status=400, xabar=f"CSV o'qilmadi: {e}")
        except MavjudEmas as e:
            return _lidlar_sahifa(request, status=503, xabar=str(e))
        log.info("lid CSV (%s): qo'shildi %s, takror %s, noto'g'ri %s, o'tkazildi %s", sess.user, n["qoshildi"],
                 n["takror"], n["notogri"], n["otkazildi"])
        xabar = (f"Qo'shildi: {n['qoshildi']}, takror: {n['takror']}, noto'g'ri raqam: {n['notogri']}"
                 + (f", {LID_CSV_MAX} qatordan keyingilari o'tkazib yuborildi: {n['otkazildi']}"
                    if n["otkazildi"] else "") + ".")
        return _lidlar_sahifa(request, ok=bool(n["qoshildi"]), xabar=xabar)

    # ── ochiq API: sayt formasi / Instagram integratsiyasi (sessiyasiz, X-Lid-Token bilan) ──
    @app.post("/api/lid")
    async def api_lid(request: Request):
        token = lid_token()
        if not token:                                        # sozlanmagan — endpoint yo'qdek
            return JSONResponse({"ok": False, "sabab": "topilmadi"}, status_code=404)
        if not app.state.api_cheklov.ruxsat(ip_of(request)):
            return JSONResponse({"ok": False, "sabab": "kop_sorov"}, status_code=429, headers={"Retry-After": "60"})
        if not hmac.compare_digest((request.headers.get("x-lid-token") or "").encode("utf-8"),
                                   token.encode("utf-8")):
            log.warning("api/lid: token noto'g'ri ip=%s", ip_of(request))
            return JSONResponse({"ok": False, "sabab": "token_notogri"}, status_code=401)
        try:
            if int(request.headers.get("content-length") or 0) > LID_API_BAYT:
                return JSONResponse({"ok": False, "sabab": "katta_sorov"}, status_code=413)
            raw = await request.body()
            body = json.loads(raw.decode("utf-8")) if 0 < len(raw) <= LID_API_BAYT else None
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            return JSONResponse({"ok": False, "sabab": "json_notogri"}, status_code=400)
        try:
            natija, job_id = await run_in_threadpool(
                lid_qosh, body.get("telefon"), body.get("ism"), body.get("manba"), body.get("sorov"),
                body.get("izoh"), manba_standart="boshqa" if body.get("manba") else "sayt")
        except MavjudEmas as e:
            log.warning("api/lid: %s", e)
            return JSONResponse({"ok": False, "sabab": "xizmat_xatosi"}, status_code=503)
        if natija == "raqam_notogri":
            return JSONResponse({"ok": False, "sabab": "raqam_notogri"}, status_code=422)
        if natija == "takror":
            return JSONResponse({"ok": False, "sabab": "takror"})
        log.info("lid qo'shildi (api) job=%s", job_id)
        return JSONResponse({"ok": True, "job_id": job_id})

    # ── bot skripti: o'zbekcha senariylar (ProAudit "Oltin senariylar" andozasi, 12-08) + mutaxassis rejimi (prompt) ──
    app.state.ai_yarat = _ai_yarat_standart(s.db_path)        # testlarda almashtiriladi (tarmoq yo'q)
    app.state.ai_qulf = threading.Lock()

    def _skript_hajm(sk: dict) -> dict:
        from sunop import prompts
        try:
            return prompts.hajm_tekshir(sk)[1]
        except Exception as e:  # noqa: BLE001 — sahifa baribir ochilsin
            log.warning("skript hajmi o'lchanmadi: %s", e)
            return {}

    def _senariy_sahifa(request: Request, sid: str, *, tahrir: bool = False, qoralama: dict | None = None,
                        xatolar=(), ok: str = "", status: int = 200, qoida_qoralama: list | None = None):
        from sunop import senariy as SN, skript
        sk = skript.joriy()
        saq = sk.get("senariylar") or {}
        tablar = [{"id": i, "nom": nom, "izoh": izoh, "ozgargan": i in saq} for i, nom, _, izoh in SN.SENARIYLAR]
        tablar.append({"id": "qoidalar", "nom": "Qoidalar", "izoh": "Bot hech qachon buzmaydigan qoidalar",
                       "ozgargan": bool(sk.get("qoidalar"))})
        ctx = dict(bolim="/skript", sarlavha="Bot skripti", tablar=tablar, sid=sid, tahrir=tahrir, ok=ok,
                   xatolar=list(xatolar), meta=sk.get("_meta") or {}, hajm=_skript_hajm(sk),
                   ai_band=app.state.ai_qulf.locked())
        if sid == "qoidalar":
            ctx.update(qoidalar=qoida_qoralama if qoida_qoralama is not None else list(sk.get("qoidalar") or []),
                       lim_qoida=skript.LIM_QOIDA, lim_qoida_matn=skript.LIM_QOIDA_MATN)
        else:
            sen = qoralama if qoralama is not None else SN.joriy(saq, sid)
            ctx.update(s=sen, ozgargan=sid in saq, yonalish=SN.YONALISH[sid], taklif=skript.taklif_ol(sid),
                       lim=dict(qadam=SN.LIM_QADAM, javob=SN.LIM_JAVOB, matn=SN.LIM_MATN, nom=SN.LIM_NOM,
                                maqsad=SN.LIM_MAQSAD))
        return render(request, "skript.html", status=status, **ctx)

    def _sid(v: str) -> str:
        from sunop import senariy as SN
        return v if v in SN.IDLAR or v == "qoidalar" else SN.IDLAR[0]

    @app.get("/skript")
    def skript_get(request: Request, s: str = "", tahrir: str = "", ok: str = ""):
        joriy(request)
        return _senariy_sahifa(request, _sid(s), tahrir=tahrir == "1" and s != "qoidalar",
                               ok=ok if ok in ("saqlandi", "qaytarildi", "standart", "qabul", "rad", "ai") else "")

    def _skript_saqla(request: Request, sess: auth.Sessiya, d: dict, izoh: str = ""):
        """Tekshiradi (matn + prompt hajmi), saqlaydi. (ok, xatolar, toza)."""
        from sunop import prompts, skript
        std = prompts.standart_bolimlar()
        toza, xato = skript.tekshir(d, std)
        if not xato:
            xato, _ = prompts.hajm_tekshir(toza)
        if xato:
            return False, xato, toza
        ok, xato = skript.saqla(toza, f"{sess.user} ({ip_of(request)}){izoh}", std)
        if ok:
            log.info("bot skripti saqlandi (%s): bo'limlar %s, senariylar %s, qoidalar %s%s", sess.user,
                     sorted(toza["bolimlar"]), sorted(toza["senariylar"]), len(toza["qoidalar"]), izoh)
        return ok, xato, toza

    def _joriy_nusxa() -> dict:
        from sunop import skript
        sk = skript.joriy()
        return {"bolimlar": dict(sk.get("bolimlar") or {}), "qoidalar": list(sk.get("qoidalar") or []),
                "senariylar": dict(sk.get("senariylar") or {})}

    def _senariy_formadan(forma) -> dict:
        from sunop import senariy as SN
        s = {"nom": str(forma.get("nom") or ""), "maqsad": str(forma.get("maqsad") or ""), "qadamlar": []}
        i = 0
        while f"q{i}_b" in forma and i < SN.LIM_QADAM + 5:
            q = {"bosqich": str(forma.get(f"q{i}_b") or ""), "operator": str(forma.get(f"q{i}_o") or ""), "javoblar": []}
            j = 0
            while f"q{i}_j{j}_m" in forma and j < SN.LIM_JAVOB + 3:
                q["javoblar"].append({"mijoz": str(forma.get(f"q{i}_j{j}_m") or ""),
                                      "operator": str(forma.get(f"q{i}_j{j}_o") or "")})
                j += 1
            s["qadamlar"].append(q)
            i += 1
        return s

    def _tuzilma(s: dict, amal: str) -> dict:
        """Tahrir tugmalari: bosqich qo'shish/o'chirish/surish, javob qo'shish/o'chirish (saqlamasdan)."""
        from sunop import senariy as SN
        qs = s["qadamlar"]
        bo = amal.split(":")
        try:
            n = [int(x) for x in bo[1:]]
        except ValueError:
            return s
        i = n[0] if n else len(qs) - 1
        if bo[0] == "qadam_qosh" and len(qs) < SN.LIM_QADAM:
            qs.insert(min(i + 1, len(qs)), {"bosqich": "", "operator": "", "javoblar": []})
        elif bo[0] == "qadam_ochir" and 0 <= i < len(qs):
            qs.pop(i)
        elif bo[0] == "yuqori" and 0 < i < len(qs):
            qs[i - 1], qs[i] = qs[i], qs[i - 1]
        elif bo[0] == "pastga" and 0 <= i < len(qs) - 1:
            qs[i + 1], qs[i] = qs[i], qs[i + 1]
        elif bo[0] == "javob_qosh" and 0 <= i < len(qs) and len(qs[i]["javoblar"]) < SN.LIM_JAVOB:
            qs[i]["javoblar"].append({"mijoz": "", "operator": ""})
        elif bo[0] == "javob_ochir" and len(n) == 2 and 0 <= i < len(qs) and 0 <= n[1] < len(qs[i]["javoblar"]):
            qs[i]["javoblar"].pop(n[1])
        return s

    @app.post("/skript/senariy")
    async def senariy_post(request: Request):
        sess = joriy(request)
        forma = await request.form()
        csrf_tekshir(sess, str(forma.get("csrf") or ""))
        sid = _sid(str(forma.get("s") or ""))
        if sid == "qoidalar":
            raise _Xato(400, "Noto'g'ri senariy.")
        s = _senariy_formadan(forma)
        amal = str(forma.get("amal") or "saqla")
        if amal != "saqla":
            return _senariy_sahifa(request, sid, tahrir=True, qoralama=_tuzilma(s, amal))
        d = _joriy_nusxa()
        d["senariylar"][sid] = s
        ok, xato, _ = await run_in_threadpool(_skript_saqla, request, sess, d, f" · senariy {sid}")
        if not ok:
            return _senariy_sahifa(request, sid, tahrir=True, qoralama=s, xatolar=xato, status=400)
        return RedirectResponse(f"/skript?{urlencode({'s': sid, 'ok': 'saqlandi'})}", status_code=303)

    @app.post("/skript/senariy/standart")
    def senariy_standart(request: Request, s: Annotated[str, Form()] = "", csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        sid = _sid(s)
        d = _joriy_nusxa()
        d["senariylar"].pop(sid, None)
        ok, xato, _ = _skript_saqla(request, sess, d, f" · senariy {sid} standartga")
        if not ok:
            return _senariy_sahifa(request, sid, xatolar=xato, status=400)
        return RedirectResponse(f"/skript?{urlencode({'s': sid, 'ok': 'standart'})}", status_code=303)

    @app.post("/skript/qoidalar")
    async def qoidalar_post(request: Request):
        sess = joriy(request)
        from sunop import skript
        forma = await request.form()
        csrf_tekshir(sess, str(forma.get("csrf") or ""))
        qoidalar, n = [], 0
        while f"q_matn_{n}" in forma and n < skript.LIM_QOIDA + 10:
            if not forma.get(f"q_ochir_{n}"):
                qoidalar.append({"tur": str(forma.get(f"q_tur_{n}") or "shart"), "matn": str(forma.get(f"q_matn_{n}") or "")})
            n += 1
        d = _joriy_nusxa()
        d["qoidalar"] = qoidalar
        ok, xato, _ = await run_in_threadpool(_skript_saqla, request, sess, d, " · qoidalar")
        if not ok:
            return _senariy_sahifa(request, "qoidalar", xatolar=xato, status=400, qoida_qoralama=qoidalar)
        return RedirectResponse("/skript?s=qoidalar&ok=saqlandi", status_code=303)

    @app.post("/skript/ai")
    async def skript_ai(request: Request, s: Annotated[str, Form()] = "", csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        from sunop import senariy as SN, skript
        sid = _sid(s)
        if sid == "qoidalar":
            raise _Xato(400, "Noto'g'ri senariy.")
        if not app.state.ai_qulf.acquire(blocking=False):
            return _senariy_sahifa(request, sid, xatolar=["AI hozir boshqa senariy ustida ishlayapti — bir daqiqadan "
                                                          "keyin qayta bosing."], status=429)
        try:
            joriy_s = SN.joriy(skript.joriy().get("senariylar"), sid)
            yangi, izoh = await run_in_threadpool(app.state.ai_yarat, sid, joriy_s)
        except Exception as e:  # noqa: BLE001
            log.warning("AI senariy yaratilmadi (%s): %r", sid, e)
            return _senariy_sahifa(request, sid, status=502, xatolar=[
                "AI javob bermadi yoki javobi yaroqsiz chiqdi. Birozdan keyin qayta urinib ko'ring."])
        finally:
            app.state.ai_qulf.release()
        skript.taklif_saqla(sid, yangi, izoh, sess.user)
        log.info("AI senariy taklifi tayyor (%s, %s): %s bosqich", sid, sess.user, len(yangi["qadamlar"]))
        return RedirectResponse(f"/skript?{urlencode({'s': sid, 'ok': 'ai'})}", status_code=303)

    @app.post("/skript/taklif")
    def skript_taklif(request: Request, s: Annotated[str, Form()] = "", amal: Annotated[str, Form()] = "",
                      csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        from sunop import skript
        sid = _sid(s)
        t = skript.taklif_ol(sid)
        if t is None:
            return RedirectResponse(f"/skript?{urlencode({'s': sid})}", status_code=303)
        if amal == "qabul":
            d = _joriy_nusxa()
            d["senariylar"][sid] = t["senariy"]
            ok, xato, _ = _skript_saqla(request, sess, d, f" · AI taklifi {sid}")
            if not ok:
                return _senariy_sahifa(request, sid, xatolar=xato, status=400)
        skript.taklif_ochir(sid)
        return RedirectResponse(f"/skript?{urlencode({'s': sid, 'ok': 'qabul' if amal == 'qabul' else 'rad'})}",
                                status_code=303)

    @app.get("/skript/docx")
    def skript_docx(request: Request):
        joriy(request)
        from sunop import senariy as SN, skript
        from .docx_yoz import senariylar_docx
        saq = skript.joriy().get("senariylar") or {}
        royxat = [(nom, SN.joriy(saq, i), i in saq) for i, nom, _, _ in SN.SENARIYLAR]
        b = senariylar_docx(royxat, hozir().strftime("%Y-%m-%d %H:%M"))
        nom = f"biolife_skript_{hozir():%Y%m%d}.docx"
        return Response(b, media_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        headers={"Content-Disposition": f'attachment; filename="{nom}"'})

    # mutaxassis rejimi: promptning inglizcha bo'limlari (oldingi "Skript" sahifasi)
    def _skript_sahifa(request: Request, *, status: int = 200, xatolar=(), ok: str = "", qoralama: dict | None = None):
        from sunop import prompts, skript
        saqlangan = skript.joriy()
        std = prompts.standart_bolimlar()
        manba = qoralama if qoralama is not None else saqlangan
        bolimlar = []
        for i, nom, izoh in skript.BOLIMLAR:
            matn = (manba.get("bolimlar") or {}).get(i) or std[i]
            bolimlar.append({"id": i, "nom": nom, "izoh": izoh, "matn": matn, "uzunlik": len(matn),
                             "ozgargan": i in (saqlangan.get("bolimlar") or {}),
                             "qoralama_ozgargan": matn.strip() != std[i].strip()})
        qoidalar = list(manba.get("qoidalar") or [])
        return render(request, "skript_prompt.html", status=status, bolim="/skript", sarlavha="Prompt (mutaxassis)",
                      bolimlar=bolimlar, qoidalar=qoidalar, bosh_qator=3, meta=saqlangan.get("_meta") or {},
                      hajm=_skript_hajm(saqlangan), xatolar=list(xatolar), ok=ok, lim_qoida=skript.LIM_QOIDA,
                      lim_qoida_matn=skript.LIM_QOIDA_MATN, lim_bolim=skript.LIM_BOLIM)

    @app.get("/skript/prompt")
    def skript_prompt_get(request: Request, ok: str = ""):
        joriy(request)
        return _skript_sahifa(request, ok=ok if ok in ("saqlandi", "qaytarildi") else "")

    @app.post("/skript/prompt")
    async def skript_prompt_post(request: Request):
        sess = joriy(request)
        from sunop import skript
        forma = await request.form()
        csrf_tekshir(sess, str(forma.get("csrf") or ""))
        d = {"bolimlar": {}, "qoidalar": [], "senariylar": _joriy_nusxa()["senariylar"]}
        for i in skript.IDLAR:
            if forma.get(f"std_{i}"):
                continue                                         # "standartga qaytarish" belgilangan
            d["bolimlar"][i] = str(forma.get(f"b_{i}") or "")
        n = 0
        while f"q_matn_{n}" in forma and n < skript.LIM_QOIDA + 10:
            if not forma.get(f"q_ochir_{n}"):
                d["qoidalar"].append({"tur": str(forma.get(f"q_tur_{n}") or "shart"),
                                      "matn": str(forma.get(f"q_matn_{n}") or "")})
            n += 1
        ok, xato, toza = await run_in_threadpool(_skript_saqla, request, sess, d)
        if not ok:
            qoralama = {"bolimlar": {**{k: v for k, v in d["bolimlar"].items() if v.strip()}}, "qoidalar": d["qoidalar"]}
            return _skript_sahifa(request, status=400, xatolar=xato, qoralama=qoralama)
        return RedirectResponse("/skript/prompt?ok=saqlandi", status_code=303)

    @app.get("/skript/korish")
    def skript_korish(request: Request, y: str = "in"):
        joriy(request)
        from sunop import personas, prompts
        y = y if y in ("in", "out", "qayta", "kompaniya") else "in"
        lead = {"out": {"ism": "Aziz", "manba": "instagram", "sorov": "suv"},
                "qayta": {"ism": "Aziz", "manba": "qayta", "manzil": "Chilonzor 19-kvartal"},
                "kompaniya": {"manba": "kompaniya", "kompaniya": "Alfa MChJ", "sorov": "IT kompaniyalar"}}.get(y)
        p = prompts.build_prompt(personas.ALL[0], "in" if y == "in" else "out", "998901234567", lead)
        return render(request, "skript_korish.html", bolim="/skript", sarlavha="Botga boradigan matn", y=y, matn=p,
                      uzunlik=len(p))

    @app.get("/skript/tarix")
    def skript_tarix(request: Request):
        joriy(request)
        from sunop import senariy as SN, skript
        nomlar = {i: nom for i, nom, _ in skript.BOLIMLAR}
        return render(request, "skript_tarix.html", bolim="/skript", sarlavha="Skript tarixi",
                      rows=skript.tarix(60), nomlar=nomlar, snomlar=SN.NOMI)

    @app.post("/skript/qaytar")
    def skript_qaytar(request: Request, nom: Annotated[str, Form()] = "", csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        from sunop import skript
        d = skript.tarixdan(nom)
        if d is None:
            raise _Xato(404, "Bu saqlangan holat topilmadi.")
        ok, xato, _ = _skript_saqla(request, sess, d, f" · qaytarildi {nom}")
        if not ok:
            return _skript_sahifa(request, status=400, xatolar=xato)
        return RedirectResponse("/skript?ok=qaytarildi", status_code=303)

    # ── Claude (MCP): ma'lumotni Claude'ga faqat o'qish uchun ulash ──
    def _tashqi_asos(request: Request) -> str:
        proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
        host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0].strip()
        if not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]{1,200}", host or "") or proto not in ("http", "https"):
            return ""
        return f"{proto}://{host}"

    def _claude_sahifa(request: Request, *, yangi: bool = False):
        from . import mcp
        k = mcp.kalit(yangi=yangi)
        asos = _tashqi_asos(request)
        return render(request, "claude.html", bolim="/claude", sarlavha="Claude'ga ulash",
                      manzil=f"{asos}/mcp/{k}" if asos else f"/mcp/{k}", asos=asos, yangi=yangi,
                      asboblar=[(n, d) for n, d, _, _ in mcp.ASBOBLAR], holat=app.state.mcp_holat,
                      tailnet=".ts.net" in asos,
                      misollar=MCP_MISOLLAR)

    @app.get("/claude")
    def claude_get(request: Request):
        joriy(request)
        return _claude_sahifa(request)

    @app.post("/claude/yangi")
    def claude_yangi(request: Request, csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        log.info("MCP kaliti yangilandi (%s, ip=%s)", sess.user, ip_of(request))
        return _claude_sahifa(request, yangi=True)

    async def _mcp(request: Request, kalit: str = ""):
        from . import mcp
        if not mcp.cheklov(ip_of(request)):
            return JSONResponse({"xato": "juda ko'p so'rov"}, status_code=429, headers={"Retry-After": "60"})
        a = request.headers.get("authorization") or ""
        k = kalit or (a[7:] if a.lower().startswith("bearer ") else "")
        if not mcp.togri(k):
            log.warning("mcp: kalit noto'g'ri ip=%s", ip_of(request))
            return JSONResponse({"xato": "MCP kalit noto'g'ri yoki yo'q"}, status_code=401,
                                headers={"WWW-Authenticate": 'Bearer realm="biolife"'})
        if request.method != "POST":
            return Response(status_code=405, headers={"Allow": "POST"})   # server-yuboruvchi oqim kerak emas
        try:
            if int(request.headers.get("content-length") or 0) > MCP_BAYT:
                return JSONResponse({"xato": "so'rov juda katta"}, status_code=413)
            raw = await request.body()
            m = json.loads(raw.decode("utf-8")) if 0 < len(raw) <= MCP_BAYT else None
        except (ValueError, UnicodeDecodeError):
            m = None
        if m is None:
            return JSONResponse({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "JSON o'qilmadi"}},
                                status_code=400)

        app.state.mcp_holat = {"oxirgi": hozir().strftime("%Y-%m-%d %H:%M"), "ip": ip_of(request),
                               "soni": app.state.mcp_holat.get("soni", 0) + 1}

        def ishla():
            if isinstance(m, list):
                return [r for r in (mcp.jarayon(s.db_path, x) for x in m[:20]) if r]
            return mcp.jarayon(s.db_path, m)
        javob = await run_in_threadpool(ishla)
        if not javob:
            return Response(status_code=202)
        return Response(json.dumps(javob, ensure_ascii=False, default=str), media_type="application/json")

    for yol in ("/mcp", "/mcp/{kalit}"):
        app.add_api_route(yol, _mcp, methods=["POST", "GET", "DELETE"], include_in_schema=False)

    return app
