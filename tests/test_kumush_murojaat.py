"""murojaat.py (QURILISH_REJASI §3): jadval idempotent yaratiladi, CHECK cheklovlari, saqla / royxat / olish /
holat_ozgartir / yangila / sanoq; b2b_telegram — soxta Telegram serveri (127.0.0.1): yuborildi, 5xx'da qayta urinish,
401'da urinish to'xtaydi + alert, token/chat yo'q — alert; token logga va hodisaga tushmaydi; fonda_yubor qo'ng'iroqni
kuttirmaydi va natijani mazmunga yozadi."""

import asyncio
import json
import os
import sqlite3
import tempfile
import time

from aiohttp import web

from sunop import alert, murojaat as M

TOKEN = "123456:sinov-TOKEN-maxfiy"


def _db() -> str:
    return os.path.join(tempfile.mkdtemp(prefix="murojaat_"), "kumush.db")


def test_jadval_va_cheklovlar():
    path = _db()
    for _ in range(2):                                   # ikki marta — xato yo'q (CREATE ... IF NOT EXISTS)
        M._ready.discard(path)
        with M.connect(path) as con:
            cols = {r[1] for r in con.execute("PRAGMA table_info(murojaatlar)")}
    assert cols == {"id", "call_id", "created_at", "phone", "lang", "turi", "holat", "mazmun", "izoh"}, cols
    con = sqlite3.connect(path)
    try:
        for sql in ("INSERT INTO murojaatlar (created_at, turi, mazmun) VALUES ('x', 'buyurtma', '{}')",
                    "INSERT INTO murojaatlar (created_at, turi, holat, mazmun) VALUES ('x', 'savol', 'ochiq', '{}')",
                    "INSERT INTO murojaatlar (turi, mazmun) VALUES ('savol', '{}')"):
            try:
                con.execute(sql)
                raise AssertionError(f"cheklov ishlamadi: {sql}")
            except sqlite3.IntegrityError:
                pass
    finally:
        con.close()
    try:
        M.saqla("buyurtma", {"matn": "x"}, path=path)
        raise AssertionError("noma'lum turi qabul qilindi")
    except ValueError:
        pass


def test_saqla_royxat_holat():
    path = _db()
    a = M.saqla("shikoyat", {"matn": "kassir qo'pol", "dokon": "Cho'lpon"}, call_id="c1", phone="998901234567",
                lang="uz", path=path)
    b = M.saqla("b2b", {"kompaniya": "Qurilish Invest"}, call_id="c2", phone="+998 93 111 22 33", lang="ru",
                path=path)
    c = M.saqla("savol", "faqat matn", call_id="c2", path=path)
    assert a < b < c
    row = M.olish(a, path=path)
    assert row["turi"] == "shikoyat" and row["holat"] == "yangi" and row["mazmun"]["dokon"] == "Cho'lpon"
    assert row["created_at"].endswith("+05:00") and row["phone"] == "998901234567" and row["izoh"] is None
    assert M.olish(c, path=path)["mazmun"] == {"matn": "faqat matn"}
    assert [r["id"] for r in M.royxat(path=path)] == [c, b, a]                      # yangilari birinchi
    assert [r["id"] for r in M.royxat(turi="b2b", path=path)] == [b]
    assert [r["id"] for r in M.royxat(call_id="c2", path=path)] == [c, b]
    assert [r["id"] for r in M.royxat(phone="93 111 22 33", path=path)] == [b]
    assert M.holat_ozgartir(a, "jarayonda", "menejer qo'ng'iroq qildi", path=path)
    assert M.olish(a, path=path)["holat"] == "jarayonda" and M.olish(a, path=path)["izoh"] == "menejer qo'ng'iroq qildi"
    assert M.holat_ozgartir(a, "hal_qilindi", path=path) and M.olish(a, path=path)["izoh"] == "menejer qo'ng'iroq qildi"
    assert not M.holat_ozgartir(9999, "yopildi", path=path)
    try:
        M.holat_ozgartir(a, "ochiq", path=path)
        raise AssertionError("noma'lum holat qabul qilindi")
    except ValueError:
        pass
    assert [r["id"] for r in M.royxat(holat="hal_qilindi", path=path)] == [a]
    assert M.yangila(b, {"hajm": "o'n tonna"}, path=path) and not M.yangila(9999, {}, path=path)
    assert M.olish(b, path=path)["mazmun"] == {"kompaniya": "Qurilish Invest", "hajm": "o'n tonna"}
    assert M.sanoq(path=path) == {"shikoyat": {"hal_qilindi": 1}, "b2b": {"yangi": 1}, "savol": {"yangi": 1}}
    big = M.saqla("savol", {"matn": "x" * 50_000}, path=path)                      # juda uzun — qisqartiriladi
    assert M.olish(big, path=path)["mazmun"].get("qisqartirildi") is True


class FakeTelegram:
    def __init__(self, statuses=(200,), delay=0.0):
        self.statuses, self.delay = list(statuses), delay
        self.got = []

    async def handle(self, request):
        body = await request.json()
        self.got.append((request.match_info["token"], body))
        await asyncio.sleep(self.delay)
        status = self.statuses.pop(0) if len(self.statuses) > 1 else self.statuses[0]
        if status != 200:
            return web.json_response({"ok": False, "description": "xato"}, status=status)
        return web.json_response({"ok": True, "result": {"message_id": len(self.got)}})


async def _with_tg(fake: FakeTelegram, fn):
    app = web.Application()
    app.router.add_post("/bot{token}/sendMessage", fake.handle)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        return await fn(f"http://127.0.0.1:{port}")
    finally:
        await runner.cleanup()


def _events(kind: str) -> list[dict]:
    try:
        with open(alert.EVENTS_PATH, encoding="utf-8") as f:
            return [json.loads(x) for x in f if f'"{kind}"' in x]
    except OSError:
        return []


def test_b2b_telegram_yuborildi():
    fake = FakeTelegram()
    logs = []
    mazmun = {"kompaniya": "Qurilish Invest MChJ", "kontakt_ismi": "Jasur", "mahsulotlar": "sement M400",
              "hajm": "o'n tonna"}

    async def run(url):
        return await M.b2b_telegram(mazmun, "+998 90 123 45 67", murojaat_id=7, token=TOKEN, chat="-1001, 555",
                                    api_url=url, timeout=3, urinish=2, pauza=0.01, log=logs.append)

    assert asyncio.run(_with_tg(fake, run)) is True
    assert [b["chat_id"] for _, b in fake.got] == ["-1001", "555"] and fake.got[0][0] == TOKEN
    text = fake.got[0][1]["text"]
    assert "#7" in text and "+998 90 123 45 67" in text and "Qurilish Invest MChJ" in text and "o'n tonna" in text
    assert not any(TOKEN in x for x in logs), logs


def test_b2b_telegram_qayta_urinish_va_xato():
    fake = FakeTelegram(statuses=(502, 502, 200))

    async def run(url):
        t0 = time.perf_counter()
        ok = await M.b2b_telegram({"kompaniya": "A"}, "998901234567", token=TOKEN, chat="1", api_url=url, timeout=3,
                                  urinish=4, pauza=0.01, log=lambda m: None)
        return ok, time.perf_counter() - t0

    ok, secs = asyncio.run(_with_tg(fake, run))
    assert ok and len(fake.got) == 3 and secs < 5, (ok, len(fake.got))
    # 401 — token noto'g'ri: qayta urinish foydasiz, darhol alert (token matnda yo'q)
    fake = FakeTelegram(statuses=(401,))
    logs = []

    async def run401(url):
        return await M.b2b_telegram({"kompaniya": "B"}, "998901234567", murojaat_id=11, token=TOKEN, chat="1",
                                    api_url=url, timeout=3, urinish=4, pauza=0.01, log=logs.append)

    n0 = len(_events("b2b_tg_xato"))
    assert asyncio.run(_with_tg(fake, run401)) is False and len(fake.got) == 1
    ev = _events("b2b_tg_xato")
    assert len(ev) == n0 + 1 and ev[-1]["level"] == "crit" and TOKEN not in json.dumps(ev[-1], ensure_ascii=False)
    assert not any(TOKEN in x for x in logs)
    # server umuman yo'q (ulanish xatosi) — urinishlar, keyin False
    assert asyncio.run(M.b2b_telegram({"kompaniya": "C"}, "998901234567", token=TOKEN, chat="1",
                                      api_url="http://127.0.0.1:9", timeout=1, urinish=2, pauza=0.01,
                                      log=lambda m: None)) is False


def test_b2b_telegram_sozlanmagan():
    n0 = len(_events("b2b_tg_sozlanmagan"))
    assert asyncio.run(M.b2b_telegram({"kompaniya": "A"}, "998901234567", token="", chat="", log=lambda m: None)) \
        is False
    assert len(_events("b2b_tg_sozlanmagan")) >= n0                     # (throttle: 10 daqiqada bir marta Telegram)


def test_fonda_yubor_kuttirmaydi():
    """Telegram sekin (1 s) — qo'ng'iroq yo'li kutmaydi; tugagach murojaatga "telegram_yuborildi" yoziladi."""
    path = _db()
    mid = M.saqla("b2b", {"kompaniya": "Qurilish Invest"}, call_id="c9", phone="998901234567", path=path)
    fake = FakeTelegram(delay=1.0)

    async def run(url):
        t0 = time.perf_counter()
        task = M.fonda_yubor({"kompaniya": "Qurilish Invest"}, "+998 90 123 45 67", mid, path=path, token=TOKEN,
                             chat="1", api_url=url, timeout=5, urinish=1, log=lambda m: None)
        started = time.perf_counter() - t0
        ok = await task
        return started, ok

    started, ok = asyncio.run(_with_tg(fake, run))
    assert started < 0.05 and ok, (started, ok)
    assert "telegram_yuborildi" in M.olish(mid, path=path)["mazmun"]


def test_saqla_fonda():
    async def run():
        M.saqla_fonda("savol", {"sabab": "texnik nosozlik"}, call_id="fonda-1", phone="998901234567")
        await M.drain(5)

    asyncio.run(run())
    rows = M.royxat(call_id="fonda-1")
    assert rows and rows[0]["mazmun"]["sabab"] == "texnik nosozlik"


def test_b2b_token_qisqartirishdan_oldin_yashiriladi():
    """Xato matni kesilganda token chegarada qolsa ham uning bo'lagi log / events.jsonl / alert'ga tushmaydi; TG_API_URL
    http:// (shifrsiz) bo'lsa token yuborilmaydi."""
    import httpx

    class Boom:
        def __init__(self, *a, **k):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *a):
            return False

        async def post(self, url, **k):
            raise RuntimeError("x" * 80 + " " + url)         # token 109-belgidan: 120 lik kesish uni bo'lardi

    logs: list = []
    orig = httpx.AsyncClient
    httpx.AsyncClient = Boom
    try:
        n0 = len(_events("b2b_tg_xato"))
        ok = asyncio.run(M.b2b_telegram({"kompaniya": "D"}, "998901234567", token=TOKEN, chat="1",
                                        api_url="https://api.telegram.org", timeout=1, urinish=1, pauza=0,
                                        log=logs.append))
    finally:
        httpx.AsyncClient = orig
    assert ok is False
    ev = _events("b2b_tg_xato")[n0:]
    dump = json.dumps(ev, ensure_ascii=False) + " ".join(logs)
    for part in (TOKEN, TOKEN[:8], TOKEN[-12:], "sinov-TOKEN"):
        assert part not in dump, part
    logs.clear()
    assert asyncio.run(M.b2b_telegram({"kompaniya": "E"}, "998901234567", token=TOKEN, chat="1",
                                      api_url="http://api.telegram.org", log=logs.append)) is False
    assert any("https" in x for x in logs) and not any(TOKEN in x for x in logs)
