"""KUMUSH NUR: uchidan-uchiga integratsiya sinovi (tarmoqsiz) — hamma ishchi modullari birga, haqiqiy yo'l bilan:

  OX Excel eksporti -> sync_ox (W3: SQLite katalog bazasi, sync_runs) -> katalog.json (QURILISH_REJASI §1)
  -> qo'lda tarkib CSV (W5: DbSpecStore + CatalogMatcher, W2 normalize) -> snapshot qayta quriladi (oxsync.snapshot)
  -> bot (W1: tools.startup -> W2 KatalogStore fon kuzatuvchisi; yangi snapshot fonda almashadi)
  -> matnli suhbat (vl_matn.VLMatnSuhbat + vl_llm.VoiceLabLLM; LLM o'rnida ssenariyli soxta VoiceLab chat):
     narx (so'z bilan), tugagan mol, o'lcham yo'q (eng yaqinlari), tarkib (W5 fakti), HR, perechisleniye (soxta
     Telegram serveri), qaytarish (metrlab sotilgan mol), shikoyat -> ROP (persona almashadi, tarix saqlanadi), ruscha
  -> jurnal + dashboard (W4: HTTP sahifalar, murojaat holatini o'zgartirish, katalog qidiruvi, sinxron holati).
Hamma fayl sinov papkasida (tests/__main__.py: DATA_DIR); haqiqiy OX, Telegram, VoiceLab'ga tegilmaydi."""

import asyncio
import html
import json
import os
import re
import tempfile
import warnings

warnings.filterwarnings("ignore", message=".*httpx.*")      # starlette TestClient: "httpx2 o'rnating" ogohlantirishi

from aiohttp import web  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

import sync_ox  # noqa: E402
from dashboard.app import Sozlama, create_app  # noqa: E402
from dashboard.data import KatalogBaza, Murojaatlar  # noqa: E402
from oxsync import snapshot as oxsnap  # noqa: E402
from oxsync.db import SqliteCatalogDB  # noqa: E402
from specs import manual as specs_manual  # noqa: E402
from specs.match import CatalogMatcher  # noqa: E402
from specs.store import rebuild_snapshot  # noqa: E402
from specs.store_db import DbSpecStore  # noqa: E402
from sunop import business, config, jurnal, murojaat, prompts, tools, vl_call, vl_matn  # noqa: E402
from sunop.voicelab import ChatStats  # noqa: E402
from tests.test_dashboard import HASH, _kir, _csrf  # noqa: E402

PHONE = "998901112233"
EXCEL_HEADER = ["ID", "Наименование", "name_uz", "Артикул", "Категория", "Бренд", "Цвет", "Размер", "Ед. изм.",
                "Цена, сум", "Остаток Чулпон 15А", "Остаток (Ахангарон)"]
EXCEL_ROWS = [
    [501, "Труба ПП 20мм белая", "PP quvur 20 mm oq", "PP-20", "Quvurlar", "Kalde", "белый", "20 мм", "шт", 12000,
     340, 25],
    [502, "Труба ПП 25мм белая", "PP quvur 25 mm oq", "PP-25", "Quvurlar", "Kalde", "белый", "25 мм", "шт", 15500, 0,
     12],
    [503, "Цемент М500 50кг", "Sement M500 50 kg", "SEM-500", "Quruq aralashmalar", "Qizilqumsement", None, "M500",
     "мешок", 78000, 0, 0],
    [504, "Цемент М400 50кг", "Sement M400 50 kg", "SEM-400", "Quruq aralashmalar", "Qizilqumsement", None, "M400",
     "мешок", 72000, 120, 0],
    [505, "Арматура А500С 12мм", "Armatura A500C 12 mm", "AR-12", "Armatura", None, None, "12 мм", "шт", 4900, 800,
     300],
    [506, "Арматура А500С 14мм", "Armatura A500C 14 mm", "AR-14", "Armatura", None, None, "14 мм", "шт", 6600, 500, 0],
    [507, "Линолеум Tarkett 3м", "Linoleum Tarkett 3 m", "LIN-3", "Pol qoplamalari", "Tarkett", None, "3 м", "м",
     85000, 200, 150],
    [508, "Кабель ВВГ 3х2.5", "Kabel VVG 3x2.5", "VVG-325", "Kabel mahsulotlari", "Uzkabel", None, "3x2.5", "м", 9800,
     500, 300],
    [509, "Перфоратор Bosch GBH 2-26", "Perforator Bosch GBH 2-26", "GBH-226", "Elektr asboblar", "Bosch", None, None,
     "шт", 2350000, 3, 0],
    [511, "Кетмон", "Ketmon", "KET-1", "Bog' asboblari", None, None, None, "шт", 45000, 30, 10],
]
QOLDA_CSV = ("ox_id,field,value_uz,value_ru,source\n"
             "ox:511,material,\"po'lat, qo'lda yasalgan\",\"сталь, ручная работа\",manual\n")
_QUOTE = re.compile(r'"([^"]+)"')


def _quotes(result: dict) -> list[str]:
    return _QUOTE.findall(str(result.get("how_to_say") or ""))


def _say_of(result: dict) -> str:
    """Model how_to_say dagi birinchi tayyor iborani aytadi (haqiqiy LLM ham shunday qilishi kerak)."""
    m = re.search(r'(?:Say(?: exactly)?|Ask exactly ONE question|exactly this meaning): "([^"]+)"',
                  str(result.get("how_to_say") or ""))
    assert m, result
    return m.group(1)


class FakeChat:
    """VoiceLabChat o'rnida: har navbat uchun ssenariy (tool chaqiruvi yoki matn). Tool argumenti va matn oldingi tool
    natijasidan hisoblanishi mumkin (callable). Har so'rov (system prompt va xabarlar) va tool natijasi yoziladi."""

    def __init__(self):
        self.queue: list = []
        self.requests: list[list[dict]] = []
        self.results: list[tuple[str, dict]] = []
        self.names: dict[str, str] = {}
        self.stats = ChatStats()
        self.closing = False
        self.n = 0

    def plan(self, *actions):
        assert not self.queue, f"oldingi ssenariy tugamagan: {self.queue}"
        self.queue = list(actions)

    async def stream(self, messages, tools=None, max_tokens=None, temperature=None, commit_event=None):
        self.requests.append(messages)
        last = messages[-1]
        prev = None
        if last.get("role") == "tool":
            prev = json.loads(last["content"])
            self.results.append((self.names.get(last.get("tool_call_id"), "?"), prev))
        if not self.queue:                          # rejalashtirilmagan raund (masalan nudge) — jim
            return
        kind, *rest = self.queue.pop(0)
        if kind == "saytool":                       # bitta javobda matn + tool (masalan "yozib oldim" + rop_ulash)
            text, name, args = rest
            text = text(prev) if callable(text) else (_say_of(prev) if text is None else text)
            for i in range(0, len(text), 12):
                yield {"type": "text", "text": text[i:i + 12]}
            self.n += 1
            cid = f"call_{self.n}"
            self.names[cid] = name
            yield {"type": "tool_calls", "finish_reason": "tool_calls",
                   "calls": [{"id": cid, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}]}
            return
        if kind == "tool":
            name, args = rest
            args = args(prev) if callable(args) else args
            self.n += 1
            cid = f"call_{self.n}"
            self.names[cid] = name
            yield {"type": "tool_calls", "finish_reason": "tool_calls",
                   "calls": [{"id": cid, "name": name, "arguments": json.dumps(args, ensure_ascii=False)}]}
            return
        text = rest[0] if rest else None
        text = text(prev) if callable(text) else (_say_of(prev) if text is None else text)
        for i in range(0, len(text), 12):
            yield {"type": "text", "text": text[i:i + 12]}

    def result(self, name: str) -> dict:
        return next(r for n, r in reversed(self.results) if n == name)


class FakeRuntime:
    """vl_matn.VLRuntime o'rnida: bitta event loop (bot katalog kuzatuvchisi, Telegram fon vazifasi — shu loop'da)."""

    def __init__(self, chat: FakeChat):
        self.loop = asyncio.new_event_loop()
        self.chat = chat

    def run(self, coro):
        return self.loop.run_until_complete(coro)

    def close(self):
        pending = [t for t in asyncio.all_tasks(self.loop) if not t.done()]
        for t in pending:
            t.cancel()
        if pending:
            self.loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        self.loop.close()


class FakeTelegram:
    """api.telegram.org o'rnida 127.0.0.1 dagi server: sendMessage so'rovlarini yozib oladi."""

    def __init__(self):
        self.sent: list[tuple[str, dict]] = []
        self.runner = None
        self.port = 0

    async def handler(self, request):
        self.sent.append((request.match_info["token"], await request.json()))
        return web.json_response({"ok": True, "result": {"message_id": len(self.sent)}})

    async def start(self):
        app = web.Application()
        app.router.add_post("/bot{token}/sendMessage", self.handler)
        self.runner = web.AppRunner(app)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]

    async def stop(self):
        if self.runner is not None:
            await self.runner.cleanup()


def _excel(path: str):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "Остатки"
    ws.append(["Отчёт по остаткам"])
    ws.append(EXCEL_HEADER)
    for r in EXCEL_ROWS:
        ws.append(r)
    wb.save(path)


def _katalog(d: str) -> tuple[str, str]:
    """W3: Excel -> sync_ox -> SQLite + snapshot; W5: qo'lda tarkib -> snapshot qayta (oxsync.snapshot.refresh)."""
    xlsx, db_path, snap = os.path.join(d, "ox.xlsx"), os.path.join(d, "katalog.db"), os.path.join(d, "katalog.json")
    _excel(xlsx)
    code = sync_ox.main(["--source", "excel", "--file", xlsx, "--db", f"sqlite:{db_path}", "--snapshot", snap],
                        env={"OX_STALE_SOAT": "2"})
    assert code == 0
    s = oxsnap.read_snapshot(snap)
    assert s["source"] == "ox_excel" and len(s["products"]) == len(EXCEL_ROWS) and not oxsnap.validate_snapshot(s)
    by = {p["id"]: p for p in s["products"]}
    assert by["ox:507"]["sold_by"] == "meter" and by["ox:503"]["stock"] == {"hub": 0, "spoke2": 0}
    assert {x["code"] for x in s["locations"]} >= {"hub", "spoke2"}
    return db_path, snap


def _qolda_tarkib(d: str, db_path: str, snap: str) -> None:
    csv_path = os.path.join(d, "qolda.csv")
    with open(csv_path, "w", encoding="utf-8") as f:
        f.write(QOLDA_CSV)
    store = DbSpecStore(SqliteCatalogDB(db_path), state_dir=d)
    try:
        rep = specs_manual.import_csv(csv_path, store, CatalogMatcher.from_snapshot(oxsnap.read_snapshot(snap)),
                                      by="sinov")
        assert rep.ok and rep.written == 1, (rep.errors, rep.warnings)
        ok, why = rebuild_snapshot(store, snap)
        assert ok, why
    finally:
        store.close()
    specs = {p["id"]: p["specs"] for p in oxsnap.read_snapshot(snap)["products"]}
    assert specs["ox:511"][0]["field"] == "material" and specs["ox:511"][0]["source"] == "manual", specs["ox:511"]


def _reply(s, chat: FakeChat, text: str, *plan) -> str:
    chat.plan(*plan)
    said = s.reply(text)
    assert not chat.queue, f"ssenariy oxirigacha bajarilmadi: {chat.queue}"
    assert not re.search(r"\d", said), f"ovozda raqam (so'z bilan aytilishi kerak): {said}"
    return said


def _dialog_uz(rt: FakeRuntime, chat: FakeChat) -> vl_matn.VLMatnSuhbat:
    s = vl_matn.VLMatnSuhbat(rt, "in", PHONE)
    assert s.start().startswith(business.greeting_in(s.persona.name, config.AI_OSHKOR)[:20])

    # 1) narx — so'z bilan, katalogdan (W3 -> W2 -> W1)
    said = _reply(s, chat, "Assalomu alaykum, yigirmalik PP quvur bormi, narxi qancha?",
                  ("tool", "mahsulot_qidir", {"sorov": "PP quvur 20 mm"}), ("say", None))
    r = chat.result("mahsulot_qidir")
    assert r["mahsulotlar"][0]["id"] == "ox:501", r
    assert "PP quvur yigirma millimetr oq" in said and "donasi o'n ikki ming so'm" in said, said
    assert "ikkala do'konimizda ham bor" in said, said          # ofis ("office") do'kon hisoblanmaydi

    # 2) tugagan mol — "mavjud emas" deb kesilmaydi
    said = _reply(s, chat, "Sement M besh yuz bormi?", ("tool", "mahsulot_qidir", {"sorov": "sement M500"}),
                  ("say", None))
    r = chat.result("mahsulot_qidir")
    assert r["mahsulotlar"][0]["id"] == "ox:503" and r["mahsulotlar"][0]["tugagan"], r
    assert "hozir omborda tugagan" in said and "mavjud emas" not in r["how_to_say"].lower(), said
    # o'xshashi — omborda bor boshqa o'lcham (W2 aniq o'lchamda boshqalarini tushiradi: tools alohida qidiradi)
    assert "O'xshashi bor: Sement M to'rt yuz ellik kilogramm, qopi yetmish ikki ming so'm" in said, said
    assert r["mahsulotlar"][-1]["id"] == "ox:504" and r["mahsulotlar"][-1]["oxshash"], r
    assert "keltirish muddatini" in r["how_to_say"], r["how_to_say"]

    # 3) so'ralgan o'lcham yo'q — eng yaqinlari, 12 mm "13 mm" deb aytilmaydi (W2 Hit.matched belgilari)
    said = _reply(s, chat, "O'n uch millimetrlik armatura kerak edi",
                  ("tool", "mahsulot_qidir", {"sorov": "armatura", "olcham": "13 mm"}), ("say", None))
    assert said.startswith("Bu o'lchamda topa olmadim. Eng yaqinlari:"), said
    assert "o'n ikki millimetr" in said and "o'n to'rt millimetr" in said, said

    # 4) tarkib: W5 qo'lda kiritgan (tasdiqlangan) fakt snapshot orqali botga yetgan
    said = _reply(s, chat, "Ketmon nimadan yasalgan?",
                  ("tool", "mahsulot_qidir", {"sorov": "ketmon"}),
                  ("tool", "mahsulot_tarkibi", lambda r: {"mahsulot_id": r["mahsulotlar"][0]["id"]}),
                  ("say", lambda r: f"Ketmonimiz {r['faktlar'][0]['qiymat']}."))
    r = chat.result("mahsulot_tarkibi")
    assert r["ok"] and r["faktlar"] == [{"maydon": "material", "qiymat": "po'lat, qo'lda yasalgan"}], r
    assert "qo'lda yasalgan" in said

    # 5) HR — Telegram va raqam so'z bilan, murojaat(hr)
    said = _reply(s, chat, "Sizlarda ish bormi? Ishga kirmoqchi edim",
                  ("tool", "murojaat_saqla", {"turi": "hr", "mazmun": {"matn": "ish so'radi"}}), ("say", None))
    assert "Eltuzar Kamolov" in said and "else, pastki chiziq, kamolov" in said, said
    assert "to'qson uch, besh yuz yigirma to'qqiz" in said, said

    # 6) perechisleniye — murojaat(b2b) + menejerga Telegram (fonda, qo'ng'iroq kutmaydi)
    said = _reply(s, chat, "Biz Qurilish Invest MChJdanmiz, perechisleniye bilan o'n tonna sement olmoqchimiz, "
                           "ismim Anvar",
                  ("tool", "b2b_sorov", {"kompaniya": "Qurilish Invest MChJ", "kontakt_ismi": "Anvar",
                                         "mahsulotlar": "sement M400", "hajm": "10 tonna"}), ("say", None))
    assert "menejerimizga yubordim" in said, said

    # 7) qaytarish — metrlab sotilgan mol (sold_by=meter W3 dan), avval bitta savol, keyin qoida
    said = _reply(s, chat, "Kecha linoleum olgandim, ortib qoldi, qaytarsam bo'ladimi?",
                  ("tool", "mahsulot_qidir", {"sorov": "linoleum"}),
                  ("tool", "qaytarish_tekshir", lambda r: {"tavsif": "linoleum",
                                                           "mahsulot_id": r["mahsulotlar"][0]["id"]}),
                  ("say", None))
    r = chat.result("qaytarish_tekshir")
    assert r["qoida"] == "aniqlanmadi" and not r["yakuniy"] and "nuqson" in said.lower(), (r, said)
    said = _reply(s, chat, "Yo'q, nuqsoni yo'q, shunchaki ortib qoldi, ikki kun bo'ldi",
                  ("tool", "qaytarish_tekshir", {"tavsif": "linoleum", "mahsulot_id": "ox:507", "nuqson_bor": False,
                                                 "kun_otgan": 2}),
                  ("say", None))
    r = chat.result("qaytarish_tekshir")
    assert r["qoida"] == "metraj" and r["yakuniy"], r
    assert "Yakuniy qarorni do'konimiz qabul qiladi" in said, said

    # 8) xodim (kassir) ustidan shikoyat -> yoziladi va ROP'ga DARHOL ulanadi (KOMPANIYA §7, so'ralmaydi): shu javobda
    #    "yozib oldim" + rop_ulash; o'tkazish iborasi so'zma-so'z (LLM'ning qo'shimcha raundi yo'q), keyin ROP salomi
    before = len(chat.requests)
    said = _reply(s, chat, "Kecha Cho'lpondagi do'koningizda kassir menga qo'pol gapirdi, shikoyat qilmoqchiman",
                  ("tool", "murojaat_saqla", {"turi": "shikoyat", "mazmun": {
                      "matn": "kassir qo'pol gapirdi", "dokon": "Cho'lpon", "vaqt": "kecha", "xodim": "kassir"}}),
                  ("saytool", None, "rop_ulash", {"sabab": "kassir ustidan shikoyat"}))
    how = chat.result("murojaat_saqla")["how_to_say"]
    assert "call rop_ulash" in how and "do not ask" in how and "Xohlasangiz" not in how, how
    assert len(chat.requests) == before + 2, "rop_ulash'dan keyin LLM raundi bo'lmasligi kerak"
    assert said == (f"Shikoyatingizni to'liq yozib oldim, rahbariyatimizga yetkaziladi. "
                    f"{business.ROP_TRANSFER_TEXTS['uz']}\n{business.rop_greeting('uz')}"), said
    assert s.rop and prompts.ROP_MARK in s.llm.system and s.ctx.handoff == "rop"
    assert vl_matn.ROP_TRIGGER == vl_call.ROP_TRIGGER                # matnli sinov telefondagi belgini ishlatadi
    said = _reply(s, chat, "Kassir juda qo'pol edi, ismi Dilshod",
                  ("tool", "murojaat_saqla", {"turi": "shikoyat", "mazmun": {"xodim": "Dilshod"}}), ("say", None))
    system = chat.requests[-1][0]["content"]
    assert prompts.ROP_MARK in system, "ROP rejimida system prompt ROP varianti bo'lishi kerak"
    history = " ".join(str(m.get("content") or "") for m in chat.requests[-1][1:])
    assert "kassir menga qo'pol gapirdi" in history and vl_matn.ROP_TRIGGER in history   # tarix saqlangan
    assert "Rahbariyat masalangizni ko'rib chiqib" in said, said

    _reply(s, chat, "Rahmat, xayr", ("say", business.GOODBYE))
    assert s.ended                                                     # xayrlashuv — go'shak (telefondagidek)
    return s


def _dialog_ru(rt: FakeRuntime, chat: FakeChat) -> None:
    s = vl_matn.VLMatnSuhbat(rt, "in", "998977654321")
    s.start()
    s.llm.lang = "ru"                                 # telefonda tilni vl_call aniqlaydi; bu yerda — qo'lda
    said = _reply(s, chat, "Здравствуйте, есть цемент М400?", ("tool", "mahsulot_qidir", {"sorov": "цемент М400"}),
                  ("say", None))
    assert said.startswith("Цемент М четыреста пятьдесят килограммов есть"), said
    assert "семьдесят две тысячи сумов за мешок" in said, said
    assert "language_note" in json.dumps(chat.result("mahsulot_qidir"))


def _jurnal(s) -> None:
    rec = s.record()
    jurnal.start_call(s.ctx.call_id, "in", PHONE, None, "", s.persona.name)
    jurnal.finish_call({"id": s.ctx.call_id, "direction": "in", "duration_s": 120, "phone": PHONE,
                        "persona": s.persona.name, "turns": rec["turns"], "lead_data": s.ctx.lead,
                        "calc": s.ctx.calc, "ended_by": "bot", "lang": "uz", "metrics": {"rop": s.rop}})


def _dashboard(s, db_path: str, snap: str, tg: FakeTelegram) -> None:
    cid = s.ctx.call_id
    rows, jami, bor = Murojaatlar(config.DB_PATH).royxat(call_id=cid, limit=50)
    by = {r["turi"]: r for r in rows}
    assert bor and set(by) == {"hr", "b2b", "qaytarish", "shikoyat", "rop"} and jami == 5, sorted(by)
    assert by["qaytarish"]["mazmun"]["qoida"] == "metraj" and by["qaytarish"]["mazmun"]["sotilgan_usul"] == "meter"
    assert by["shikoyat"]["mazmun"]["xodim"] == "kassir | Dilshod", by["shikoyat"]["mazmun"]   # bitta yozuv
    assert by["rop"]["mazmun"]["shikoyat_id"] == by["shikoyat"]["id"]
    assert by["shikoyat"]["mazmun"]["rop"] is True and by["shikoyat"]["mazmun"]["rop_id"] == by["rop"]["id"]
    assert by["b2b"]["mazmun"].get("telegram_yuborildi"), by["b2b"]["mazmun"]
    assert len(tg.sent) == 1 and tg.sent[0][1]["chat_id"] == "-100123"
    assert "Qurilish Invest MChJ" in tg.sent[0][1]["text"] and "90 111 22 33" in tg.sent[0][1]["text"]
    assert all(r["phone"] == PHONE and r["lang"] == "uz" for r in rows)

    kb = KatalogBaza(factory=lambda: SqliteCatalogDB(db_path),
                     store_factory=lambda: DbSpecStore(SqliteCatalogDB(db_path), state_dir=os.path.dirname(db_path)))
    runs = kb.sinxronlar()
    assert runs and runs[0]["ok"] and runs[0]["source"] == "ox_excel", runs
    sozlama = Sozlama(db_path=config.DB_PATH, snapshot_path=snap, user="admin", parol_hash=HASH)
    c = TestClient(create_app(sozlama, katalog_db=kb, katalog_db_avto=False), base_url="http://testserver",
                   follow_redirects=False)
    assert _kir(c).status_code == 303
    r = c.get("/murojaatlar?turi=b2b")
    assert r.status_code == 200 and "Qurilish Invest MChJ" in r.text
    r = c.get(f"/qongiroqlar/{cid}")
    page = html.unescape(r.text)
    assert r.status_code == 200 and "kassir menga qo'pol gapirdi" in page and "ROP" in page
    assert "Sotilgan usul: meter" in page and "Xodim: kassir | Dilshod" in page
    r = c.get("/mahsulotlar?q=linoleum")
    assert r.status_code == 200 and "Linoleum Tarkett" in r.text
    r = c.get("/mahsulotlar?q=ketmon")
    assert r.status_code == 200 and "po'lat, qo'lda yasalgan" in html.unescape(r.text)
    r = c.get("/sinxron")
    assert r.status_code == 200 and "ox_excel" in r.text
    rid = by["rop"]["id"]
    page = c.get(f"/murojaatlar/{rid}")
    assert page.status_code == 200 and "kassir ustidan shikoyat" in page.text
    r = c.post(f"/murojaatlar/{rid}/holat", data={"holat": "jarayonda", "izoh": "ROP qo'ng'iroq qildi",
                                                  "csrf": _csrf(page.text)})
    assert r.status_code == 303, r.text[:300]
    m = murojaat.olish(rid)
    assert m["holat"] == "jarayonda" and "ROP qo'ng'iroq qildi" in (m["izoh"] or "")


def test_uchidan_uchiga():
    d = tempfile.mkdtemp(prefix="e2e_", dir=os.environ.get("DATA_DIR") or None)
    db_path, snap = _katalog(d)
    chat = FakeChat()
    rt = FakeRuntime(chat)
    tg = FakeTelegram()
    old = (config.B2B_TG_TOKEN, config.B2B_TG_CHAT, config.TG_API_URL)
    tools.set_katalog(None)
    try:
        rt.run(tg.start())
        config.B2B_TG_TOKEN, config.B2B_TG_CHAT = "sinov-token", "-100123"
        config.TG_API_URL = f"http://127.0.0.1:{tg.port}"
        assert rt.run(tools.startup(snap, interval=3600))            # W2 KatalogStore (fon kuzatuvchisi)
        store = tools._STORE
        assert store is not None and store.current().get("ox:511")["specs"] == []
        _qolda_tarkib(d, db_path, snap)                               # W5 -> W3 snapshot qayta yozildi
        assert rt.run(store.check_now())                              # bot yangi snapshot'ni fonda oldi
        assert tools.katalog_current().get("ox:511")["specs"][0]["value_uz"] == "po'lat, qo'lda yasalgan"
        s = _dialog_uz(rt, chat)
        rt.run(murojaat.drain(10))                                    # fondagi Telegram xabari
        _dialog_ru(rt, chat)
        _jurnal(s)
        _dashboard(s, db_path, snap, tg)
    finally:
        config.B2B_TG_TOKEN, config.B2B_TG_CHAT, config.TG_API_URL = old
        try:
            rt.run(tools.shutdown(5))
            rt.run(tg.stop())
        finally:
            rt.close()
            tools.set_katalog(None)


def test_dev_katalog_vositasi():
    """tools_dev/dev_katalog.py: sintetik katalog W3 yo'li bilan (baza -> snapshot), bot yuklovchisi o'qiydi."""
    import io
    import contextlib
    from tools_dev import dev_katalog
    d = tempfile.mkdtemp(prefix="devkat_", dir=os.environ.get("DATA_DIR") or None)
    db_path, snap = os.path.join(d, "katalog.db"), os.path.join(d, "katalog.json")
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        assert dev_katalog.main(["--n", "300", "--db", db_path, "--snapshot", snap]) == 0, out.getvalue()
        assert dev_katalog.main(["--n", "300", "--db", db_path, "--snapshot", snap]) == 1      # --majbur siz
    s = oxsnap.read_snapshot(snap)
    assert s["source"] == "fixture" and 250 <= len(s["products"]) <= 300 and not oxsnap.validate_snapshot(s)
    assert any(p["aliases"] for p in s["products"]) and {"hub", "spoke2"} <= {x["code"] for x in s["locations"]}
    xlsx = os.path.join(d, "ox.xlsx")                                  # haqiqiy OX ma'lumoti bor bazaga yozmaydi
    _excel(xlsx)
    real_db = os.path.join(d, "real.db")
    assert sync_ox.main(["--source", "excel", "--file", xlsx, "--db", f"sqlite:{real_db}", "--snapshot",
                         os.path.join(d, "real.json")], env={}) == 0
    with contextlib.redirect_stdout(out):
        assert dev_katalog.main(["--n", "50", "--db", real_db, "--snapshot", os.path.join(d, "x.json")]) == 1
    assert "sintetik bo'lmagan" in out.getvalue()
