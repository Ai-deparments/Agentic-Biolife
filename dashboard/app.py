"""
KUMUSH NUR dashboard: FastAPI ilovasi (sahifalar o'zbekcha, oddiy HTML, tashqi CDN yo'q).

Sahifalar: kirish, bosh sahifa, qo'ng'iroqlar, murojaatlar (shikoyat, qaytarish, b2b, savol, rop, hr), mijozlar,
mahsulotlar, tarkib tasdiqlash, sinxron holati. Hammasi kirishni talab qiladi (/login, /static, /healthz dan
tashqari); har POST — CSRF token bilan; chiqish Jinja autoescape bilan; javoblar keshlanmaydi (Cache-Control
no-store): telefon raqamlari brauzer keshida qolmaydi.

    from dashboard.app import create_app, Sozlama
    app = create_app()                       # .env (sunop.config) dan
"""

import logging
import os
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated
from urllib.parse import urlencode

from fastapi import FastAPI, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from jinja2 import Environment, FileSystemLoader
from starlette.exceptions import HTTPException as StarletteHTTPException

from . import auth
from .data import (HOLATLAR, OTISHLAR, QONGIROQ_HOLATLARI, TASHKENT_TZ, TILLAR, TURLAR, Jurnal, Katalog, KatalogBaza,
                   MavjudEmas, Murojaatlar, bugun, hozir, iso, mazmun_qatorlari, qiymat_matni, raqamlar, sana)

log = logging.getLogger("dashboard")
kirish_log = logging.getLogger("dashboard.kirish")

PAPKA = os.path.dirname(os.path.abspath(__file__))
COOKIE = "kn_sessiya"
LOGIN_COOKIE = "kn_kirish"                 # login formasi CSRF'i (sessiyadan oldin, double-submit)
SAHIFA = 50

MENYU = (("/", "Bosh sahifa"), ("/qongiroqlar", "Qo'ng'iroqlar"), ("/murojaatlar", "Murojaatlar"),
         ("/mijozlar", "Mijozlar"), ("/mahsulotlar", "Mahsulotlar"), ("/tarkib", "Tarkib tasdiqlash"),
         ("/sinxron", "Sinxron holati"))
TUR_NOMI = {"shikoyat": "Shikoyat", "qaytarish": "Qaytarish", "b2b": "B2B (perechisleniye)", "savol": "Savol",
            "rop": "ROP", "hr": "HR"}
HOLAT_NOMI = {"yangi": "Yangi", "jarayonda": "Jarayonda", "hal_qilindi": "Hal qilindi", "yopildi": "Yopildi",
              "ochiq": "Ochiq (yangi + jarayonda)"}
QONGIROQ_HOLAT_NOMI = {"tugadi": "Tugadi", "jim": "Jim (mijoz gapirmadi)", "xato": "Xato (tizim)",
                       "jarayonda": "Davom etmoqda"}
TUGATDI_NOMI = {"mijoz": "mijoz", "bot": "bot (xayrlashdi)", "jim": "jimlik", "uzildi": "aloqa uzildi",
                "qutqaruv": "qutqaruv (tizim xatosi)"}
TIL_NOMI = {"uz": "o'zbekcha", "ru": "ruscha", "en": "inglizcha"}
SOTILISH_NOMI = {"piece": "dona", "pack": "qadoq", "weight": "og'irlik", "meter": "metraj", "unknown": "noma'lum"}

CSP = ("default-src 'self'; style-src 'self'; img-src 'self' data:; script-src 'none'; object-src 'none'; "
       "form-action 'self'; frame-ancestors 'none'; base-uri 'none'")


@dataclass
class Sozlama:
    db_path: str
    snapshot_path: str
    user: str = ""
    parol_hash: str = ""
    cookie_secure: bool = False
    sessiya_soat: float = 8.0
    database_url: str = ""          # faqat CatalogDB'ga; sahifa va logga chiqmaydi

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

        snap = s("KATALOG_SNAPSHOT") or os.path.join(config.DATA_DIR, "katalog.json")
        if not os.path.isabs(snap):
            snap = os.path.join(config.BASE_DIR, snap)
        try:
            soat = float(s("DASHBOARD_SESSIYA_SOAT", "8") or 8)
        except ValueError:
            soat = 8.0
        return cls(db_path=config.DB_PATH, snapshot_path=snap, user=s("DASHBOARD_USER"),
                   parol_hash=s("DASHBOARD_PAROL_HASH"),
                   cookie_secure=s("DASHBOARD_COOKIE_SECURE", "0").lower() in ("1", "true", "yes", "ha"),
                   sessiya_soat=max(0.25, min(soat, 72.0)), database_url=s("DATABASE_URL"))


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


def create_app(sozlama: Sozlama | None = None, *, katalog_db=None, katalog_db_avto: bool = True, w1: bool = True,
               w2: bool = True) -> FastAPI:
    """sozlama — None bo'lsa .env dan. katalog_db: CatalogDB obyekti yoki KatalogBaza (sinovda soxta);
    None va katalog_db_avto=True — oxsync.db.CatalogDB (DATABASE_URL) dan, aks holda "mavjud emas"."""
    s = sozlama or Sozlama.muhitdan()
    app = FastAPI(title="KUMUSH NUR dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    app.state.sozlama = s
    app.state.sessiyalar = auth.Sessiyalar(bosh_turish_s=s.sessiya_soat * 3600,
                                           umumiy_s=max(s.sessiya_soat * 3, 24) * 3600)
    app.state.cheklov = auth.KirishCheklov()
    jurnal = Jurnal(s.db_path)
    murojaat = Murojaatlar(s.db_path, w1=w1)
    katalog = Katalog(s.snapshot_path, w2=w2)
    if isinstance(katalog_db, KatalogBaza):
        kb = katalog_db
    elif katalog_db is not None:
        kb = KatalogBaza(katalog_db)
    elif katalog_db_avto:
        kb = KatalogBaza.avto(s.database_url)
    else:
        kb = KatalogBaza(sabab="katalog bazasi mavjud emas")
    app.state.jurnal, app.state.murojaat, app.state.katalog, app.state.katalog_baza = jurnal, murojaat, katalog, kb

    env = Environment(loader=FileSystemLoader(os.path.join(PAPKA, "templates")), autoescape=True,
                      trim_blocks=True, lstrip_blocks=True)
    env.filters.update(vaqt=f_vaqt, davomiylik=f_davomiylik, pul=f_pul, yosh=f_yosh, tashqi_url=f_tashqi_url,
                       qiymat=qiymat_matni)
    env.globals.update(MENYU=MENYU, TURLAR=TURLAR, HOLATLAR=HOLATLAR, TUR_NOMI=TUR_NOMI, HOLAT_NOMI=HOLAT_NOMI,
                       QONGIROQ_HOLAT_NOMI=QONGIROQ_HOLAT_NOMI, TUGATDI_NOMI=TUGATDI_NOMI, TIL_NOMI=TIL_NOMI,
                       SOTILISH_NOMI=SOTILISH_NOMI, TILLAR=TILLAR, QONGIROQ_HOLATLARI=QONGIROQ_HOLATLARI,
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
            m_bugun, m_hafta, m_ochiq = murojaat.hisob(kun_bosh), murojaat.hisob(hafta_bosh), murojaat.ochiq_hisob()
        except MavjudEmas as e:
            m_bugun = m_hafta = m_ochiq = {}
            ogohlar.append(str(e))
        kat = katalog.holat()
        try:
            oxirgi_ok, sinxron_sabab = kb.oxirgi_ok(), ""
        except MavjudEmas as e:
            oxirgi_ok, sinxron_sabab = None, str(e)
        ok_dt = _dt(oxirgi_ok) if oxirgi_ok else None
        ok_yosh = (hozir() - ok_dt).total_seconds() / 60 if ok_dt else None
        return render(request, "bosh.html", bolim="/", sarlavha="Bosh sahifa", q_bugun=q_bugun, q_hafta=q_hafta,
                      xato_24=xato_24, m_bugun=m_bugun, m_hafta=m_hafta, m_ochiq=m_ochiq, kat=kat,
                      oxirgi_ok=oxirgi_ok, ok_yosh=ok_yosh, sinxron_sabab=sinxron_sabab, ogohlar=ogohlar,
                      bugun=kun_bosh)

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
        except MavjudEmas:
            mlar = []
        return render(request, "qongiroq.html", bolim="/qongiroqlar", sarlavha="Qo'ng'iroq", c=c, mlar=mlar,
                      tel=raqamlar(c.get("phone")))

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
        qlar, mlar, royxat = [], [], []
        try:
            if len(tel) >= 5:
                qlar, _ = jurnal.royxat(tel=tel, limit=500)
                mlar, _, _ = murojaat.royxat(tel=tel, limit=500)
            else:
                royxat = jurnal.mijozlar()
        except MavjudEmas as e:
            xabar = str(e)
        return render(request, "mijozlar.html", bolim="/mijozlar", sarlavha="Mijozlar", tel=tel, qlar=qlar,
                      mlar=mlar, royxat=royxat, xabar=xabar)

    # ── mahsulotlar ──
    @app.get("/mahsulotlar")
    def mahsulotlar(request: Request, q: str = "", filial: str = ""):
        joriy(request)
        q = (q or "").strip()[:200]
        kat = katalog.holat()
        joylar = katalog.joylar()
        kodlar = {str(j.get("code")) for j in joylar}
        filial = filial if filial in kodlar else ""
        natija, xabar = [], ""
        if q and kat.get("mavjud"):
            try:
                natija = katalog.qidir(q, filial=filial, limit=20)
            except MavjudEmas as e:
                xabar = str(e)
            except Exception as e:  # noqa: BLE001 — qidiruv xatosi sahifani yiqitmasin
                log.warning("katalog qidiruvi xatosi: %s", type(e).__name__)
                xabar = f"qidiruv xatosi ({type(e).__name__})"
        return render(request, "mahsulotlar.html", bolim="/mahsulotlar", sarlavha="Mahsulotlar", q=q,
                      filial=filial, joylar=joylar, kat=kat, natija=natija, xabar=xabar)

    # ── tarkib tasdiqlash ──
    @app.get("/tarkib")
    def tarkib(request: Request, ok: str = ""):
        joriy(request)
        try:
            navbat, sabab = kb.navbat("pending"), ""
        except MavjudEmas as e:
            navbat, sabab = [], str(e)
        for n in navbat:
            pid = n.get("_pid") or ""
            n["_mahsulot"] = (katalog.ol(pid) or (katalog.ol(f"ox:{pid}") if not pid.startswith("ox:") else None)
                              ) if pid else None
        return render(request, "tarkib.html", bolim="/tarkib", sarlavha="Tarkib tasdiqlash", navbat=navbat,
                      sabab=sabab, ok=ok)

    @app.post("/tarkib/{item_id}/qaror")
    def tarkib_qaror(request: Request, item_id: str, qaror: Annotated[str, Form()] = "",
                     izoh: Annotated[str, Form()] = "", mahsulot: Annotated[str, Form()] = "",
                     csrf: Annotated[str, Form()] = ""):
        sess = joriy(request)
        csrf_tekshir(sess, csrf)
        mahsulot = (mahsulot or "").strip()
        if qaror not in ("tasdiq", "rad") or not re.fullmatch(r"[\w\-:.]{1,80}", item_id) or (
                mahsulot and not re.fullmatch(r"[\w\-:.]{1,64}", mahsulot)):
            raise _Xato(400, "Noto'g'ri so'rov.")
        try:
            kb.qaror(item_id, qaror == "tasdiq", sess.user, (izoh or "").strip()[:500], mahsulot=mahsulot)
        except LookupError as e:
            raise _Xato(404, str(e)) from None
        except MavjudEmas as e:
            raise _Xato(503, str(e)) from None
        return RedirectResponse(f"/tarkib?ok={qaror}", status_code=303)

    # ── sinxron holati ──
    @app.get("/sinxron")
    def sinxron(request: Request):
        joriy(request)
        try:
            rows, holat, sabab = kb.sinxronlar(50), kb.holat(), ""
        except MavjudEmas as e:
            rows, holat, sabab = [], None, str(e)
        oxirgi_ok = (holat or {}).get("last_ok") if holat is not None else next(
            (r.get("finished_at") or r.get("started_at") for r in rows if r.get("ok")), None)
        ok_dt = _dt(oxirgi_ok) if oxirgi_ok else None
        ok_yosh = (hozir() - ok_dt).total_seconds() / 60 if ok_dt else None
        xatolar = [r for r in rows if r.get("ok") is False or (r.get("ok") is None and r.get("finished_at"))]
        return render(request, "sinxron.html", bolim="/sinxron", sarlavha="Sinxron holati", rows=rows, sabab=sabab,
                      holat=holat or {}, oxirgi_ok=oxirgi_ok, ok_yosh=ok_yosh, xatolar=xatolar, kat=katalog.holat())

    return app
