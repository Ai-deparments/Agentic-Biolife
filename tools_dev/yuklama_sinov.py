"""
Yuklama sinovi: bitta bot jarayoni (VoiceLab dvigateli, sunop/vl_call.py) bir vaqtda nechta qo'ng'iroqni ko'taradi.
Haqiqiy tarmoq va haqiqiy VoiceLab ishlatilmaydi: soxta VoiceLab (tests/test_vl.Mock asosida, kechikishlar real
qiymatga yaqin) va soxta Asterisk (AudioSocket, 20 ms / 320 bayt slin kadrlar, tests/test_vl.tone tovushlari).

  python tools_dev/yuklama_sinov.py                       to'liq to'plam: N=1 (asos) + N 2..30 x VL_LLM_CONCURRENCY 4..30
  python tools_dev/yuklama_sinov.py --n 5,10 --conc 10 --davomiylik 60      tanlangan kombinatsiyalar, qisqa suhbat
  python tools_dev/yuklama_sinov.py --reja 40:20,60:30 --davom      har N uchun o'z VL_LLM_CONCURRENCY si
  python tools_dev/yuklama_sinov.py --reja 40:15 --bot-jarayon 2 --chiqish _sinov/yuklama/natija_2jarayon.json
                                                 2 ta bot jarayoni (ikki port), N teng bo'linadi, conc — har biriga
  python tools_dev/yuklama_sinov.py --jadval _sinov/yuklama/natija.json      saqlangan natijadan markdown jadval

Alohida jarayonlar (o'lchovlar bir-biriga aralashmasin): soxta VoiceLab | bot(lar) (dvigatel + o'lchagichlar) | soxta
mijozlar (N > 30 da bir nechta jarayonga bo'linadi — mijoz tomoni tor joy bo'lmasin).
Dvigatel o'zgartirilmaydi: o'lchagichlar faqat chetdan o'raydi (AudioSocket writer, LLM slot navbati, event loop).

O'lchanadi: bot event loop kechikishi (p50/p95/p99), botdan chiqqan kadrlar jitteri (|oraliq - 20 ms|), "gap tugadi ->
telefonga ovoz" (mijoz tomonda: "Bir soniya" yoki javob) va "gap tugadi -> javob ovozi" (haqiqiy javob), LLM slot
navbatida kutish, CPU (jarayon va event loop oqimi), RAM. Soxta TTS: javob 400 Hz, "Bir soniya" 250 Hz (dvigatel ovoz
balandligini normallashtiradi — shuning uchun chastota bilan ajratiladi).

Windows: Python 3.12 da time.monotonic = GetTickCount64 (15,6 ms qadam), asyncio taymerlari va PhonePlayer kadr jadvali
shu soatda. Linux serverni taqlid qilish uchun standart bo'yicha: tizim taymeri 1 ms (timeBeginPeriod) va
monotonic = perf_counter (--windows-taymer — o'zgartirmasdan, Windows'ning o'z taymeri bilan). Linux'da hech narsa
qilinmaydi. Natijalar _sinov/yuklama/ ga (git'ga kirmaydi); xulosa: docs/YUKLAMA_NATIJALARI.md.
"""

import argparse
import asyncio
import json
import os
import platform
import random
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import uuid

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NATIJA_DIR = os.path.join(ROOT, "_sinov", "yuklama")

# ── Soxta VoiceLab kechikishlari (real qiymatga yaqin) ──
LLM_TTFT = (0.8, 1.2)              # birinchi token, s (tekis taqsimot)
LLM_BOLAK, LLM_BOLAK_S = 6, 0.015  # oqim: 6 belgi har 15 ms (~400 belgi/s)
TAHLIL_S = (1.5, 2.5)              # qo'ng'iroqdan keyingi tahlil (JSON)
TTS_TTFB = (0.2, 0.3)              # TTS birinchi bayt, s
TTS_SEK_HARF = 0.065               # ovoz davomiyligi: ~15 belgi/s
TTS_TEZLIK = 2.0                   # TTS ovozni real vaqtdan 2 marta tez yuboradi
JAVOB_HZ, KUTISH_HZ = 400, 250     # javob / "Bir soniya" (mijoz nol kesishlar bilan ajratadi)
KUTISH_MATN = ("bir soniya", "секунду", "one moment")

# ── Mijoz ssenariysi: chastota -> matn (soxta STT tests/test_vl.classify bilan taniydi) ──
SOZLAR = {
    440: "sement em to'rt yuz narxi qancha", 550: "armatura o'n ikki bormi", 660: "pp quvur yigirma kerak",
    1210: "kabel uch ga ikki yarim bormi",
    770: "yetkazib berish bormi", 990: "qayerda joylashgansiz", 1100: "to'lov qanday bo'ladi",
    1320: "soat nechagacha ishlaysiz",
    880: "rahmat xayr", 1430: "aytib bering",
}
MAHSULOT_HZ, ODDIY_HZ, XAYR_HZ, DAVOM_HZ = (440, 550, 660, 1210), (770, 990, 1100, 1320), 880, 1430
MAHSULOT_KALIT = ("sement", "armatura", "quvur", "kabel")
ODDIY_JAVOB = (("yetkazib", "Ha, Toshkent bo'ylab yetkazib beramiz, mashina narxi {narx}dan boshlanadi."),
               ("qayerda", "Markaziy do'konimiz Yashnobod tumanida, Cho'lpon ko'chasida, yetkazish {narx}dan."),
               ("to'lov", "Naqd, karta yoki perechisleniye bilan to'lash mumkin, eng kam buyurtma {narx}."),
               ("soat", "Har kuni ertalab sakkizdan kechki to'qqizgacha ishlaymiz, bugun aksiya {narx}dan."))
# guards.wants_tool ga tushmasin ("hisoblab beraymi" — dvigatel tool'siz va'da deb qo'shimcha LLM raundi qiladi)
YAKUNLAR = ("Qancha miqdorda olmoqchisiz?", "Yetkazib berish ham kerak bo'ladimi?", "Qaysi tumanga kerak bo'ladi?",
            "Boshqa o'lchamini ham aytib beraymi?")
OYLASH_S = (0.6, 1.4)              # bot gapi tugagach mijoz o'ylaydi
GAP_S = (1.2, 2.0)                 # mijoz gapi davomiyligi
PAUZA_EHTIMOL = 0.25               # gap o'rtasida 0,4 s pauza (oldindan javob boshlanib, tashlanadi)
JIM_S = 1.2                        # bot gapi tugadi: shuncha jimlik
JAVOB_KUT_S = 15.0                 # javob ovozi shuncha kelmasa — "javobsiz"

# ── Qabul chegarasi ──
LAG_P99_MS, JITTER_P99_MS, JAVOB_OSHISH = 10.0, 5.0, 1.10


# ══ Umumiy ════════════════════════════════════════════════════════════════════════════════════════════════════════
def _taymer(windows_taymer: bool):
    """Windows'da Linux serverdagi taymer aniqligini taqlid (modul docstring'i). Boshqa importlardan OLDIN."""
    if sys.platform == "win32" and not windows_taymer:
        import ctypes
        ctypes.windll.winmm.timeBeginPeriod(1)
        time.monotonic = time.perf_counter


def _loop_aniq(windows_taymer: bool):
    if sys.platform == "win32" and not windows_taymer:     # loop yaratilganda olingan 15,6 ms aniqlik — perf_counter'niki
        asyncio.get_running_loop()._clock_resolution = time.get_clock_info("perf_counter").resolution


def _muhit(d: str, vl_port: int, extra: dict | None = None):
    """tests/__main__ muhiti (tarmoq bloki: faqat 127.0.0.1; .env o'qilmaydi; soxta kalitlar) — papkalar run papkasiga."""
    sys.path.insert(0, ROOT)
    import tests.__main__ as sm
    for k, v in list(os.environ.items()):
        if sm.TMP in v:
            os.environ[k] = v.replace(sm.TMP, d)
    os.environ.update({"VOICELAB_BASE_URL": f"http://127.0.0.1:{vl_port}", "SUN_SINOV_VL_PORT": str(vl_port),
                       "VL_TTS_POOL": "3"})                # ishchi standarti (sinovda 2)
    os.environ.update(extra or {})
    for sub in ("data", "calls", "cache", "logs", "vl_cache"):
        os.makedirs(os.path.join(d, sub), exist_ok=True)
    shutil.rmtree(sm.TMP, ignore_errors=True)


def _pc(xs) -> dict:
    import numpy as np
    a = np.asarray(xs, dtype=float)
    if not a.size:
        return {"n": 0}
    p50, p95, p99 = np.percentile(a, [50, 95, 99])
    return {"n": int(a.size), "p50": round(float(p50), 2), "p95": round(float(p95), 2), "p99": round(float(p99), 2),
            "max": round(float(a.max()), 2)}


def _rss_mb() -> float:
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes as wt

        class PMC(ctypes.Structure):
            _fields_ = [("cb", wt.DWORD), ("PageFaultCount", wt.DWORD)] + [
                (n, ctypes.c_size_t) for n in ("PeakWorkingSetSize", "WorkingSetSize", "QuotaPeakPagedPoolUsage",
                                               "QuotaPagedPoolUsage", "QuotaPeakNonPagedPoolUsage",
                                               "QuotaNonPagedPoolUsage", "PagefileUsage", "PeakPagefileUsage")]
        k32, psapi = ctypes.windll.kernel32, ctypes.windll.psapi
        k32.GetCurrentProcess.restype = wt.HANDLE
        psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.POINTER(PMC), wt.DWORD]
        pmc = PMC()
        pmc.cb = ctypes.sizeof(PMC)
        psapi.GetProcessMemoryInfo(k32.GetCurrentProcess(), ctypes.byref(pmc), pmc.cb)
        return pmc.WorkingSetSize / 2 ** 20
    with open("/proc/self/status") as f:
        for line in f:
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    return 0.0


async def _lag(samples: list, interval: float = 0.01):
    """Event loop kechikishi: 10 ms uyqu qanchaga kechikib uyg'ondi (ms)."""
    while True:
        t = time.perf_counter()
        await asyncio.sleep(interval)
        samples.append((t, (time.perf_counter() - t - interval) * 1000))


async def _stdin_eof():
    await asyncio.get_running_loop().run_in_executor(None, sys.stdin.read)


def _yoz(path: str, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)
    os.replace(tmp, path)


# ══ 1. Soxta VoiceLab ═════════════════════════════════════════════════════════════════════════════════════════════
async def _vl(a):
    _loop_aniq(a.windows_taymer)
    from aiohttp import web

    from sunop import business
    from sunop.nutq import number_to_uzbek
    from tests import test_vl as tv

    tv.FREQ_TEXT.clear()
    tv.FREQ_TEXT.update(SOZLAR)
    tayyor_fayl = os.path.join(a.dir, "real")

    class SoxtaVL(tv.Mock):
        """tests/test_vl.Mock: /v1/models, /v1/voices, STT (FFT -> matn) o'sha; LLM va TTS — real vaqtga yaqin."""

        def __init__(self):
            super().__init__()
            self.rng = random.Random(a.seed)
            self.faol = self.eng_kop = self.sorovlar = self.toollar = 0
            self.tayyor = False

        def real(self) -> bool:
            """Bot tayyor bo'lguncha (kesh isitish) — kechikishsiz; keyin real vaqt."""
            if not self.tayyor:
                self.tayyor = os.path.exists(tayyor_fayl)
            return self.tayyor

        def _javob(self, last: dict, low: str) -> str:
            narx = f"{number_to_uzbek(self.rng.randrange(50, 9000) * 100)} so'm"   # har javob boshqa (TTS keshi)
            yakun = self.rng.choice(YAKUNLAR)
            if last["role"] == "tool":
                return f"Ha, bu mahsulot omborda bor, donasi {narx}. {yakun}"
            if low.startswith("[system:"):                    # dvigatel eslatmasi (nudge, uzilgan javob davomi)
                return "Tushunarli."
            if "xayr" in low:
                return business.GOODBYE
            for kalit, shablon in ODDIY_JAVOB:
                if kalit in low:
                    return f"{shablon.format(narx=narx)} {yakun}"
            return f"Tushundim, aniq ma'lumot beraman, narxlar {narx}dan boshlanadi. {yakun}"

        async def chat(self, request):
            body = await request.json()
            if body.get("stream") is False:                  # prime / tekshiruv (1 token) va tahlil — Mock javobi
                if self.real():
                    await asyncio.sleep(self.rng.uniform(*(LLM_TTFT if body.get("max_tokens") == 1 else TAHLIL_S)))
                return await super().chat(request)
            assert request.headers.get("Authorization") == f"Bearer {tv.VOICELAB_API_KEY}"
            msgs = body["messages"]
            last = msgs[-1]
            low = (last.get("content") or "").split("\n[CALL MEMORY")[0].lower()
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream", "X-LLM-Request-ID": "llm_yuklama"})
            await resp.prepare(request)

            def ev(delta=None, finish=None):
                return ("data: " + json.dumps({"choices": [{"index": 0, "delta": delta or {}, "finish_reason": finish}]},
                                              ensure_ascii=False) + "\n\n").encode()

            self.sorovlar += 1
            self.faol += 1
            self.eng_kop = max(self.eng_kop, self.faol)
            real = self.real()
            try:
                if real:
                    await asyncio.sleep(self.rng.uniform(*LLM_TTFT))
                if last["role"] == "user" and any(k in low for k in MAHSULOT_KALIT):
                    self.toollar += 1
                    sorov = json.dumps({"sorov": low.replace("aytib bering", "").strip()}, ensure_ascii=False)
                    await resp.write(ev({"role": "assistant", "tool_calls": [{
                        "index": 0, "id": f"call_{self.toollar}", "type": "function",
                        "function": {"name": "mahsulot_qidir", "arguments": ""}}]}))
                    await resp.write(ev({"tool_calls": [{"index": 0, "function": {"arguments": sorov}}]}))
                    await resp.write(ev(finish="tool_calls"))
                else:
                    text = self._javob(last, low)
                    for i in range(0, len(text), LLM_BOLAK):
                        await resp.write(ev({"content": text[i:i + LLM_BOLAK]}))
                        if real:
                            await asyncio.sleep(LLM_BOLAK_S)
                    await resp.write(ev(finish="stop"))
                await resp.write(b"data: [DONE]\n\n")
            except (ConnectionError, RuntimeError):              # dvigatel so'rovni tashladi (abort)
                pass
            finally:
                self.faol -= 1
            return resp

        async def tts(self, request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({"event": "ready", "format": "pcm_s16le", "sample_rate": 24000, "channels": 1})
            msg = await ws.receive()
            if msg.type.name != "TEXT":
                return ws
            text = json.loads(msg.data)["text"]
            real = self.real()
            if real:
                await asyncio.sleep(self.rng.uniform(*TTS_TTFB))
            kutish = text.strip().rstrip(".").lower() in KUTISH_MATN
            pcm = tv.tone(KUTISH_HZ if kutish else JAVOB_HZ, max(0.4, TTS_SEK_HARF * len(text)), 24000, lead=0.05)
            step = 24000 * 2 // 4                                 # 0,25 s
            try:
                for i in range(0, len(pcm), step):
                    await ws.send_bytes(pcm[i:i + step])
                    if real:
                        await asyncio.sleep(0.25 / TTS_TEZLIK)
                await ws.send_json({"event": "done", "duration_ms": len(pcm) // 48})
                async for _ in ws:
                    pass
            except (ConnectionError, RuntimeError):
                pass
            return ws

    mock = SoxtaVL()
    runner = await tv.start_mock(mock)                    # port: SUN_SINOV_VL_PORT (_muhit)
    lag: list[tuple] = []
    lag_task = asyncio.create_task(_lag(lag))             # soxta VoiceLab o'zi tor joy emasligini ko'rsatadi
    _yoz(os.path.join(a.dir, "vl_tayyor"), {"port": tv.PORT})
    await _stdin_eof()                                    # orkestrator stdin'ni yopadi
    lag_task.cancel()
    _yoz(os.path.join(a.dir, "vl.json"), {"llm_sorovlar": mock.sorovlar, "llm_eng_kop_parallel": mock.eng_kop,
                                          "tool_raundlar": mock.toollar, "tahlil": mock.analysis,
                                          "lag": _pc([v for _, v in lag])})
    await runner.cleanup()


# ══ 2. Bot (dvigatel + o'lchagichlar) ═════════════════════════════════════════════════════════════════════════════
class _KadrOlchov:
    """AudioSocket writer o'rami: botdan chiqqan har ovoz kadri (0x10) yozilgan payt. Qolgani — asl writer."""
    __slots__ = ("_w", "_t")

    def __init__(self, w, t: list):
        self._w, self._t = w, t

    def write(self, data):
        if data[:1] == b"\x10":
            self._t.append(time.perf_counter())
        return self._w.write(data)

    def __getattr__(self, name):
        return getattr(self._w, name)


async def _bot(a):
    _loop_aniq(a.windows_taymer)
    if a.sekin_ms:                                         # diagnostika: loop'ni shuncha ms+ band qilgan callback'lar
        import logging
        logging.basicConfig(level=logging.WARNING, stream=sys.stdout)
        loop = asyncio.get_running_loop()
        loop.set_debug(True)
        loop.slow_callback_duration = a.sekin_ms / 1000
    import numpy as np

    from sunop import jurnal, tahlil, tools, vl_call
    from sunop.katalog import CatalogIndex
    from tests import katalog_fixture as kf

    tools.set_katalog(CatalogIndex.from_snapshot(kf.generate(n=a.katalog, seed=11)))   # 5000 ta, haqiqiy indeks
    stack = vl_call.VoiceLabStack()
    if not await vl_call.prepare(stack):
        raise SystemExit("ovoz tayyor emas")

    # LLM slot navbati (VL_LLM_CONCURRENCY): faqat jonli suhbat chat'i (tahlil o'z chat'ida)
    slot = stack.chat.slots
    asl_acquire = slot.acquire
    slot_kut, slot_eng = [], [0]

    async def acquire(commit_event, state):
        t = time.perf_counter()
        ok = await asl_acquire(commit_event, state)
        if ok:
            slot_kut.append((time.perf_counter() - t) * 1000)
            slot_eng[0] = max(slot_eng[0], slot.used)
        return ok

    slot.acquire = acquire

    # Event loop ichidagi sinxron qadamlar (loop'ni shuncha band qiladi): qo'ng'iroq boshlanishi (VoiceLabCall.__init__),
    # har javobdan keyin suhbat xotirasi fayli (xotira.save), qo'ng'iroq yakuni (_summary: xotira, CSV, jurnal SQLite)
    sinxron: dict[str, list] = {"boshlash": [], "xotira": [], "yakun": [], "jurnal": []}

    def vaqtla(obj, nom, kalit):
        asl = getattr(obj, nom)

        def o(*args, **kw):
            t = time.perf_counter()
            try:
                return asl(*args, **kw)
            finally:
                if threading.current_thread() is threading.main_thread():
                    sinxron[kalit].append((time.perf_counter() - t) * 1000)
        setattr(obj, nom, o)

    import threading

    from sunop import xotira
    mening: list[str] = []                                  # shu bot jarayoniga kelgan qo'ng'iroqlar (jurnal uchun)
    asl_init = vl_call.VoiceLabCall.__init__

    def init(self, *args, **kw):
        asl_init(self, *args, **kw)
        mening.append(self.call_id)

    vl_call.VoiceLabCall.__init__ = init
    vaqtla(vl_call.VoiceLabCall, "__init__", "boshlash")
    vaqtla(vl_call.VoiceLabCall, "_summary", "yakun")
    vaqtla(xotira.CallMemoryStore, "save", "xotira")
    vaqtla(jurnal, "finish_call", "jurnal")

    import gc
    gc_ms: list[tuple] = []                                 # (t, avlod, ms): Python GC to'xtashlari (loop ham to'xtaydi)
    gc_bosh = [0.0]

    def gc_olchov(phase, info):
        if phase == "start":
            gc_bosh[0] = time.perf_counter()
        else:
            gc_ms.append((gc_bosh[0], info["generation"], (time.perf_counter() - gc_bosh[0]) * 1000))

    gc.callbacks.append(gc_olchov)

    kadrlar: list[list[float]] = []
    st = {"faol": 0, "kelgan": 0, "t0": None, "t1": None}
    tugadi = asyncio.Event()
    namuna: list[tuple] = []                                # (t, rss_mb, loop_cpu, jarayon_cpu)

    def olcha():
        namuna.append((time.perf_counter(), _rss_mb(), time.thread_time(), time.process_time()))

    async def ulanish(r, w):
        rec: list[float] = []
        kadrlar.append(rec)
        if st["t0"] is None:
            st["t0"] = time.perf_counter()
            olcha()
        st["faol"] += 1
        st["kelgan"] += 1
        try:
            await vl_call.handle_connection(stack, r, _KadrOlchov(w, rec))
        finally:
            st["faol"] -= 1
            if st["faol"] == 0 and st["kelgan"] >= a.n and st["t1"] is None:
                st["t1"] = time.perf_counter()
                olcha()
                tugadi.set()

    async def sampler():
        while True:
            olcha()
            await asyncio.sleep(0.5)

    server = await asyncio.start_server(ulanish, "127.0.0.1", a.port)
    lag: list[tuple] = []
    bg = [asyncio.create_task(_lag(lag)), asyncio.create_task(sampler())]
    t_tayyor = time.perf_counter()
    _yoz(os.path.join(a.dir, f"bot_tayyor_{a.idx}"), {"t": t_tayyor})
    try:
        await asyncio.wait_for(tugadi.wait(), a.stagger + a.davomiylik + 240)
    except asyncio.TimeoutError:
        st["t1"] = time.perf_counter()
        olcha()
    for t in bg:
        t.cancel()
    server.close()
    t0, t1 = st["t0"] or t_tayyor, st["t1"]

    lag_oyna = [ms for t, ms in lag if t0 <= t <= t1]
    lag_bosh = [ms for t, ms in lag if t_tayyor <= t < t0]
    dev = []
    for rec in kadrlar:
        if len(rec) > 6:
            dev.append(np.abs(np.diff(np.asarray(rec[5:])) * 1000 - 20.0))
    dev = np.concatenate(dev) if dev else np.zeros(0)
    w = [x for x in namuna if t0 <= x[0] <= t1]
    sek = []                                               # har ~1 s dagi loop oqimi CPU %
    for i in range(2, len(w), 2):
        dt = w[i][0] - w[i - 2][0]
        if dt > 0:
            sek.append((w[i][2] - w[i - 2][2]) / dt * 100)
    wall = (w[-1][0] - w[0][0]) if len(w) > 1 else 0.0
    cpu = {}
    if wall > 0:
        cpu = {"jarayon_foiz": round((w[-1][3] - w[0][3]) / wall * 100, 1),
               "loop_foiz": round((w[-1][2] - w[0][2]) / wall * 100, 1),
               "loop_1s": _pc(sek)}
    ram = {"bosh_mb": round(namuna[0][1], 1) if namuna else None,
           "oyna_oldi_mb": round(next((x[1] for x in namuna if x[0] >= t0), 0), 1),
           "eng_kop_mb": round(max((x[1] for x in w), default=0), 1)}

    await asyncio.sleep(3.0)                               # jurnal yozuvlari (fon oqimlari) tugasin
    if tahlil._background:
        await asyncio.wait(set(tahlil._background), timeout=10)
    ids = list(mening)
    lat, ttft, dv = [], [], {"holds": 0, "stt_holds": 0, "guard_drops": 0, "nudges": 0, "rescued": 0, "xato": 0,
                                  "yozuvlar": 0}
    for cid in ids:
        rec = jurnal.get_call(cid) or {}
        if not rec:
            continue
        dv["yozuvlar"] += 1
        m = rec.get("metrics") or {}
        for k in ("holds", "stt_holds", "guard_drops", "nudges"):
            dv[k] += int(m.get(k) or 0)
        dv["rescued"] += 1 if m.get("rescued") else 0
        dv["xato"] += 1 if rec.get("status") == "xato" else 0
        for t in rec.get("turns") or []:
            if t.get("latency_ms") and float(t["latency_ms"]) >= vl_call.MIN_REAL_LATENCY_MS:
                lat.append(float(t["latency_ms"]))
            if t.get("ttft_ms"):
                ttft.append(float(t["ttft_ms"]))
    s = stack.chat.stats
    _yoz(os.path.join(a.dir, f"bot_{a.idx}.json"), {
        "oyna_s": round(t1 - t0, 1), "qongiroqlar": st["kelgan"],
        "lag": _pc(lag_oyna), "lag_bosh": _pc(lag_bosh), "jitter": _pc(dev),
        "slot": {"kutish_ms": _pc(slot_kut), "kutgan_50ms": sum(1 for x in slot_kut if x > 50),
                 "eng_band": slot_eng[0], "conc": stack.chat.concurrency, "drained": s.drained, "aborted": s.aborted,
                 "xato": s.errors},
        "cpu": cpu, "ram": ram,
        "gc": {f"avlod{g}": dict(_pc([ms for t, gg, ms in gc_ms if gg == g and t0 <= t <= t1]))
               for g in (0, 1, 2)},
        "lag_20ms": sum(1 for v in lag_oyna if v > 20),
        "sinxron_ms": {k: _pc(v) for k, v in sinxron.items()},
        "dvigatel": dict(dv, latency=_pc(lat), ttft=_pc(ttft)),
    })
    try:
        await asyncio.wait_for(stack.close(20), 40)
    except Exception as e:  # noqa: BLE001
        print(f"  stack.close: {e!r}", flush=True)


# ══ 3. Soxta mijozlar (Asterisk AudioSocket) ══════════════════════════════════════════════════════════════════════
async def _mijoz(a):
    _loop_aniq(a.windows_taymer)
    import numpy as np

    from sunop.audiosocket import KIND_AUDIO, KIND_HANGUP, KIND_UUID, packet, read_packet
    from sunop.config import CALLS_DIR
    from tests.test_vl import sil, tone

    rng = random.Random(a.seed)
    ids = [str(uuid.UUID(int=rng.getrandbits(128), version=4)) for _ in range(a.n)]
    offs = [0.0] + sorted(rng.uniform(0, a.stagger) for _ in range(a.n - 1))
    portlar = [int(x) for x in a.portlar.split(",")]
    mening = [i for i in range(a.n) if i % a.mijoz_soni == a.idx]      # shu mijoz jarayonining qo'ng'iroqlari

    def turi(payload: bytes) -> int:
        """0 — jim, 1 — "Bir soniya" (250 Hz), 2 — javob ovozi (400 Hz), 3 — ovoz, lekin aniqlanmadi (gap boshi:
        PcmShaper o'tishi). Nol kesishlar 20 ms da: 250 Hz — 10, 400 Hz — 15-16."""
        x = np.frombuffer(payload, np.int16)
        if not x.size or int(np.abs(x.astype(np.int32)).max()) <= 300:
            return 0
        zc = int(np.count_nonzero(np.diff(np.signbit(x))))
        return 1 if 8 <= zc <= 12 else 2 if 13 <= zc <= 19 else 3

    async def qongiroq(i: int, cid: str) -> dict:
        r = random.Random(a.seed * 1000 + i)
        await asyncio.sleep(offs[i])
        with open(os.path.join(CALLS_DIR, cid), "w") as f:
            f.write(f"in|99890{r.randrange(10 ** 7):07d}||")
        port = portlar[_bot_idx(i, a.mijoz_soni, len(portlar))]
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        writer.get_extra_info("socket").setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        writer.write(packet(KIND_UUID, uuid.UUID(cid).bytes))
        t_start = time.perf_counter()
        s = {"rx": [], "oxirgi": None, "mark": t_start, "ovoz": None, "javob": None, "out": bytearray(),
             "gapir": False}
        hung, gap_tugadi = asyncio.Event(), asyncio.Event()

        async def rx():
            try:
                while True:
                    kind, payload = await read_packet(reader)
                    t = time.perf_counter()
                    if kind == KIND_AUDIO:
                        s["rx"].append(t)
                        k = turi(payload)
                        if k:
                            s["oxirgi"] = t
                            if s["ovoz"] is None:
                                s["ovoz"] = t
                            if k == 2 and s["javob"] is None:
                                s["javob"] = t
                    elif kind == KIND_HANGUP:
                        return
            except (asyncio.IncompleteReadError, ConnectionError):
                pass
            finally:
                hung.set()

        async def tx():
            n, t0, jim = 0, time.perf_counter(), bytes(320)
            try:
                while not hung.is_set():
                    if s["out"]:
                        frame = bytes(s["out"][:320]).ljust(320, b"\0")
                        del s["out"][:320]
                    else:
                        frame = jim
                    writer.write(packet(KIND_AUDIO, frame))
                    if s["gapir"] and not s["out"]:              # gapning oxirgi kadri ketdi — kechikish shu paytdan
                        s.update(gapir=False, mark=time.perf_counter(), ovoz=None, javob=None)
                        gap_tugadi.set()
                    await writer.drain()
                    n += 1
                    await asyncio.sleep(max(0.0, t0 + n * 0.02 - time.perf_counter()))
            except ConnectionError:
                hung.set()

        async def javob_kut(limit: float = JAVOB_KUT_S):
            """Javob ovozi kelib, keyin JIM_S jimlik (bot gapi tugadi) — yoki limit / go'shak."""
            t_lim = s["mark"] + limit
            while not hung.is_set():
                t = time.perf_counter()
                if s["javob"] is not None and s["oxirgi"] is not None and t - s["oxirgi"] >= JIM_S:
                    return
                if s["javob"] is None and t > t_lim:
                    return
                if t > s["mark"] + 60:
                    return
                await asyncio.sleep(0.05)

        tasks = [asyncio.create_task(rx()), asyncio.create_task(tx())]
        await javob_kut()
        res = {"salom_ms": round((s["ovoz"] - t_start) * 1000) if s["ovoz"] else None, "turlar": []}
        nav = r.randrange(2)
        while not hung.is_set():
            await asyncio.sleep(r.uniform(*OYLASH_S))
            if time.perf_counter() - t_start >= a.davomiylik:
                tur, hz = "xayr", XAYR_HZ
            else:
                tur = ("mahsulot", "oddiy")[nav % 2]
                hz = r.choice(MAHSULOT_HZ if tur == "mahsulot" else ODDIY_HZ)
                nav += 1
            dur = r.uniform(*GAP_S)
            pauza = tur != "xayr" and r.random() < PAUZA_EHTIMOL
            pcm = tone(hz, dur * 0.6) + sil(0.4) + tone(DAVOM_HZ, 0.7) if pauza else tone(hz, dur)
            gap_tugadi.clear()
            s["out"].extend(pcm)
            s["gapir"] = True
            await gap_tugadi.wait()
            await javob_kut()
            m = s["mark"]
            res["turlar"].append({"tur": tur, "pauza": pauza,
                                  "ovoz_ms": round((s["ovoz"] - m) * 1000) if s["ovoz"] else None,
                                  "javob_ms": round((s["javob"] - m) * 1000) if s["javob"] else None})
            if tur == "xayr":
                try:
                    await asyncio.wait_for(hung.wait(), 15)
                except asyncio.TimeoutError:
                    pass
                break
        res["bot_qoydi"] = hung.is_set()
        res["davomiylik_s"] = round(time.perf_counter() - t_start, 1)
        if not hung.is_set():
            try:
                writer.write(packet(KIND_HANGUP))
                await writer.drain()
            except ConnectionError:
                pass
        hung.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        writer.close()
        rx_t = np.asarray(s["rx"][5:])
        res["rx_jitter"] = np.abs(np.diff(rx_t) * 1000 - 20.0) if rx_t.size > 1 else np.zeros(0)
        return res

    lag: list[tuple] = []
    lag_task = asyncio.create_task(_lag(lag))
    natija = await asyncio.gather(*(qongiroq(i, ids[i]) for i in mening), return_exceptions=True)
    lag_task.cancel()
    ok = [x for x in natija if isinstance(x, dict)]
    rxj = [x.pop("rx_jitter") for x in ok]
    _yoz(os.path.join(a.dir, f"mijoz_{a.idx}.json"), {
        "qongiroqlar": ok, "xatolar": [repr(x) for x in natija if not isinstance(x, dict)][:5],
        "rx_jitter": _pc(np.concatenate(rxj) if rxj else []), "lag": _pc([v for _, v in lag]),
    })


def _bot_idx(i: int, mijoz_soni: int, bot_soni: int) -> int:
    """i-qo'ng'iroq qaysi bot jarayoniga: har mijoz jarayonining qo'ng'iroqlari botlar orasida navbat bilan."""
    return (i // mijoz_soni) % bot_soni


def _eng_yomon(xs: list) -> dict:
    """Bir nechta jarayon foizlik ko'rsatkichlari — har kalit bo'yicha eng yomoni (konservativ)."""
    xs = [x for x in xs if (x or {}).get("n")]
    return {k: max(x[k] for x in xs) for k in xs[0]} if xs else {"n": 0}


def _mijoz_jamla(qismlar: list) -> dict:
    """Mijoz jarayonlari xom natijasi -> umumiy ko'rsatkichlar (rx jitter va lag — eng yomon jarayonniki)."""
    ok = [x for q in qismlar for x in q["qongiroqlar"]]
    turlar = [t for x in ok for t in x["turlar"]]

    def ms(kalit, *tur):
        return [t[kalit] for t in turlar if t["tur"] in tur and t[kalit] is not None]

    return {
        "qongiroqlar": len(ok), "xatolar": [e for q in qismlar for e in q["xatolar"]][:5], "turlar": len(turlar),
        "bot_qoydi": sum(1 for x in ok if x["bot_qoydi"]),
        "davomiylik_s": _pc([x["davomiylik_s"] for x in ok]),
        "salom_ms": _pc([x["salom_ms"] for x in ok if x["salom_ms"] is not None]),
        "javob_oddiy_ms": _pc(ms("javob_ms", "oddiy")), "javob_mahsulot_ms": _pc(ms("javob_ms", "mahsulot")),
        "ovoz_ms": _pc(ms("ovoz_ms", "oddiy", "mahsulot")), "javob_xayr_ms": _pc(ms("javob_ms", "xayr")),
        "kutish_eshitildi": sum(1 for t in turlar if t["ovoz_ms"] is not None and t["javob_ms"] is not None
                                and t["javob_ms"] - t["ovoz_ms"] > 100),
        "javobsiz": sum(1 for t in turlar if t["javob_ms"] is None),
        "rx_jitter": _eng_yomon([q["rx_jitter"] for q in qismlar]), "lag": _eng_yomon([q["lag"] for q in qismlar]),
        "jarayonlar": len(qismlar),
    }


def _bot_jamla(botlar: list) -> dict:
    """Bir nechta bot jarayoni: loop/jitter/slot — eng yomon jarayonniki, CPU va RAM — yig'indi, sanoqlar — yig'indi."""
    if len(botlar) == 1:
        return botlar[0]

    def ichki(b, *yol):
        for k in yol:
            b = (b or {}).get(k) or {}
        return b

    def yomon(*yol):
        return _eng_yomon([ichki(b, *yol) for b in botlar])

    cpu = [b.get("cpu") or {} for b in botlar]
    ram = [b.get("ram") or {} for b in botlar]
    dv = [b.get("dvigatel") or {} for b in botlar]
    return {
        "oyna_s": max(b.get("oyna_s") or 0 for b in botlar), "qongiroqlar": sum(b.get("qongiroqlar") or 0 for b in botlar),
        "lag": yomon("lag"), "lag_bosh": yomon("lag_bosh"), "jitter": yomon("jitter"),
        "slot": {"kutish_ms": yomon("slot", "kutish_ms"),
                 "kutgan_50ms": sum(ichki(b, "slot").get("kutgan_50ms", 0) for b in botlar),
                 "eng_band": max(ichki(b, "slot").get("eng_band", 0) for b in botlar),
                 "conc": ichki(botlar[0], "slot").get("conc")},
        "cpu": {"jarayon_foiz": round(sum(c.get("jarayon_foiz") or 0 for c in cpu), 1),
                "loop_foiz": max(c.get("loop_foiz") or 0 for c in cpu), "loop_1s": yomon("cpu", "loop_1s"),
                "har_jarayon": [c.get("jarayon_foiz") for c in cpu]},
        "ram": {"oyna_oldi_mb": round(sum(r.get("oyna_oldi_mb") or 0 for r in ram), 1),
                "eng_kop_mb": round(sum(r.get("eng_kop_mb") or 0 for r in ram), 1)},
        "gc": {g: yomon("gc", g) for g in ("avlod0", "avlod1", "avlod2")},
        "lag_20ms": sum(b.get("lag_20ms") or 0 for b in botlar),
        "sinxron_ms": {k: yomon("sinxron_ms", k) for k in ("boshlash", "xotira", "yakun", "jurnal")},
        "dvigatel": dict({k: sum(d.get(k) or 0 for d in dv) for k in
                          ("holds", "stt_holds", "guard_drops", "nudges", "rescued", "xato", "yozuvlar")},
                         latency=yomon("dvigatel", "latency"), ttft=yomon("dvigatel", "ttft")),
    }


# ══ Orkestrator ═══════════════════════════════════════════════════════════════════════════════════════════════════
def _bosh_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _kut_fayl(path: str, proc: subprocess.Popen, limit: float, nom: str):
    t = time.monotonic() + limit
    while not os.path.exists(path):
        if proc.poll() is not None:
            raise RuntimeError(f"{nom} jarayoni to'xtadi (kod {proc.returncode})")
        if time.monotonic() > t:
            raise RuntimeError(f"{nom} {limit:.0f} s da tayyor bo'lmadi")
        time.sleep(0.2)


def _bir_run(n: int, conc: int, a) -> dict:
    k = max(1, a.bot_jarayon)
    m = a.mijoz_jarayon or max(1, -(-n // 30))             # standart: har 30 qo'ng'iroqqa bitta mijoz jarayoni
    d = tempfile.mkdtemp(prefix=f"yuklama_{n}_{conc}_{k}_")
    vl_port, bot_portlar = _bosh_port(), [_bosh_port() for _ in range(k)]
    davomiylik = a.asos_davomiylik if n == 1 else a.davomiylik
    stagger = 0.0 if n == 1 else a.stagger
    umumiy = [sys.executable, os.path.abspath(__file__), "--dir", d, "--vl-port", str(vl_port), "--n", str(n),
              "--conc", str(conc), "--seed", str(a.seed), "--davomiylik", str(davomiylik), "--stagger", str(stagger),
              "--katalog", str(a.katalog), "--sekin-ms", str(a.sekin_ms)] + (
        ["--windows-taymer"] if a.windows_taymer else []) + [x for kv in a.muhit for x in ("--muhit", kv)]
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    procs, loglar = [], []

    def boshla(rol, port, stdin=None, idx=0, extra=()):
        log = open(os.path.join(d, f"{rol}_{idx}.log"), "w", encoding="utf-8")
        loglar.append(log)
        flags = 0x80 if a.ustuvor and rol == "bot" and sys.platform == "win32" else 0   # HIGH_PRIORITY_CLASS
        p = subprocess.Popen(umumiy + ["--rol", rol, "--port", str(port), "--idx", str(idx), *extra],
                             stdout=log, stderr=subprocess.STDOUT, stdin=stdin, env=env, cwd=ROOT, creationflags=flags)
        procs.append(p)
        return p

    def oqi(nom):
        with open(os.path.join(d, nom), encoding="utf-8") as f:
            return json.load(f)

    t0 = time.monotonic()
    try:
        vl = boshla("vl", vl_port, stdin=subprocess.PIPE)
        _kut_fayl(os.path.join(d, "vl_tayyor"), vl, 60, "soxta VoiceLab")
        ulush = [sum(1 for i in range(n) if _bot_idx(i, m, k) == b) for b in range(k)]
        botlar = []
        for b in range(k):                                  # ketma-ket: kesh isitish bir-biriga xalaqit bermasin
            botlar.append(boshla("bot", bot_portlar[b], idx=b, extra=("--ulush", str(ulush[b]))))
            _kut_fayl(os.path.join(d, f"bot_tayyor_{b}"), botlar[-1], 240, f"bot {b}")
        _yoz(os.path.join(d, "real"), {"t": time.time()})   # soxta VoiceLab real vaqt kechikishlariga o'tadi
        mijozlar = [boshla("mijoz", 0, idx=j, extra=("--portlar", ",".join(map(str, bot_portlar)),
                                                     "--mijoz-soni", str(m))) for j in range(m)]
        for p in mijozlar:
            p.wait(timeout=stagger + davomiylik + 240)
        for p in botlar:
            p.wait(timeout=150)
        vl.stdin.close()
        vl.wait(timeout=30)
        bot_list = [oqi(f"bot_{b}.json") for b in range(k)]
        bot_r = _bot_jamla(bot_list)
        mijoz_r = _mijoz_jamla([oqi(f"mijoz_{j}.json") for j in range(m)])
        vl_r = oqi("vl.json")
        ok = True
    except Exception as e:  # noqa: BLE001
        print(f"  ❌ N={n} conc={conc}: {e!r} — loglar: {d}", flush=True)
        bot_r = mijoz_r = vl_r = {}
        bot_list = []
        ok = False
    finally:
        for p in procs:
            if p.poll() is None:
                p.kill()
        for log in loglar:
            log.close()
    if ok and not a.qoldir:
        shutil.rmtree(d, ignore_errors=True)
    elif ok:
        print(f"    papka: {d}", flush=True)
    return {"n": n, "conc": conc, "jarayon": k, "mijoz_jarayon": m, "davomiylik": davomiylik,
            "sekund": round(time.monotonic() - t0), "ok": ok, "bot": bot_r, "mijoz": mijoz_r, "vl": vl_r,
            "botlar": bot_list if k > 1 else []}


def _baho(run: dict, asos: dict | None) -> dict:
    """Qabul chegarasi: lag p99 <= 10 ms, jitter p99 <= 5 ms, javob p50 (oddiy va mahsulot) <= asos x 1,10."""
    b, m = run.get("bot") or {}, run.get("mijoz") or {}
    lag = (b.get("lag") or {}).get("p99")
    jit = (b.get("jitter") or {}).get("p99")
    out = {"lag": lag is not None and lag <= LAG_P99_MS, "jitter": jit is not None and jit <= JITTER_P99_MS}
    for k in ("javob_oddiy_ms", "javob_mahsulot_ms"):
        cur = (m.get(k) or {}).get("p50")
        base = ((asos or {}).get("mijoz", {}).get(k) or {}).get("p50")
        out[k] = cur is not None and base is not None and cur <= base * JAVOB_OSHISH
        out[k + "_nisbat"] = round(cur / base, 3) if cur and base else None
    out["javobsiz"] = m.get("javobsiz", 1) == 0 and m.get("qongiroqlar") == run["n"]
    out["hammasi"] = all(out[k] for k in ("lag", "jitter", "javob_oddiy_ms", "javob_mahsulot_ms", "javobsiz"))
    return out


QABUL_NOMI = (("lag", "lag"), ("jitter", "jitter"), ("javob_oddiy_ms", "oddiy"), ("javob_mahsulot_ms", "mahsulot"),
              ("javobsiz", "javobsiz"))


def _qator(run: dict, asos: dict | None) -> str:
    b, m = run.get("bot") or {}, run.get("mijoz") or {}
    if not run.get("ok"):
        return f"| {run['n']} | {run['conc']} | ❌ ishga tushmadi | | | | | | | | | |"
    g = _baho(run, asos)
    cpu, ram, sl, dv = b.get("cpu") or {}, b.get("ram") or {}, b.get("slot") or {}, b.get("dvigatel") or {}
    turlar = max(1, m.get("turlar") or 1)
    hold = dv.get("holds", 0) + dv.get("stt_holds", 0)
    ram_q = ((ram.get("eng_kop_mb") or 0) - (ram.get("oyna_oldi_mb") or 0)) / max(1, run["n"])

    def v(x, k="p50", f="{:.0f}"):
        x = (x or {}).get(k)
        return f.format(x) if x is not None else "—"

    k = run.get("jarayon", 1)
    nn = f"{run['n']} ({k}×{run['n'] // k})" if k > 1 else f"{run['n']}"
    return (f"| {nn} | {run['conc']} | {v(b.get('lag'), 'p50', '{:.1f}')} / {v(b.get('lag'), 'p95', '{:.1f}')} / "
            f"{v(b.get('lag'), 'p99', '{:.1f}')} | {v(b.get('jitter'), 'p99', '{:.1f}')} | "
            f"{v(m.get('javob_oddiy_ms'))} / {v(m.get('javob_oddiy_ms'), 'p95')} | "
            f"{v(m.get('javob_mahsulot_ms'))} / {v(m.get('javob_mahsulot_ms'), 'p95')} | "
            f"{v(m.get('ovoz_ms'))} / {v(m.get('ovoz_ms'), 'p95')} | "
            f"{hold} / {turlar} | {v(sl.get('kutish_ms'))} / {v(sl.get('kutish_ms'), 'p95')} / "
            f"{v(sl.get('kutish_ms'), 'max')} | "
            f"{cpu.get('jarayon_foiz', '—')} / {cpu.get('loop_foiz', '—')} | "
            f"{(cpu.get('jarayon_foiz') or 0) / run['n']:.1f} | {ram.get('eng_kop_mb', '—')} (+{ram_q:.1f}) | "
            f"{'✅' if g['hammasi'] else '❌ ' + ', '.join(nom for k, nom in QABUL_NOMI if not g[k])} |")


JADVAL_BOSH = ("| N | conc | loop lag p50/p95/p99, ms | kadr jitter p99, ms | javob (oddiy) p50/p95, ms | "
               "javob (mahsulot) p50/p95, ms | birinchi ovoz p50/p95, ms | \"Bir soniya\" / turlar | "
               "LLM slot kutish p50/p95/max, ms | CPU % jarayon / loop | CPU %/qo'ng'iroq | RAM eng ko'p, MB "
               "(+MB/qo'ng'iroq) | qabul |\n|---|---|---|---|---|---|---|---|---|---|---|---|---|")


def _asos(runs: list) -> dict | None:
    """N=1 asos: shu fayldan, bo'lmasa _sinov/yuklama/natija.json dan (2 jarayon / diagnostika fayllari uchun)."""
    asos = next((r for r in runs if r["n"] == 1 and r.get("ok")), None)
    if asos is None and os.path.exists(os.path.join(NATIJA_DIR, "natija.json")):
        with open(os.path.join(NATIJA_DIR, "natija.json"), encoding="utf-8") as f:
            asos = next((r for r in json.load(f).get("runs", []) if r["n"] == 1 and r.get("ok")), None)
    return asos


def _jadval(natija: dict) -> str:
    runs = natija.get("runs") or []
    asos = _asos(runs)
    qatorlar = [JADVAL_BOSH] + [_qator(r, asos) for r in
                                sorted(runs, key=lambda r: (r.get("jarayon", 1), r["conc"], r["n"]))]
    return "\n".join(qatorlar)


def _orkestr(a):
    ns = [int(x) for x in a.n_list.split(",") if x.strip()]
    concs = [int(x) for x in a.conc_list.split(",") if x.strip()]
    os.makedirs(NATIJA_DIR, exist_ok=True)
    path = a.chiqish or os.path.join(NATIJA_DIR, "natija.json")
    natija = {"meta": {"sana": time.strftime("%Y-%m-%d %H:%M"), "platforma": platform.platform(),
                       "python": sys.version.split()[0], "cpu": platform.processor(), "yadrolar": os.cpu_count(),
                       "taymer": ("linux (o'z taymeri)" if sys.platform != "win32" else "windows (standart, 15,6 ms)"
                                  if a.windows_taymer else "linuxdek (timeBeginPeriod 1 ms + perf_counter)"),
                       "davomiylik": a.davomiylik, "asos_davomiylik": a.asos_davomiylik, "stagger": a.stagger,
                       "seed": a.seed, "katalog": a.katalog, "muhit": a.muhit,
                       "soxta_vl": {"llm_ttft_s": LLM_TTFT, "tts_ttfb_s": TTS_TTFB, "tts_s_harf": TTS_SEK_HARF,
                                    "tahlil_s": TAHLIL_S}},
               "runs": []}
    if a.davom and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            natija["runs"] = json.load(f).get("runs", [])
    k = max(1, a.bot_jarayon)
    bor = {(r["n"], r["conc"]) for r in natija["runs"] if r.get("ok") and r.get("jarayon", 1) == k}
    if a.reja:                                              # "40:20,60:30" — har N uchun o'z conc'i
        reja = [tuple(int(x) for x in p.split(":")) for p in a.reja.split(",") if p.strip()]
    else:
        reja = [(n, c) for c in concs for n in ns]
    asos = a.asos if a.asos is not None else not a.reja
    reja = ([(1, concs[0])] if asos and k == 1 else []) + reja
    reja = [x for x in dict.fromkeys(reja) if x not in bor]
    print(f"  Yuklama sinovi: {len(reja)} ta run, natija -> {path}", flush=True)
    for n, c in reja:
        print(f"  ▶ N={n} conc={c} ...", flush=True)
        run = _bir_run(n, c, a)
        natija["runs"] = [r for r in natija["runs"] if (r["n"], r["conc"], r.get("jarayon", 1)) != (n, c, k)] + [run]
        _yoz(path, natija)
        print("    " + _qator(run, _asos(natija["runs"])) + f"  ({run['sekund']} s)", flush=True)
    print("\n" + _jadval(natija))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--n", dest="n_list", default="2,5,10,15,20,30", help="bir vaqtdagi qo'ng'iroqlar (vergul bilan)")
    p.add_argument("--conc", dest="conc_list", default="4,10,20,30", help="VL_LLM_CONCURRENCY qiymatlari")
    p.add_argument("--davomiylik", type=float, default=120, help="suhbat, s (keyin mijoz xayrlashadi)")
    p.add_argument("--asos-davomiylik", type=float, default=300, help="N=1 asos suhbati, s (p50 shovqini kamroq)")
    p.add_argument("--stagger", type=float, default=10, help="qo'ng'iroqlar 0..shu soniya ichida boshlanadi")
    p.add_argument("--seed", type=int, default=20261017)
    p.add_argument("--katalog", type=int, default=5000, help="sintetik katalog hajmi (tests/katalog_fixture)")
    p.add_argument("--asos", action=argparse.BooleanOptionalAction, default=None,
                   help="N=1 asos run (standart: --reja bo'lmasa ha)")
    p.add_argument("--reja", default="", help="N:conc juftlari, masalan 40:20,60:30 (--n/--conc o'rniga)")
    p.add_argument("--bot-jarayon", type=int, default=1, help="bot jarayonlari soni (har biri o'z portida)")
    p.add_argument("--mijoz-jarayon", type=int, default=0, help="soxta mijoz jarayonlari (0 — har 30 ga bittadan)")
    p.add_argument("--davom", action="store_true", help="natija faylidagi tayyor run'lar qayta o'tkazilmaydi")
    p.add_argument("--chiqish", default="", help="natija JSON yo'li (standart _sinov/yuklama/natija.json)")
    p.add_argument("--jadval", default="", help="saqlangan natija JSON'idan markdown jadval chiqarish")
    p.add_argument("--windows-taymer", action="store_true", help="Windows taymerini o'zgartirmaslik (15,6 ms)")
    p.add_argument("--sekin-ms", type=float, default=0, help="diagnostika: bot loop'ini shuncha ms+ band qilganlar logi")
    p.add_argument("--qoldir", action="store_true", help="run papkasi (loglar) o'chirilmasin")
    p.add_argument("--ustuvor", action="store_true", help="diagnostika: bot jarayoni Windows'da yuqori ustuvorlikda")
    p.add_argument("--muhit", action="append", default=[], metavar="KALIT=QIYMAT",
                   help="diagnostika: bot sozlamasi (masalan VL_XOTIRA=0), takrorlanadi")
    # ichki: rol jarayonlari
    p.add_argument("--rol", choices=("vl", "bot", "mijoz"), help=argparse.SUPPRESS)
    p.add_argument("--dir", help=argparse.SUPPRESS)
    p.add_argument("--port", type=int, help=argparse.SUPPRESS)
    p.add_argument("--vl-port", type=int, help=argparse.SUPPRESS)
    p.add_argument("--idx", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument("--ulush", type=int, default=0, help=argparse.SUPPRESS)
    p.add_argument("--portlar", default="", help=argparse.SUPPRESS)
    p.add_argument("--mijoz-soni", type=int, default=1, help=argparse.SUPPRESS)
    a = p.parse_args()
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if a.jadval:
        with open(a.jadval, encoding="utf-8") as f:
            print(_jadval(json.load(f)))
        return
    if not a.rol:
        _orkestr(a)
        return
    a.n = a.ulush if a.rol == "bot" else int(a.n_list)      # bot: o'z ulushi; mijoz: hammasi (o'zinikini tanlaydi)
    a.conc = int(a.conc_list)
    _taymer(a.windows_taymer)
    _muhit(a.dir, a.vl_port, dict([kv.split("=", 1) for kv in a.muhit], VL_LLM_CONCURRENCY=str(a.conc)))
    asyncio.run({"vl": _vl, "bot": _bot, "mijoz": _mijoz}[a.rol](a))


if __name__ == "__main__":
    main()
