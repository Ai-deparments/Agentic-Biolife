"""
BIOLIFE: kompaniyalarga qo'ng'iroq — @Biolifeled_bot (egasi 2026-10-29).

  Aziz aka botga Excel (.xlsx) yoki CSV tashlaydi -> kompaniyalar bazaga (kompaniyalar jadvali, jurnal bazasida):
  nomi, soha, telefonlar (bir nechta), manzil. Ustunlar sarlavhadan taniladi (o'zbek/rus/ingliz); raqam bir xil bo'lsa
  takror qo'shilmaydi. Har kuni LED_NAVBAT_SOAT da tanlangan sohadan LED_KUNLIK ta kompaniya dialer navbatiga
  (dial_jobs, manba "kompaniya", context.telefonlar — birinchisi ko'tarmasa ikkinchisi). Kechqurun LED_HISOBOT_SOAT da
  hisobot: bugun nechta raqamga qo'ng'iroq qilindi, nechtasi ko'tardi, buyurtma, "keyinroq", qolgan — va "ertaga qaysi
  soha?" tugmalari. Buyruqlar: /holat, /sohalar, /soha <nom> (yoki "ertaga <nom>"), /hozir [soni], /yordam.

Bot faqat LEDBOT_CHATS dagi chatlarga javob beradi; boshqalarga chat ID'sini aytadi (administrator qo'shishi uchun).
Golden Pages yoki boshqa saytdan avtomatik yig'ish YO'Q: ro'yxat egasidan keladi (sotib olingan yoki o'zi tuzgan).
"""

import csv
import io
import json
import os
import re
import time
import urllib.parse
import urllib.request
from collections import Counter

from . import jurnal
from .business import KOMPANIYA_MANBA, now_tashkent
from .config import DATA_DIR, LED_HISOBOT_SOAT, LED_KUNLIK, LED_NAVBAT_SOAT, LEDBOT_CHATS, LEDBOT_TOKEN

SCHEMA = """
CREATE TABLE IF NOT EXISTS kompaniyalar (
    id         INTEGER PRIMARY KEY,
    nomi       TEXT NOT NULL,
    soha       TEXT DEFAULT '',
    tel1       TEXT NOT NULL UNIQUE,          -- birinchi raqam (9 xona) — takrorni shu bilan aniqlaymiz
    telefonlar TEXT DEFAULT '[]',             -- JSON: hamma raqamlar (9 xona)
    manzil     TEXT DEFAULT '',
    fayl       TEXT DEFAULT '',
    holat      TEXT DEFAULT 'yangi',          -- yangi | navbatda | otkazildi (avval qo'ng'iroq qilingan raqam)
    job_id     TEXT DEFAULT '',
    qoshilgan  TEXT,
    navbatga   TEXT
);
CREATE INDEX IF NOT EXISTS kompaniya_soha ON kompaniyalar(soha, holat);
CREATE TABLE IF NOT EXISTS led_sozlama (k TEXT PRIMARY KEY, v TEXT);
"""
PHONE_RE = re.compile(r"(?:\+?998)?[\s\-()]*(\d{2})[\s\-()]*(\d{3})[\s\-]*(\d{2})[\s\-]*(\d{2})(?!\d)")
OPERATOR_CODES = {"20", "33", "50", "55", "61", "62", "65", "66", "67", "69", "70", "71", "72", "73", "74", "75", "76",
                  "77", "78", "79", "88", "90", "91", "93", "94", "95", "97", "98", "99"}
HEAD = {   # sarlavha kalit so'zlari (kichik harfda, qism bo'yicha)
    "nomi": ("nom", "kompan", "tashkilot", "firma", "name", "company", "наимен", "назван", "компан", "организ"),
    "soha": ("soha", "faoliyat", "rubrik", "kategor", "sarlavha", "yo'nalish", "category", "рубрик", "категор",
             "деятель", "отрасл"),
    "tel": ("tel", "phone", "raqam", "mobil", "телеф", "номер"),
    "manzil": ("manzil", "address", "адрес"),
}
HELP = ("Kompaniyalar bo'yicha qo'ng'iroq boti.\n"
        "• Excel (.xlsx) yoki CSV tashlang: kompaniya nomi, soha, telefon(lar), manzil ustunlari bilan. Soha ustuni "
        "bo'lmasa — fayl izohiga (caption) soha nomini yozing.\n"
        "• /sohalar — bazadagi sohalar va qolgan kompaniyalar\n"
        "• /soha <nom> yoki \"ertaga <nom>\" — ertangi qo'ng'iroqlar sohasi\n"
        "• /hozir [soni] — tanlangan sohadan hozir navbatga qo'yish\n"
        "• /holat — bugungi hisobot")


def log(msg: str):
    print(f"  [{time.strftime('%H:%M:%S')}] [LEDBOT] {msg}", flush=True)


def init(path: str | None = None) -> None:
    with jurnal.connect(path) as con:
        con.executescript(SCHEMA)


def _get(k: str, path: str | None = None) -> str:
    with jurnal.connect(path) as con:
        r = con.execute("SELECT v FROM led_sozlama WHERE k=?", (k,)).fetchone()
    return r[0] if r else ""


def _set(k: str, v: str, path: str | None = None) -> None:
    with jurnal.connect(path) as con:
        con.execute("INSERT INTO led_sozlama (k, v) VALUES (?, ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, v))


# ── Fayl o'qish ──────────────────────────────────────────────────────────────────────────────────────────────────
def phones_in(text) -> list[str]:
    out = []
    for m in PHONE_RE.finditer(str(text or "")):
        p = "".join(m.groups())
        if p[:2] in OPERATOR_CODES and p not in out:
            out.append(p)
    return out


def read_file(name: str, data: bytes) -> list[list]:
    """.xlsx (birinchi varaq) yoki .csv (; yoki , bilan) -> qatorlar."""
    if name.lower().endswith((".xlsx", ".xlsm")):
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        ws = wb.worksheets[0]
        return [["" if c is None else c for c in row] for row in ws.iter_rows(values_only=True)]
    text = data.decode("utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    return [list(r) for r in csv.reader(io.StringIO(text), dialect)]


def _columns(header: list) -> dict[str, list[int]]:
    cols: dict[str, list[int]] = {k: [] for k in HEAD}
    for i, h in enumerate(header):
        t = str(h or "").strip().lower()
        if not t:
            continue
        for k, keys in HEAD.items():
            if any(x in t for x in keys):
                cols[k].append(i)
                break
    return cols


def parse_rows(rows: list[list], soha_default: str = "") -> list[dict]:
    """Sarlavhani dastlabki 10 qatordan topadi (nom va telefon ustuni bo'lgan birinchi qator). Sarlavha bo'lmasa:
    raqam bor ustunlar — telefon, birinchi matnli ustun — nom."""
    hdr_i, cols = -1, None
    for i, row in enumerate(rows[:10]):
        c = _columns(row)
        if c["nomi"] and c["tel"]:
            hdr_i, cols = i, c
            break
    if cols is None:
        sample = rows[:50]
        width = max((len(r) for r in sample), default=0)
        tel = [j for j in range(width) if sum(bool(phones_in(r[j] if j < len(r) else "")) for r in sample) >= 1]
        nom = [j for j in range(width) if j not in tel][:1]
        cols = {"nomi": nom, "soha": [], "tel": tel, "manzil": []}
    out = []
    for row in rows[hdr_i + 1:]:
        cell = lambda js: " ".join(str(row[j]).strip() for j in js if j < len(row) and str(row[j]).strip())  # noqa: E731
        phones = []
        for j in cols["tel"]:
            for p in phones_in(row[j] if j < len(row) else ""):
                if p not in phones:
                    phones.append(p)
        nomi = re.sub(r"\s+", " ", cell(cols["nomi"][:1]))[:120]
        if not phones or not nomi:
            continue
        out.append({"nomi": nomi, "soha": (cell(cols["soha"][:1]) or soha_default or "boshqa")[:80],
                    "telefonlar": phones[:3], "manzil": cell(cols["manzil"][:1])[:200]})
    return out


def import_rows(items: list[dict], fayl: str = "", path: str | None = None) -> dict:
    """Bazaga qo'shadi. Takror: tel1 yoki istalgan raqami bazada (kompaniyalar) bor bo'lsa."""
    init(path)
    added, dup, sohalar = 0, 0, Counter()
    ts = jurnal.now_iso()
    with jurnal.connect(path) as con:
        known = set()
        for (t,) in con.execute("SELECT telefonlar FROM kompaniyalar"):
            known.update(json.loads(t or "[]"))
        for it in items:
            if any(p in known for p in it["telefonlar"]):
                dup += 1
                continue
            con.execute("INSERT INTO kompaniyalar (nomi, soha, tel1, telefonlar, manzil, fayl, qoshilgan) "
                        "VALUES (?,?,?,?,?,?,?)", (it["nomi"], it["soha"], it["telefonlar"][0],
                                                   json.dumps(it["telefonlar"]), it["manzil"], fayl[:120], ts))
            known.update(it["telefonlar"])
            added += 1
            sohalar[it["soha"]] += 1
    return {"qoshildi": added, "takror": dup, "sohalar": dict(sohalar)}


# ── Navbat ───────────────────────────────────────────────────────────────────────────────────────────────────────
def sohalar(path: str | None = None) -> list[tuple[str, int, int]]:
    """[(soha, yangi, jami)] — yangisi ko'p bo'lgani birinchi."""
    init(path)
    with jurnal.connect(path) as con:
        rows = con.execute("SELECT soha, SUM(holat='yangi'), COUNT(*) FROM kompaniyalar GROUP BY soha "
                           "ORDER BY 2 DESC, 1").fetchall()
    return [(r[0], int(r[1] or 0), int(r[2])) for r in rows]


def match_soha(text: str, path: str | None = None) -> str:
    t = (text or "").strip().lower()
    if not t:
        return ""
    names = [s for s, _, _ in sohalar(path)]
    for s in names:
        if s.lower() == t:
            return s
    hits = [s for s in names if t in s.lower() or s.lower() in t]
    return hits[0] if len(hits) == 1 else ""


def navbatga(soha: str = "", limit: int = LED_KUNLIK, path: str | None = None) -> dict:
    """Sohadan (bo'sh — hammasidan) eng avval qo'shilgan 'yangi' kompaniyalarni dialer navbatiga."""
    init(path)
    q = "SELECT id, nomi, soha, telefonlar FROM kompaniyalar WHERE holat='yangi'"
    args: list = []
    if soha:
        q += " AND soha=?"
        args.append(soha)
    q += " ORDER BY id LIMIT ?"
    args.append(max(0, int(limit)))
    with jurnal.connect(path) as con:
        rows = con.execute(q, args).fetchall()
    navbat, otkazildi = 0, 0
    for kid, nomi, s, tel in rows:
        phones = json.loads(tel or "[]")
        ctx = {"manba": KOMPANIYA_MANBA, "kompaniya": nomi[:60], "sorov": (s or "")[:60], "telefonlar": phones}
        job = jurnal.add_job(phones[0], nomi[:80], None, ctx, path=path)
        with jurnal.connect(path) as con:
            if job:
                con.execute("UPDATE kompaniyalar SET holat='navbatda', job_id=?, navbatga=? WHERE id=?",
                            (job, jurnal.now_iso(), kid))
                navbat += 1
            else:                                           # bu raqamga avval qo'ng'iroq qilingan / navbatda bor
                con.execute("UPDATE kompaniyalar SET holat='otkazildi', navbatga=? WHERE id=?", (jurnal.now_iso(), kid))
                otkazildi += 1
    return {"navbatga": navbat, "otkazildi": otkazildi}


# ── Hisobot ──────────────────────────────────────────────────────────────────────────────────────────────────────
def hisobot(day: str | None = None, path: str | None = None) -> dict:
    """Bugungi (day = 'YYYY-MM-DD', Toshkent) kompaniya qo'ng'iroqlari."""
    init(path)
    day = day or now_tashkent().strftime("%Y-%m-%d")
    like = f"{day}%"
    with jurnal.connect(path) as con:
        jobs = {r[0]: r for r in con.execute(
            "SELECT j.id, j.status, j.attempts, j.updated_at, k.soha FROM kompaniyalar k JOIN dial_jobs j "
            "ON j.id = k.job_id")}
        today = [r for r in jobs.values() if (r[3] or "").startswith(day) and (r[2] or r[1] in ("gaplashildi",))]
        calls = {r[0]: r[1] for r in con.execute("SELECT id, job_id FROM calls WHERE started_at LIKE ? AND job_id != ''",
                                                 (like,)) if r[1] in jobs}

        def count(table: str, extra: str = "") -> int:
            try:
                rows = con.execute(f"SELECT call_id FROM {table} WHERE created_at LIKE ? {extra}", (like,)).fetchall()
            except Exception:  # noqa: BLE001 — jadval hali yo'q (bot hech narsa yozmagan)
                return 0
            return sum(1 for (c,) in rows if c in calls)

        buyurtma = count("buyurtmalar")
        keyinroq = count("murojaatlar", "AND turi='qayta_qongiroq'")
        qolgan = sum(1 for r in jobs.values() if r[1] in ("navbatda", "qayta", "terilmoqda"))
    sohalar_bugun = Counter(r[4] for r in today)
    return {"kun": day, "qilindi": len(today), "kotardi": sum(1 for r in today if r[1] == "gaplashildi"),
            "javobsiz": sum(1 for r in today if r[1] == "javobsiz"), "buyurtma": buyurtma, "keyinroq": keyinroq,
            "qolgan": qolgan, "sohalar": dict(sohalar_bugun)}


def kampaniya_jadvali(path: str | None = None) -> dict:
    """Dashboard uchun: chiquvchi qo'ng'iroqlar manba (va kompaniyalarda soha) bo'yicha — jami, gaplashdi, javobsiz,
    navbatda, buyurtma; kompaniyalar bazasida hali navbatga qo'yilmaganlar."""
    init(path)
    nomi = {KOMPANIYA_MANBA: "Kompaniyalar", "qayta": "Qaytgan mijozlar (Linko)", "sayt": "Sayt", "instagram":
            "Instagram", "telegram": "Telegram"}
    with jurnal.connect(path) as con:
        jobs = con.execute("SELECT id, status, context FROM dial_jobs").fetchall()
        call_job = {r[0]: r[1] for r in con.execute("SELECT id, job_id FROM calls WHERE job_id != ''")}
        try:
            orders = [r[0] for r in con.execute("SELECT call_id FROM buyurtmalar WHERE call_id != ''")]
        except Exception:  # noqa: BLE001
            orders = []
        baza = con.execute("SELECT soha, SUM(holat='yangi'), COUNT(*) FROM kompaniyalar GROUP BY soha").fetchall()
    sotdi = Counter(call_job.get(c) for c in orders if call_job.get(c))
    guruh: dict[tuple, Counter] = {}
    for jid, status, ctx in jobs:
        c = json.loads(ctx or "{}")
        m = str(c.get("manba") or "boshqa").lower()
        key = (nomi.get(m, m), c.get("sorov", "") if m == KOMPANIYA_MANBA else "")
        g = guruh.setdefault(key, Counter())
        g["jami"] += 1
        g[{"gaplashildi": "gaplashdi", "javobsiz": "javobsiz"}.get(status, "navbatda" if status in
           ("navbatda", "qayta", "terilmoqda") else "boshqa")] += 1
        g["buyurtma"] += sotdi.get(jid, 0)
    rows = [{"guruh": k[0], "soha": k[1], **{x: v.get(x, 0) for x in ("jami", "gaplashdi", "javobsiz", "navbatda",
                                                                      "buyurtma")}}
            for k, v in sorted(guruh.items())]
    return {"rows": rows, "baza": [{"soha": s, "yangi": int(y or 0), "jami": int(j)} for s, y, j in baza],
            "bugun": hisobot(path=path)}


def hisobot_matn(h: dict, ertangi: str = "") -> str:
    soha = ", ".join(f"{k} ({v})" for k, v in h["sohalar"].items()) or "—"
    lines = [f"📊 Kompaniyalar bo'yicha hisobot, {h['kun']}",
             f"Sohalar: {soha}",
             f"📞 Qo'ng'iroq qilindi: {h['qilindi']}",
             f"✅ Ko'tardi va gaplashdi: {h['kotardi']}",
             f"🛒 Buyurtma berdi: {h['buyurtma']}",
             f"🕑 \"Keyinroq\" dedi: {h['keyinroq']}",
             f"📵 Javob bermadi: {h['javobsiz']}",
             f"⏳ Navbatda qoldi: {h['qolgan']}"]
    lines.append(f"Ertangi soha: {ertangi}" if ertangi else "Ertaga qaysi soha bo'yicha qo'ng'iroq qilay?")
    return "\n".join(lines)


# ── Telegram ─────────────────────────────────────────────────────────────────────────────────────────────────────
class LedBot:
    def __init__(self, token: str = LEDBOT_TOKEN, chats: str = LEDBOT_CHATS, path: str | None = None,
                 api: str = "https://api.telegram.org", clock=now_tashkent):
        self.token, self.path, self.api, self.clock = token, path, api.rstrip("/"), clock
        self.chats = {c.strip() for c in (chats or "").split(",") if c.strip()}
        self.offset = 0

    def call(self, method: str, _timeout: float = 30, **params) -> dict:
        data = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (dict, list)) else v)
                                       for k, v in params.items()}).encode()
        req = urllib.request.Request(f"{self.api}/bot{self.token}/{method}", data=data)
        with urllib.request.urlopen(req, timeout=_timeout) as r:
            return json.loads(r.read().decode())

    def send(self, chat, text: str, buttons: list[str] | None = None) -> None:
        params = {"chat_id": chat, "text": text[:3900]}
        if buttons:
            params["reply_markup"] = {"inline_keyboard": [[{"text": b[:40], "callback_data": f"soha:{b}"[:64]}]
                                                          for b in buttons[:8]]}
        try:
            self.call("sendMessage", **params)
        except Exception as e:  # noqa: BLE001
            log(f"xabar yuborilmadi: {str(e)[:160]}")

    def _file(self, file_id: str) -> bytes:
        info = self.call("getFile", file_id=file_id)["result"]
        with urllib.request.urlopen(f"{self.api}/file/bot{self.token}/{info['file_path']}", timeout=60) as r:
            return r.read(20 * 1024 * 1024)

    def _soha_buttons(self) -> list[str]:
        return [s for s, yangi, _ in sohalar(self.path) if yangi > 0]

    # ── xabarlar ──
    def handle(self, upd: dict) -> None:
        if "callback_query" in upd:
            cq = upd["callback_query"]
            chat = str(cq.get("message", {}).get("chat", {}).get("id", ""))
            if chat in self.chats and str(cq.get("data", "")).startswith("soha:"):
                s = match_soha(cq["data"][5:], self.path)
                if s:
                    _set("ertangi_soha", s, self.path)
                    self.send(chat, f"✅ Ertaga \"{s}\" sohasi bo'yicha qo'ng'iroq qilaman.")
            try:
                self.call("answerCallbackQuery", callback_query_id=cq["id"])
            except Exception:  # noqa: BLE001
                pass
            return
        msg = upd.get("message") or {}
        chat = str(msg.get("chat", {}).get("id", ""))
        if not chat:
            return
        if chat not in self.chats:
            log(f"ruxsatsiz chat {chat} ({msg.get('from', {}).get('first_name', '')})")
            self.send(chat, f"Bu bot faqat Biolife xodimlari uchun. Chat ID: {chat} — administratorga yuboring.")
            return
        if msg.get("document"):
            self._document(chat, msg)
            return
        text = (msg.get("text") or "").strip()
        low = text.lower()
        if low in ("/start", "/yordam", "/help"):
            self.send(chat, HELP)
        elif low.startswith("/holat"):
            self.send(chat, hisobot_matn(hisobot(path=self.path), _get("ertangi_soha", self.path)))
        elif low.startswith("/sohalar"):
            rows = sohalar(self.path)
            self.send(chat, "\n".join(f"• {s}: {y} ta yangi / {j} ta jami" for s, y, j in rows) or "Baza bo'sh.")
        elif low.startswith("/soha") or low.startswith("ertaga"):
            q = re.sub(r"^(/soha\S*|ertaga)\s*", "", text, flags=re.I)
            s = match_soha(q, self.path)
            if s:
                _set("ertangi_soha", s, self.path)
                self.send(chat, f"✅ Ertaga \"{s}\" sohasi bo'yicha qo'ng'iroq qilaman.")
            else:
                self.send(chat, "Qaysi soha? Tanlang:", self._soha_buttons())
        elif low.startswith("/hozir"):
            n = int(re.search(r"\d+", low).group()) if re.search(r"\d+", low) else LED_KUNLIK
            r = navbatga(_get("ertangi_soha", self.path), n, self.path)
            self.send(chat, f"📞 Navbatga qo'yildi: {r['navbatga']} ta (avval qo'ng'iroq qilingani: {r['otkazildi']}).")
        else:
            self.send(chat, HELP)

    def _document(self, chat: str, msg: dict) -> None:
        doc = msg["document"]
        name = doc.get("file_name") or "fayl"
        if not name.lower().endswith((".xlsx", ".xlsm", ".csv")):
            self.send(chat, "Faqat .xlsx yoki .csv fayl qabul qilaman.")
            return
        try:
            data = self._file(doc["file_id"])
            soha = (msg.get("caption") or "").strip() or os.path.splitext(name)[0]
            items = parse_rows(read_file(name, data), soha_default=soha)
            r = import_rows(items, name, self.path)
        except Exception as e:  # noqa: BLE001
            log(f"fayl o'qilmadi {name}: {e!r}")
            self.send(chat, f"Faylni o'qib bo'lmadi: {str(e)[:200]}")
            return
        soha_txt = ", ".join(f"{k} ({v})" for k, v in r["sohalar"].items()) or "—"
        self.send(chat, f"📥 {name}: {r['qoshildi']} ta kompaniya qo'shildi, {r['takror']} ta takror.\n"
                        f"Sohalar: {soha_txt}\nQachon qo'ng'iroq qilay? /hozir — darhol, yoki ertangi sohani tanlang:",
                  self._soha_buttons())

    # ── jadval ──
    def tick(self) -> None:
        now = self.clock()
        day = now.strftime("%Y-%m-%d")
        hm = now.strftime("%H:%M")
        if hm >= LED_NAVBAT_SOAT and _get("navbat_kun", self.path) != day:
            _set("navbat_kun", day, self.path)
            soha = _get("ertangi_soha", self.path)
            r = navbatga(soha, LED_KUNLIK, self.path)
            if r["navbatga"] or r["otkazildi"]:
                for c in self.chats:
                    self.send(c, f"☀️ Bugun \"{soha or 'hamma sohalar'}\" bo'yicha {r['navbatga']} ta kompaniyaga "
                                 f"qo'ng'iroq qilaman.")
        if hm >= LED_HISOBOT_SOAT and _get("hisobot_kun", self.path) != day:
            _set("hisobot_kun", day, self.path)
            h = hisobot(day, self.path)
            for c in self.chats:
                self.send(c, hisobot_matn(h), self._soha_buttons())

    def run_forever(self) -> None:
        init(self.path)
        if not self.token:
            log("LEDBOT_TOKEN yo'q — bot ishlamaydi")
            return
        log(f"ishga tushdi: {len(self.chats)} ta ruxsat etilgan chat, navbat {LED_NAVBAT_SOAT}, hisobot {LED_HISOBOT_SOAT}")
        while True:
            try:
                self.tick()
                # long polling: Telegram 30 s ushlab turadi; jadval (tick) shu oraliqda tekshiriladi
                res = self.call("getUpdates", _timeout=45, timeout=30, offset=self.offset, limit=20,
                                allowed_updates=["message", "callback_query"])
                for upd in res.get("result", []):
                    self.offset = upd["update_id"] + 1
                    try:
                        self.handle(upd)
                    except Exception as e:  # noqa: BLE001
                        log(f"xabar ishlovida xato: {e!r}")
            except Exception as e:  # noqa: BLE001
                log(f"Telegram xatosi: {str(e)[:160]}")
                time.sleep(10)
