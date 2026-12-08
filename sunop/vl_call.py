"""
SIP: Asterisk AudioSocket <-> VoiceLab (STT → LLM → TTS) — SUN-HIGHTECH operatori, hammasi VoiceLab'da, realtime.

    Telefon 8 kHz ─► gap aniqlash (moslashuvchi energiya VAD) ─► VoiceLab STT WebSocket (16 kHz, gap davomida oqim)
                     pauza (VL_SPEC_PAUSE_MS): commit → matn → LLM javobi OLDINDAN boshlanadi (tool'lar kutadi)
                     jimlik (VL_END_SILENCE_MS): javob tasdiqlanadi va chaladi; mijoz davom etsa — oldindan javob tashlanadi
    LLM (VoiceLab SSE) ─► jumlalar ─► VoiceLab TTS WebSocket (24 kHz, kesh) ─► PhonePlayer (8 kHz, 20 ms) ─► telefon

Liniya himoyalari (live.py dagidek): mijoz bot ustidan VL_BARGE_IN_MS gapirsa — bot to'xtaydi; qisqa "ha" / aks-sado —
e'tiborsiz; jimlikda "eshityapsizmi?" (IDLE_PROMPTS); xayrlashuvdan keyin go'shak; chiquvchi qo'ng'iroqda OPENER.
Uzilishlarga qarshi: LLM javobi o'rtasida uzilsa — aytilgan joyidan davom (vl_llm); TTS jumla o'rtasida uzilsa —
qolgan qismi (voicelab); STT oqimi ishlamasa — bir martalik so'rov; ketma-ket VL_QUTQARUV_XATO xato — uzr, "menejerimiz
qayta qo'ng'iroq qiladi", lid Odoo'ga (keyingi_qadam: qayta_qongiroq). Liniya uzilsa — suhbat xotirasi (xotira.py).
Qo'ng'iroq tugagach: jurnal, fonda AI tahlil (VoiceLab LLM) va Odoo CRM (tahlil.py) — live.py bilan bir xil.
"""

import asyncio
import collections
import csv
import functools
import hashlib
import os
import re
import signal
import socket
import statistics
import time
import uuid
from dataclasses import dataclass, field

from . import alert, business, guards, jurnal, tahlil, xotira
from . import personas as _personas, prompts as _prompts, tools as _tools      # KUMUSH: ROP, katalog, murojaat ilgaklari
from .audiosocket import (
    KIND_AUDIO, KIND_DTMF, KIND_ERROR, KIND_HANGUP, KIND_UUID, PHONE_BPS, CallInfo, LineVAD, PhonePlayer, Resampler,
    chunk_rms, now, packet, pop_call_info, read_packet,
)
from .config import (
    AI_OSHKOR, BRIDGE_HOST, BRIDGE_PORT, CRM_NARX, DRAIN_TOTAL_SECS, HANGUP_AFTER_GOODBYE_SECS, HEALTH_POLL_SECS,
    HEARTBEAT_SECS, IDLE_PROMPTS, IDLE_TIMEOUT, INPUT_RATE, LOG_DIR, MAX_IDLE_RETRIES, OUT_OPENER_WAIT_SECS,
    OUTPUT_RATE, PHONE_RATE, PHONE_VAD_THRESHOLD, VAD_NOISE_RATIO, VL_BARGE_IN_MS, VL_CACHE_DIR, VL_END_SILENCE_MS,
    VL_LANG_SWITCH_SENTENCES, VL_LANGUAGE, VL_LLM_MODEL, VL_LLM_PRIME, VL_MAX_CALL_SECS, VL_MAX_SENTENCES,
    VL_MIN_UTTERANCE_MS, VL_QUTQARUV_XATO, VL_RAQAM_QORIQCHI, VL_RESTART_DELAY_SECS, VL_SPEC_PAUSE_MS,
    VL_START_RECHECK_SECS, VL_STT_FOLLOW_LANG, VL_STT_HOLD_SECS, VL_STT_TIMEOUT_SECS, VL_TAIL_DROP,
    VL_TTS_CACHE_MAX_MB,
)
from .config import ROP_PAUZA_SECS, VL_TTS_VOICE_ROP                            # KUMUSH
from .crm_live import LiveCRM
from .nutq import APOSTROPHES, SentenceAggregator, normalize_for_tts
from .personas import ALL as ALL_PERSONAS, Persona, next_persona
from .prompts import build_prompt
from .tools import ToolContext
from .vl_llm import HOLD_FILLERS, MID_FAIL_TEXTS, Turn, VoiceLabLLM, VoiceLabText
from .voicelab import AishaError, VoiceLab, VoiceLabChat, VoiceLabSTT, VoiceLabSTTConn, VoiceLabTTS, redact, \
    text_language

try:                                         # audiosocket.py: go'shak sababi (.cause) va G.711 latch (POYDEVOR 2.7-2.8)
    from .audiosocket import InboundCodec, classify_cause, pop_hangup_cause
except ImportError:                          # eski audiosocket — ishlayveradi, lekin sabab ajratilmaydi
    InboundCodec = None

    async def pop_hangup_cause(call_id, calls_dir=None, wait_secs=1.5):
        return None

    def classify_cause(cause):
        return "mijoz" if cause in ("", "0", "16") else "uzildi"

FRAME_MS = 20
VAD_START_MS = 60                    # shuncha ketma-ket ovoz = gap boshlandi
PREROLL_MS = 300                     # gap boshidan oldingi audio ham STT'ga (VAD kechikishi — birinchi bo'g'in yutilmasin)
RESUME_LEAD_MS = 120
MIN_REAL_LATENCY_MS = 250
STT_RECHECK_MS = 300                 # oqim bo'sh matn berdi, lekin shuncha ovoz bor edi — bir martalik so'rov bilan qayta
IN_TRIGGER = "[SYSTEM: Mijoz qo'ng'iroq qildi.]"
BACK_TRIGGER = "[SYSTEM: Aloqa uzilgandan keyin mijoz qayta qo'ng'iroq qildi.]"
OUT_OPENER = "[SYSTEM: Mijoz go'shakni oldi. Hozir OPENER jumlasini ayt (so'zma-so'z).]"
WRAP_UP_PROMPT = ("[SYSTEM: Suhbat vaqti tugayapti (bir daqiqa qoldi). Shu gapni tugat, keyingi qadam va vaqtni kelishib "
                  "ol (kelishilmagan bo'lsa — menejer qayta qo'ng'iroq qiladi), lid_saqla, xayrlash va end_call.]")
WRAP_UP_PROMPT = getattr(_tools, "WRAP_UP_PROMPT", WRAP_UP_PROMPT)               # KUMUSH: kompaniya tool'i nomi bilan
LLM_FAIL_TEXT = "Kechirasiz, yaxshi eshitmadim, qaytarib aytib yuborasizmi?"
# Birinchi texnik xato — mijoz aybi emas (POYDEVOR 11.1 #20): "eshitmadim" emas, "uzilib qoldi"
INFRA_FAIL_TEXTS = {"uz": "Uzr, ovoz uzilib qoldi. Savolingizni yana bir aytib yuborasizmi?",
                    "ru": "Извините, звук прервался. Повторите, пожалуйста, ваш вопрос.",
                    "en": "Sorry, the audio dropped. Could you repeat your question, please?"}
OPENER_NOTE = "[SYSTEM: The opener has just been played to the customer — do not repeat it; continue from step 3.]"
ROP_TRIGGER = "[SYSTEM: Mijoz savdo bo'limi rahbariga ulandi.]"                 # KUMUSH: persona almashgan joy
CONTINUE_WINDOW_SECS = 1.0               # javob shundan kam chalingan bo'lsa, mijoz gapi — bo'lish emas, davom
GREETING_GUARD_MS, GREETING_GUARD_SPEECH_MS = 1300, 600      # salom boshida qisqa "Allo" salomni to'xtatmaydi
RESCUE_TEXT = ("Kechirasiz, tizimimizda texnik nosozlik bo'lyapti. Raqamingizni yozib oldim — menejerimiz tez orada "
               "o'zi sizga qo'ng'iroq qiladi. Rahmat!")
RESCUE_NO_NUMBER = "Kechirasiz, texnik nosozlik yuz berdi. Iltimos, birozdan so'ng qayta qo'ng'iroq qiling."
FILLERS = ["Bir soniya, hisoblab beraman.", "Bir daqiqa, yozib qo'yaman."]
# Suhbat tilida (uz / ru / en): telefonda keshdan
LLM_FAIL_TEXTS = {"uz": LLM_FAIL_TEXT,
                  "ru": "Извините, я не расслышала. Повторите, пожалуйста.",
                  "en": "Sorry, I didn't catch that. Could you say it again, please?"}
RESCUE_TEXTS = {"uz": RESCUE_TEXT,
                "ru": ("Извините, у нас технический сбой. Я записала ваш номер — наш менеджер сам вам скоро "
                       "перезвонит. Спасибо!"),
                "en": ("Sorry, we are having a technical problem. I've noted your number — our manager will call "
                       "you back shortly. Thank you!")}
RESCUE_NO_NUMBER_TEXTS = {"uz": RESCUE_NO_NUMBER,
                          "ru": "Извините, произошёл технический сбой. Пожалуйста, перезвоните чуть позже.",
                          "en": "Sorry, there was a technical problem. Please call us again a little later."}
GOODBYES = {"uz": business.GOODBYE, "ru": business.GOODBYE_RU, "en": business.GOODBYE_EN}
CACHE_MAX_CHARS = 220
_NAME_RE = re.compile(r"\b(ismim|mening ismim|меня зовут|my name is)\b|\b[A-ZА-Я][a-zа-я']{2,}\s+(aka|opa|ака|опа)\b")


def private_text(text: str) -> bool:
    """Keshga yozilmaydigan matn (POYDEVOR 5-oltin qoida: PII keshda yo'q): ism, raqam guruhlari, ≥7 raqam, raqam-so'zlar
    qatori. Tayyor gaplar (salom, uzr, xayrlashuv) bunga tushmaydi."""
    if text in _fixed_greetings():
        return False                             # BIOLIFE: kompaniya salomi ("ismim Madina") — operator ismi, PII emas
    t = (text or "").translate(APOSTROPHES)
    return bool(guards.digits_of(t) or guards._number_runs(t) or _NAME_RE.search(t))


@functools.lru_cache(maxsize=1)
def _fixed_greetings() -> frozenset:
    """BIOLIFE: kiruvchi salomlar (hamma persona va til) va ularning jumlalari — mijoz ismi emas, operator ismi bor
    (anketadagi salom "ismim ..." bilan; _NAME_RE ularni keshdan chiqarib, har qo'ng'iroqda jonli sintez qilardi)."""
    out = set()
    for p in ALL_PERSONAS:
        for lang in ("uz", "ru", "en"):
            text = greeting_text(p, lang)
            out.add(text)
            out.update(split_like_llm(text))
    return frozenset(out)
FIRST_CHUNK_MIN_WORDS, MAX_WORDS = 3, 15

MEMORY = xotira.CallMemoryStore()


def greeting_text(persona: Persona, lang: str = "uz") -> str:
    if lang == "uz":
        return business.greeting_in(persona.name, AI_OSHKOR)
    try:                                         # KUMUSH: salom suhbat tilida (shu raqamning oxirgi tili ruscha)
        return business.greeting_in(persona.name, AI_OSHKOR, lang)
    except TypeError:                            # Sun business.greeting_in — faqat o'zbekcha
        return business.greeting_in(persona.name, AI_OSHKOR)


def rop_phrases() -> list[str]:
    """KUMUSH: ROP salomlari (butunligicha — "fixed" javob bitta jumla bo'lib aytiladi) — ROP ovozi keshiga."""
    fn = getattr(business, "rop_greeting", None)
    return [fn(lang) for lang in ("uz", "ru")] if fn else []


def split_like_llm(text: str) -> list[str]:
    """Matnni dvigatel bo'lgandek jumlalarga bo'ladi (kesh kalitlari jonli javob bilan bir xil bo'lsin)."""
    agg = SentenceAggregator(FIRST_CHUNK_MIN_WORDS, MAX_WORDS)
    out = agg.add(text + " ")
    tail = agg.flush()
    return out + ([tail] if tail else [])


def opener_text(persona: Persona, qayta: bool = False, manba: str = "") -> str:
    """Chiquvchi qo'ng'iroq OPENER'i — ismsiz (keshdan 0 ms; ism PII, keshlanmaydi). BIOLIFE: oldin buyurtma qilgan
    mijozga (qayta=True yoki manba "qayta") va kompaniyaga (manba "kompaniya") boshqa OPENER."""
    if manba == getattr(business, "KOMPANIYA_MANBA", None):
        return business.greeting_out_kompaniya(persona.name, AI_OSHKOR)
    if (qayta or manba == getattr(business, "QAYTA_MANBA", None)) and hasattr(business, "greeting_out_qayta"):
        return business.greeting_out_qayta(persona.name, AI_OSHKOR)
    return business.greeting_out(persona.name, "", AI_OSHKOR)


def _manba(lead_ctx: dict | None) -> str:
    return str((lead_ctx or {}).get("manba") or "").lower()


def _is_qayta(lead_ctx: dict | None) -> bool:
    return _manba(lead_ctx) == getattr(business, "QAYTA_MANBA", "qayta")


def essential_phrases() -> list[str]:
    """Har qo'ng'iroqda yoki uzilishda aytiladigan gaplar — ishga tushishda keshga (0 ms, VoiceLab sekinlashsa ham)."""
    out = ([greeting_text(p) for p in ALL_PERSONAS] + xotira.resume_phrases()
           + [f.strip() for f in HOLD_FILLERS.values()] + guards.guard_phrases())
    out[1:1] = [greeting_text(p, lang) for lang in ("ru", "en") for p in ALL_PERSONAS]          # KUMUSH
    for t in getattr(business, "ROP_TRANSFER_TEXTS", {}).values():                             # KUMUSH: rop_ulash
        out += split_like_llm(t)
    for p in ALL_PERSONAS:
        out += split_like_llm(opener_text(p))
        out += split_like_llm(opener_text(p, qayta=True))                                    # BIOLIFE
        out += split_like_llm(opener_text(p, manba=getattr(business, "KOMPANIYA_MANBA", "")))
    for group in (LLM_FAIL_TEXTS, INFRA_FAIL_TEXTS, MID_FAIL_TEXTS, RESCUE_TEXTS, RESCUE_NO_NUMBER_TEXTS, GOODBYES):
        for t in group.values():
            out += split_like_llm(t)
    for t in FILLERS:
        out += split_like_llm(t)
    seen, res = set(), []
    for t in out:
        if t.strip().lower() not in seen:
            seen.add(t.strip().lower())
            res.append(t.strip())
    return res


# ══ TTS kesh ══════════════════════════════════════════════════════════════════════════════════════════════════
class TTSCache:
    """Jumla → PCM (24 kHz) disk + xotira keshi. Kalit: VoiceLab ovozi + normallashtirilgan matn. Gap o'rtasidan
    tiklangan (ikki sintez ulangan) jumla yozilmaydi. Chegaradan oshsa — eng uzoq ishlatilmaganlar o'chiriladi."""

    MEM_BYTES = 48 * 1024 * 1024
    CHUNK = int(OUTPUT_RATE * 2 * 0.1)

    def __init__(self, tts: VoiceLabTTS, cache_dir: str = VL_CACHE_DIR, max_mb: int = VL_TTS_CACHE_MAX_MB):
        self.tts, self.dir, self.max_bytes = tts, cache_dir, max_mb * 1024 * 1024
        self._mem: collections.OrderedDict = collections.OrderedDict()
        self._mem_bytes = 0
        self.hits = self.writes = 0
        self.last_backend = ""

    def _path(self, text: str, lang: str = "uz") -> str:
        lang = text_language(text, lang)
        try:
            vid = self.tts.voice_id_for(text, lang)
        except TypeError:                                   # eski imzo (tilsiz)
            vid = self.tts.voice_id_for(text)
        key = hashlib.sha1(f"{vid}|{lang}|{normalize_for_tts(text).lower().strip()}".encode())
        return os.path.join(self.dir, f"{key.hexdigest()[:16]}.pcm")

    def cached(self, text: str, lang: str = "uz") -> bool:
        try:
            p = self._path(text, lang)
        except Exception:  # noqa: BLE001 — ovoz hali aniqlanmagan
            return False
        return p in self._mem or os.path.exists(p)

    def _mem_put(self, path: str, data: bytes):
        old = self._mem.pop(path, None)
        if old is not None:
            self._mem_bytes -= len(old)
        self._mem[path] = data
        self._mem_bytes += len(data)
        while self._mem_bytes > self.MEM_BYTES and len(self._mem) > 1:
            _, v = self._mem.popitem(last=False)
            self._mem_bytes -= len(v)

    async def synthesize(self, text: str, lang: str = "uz"):
        cacheable = len(text) <= CACHE_MAX_CHARS and not private_text(text)
        path = ""
        if cacheable:
            try:
                path = self._path(text, lang)
            except Exception:  # noqa: BLE001
                cacheable = False
        data = self._mem.get(path) if cacheable else None
        if data is None and cacheable and os.path.exists(path):
            try:
                with open(path, "rb") as f:
                    data = f.read()
                os.utime(path)
                self._mem_put(path, data)
            except OSError:
                data = None
        if data:
            self._mem.move_to_end(path)
            self.hits += 1
            self.last_backend = "kesh"
            try:
                os.utime(path)                                # xotiradan topilgani ham "ishlatildi" (tozalash tartibi)
            except OSError:
                pass
            for i in range(0, len(data), self.CHUNK):
                yield data[i:i + self.CHUNK]
            return
        pcm = bytearray()
        complete = False
        self.last_backend = "voicelab"
        try:
            try:
                stream = self.tts.synthesize(text, lang)
            except TypeError:                                 # eski imzo
                stream = self.tts.synthesize(text)
            async for chunk in stream:
                pcm += chunk
                yield chunk
            complete = True
        finally:
            spliced = text in self.tts.spliced
            if spliced:
                self.tts.spliced.discard(text)
            if cacheable and complete and not spliced and len(pcm) > OUTPUT_RATE * 2 * 0.15:
                try:
                    os.makedirs(self.dir, exist_ok=True)
                    tmp = f"{path}.{os.getpid()}.tmp"
                    with open(tmp, "wb") as f:
                        f.write(pcm)
                    os.replace(tmp, path)
                    self._mem_put(path, bytes(pcm))
                    self.writes += 1
                    if self.writes % 50 == 0:
                        self.enforce_limit()
                except OSError as e:
                    print(f"  [TTS kesh] yozilmadi: {e}", flush=True)

    async def warm(self, phrases: list[str]) -> int:
        made = 0
        for p in phrases:
            lang = text_language(p, "uz")
            if self.cached(p, lang):
                continue
            try:
                async for _ in self.synthesize(p, lang):
                    pass
                made += 1
            except Exception as e:  # noqa: BLE001
                print(f"  [TTS kesh] \"{p[:40]}\" yaratilmadi: {redact(str(e))[:120]}", flush=True)
                break                                   # VoiceLab ishlamayapti — qolganini bekorga urinmaymiz
        return made

    def keep_phrases(self) -> list[str]:
        """Tozalashda o'chirilmaydigan iboralar (shu keshning ovozida). KUMUSH: ROP salomi ham (ROP ovozi ishlamasa
        operator ovozida aytiladi); Sun'da rop_phrases() bo'sh."""
        return essential_phrases() + rop_phrases()

    def enforce_limit(self) -> int:
        try:
            files = [(e.stat().st_atime, e.stat().st_size, e.path) for e in os.scandir(self.dir)
                     if e.name.endswith(".pcm")]
        except OSError:
            return 0
        total, n = sum(s for _, s, _ in files), 0
        keep = set()
        for p in self.keep_phrases():                    # KUMUSH: ROP keshi o'z iboralarini saqlaydi (_RopCache)
            try:
                keep.add(self._path(p, text_language(p, "uz")))
            except Exception:  # noqa: BLE001
                pass
        for _, size, path in sorted(files):
            if total <= self.max_bytes:
                break
            if path in keep:
                continue
            try:
                os.unlink(path)
                total -= size
                n += 1
            except OSError:
                pass
        return n


class _RopVoice(VoiceLabTTS):
    """KUMUSH: ROP ovozi (VL_TTS_VOICE_ROP) — alohida xotira fayli: asosiy ovoz ID'si (qutqaruv keshi kaliti)
    bosilmasin."""
    MEMO = "voicelab_ovozlar_rop.json"


class _RopCache(TTSCache):
    """KUMUSH: ROP ovozi keshi — alohida papkada (VL_CACHE_DIR/rop): uning tozalashi (enforce_limit) operator ovozining
    qutqaruv/xayrlashuv fayllarini o'chirmasin; saqlanadiganlari — ROP salomlari."""

    def keep_phrases(self) -> list[str]:
        return rop_phrases()


# ══ Umumiy holat (hamma qo'ng'iroqlar uchun) ═══════════════════════════════════════════════════════════════════
class VoiceLabStack:
    def __init__(self, vl: VoiceLab | None = None):
        self.vl = vl or VoiceLab()
        self.chat = VoiceLabChat(self.vl)
        self.stt = VoiceLabSTT(self.vl)
        self.voice = VoiceLabTTS(self.vl)
        self.tts = TTSCache(self.voice)
        # KUMUSH: ROP personasining ovozi (o'z keshi, o'z papkasi bilan) — faqat kompaniya moduli ROP bersa (Sun'da
        # yo'q: ortiqcha ovoz katalogi so'rovi, WS va pool ulanishi bo'lmasin); ishga tushmasa ROP operator ovozida
        if getattr(_personas, "ROP", None) is not None:
            self.voice_rop = _RopVoice(self.vl, voice=VL_TTS_VOICE_ROP, voice_ru=VL_TTS_VOICE_ROP, pool=1,
                                       strict=False)
            self.tts_rop = _RopCache(self.voice_rop, cache_dir=os.path.join(VL_CACHE_DIR, "rop"))
        else:
            self.voice_rop = self.tts_rop = None
        # Fon tahlili (jonli CRM, qo'ng'iroqdan keyingi) — alohida navbat: jonli javoblarni kuttirmaydi
        self.text_chat = VoiceLabChat(self.vl, concurrency=2, live=False)
        self.text = VoiceLabText(self.text_chat)
        self.started = False
        self.start_failed = ""                           # ishga tushishda VoiceLab o'tmadi — QUTQARUV REJIMI (sabab)

    async def start(self) -> bool:
        await self.vl.start()
        self.started = await self.voice.start()
        if self.started and self.voice_rop is not None and not self.voice_rop.started:   # KUMUSH: ROP (majburiy emas)
            try:
                if not await self.voice_rop.start():
                    print(f"  ⚠ ROP ovozi ishga tushmadi ({redact(str(self.voice_rop.start_error))[:100]}) — ROP "
                          f"operator ovozida gapiradi", flush=True)
            except Exception as e:  # noqa: BLE001
                print(f"  ⚠ ROP ovozi ishga tushmadi: {redact(str(e))[:100]}", flush=True)
        return self.started

    @property
    def healthy(self) -> bool:
        """Hammasi bir vaqtda (POYDEVOR 3.4): ishga tushgan, VoiceLab sog' (ping/kalit/balans), STT "down" emas,
        TTS o'lik emas. Sog' bo'lmasa yangi qo'ng'iroq qutqaruv yo'liga ketadi."""
        return (not self.start_failed and self.vl.healthy and not getattr(self.vl, "stt_down", False)
                and not getattr(self.voice, "dead", False))

    def health_reason(self) -> str:
        if self.start_failed:
            return self.start_failed
        fn = getattr(self.vl, "healthy_reason", None)
        reason = fn() if callable(fn) else ("" if self.vl.healthy else (self.vl.fatal or "VoiceLab javob bermayapti"))
        if not reason and getattr(self.vl, "stt_down", False):
            reason = f"STT ishlamayapti ({getattr(self.vl, 'stt_error', '')[:80]})"
        if not reason and getattr(self.voice, "dead", False):
            reason = "TTS ovoz bermayapti"
        return reason

    async def close(self, budget: float = 60.0):
        """Jarayon tugashi: boshlangan tahlil so'rovlari va LLM oqimlari oxirigacha o'qiladi (usage_pending yo'q) —
        hammasi `budget` soniyaga sig'adi (TimeoutStopSec dan kam bo'lsin)."""
        from .vl_llm import _BACKGROUND
        deadline = time.monotonic() + max(20.0, budget)
        if _BACKGROUND:
            await asyncio.wait(set(_BACKGROUND), timeout=max(5.0, deadline - time.monotonic() - 20))
        left = max(5.0, deadline - time.monotonic())
        await self.chat.drain_all(min(15.0, left / 2))
        await self.text_chat.drain_all(min(15.0, max(5.0, deadline - time.monotonic())))
        await self.voice.close()
        if self.voice_rop is not None:                           # KUMUSH
            await self.voice_rop.close()
        await self.vl.close()


# ══ STT: gap → bo'laklar → matn ══════════════════════════════════════════════════════════════════════════════
@dataclass
class _Seg:
    start: int                                   # utt.audio dagi bayt o'rni
    end: int | None = None                       # commit qilingan joy (None — hali ochiq)
    voiced_ms: float = 0.0
    task: asyncio.Task | None = None
    wake: asyncio.Event = field(default_factory=asyncio.Event)


@dataclass
class _Utt:
    t_start: float
    tentative: bool                              # bot ovozi eshitilayotganda boshlangan (bo'lish yoki bot jim bo'lguncha)
    audio: bytearray = field(default_factory=bytearray)
    segs: list = field(default_factory=list)
    prefix: list = field(default_factory=list)   # bot hali gapirmagan javobning bo'laklari — shu gapga qo'shiladi
    voiced_ms: float = 0.0
    quiet_voiced_ms: float = 0.0                 # bot ovozi tugagandan keyingi ovoz (aks-sado emas — haqiqiy gap)
    run_voiced_ms: float = 0.0                   # bot gapirayotganda deyarli uzluksiz ovoz (bo'lish uchun)
    run_gap_ms: float = 0.0
    last_voice: float = 0.0
    paused: bool = False
    spec: "object | None" = None                 # pauzada oldindan boshlangan javob
    t_end: float | None = None
    held: "object | None" = None                 # bu gap boshlanganda ushlab turilgan (bot hali aytmagan) javob
    merged: bool = False                         # haqiqiy gap deb topildi — oldingi javob tashlanib birlashtirildi


class SttPool:
    """Bitta qo'ng'iroqning STT ulanishlari: oldindan ochilgan (salom chalayotganda), qayta ishlatiladi."""

    def __init__(self, stt: VoiceLabSTT, log, max_idle: int = 2):
        self.stt, self.log, self.max_idle = stt, log, max_idle
        self.idle: list[VoiceLabSTTConn] = []
        self.closed = False
        self.fallbacks = self.rechecks = 0
        self.lat_ms: list[float] = []

    async def prewarm(self, n: int = 2):
        async def one():
            try:
                conn = await self.stt.connect()
                if self.closed:
                    await conn.close()
                else:
                    self.idle.append(conn)
            except Exception as e:  # noqa: BLE001
                self.log(f"[STT] oldindan ulanmadi: {redact(str(e))[:100]}")
        await asyncio.gather(*(one() for _ in range(n)))

    async def acquire(self) -> VoiceLabSTTConn:
        while self.idle:
            c = self.idle.pop()
            if not c.closed:
                return c
        return await self.stt.connect()

    async def release(self, conn: VoiceLabSTTConn | None, healthy: bool):
        if conn is None:
            return
        if healthy and not conn.closed and not self.closed and len(self.idle) < self.max_idle:
            self.idle.append(conn)
        else:
            await conn.close()

    async def close(self):
        self.closed = True
        conns, self.idle = self.idle, []
        await asyncio.gather(*(c.close() for c in conns), return_exceptions=True)


# ══ Bitta javob ═══════════════════════════════════════════════════════════════════════════════════════════════
class Response:
    """Bot javobi: tayyor matn (salom, uzr) yoki LLM (mijoz gapi / tizim eslatmasi). Tasdiqlanmaguncha ovoz
    pleyerga berilmaydi (oldindan javob), lekin LLM va TTS ishlayveradi."""

    def __init__(self, kind: str, *, fixed: str = "", turn: Turn | None = None, segs: list | None = None,
                 note: str = "", committed: bool = True, t_user_end: float | None = None):
        self.kind, self.fixed, self.turn, self.note = kind, fixed, turn, note
        self.segs = list(segs or [])             # mijoz gapining STT bo'laklari (matn shulardan)
        self.stopped = False                     # to'xtatildi — yangi ovoz pleyerga berilmaydi (darhol, sinxron)
        self.committed = asyncio.Event()
        if committed:
            self.committed.set()
        self.t_user_end = t_user_end
        self.task: asyncio.Task | None = None
        self.started: list[str] = []             # telefonda eshitila boshlagan jumlalar
        self.audio_secs = 0.0
        self.noise = False
        self.failed: Exception | None = None
        self.cancelled_by = ""                   # "bo'lindi" | "davom" (mijoz davom etdi — oldindan javob)
        self.latency_ms: float | None = None
        self.tts_errors = 0
        self.turn_index: int | None = None       # self.turns dagi o'rni (ovozi chalinayotganda bo'linsa — tuzatiladi)
        self.done = asyncio.Event()
        self.held = False                        # mijoz yana gapira boshladi — ovoz ushlab turiladi (shovqin bo'lsa davom)
        self.t_audible: float | None = None      # birinchi ovoz telefonga ketgan payt
        self.greeting = False                    # salom (bo'lish himoyasi: boshida qisqa "Allo" to'xtatmaydi)
        self.lang_eval: str | None = None        # mijoz gapining tili (tasdiqlanganda hisobga olinadi)
        self.release: asyncio.Event | None = None
        self.guard_failed = False
        self.guarded_text: str | None = None     # guard'dan o'tib telefonga ketgan matn (LLM matnidan farq qilsa)
        self.guard_drops = 0

    @property
    def text(self) -> str:
        return self.fixed if self.kind == "fixed" else (self.turn.text if self.turn else "")


# ══ Qo'ng'iroq ════════════════════════════════════════════════════════════════════════════════════════════════
class VoiceLabCall:
    def __init__(self, stack: VoiceLabStack, reader, writer, call_id: str, info: CallInfo,
                 persona: Persona | None = None):
        self.stack, self.reader, self.writer = stack, reader, writer
        self.call_id, self.info, self.tag = call_id, info, call_id[:8]
        self.outbound = info.direction == "out"
        self.persona = persona or next_persona()
        self.started_at = jurnal.now_iso()
        self.started_ts = time.time()
        self.t0 = now()
        self.lead_ctx = _job_context(info)
        self.ctx = ToolContext(call_id=call_id, direction=info.direction, phone=info.phone, lead_id=info.lead_id)
        self.player = PhonePlayer(writer)
        self.vad = LineVAD(PHONE_VAD_THRESHOLD, VAD_NOISE_RATIO)
        self.to16 = Resampler(PHONE_RATE, INPUT_RATE, quality="QQ")
        self.preroll: collections.deque = collections.deque(maxlen=PREROLL_MS // FRAME_MS)
        self.stt = SttPool(stack.stt, self.log)
        self.codec = InboundCodec() if InboundCodec is not None else None
        self.language = VL_LANGUAGE
        self._lang_cand: tuple[str, int] = ("", 0)      # boshqa tildagi ketma-ket to'liq gaplar (almashish uchun)
        self.lang_switches = 0
        self.end_detail = ""
        self.last_error = ""
        self.stt_holds = self.guard_drops = self.auto_promise = 0
        self.greeting_barged = False
        self._tok0 = (stack.chat.stats.prompt_tok, stack.chat.stats.cached_tok)
        self.utt: _Utt | None = None
        self.voice_run_ms = 0.0
        self.silence_ms = 0.0
        self.active: Response | None = None
        self.playing: Response | None = None     # oxirgi tugagan javob (ovozi pleyerda bo'lishi mumkin)
        self.responses: set[Response] = set()    # tugamagan javoblar (qo'ng'iroq oxirida hammasi to'xtatiladi)
        self.closing = False                     # qo'ng'iroq yopilmoqda — yangi javob boshlanmaydi
        self.finalized = False                   # yakuniy xotira yozildi — keyingi "davom" yozuvi uni bosmasin
        self.hangup_scheduled = False
        self.turns: list[dict] = []
        self.hangup = asyncio.Event()
        self.ended_by = ""
        self.last_activity = now()
        self.idle_count = 0
        self.fail_streak = 0
        self.rescued = False
        self.barge_ins = self.discarded = self.spec_started = self.spec_cancelled = 0
        self.opened = not self.outbound            # chiquvchi: OPENER hali aytilmagan
        self.wrap_up_sent = False
        self.restored = ""
        self.rop = False                         # KUMUSH: ROP personasiga o'tildi (ovoz, prompt)
        self.rop_started = False
        self.rop_persona: Persona | None = None
        self._bg: set[asyncio.Task] = set()
        crm_lead = info.lead_id
        prompt = build_prompt(self.persona, info.direction, info.phone, self.lead_ctx)
        self.llm = VoiceLabLLM(stack.chat, prompt, self.ctx, on_tool=self._on_tool, on_language=self._set_language,
                               log=self.log)
        self.prev = None if self.outbound else self._load_memory()
        if self.prev is None and not self.outbound:      # oxirgi qo'ng'iroq tili (30 daqiqadan keyin ham)
            try:
                last = jurnal.last_lang(info.phone)
                if last in ("uz", "ru", "en"):
                    self.language = last
            except Exception:  # noqa: BLE001
                pass
        if self.prev and self.prev.get("odoo_lead_id"):
            crm_lead = crm_lead or self.prev.get("odoo_lead_id")
        self.crm = LiveCRM(stack.text, call_id, info.direction, info.phone, lead_id=crm_lead,
                           started_at=self.started_at, log=self.log)
        if CRM_NARX and self.crm.enabled:
            self.ctx.quote = self.crm.quote

    def log(self, msg: str):
        print(f"  [{time.strftime('%H:%M:%S')}] [{self.tag}] {msg}", flush=True)

    # ── xotira ──
    def _load_memory(self):
        try:
            return MEMORY.load(self.info.phone)
        except Exception as e:  # noqa: BLE001
            self.log(f"[XOTIRA] o'qilmadi: {e!r}")
            return None

    def _restore(self) -> str:
        """Oldingi (≤ VL_XOTIRA_DAQIQA) suhbat: tarix, lid, hisob, til. Qaytaradi: salom matni ("" — odatdagi)."""
        prev = self.prev
        if not prev:
            return ""
        dropped = prev.get("status") in xotira.DROPPED
        self.llm.restore(prev.get("history") or [], prev.get("digest") or [], xotira.restore_note(prev, dropped))
        self.ctx.lead.update({k: v for k, v in (prev.get("lead") or {}).items() if v not in (None, "")})
        self.ctx.calc.update(prev.get("calc") or {})
        if prev.get("lang") in ("uz", "ru", "en"):
            self._set_language(prev["lang"])
        self.restored = "davom" if dropped else "qayta"
        known = xotira.known_line(self.ctx.lead, self.ctx.calc)
        self.log(f"🧠 Xotira tiklandi: {prev.get('status')} qo'ng'iroq {float(prev.get('age_s') or 0) / 60:.0f} daqiqa "
                 f"oldin ({sum(1 for m in self.llm.history if m.get('role') == 'user')} ta mijoz gapi"
                 f"{'; ' + known if known else ''}) — "
                 f"{'suhbat o‘sha joyidan davom etadi' if dropped else 'oldingi suhbat yodda'}")
        if not dropped:
            return ""
        return xotira.RESUME_GREETINGS.get(self.language, xotira.RESUME_GREETING)

    def _save_memory(self, status: str):
        if self.finalized and status == "davom":
            return
        if self.outbound or not any(m.get("role") == "user" and not str(m.get("content", "")).startswith("[SYSTEM")
                                    for m in self.llm.history):
            return
        MEMORY.save(self.info.phone, {
            "status": status, "call_id": self.call_id, "started_at": self.started_at, "started_ts": self.started_ts,
            "history": self.llm.history, "digest": self.llm.digest, "lead": dict(self.ctx.lead),
            "calc": dict(self.ctx.calc), "lang": self.language, "odoo_lead_id": self.crm.lead_id,
        })

    def _set_language(self, lang: str):
        """Suhbat tili: STT shu til rejimida taniydi, tayyor gaplar (uzr, "Bir soniya") shu tilda."""
        if lang in ("uz", "ru", "en") and lang != self.language:
            self.log(f"[TIL] {self.language} → {lang}")
            self.language = lang
            self.lang_switches += 1
            self._lang_cand = ("", 0)
        self.llm.lang = self.language

    def _eval_language(self, text: str):
        """Til holati faqat mijoz gapidan (POYDEVOR 9.3): aniq so'rov — darhol; boshqa tilda ketma-ket
        VL_LANG_SWITCH_SENTENCES ta TO'LIQ gap (yolg'iz "da/ok/yes" emas) — almashadi; aks holda qoladi."""
        asked = guards.explicit_language(text)
        if asked:
            self._set_language(asked)
            return
        said = text_language(text, self.language)
        if said == self.language or not guards.full_sentence(text):
            if said == self.language:
                self._lang_cand = ("", 0)
            return
        cand, n = self._lang_cand
        n = n + 1 if cand == said else 1
        self._lang_cand = (said, n)
        if n >= max(1, VL_LANG_SWITCH_SENTENCES):
            self._set_language(said)

    @property
    def stt_language(self) -> str:
        return self.language if VL_STT_FOLLOW_LANG else VL_LANGUAGE

    def _on_tool(self, name: str, args: dict, result: str):
        if name == "lid_saqla":                  # servis to'xtab qolsa ham ma'lumot yo'qolmasin
            self.crm.on_save(self.turns, self.ctx.lead, self.ctx.calc)
            self._spawn(asyncio.to_thread(jurnal.update_lead_data, self.call_id, self.ctx.lead, self.ctx.calc),
                        "lid jurnalga yozilmadi")

    def _spawn(self, coro, err: str = ""):
        async def run():
            try:
                await coro
            except asyncio.CancelledError:
                raise
            except Exception as e:  # noqa: BLE001
                self.log(f"{err or 'fon vazifasi xatosi'}: {e!r}")
        t = asyncio.create_task(run())
        self._bg.add(t)
        t.add_done_callback(self._bg.discard)
        return t

    # ── asosiy ──
    async def run(self, rescue: bool = False):
        kind = "CHIQUVCHI" if self.outbound else "kiruvchi"
        # BIOLIFE: raqamning oxirgi 4 xonasi journal'da yashiriladi (to'liq raqam — biolife.db da)
        masked = (self.info.phone[:-4] + "****") if len(self.info.phone or "") > 4 else "noma`lum"
        self.log(f"Qo'ng'iroq boshlandi ({kind}, VoiceLab), raqam: {masked}, "
                 f"lid: {self.info.lead_id or '-'}, operator: {self.persona.name}"
                 + (f" — QUTQARUV REJIMI ({self.stack.health_reason()[:80]})" if rescue else ""))
        # Jurnal yozuvi salomni kuttirmaydi (DB qulfi bo'lsa salom 15 s kechikardi)
        self._spawn(asyncio.to_thread(jurnal.start_call, self.call_id, self.info.direction, self.info.phone,
                                      self.info.lead_id, self.info.job_id, self.persona.name), "jurnalga yozilmadi")
        greeting = ""
        if rescue:
            self.llm.restore([], [], "")
        else:
            try:
                greeting = self._restore()
            except Exception as e:  # noqa: BLE001 — xotira qo'ng'iroqni buzmasin
                self.log(f"[XOTIRA] tiklanmadi: {e!r} — yangi suhbat")
                self.llm.restore([], [], "")
                self.restored = ""
        self.llm.on_commit = lambda: self._save_memory("davom")
        tasks = [asyncio.create_task(self.player.run(), name="player"),
                 asyncio.create_task(self.phone_in(), name="phone_in"),
                 asyncio.create_task(self.monitor(), name="monitor")]
        prewarm = asyncio.create_task(self.stt.prewarm(2 if not rescue else 0))
        if rescue:
            self._rescue(immediate=True)
        elif not self.outbound:
            text = greeting or greeting_text(self.persona, self.language)          # KUMUSH: suhbat tilida
            if not self.stack.tts.cached(text, self.language):      # salom hech qachon jonli bo'lmasligi kerak
                alert.event("greeting_not_cached", {"text": text[:60]}, level="warn", call_id=self.call_id,
                            text="Salom keshda yo'q — jonli sintez (VoiceLab TTS / kesh papkasini tekshiring)")
            self.llm.add_user_text(BACK_TRIGGER if greeting else IN_TRIGGER)
            resp = Response("fixed", fixed=text)
            resp.greeting = True
            self._start(resp)
            if VL_LLM_PRIME:
                self._spawn(self._prime(text), "prime")
        hang = asyncio.create_task(self.hangup.wait())
        try:
            done, _ = await asyncio.wait(tasks + [hang], timeout=VL_MAX_CALL_SECS,
                                         return_when=asyncio.FIRST_COMPLETED)
            if not done:
                self.log(f"{VL_MAX_CALL_SECS} s limit — go'shak qo'yilmoqda")
            for t in done:
                e = None if t is hang or t.cancelled() else t.exception()
                if e is not None and not isinstance(e, ConnectionError):      # go'shak: ulanish yopildi — xato emas
                    self.log(f"vazifa xatosi ({t.get_name()}): {e!r}")
        finally:
            # Tartib muhim: avval kirish (telefon, monitor) to'xtaydi — yangi javob boshlanmasin; keyin hamma javoblar
            # (oldindan boshlanganlari ham) to'xtatilib KUTILADI; xotira va jurnal shundan keyin yoziladi
            for t in tasks + [hang, prewarm]:
                t.cancel()
            await asyncio.gather(*tasks, hang, prewarm, return_exceptions=True)
            self.closing = True
            if self.utt is not None:
                self._drop_utt(self.utt)
                self.utt = None
            pending = [r for r in list(self.responses) if r.task is not None]
            for r in pending:
                self._stop(r, "tugadi")
            await asyncio.gather(*(r.task for r in pending), return_exceptions=True)
            await self.stt.close()
            for t in list(self._bg):
                t.cancel()
            await asyncio.gather(*self._bg, return_exceptions=True)
            self._summary(now() - self.t0)

    async def _prime(self, greeting: str):
        ms = await self.llm.prime(greeting)
        if ms:
            self.log(f"[LLM] prefiks keshi isitildi ({ms:.0f} ms)")

    # ── telefon → gap aniqlash ──
    async def phone_in(self):
        try:
            while True:
                kind, payload = await read_packet(self.reader)
                if kind == KIND_AUDIO:
                    if self.codec is not None:
                        payload = self.codec.feed(payload)
                    self._on_frame(payload, now())
                elif kind == KIND_DTMF:
                    self.log(f"DTMF: {payload.decode(errors='replace')}")
                elif kind == KIND_HANGUP:
                    self.log("Mijoz go'shakni qo'ydi")
                    self.ended_by = self.ended_by or "mijoz"
                    return
                elif kind == KIND_ERROR:
                    self.log(f"Asterisk xatosi: {payload.hex()}")
                    self.ended_by = "uzildi"
                    self.end_detail = f"asterisk 0xFF {payload.hex()[:16]}"
                    return
        except (asyncio.IncompleteReadError, ConnectionError):
            # Asterisk mijoz qo'yganda 0x00 yubormaydi, TCP'ni yopadi (POYDEVOR 2.8): sabab .cause faylida
            if self.ended_by:
                return
            cause = await pop_hangup_cause(self.call_id)
            who = classify_cause(cause)
            self.ended_by = who
            self.end_detail = f"cause {cause}" if cause is not None else "cause yo'q"
            self.log("Mijoz go'shakni qo'ydi" if who == "mijoz" else f"Aloqa uzildi ({self.end_detail})")

    def _on_frame(self, payload: bytes, t: float):
        voiced = self.vad.is_voiced(chunk_rms(payload))
        pcm16 = self.to16(payload)
        ms = len(payload) / PHONE_BPS * 1000
        utt = self.utt
        if utt is None:
            self.preroll.append(pcm16)
            self.voice_run_ms = self.voice_run_ms + ms if voiced else 0.0
            if self.voice_run_ms >= VAD_START_MS:
                self._utt_start(t)
            return
        utt.audio.extend(pcm16)
        self._wake(utt)
        if t - utt.t_start >= 30:                       # juda uzun gap (VoiceLab: commit ≤ 35 s) — shu yerda tugatamiz
            if not utt.paused:
                self._utt_pause(utt, t)
            self._utt_end(utt, t)
            return
        audible = self.player.is_audible(t)
        if voiced:
            utt.voiced_ms += ms
            utt.last_voice = t
            seg = utt.segs[-1]
            if seg.end is None:
                seg.voiced_ms += ms
            if not audible:
                utt.quiet_voiced_ms += ms
            if utt.tentative:
                utt.run_gap_ms = 0.0
                if audible:
                    utt.run_voiced_ms += ms
                    if utt.run_voiced_ms >= self._barge_threshold_ms():
                        self._barge_in(utt)
                elif utt.quiet_voiced_ms >= VL_MIN_UTTERANCE_MS:
                    # Bot jim bo'lgandan keyin ham gapiryapti — aks-sado emas, javob (masalan "Toshkentdan" bot
                    # savolidan 0,2 s keyin): oddiy gap bo'ladi
                    self._promote(utt)
            elif not utt.merged and utt.voiced_ms >= VL_MIN_UTTERANCE_MS:
                # Haqiqiy gap (shovqin emas): bot hali gapirmagan javob tashlanadi, bo'laklari shu gapga qo'shiladi
                utt.merged = True
                self._continue_turn(utt)
            if utt.paused:
                self.voice_run_ms += ms
                if self.voice_run_ms >= 2 * FRAME_MS:           # chertish emas — mijoz gapni davom ettirdi
                    self.silence_ms = 0.0
                    self._utt_resume(utt)
            else:
                self.silence_ms = 0.0
            return
        self.voice_run_ms = 0.0
        if utt.tentative:
            utt.run_gap_ms += ms
            if utt.run_gap_ms > 120:                    # so'zlar orasidagi qisqa tanaffus bo'lishni to'xtatmaydi
                utt.run_voiced_ms = 0.0
        self.silence_ms += ms
        if not utt.paused and self.silence_ms >= VL_SPEC_PAUSE_MS:
            self._utt_pause(utt, t)
        if self.silence_ms >= VL_END_SILENCE_MS:
            self._utt_end(utt, t)

    def _barge_threshold_ms(self) -> float:
        """Salomning birinchi GREETING_GUARD_MS ichida qisqa "Allo" (< GREETING_GUARD_SPEECH_MS) salomni to'xtatmaydi."""
        act = self.active or self.playing
        if act is not None and act.greeting and act.t_audible is not None \
                and (now() - act.t_audible) * 1000 < GREETING_GUARD_MS:
            return max(VL_BARGE_IN_MS, GREETING_GUARD_SPEECH_MS)
        return VL_BARGE_IN_MS

    def _utt_start(self, t: float):
        audible = self.player.is_audible(t)
        utt = _Utt(t_start=t, tentative=audible, last_voice=t)
        for chunk in self.preroll:
            utt.audio.extend(chunk)
        self.preroll.clear()
        utt.voiced_ms = self.voice_run_ms
        if audible:
            utt.run_voiced_ms = self.voice_run_ms
        else:
            utt.quiet_voiced_ms = self.voice_run_ms
            self._hold_turn(utt)
        self.voice_run_ms = self.silence_ms = 0.0
        self.utt = utt
        self._open_seg(utt, 0)
        self.last_activity = now()

    def _hold_turn(self, utt: _Utt):
        """Mijoz yana gapira boshladi, bot hali gapirmagan: javob USHLAB turiladi (ovoz chalinmaydi). Gap haqiqiy
        bo'lsa (VL_MIN_UTTERANCE_MS) — _continue_turn: javob tashlanadi va bo'laklar birlashtiriladi; shovqin/chertish
        bo'lsa — _drop_utt hold'ni bo'shatadi va javob chalinadi (POYDEVOR 4.7 hold va davom)."""
        act = self.active
        if act is None or act.kind == "fixed" or act.started or self.player.is_audible(now()):
            return
        act.held = True
        utt.held = act

    def _continue_turn(self, utt: _Utt):
        """Bot hali gapirmagan (o'ylayapti, STT kutyapti) — mijoz gapini davom ettirdi: tayyorlanayotgan javob bekor,
        oldingi gap bo'laklari yangi gapga qo'shiladi (javob butun gapga beriladi, birinchi qismi yo'qolmaydi)."""
        act = utt.held or self.active
        utt.held = None
        if act is None or act.kind == "fixed" or act.started or act.done.is_set() \
                or (act.committed.is_set() and self.player.is_audible(now()) and not act.held):
            if act is not None:
                self._release(act)
            return                                       # salom, uzr — tayyor gaplar bekor qilinmaydi
        if act.kind == "user":
            utt.prefix = list(act.segs)
        act.held = False
        self._stop(act, "davom")

    def _release(self, resp: Response):
        """Ushlab turilgan javob yana chalinadi (gap shovqin bo'lib chiqdi)."""
        if resp.held:
            resp.held = False
            if resp.release is not None:
                resp.release.set()

    def _promote(self, utt: _Utt):
        utt.tentative = False
        if not utt.merged:
            utt.merged = True
            self._continue_turn(utt)

    def _open_seg(self, utt: _Utt, start: int):
        seg = _Seg(start=start)
        utt.segs.append(seg)
        seg.task = asyncio.create_task(self._run_seg(utt, seg))

    @staticmethod
    def _wake(utt: _Utt):
        if utt.segs and utt.segs[-1].end is None:
            utt.segs[-1].wake.set()

    def _utt_pause(self, utt: _Utt, t: float):
        utt.paused = True
        seg = utt.segs[-1]
        if seg.end is None:
            seg.end = len(utt.audio)
            seg.wake.set()
        if utt.tentative or utt.voiced_ms < VL_MIN_UTTERANCE_MS or not self.opened:
            return                                       # chiquvchida OPENER aytilmaguncha oldindan javob yo'q
        utt.spec = Response("user", turn=Turn(), segs=utt.prefix + list(utt.segs), note=self._opener_note(),
                            committed=False, t_user_end=utt.last_voice)
        self.spec_started += 1
        self._start(utt.spec)

    def _utt_resume(self, utt: _Utt):
        utt.paused = False
        self.voice_run_ms = 0.0
        if utt.spec is not None:
            spec, utt.spec = utt.spec, None
            if not spec.committed.is_set():
                self.spec_cancelled += 1
                self._stop(spec, "davom")
        lead = int(INPUT_RATE * 2 * RESUME_LEAD_MS / 1000)
        start = max(utt.segs[-1].end or 0, len(utt.audio) - lead)
        self._open_seg(utt, start - start % 2)

    def _utt_end(self, utt: _Utt, t: float):
        self.utt = None
        self.silence_ms = 0.0
        utt.t_end = t
        seg = utt.segs[-1]
        if seg.end is None:
            seg.end = len(utt.audio)
            seg.wake.set()
        if utt.tentative and utt.quiet_voiced_ms >= VL_MIN_UTTERANCE_MS:
            self._promote(utt)
        if utt.tentative or utt.voiced_ms < VL_MIN_UTTERANCE_MS:
            self.discarded += 1
            self._drop_utt(utt)
            return
        self.last_activity = now()
        self.idle_count = 0
        if not self.opened:
            # Chiquvchi: mijoz "alo" dedi — OPENER keshdan (jonli sintez yo'q); uning "alo"si javob talab qilmaydi,
            # uzunroq gap bo'lsa OPENER'dan keyin LLM'ga (opener aytilgani eslatma bilan)
            self._say_opener()
            if utt.voiced_ms < 1200:
                self._drop_utt(utt)
                return
        spec = utt.spec
        if spec is None or spec.done.is_set() or spec.stopped:
            self._start(Response("user", turn=Turn(), segs=utt.prefix + list(utt.segs), note=self._opener_note(),
                                 t_user_end=utt.last_voice))
        else:
            spec.t_user_end = utt.last_voice
            self._activate(spec)                 # oldindan javob tasdiqlandi — tayyor ovoz darhol chaladi

    def _drop_utt(self, utt: _Utt):
        for seg in utt.segs:
            if seg.task is not None and not seg.task.done():
                seg.task.cancel()
        if utt.spec is not None and not utt.spec.committed.is_set():
            self._stop(utt.spec, "davom")
        if utt.held is not None:                        # shovqin edi — ushlab turilgan javob chalinadi
            self._release(utt.held)
            utt.held = None

    def _say_opener(self):
        if self.opened:
            return
        self.opened = True
        self._opener_said = True
        self._start(Response("fixed", fixed=opener_text(self.persona, manba=_manba(getattr(self, "lead_ctx", None)))))

    def _opener_note(self) -> str:
        if getattr(self, "_opener_said", False):
            self._opener_said = False
            return OPENER_NOTE
        return ""

    async def _run_seg(self, utt: _Utt, seg: _Seg) -> str:
        """Bo'lak matni: audio gap davomida WebSocket'ga oqib boradi, pauzada commit. Oqim ishlamasa — bir martalik."""
        conn, healthy, streamed = None, False, False
        t_commit = None
        try:
            conn = await self.stt.acquire()
            await conn.begin(self.stt_language)
            sent = seg.start
            while True:
                limit = seg.end if seg.end is not None else len(utt.audio)
                if sent < limit:
                    end = min(limit, sent + 32000)
                    await conn.send(bytes(utt.audio[sent:end]))
                    sent = end
                    continue
                if seg.end is not None:
                    break
                seg.wake.clear()
                await seg.wake.wait()
            if seg.end - seg.start < int(INPUT_RATE * 2 * 0.1):
                await conn.interrupt()
                healthy = not conn.closed
                return ""
            streamed, t_commit = True, now()
            text = await conn.commit(VL_STT_TIMEOUT_SECS)
            healthy = True
            self._stt_ok()
            self.stt.lat_ms.append((now() - t_commit) * 1000)
            if not text.strip() and seg.voiced_ms >= STT_RECHECK_MS:
                self.stt.rechecks += 1
                text = await self._oneshot(utt, seg, "oqim bo'sh matn berdi")
                healthy = False                     # "kar" bo'lib qolgan bo'lishi mumkin — yangisi olinadi
            return text
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            if streamed and isinstance(e, asyncio.TimeoutError):
                # commit javobsiz — bir martalik so'rov (vaqt byudjeti: LLM matnni VL_STT_TIMEOUT_SECS+6 kutadi)
                self._stt_err(AishaError("STT", f"matn {VL_STT_TIMEOUT_SECS:.0f} s ichida kelmadi", code="timeout"))
                return await self._oneshot(utt, seg, "commit javobsiz", budget=2.5)
            while seg.end is None:
                seg.wake.clear()
                await seg.wake.wait()
            self._stt_err(e)
            return await self._oneshot(utt, seg, f"oqim xatosi: {redact(str(e))[:100]}")
        finally:
            await self.stt.release(conn, healthy)

    def _stt_ok(self):
        pass                                             # sog'liq hisobi voicelab.VoiceLabSTTConn.commit da (bir marta)

    def _stt_err(self, e: Exception):
        self.last_error = redact(str(e))[:160]           # qutqaruv sababi uchun; hisob voicelab'da

    _ONESHOT_RETRY = ("busy", "overloaded", "service_unavailable", "rate_limited")

    async def _oneshot(self, utt: _Utt, seg: _Seg, why: str, budget: float | None = None) -> str:
        self.stt.fallbacks += 1
        self.log(f"[STT] {why} — bir martalik so'rov")
        audio = bytes(utt.audio[seg.start:seg.end])
        limit = budget if budget is not None else VL_STT_TIMEOUT_SECS + 1
        for attempt in (1, 2):
            try:
                text = await asyncio.wait_for(self.stack.stt.transcribe(audio, self.stt_language), limit)
                self._stt_ok()
                return text
            except AishaError as e:
                self._stt_err(e)
                if attempt == 2 or not (e.code in self._ONESHOT_RETRY or e.status in (502, 503, 504)):
                    raise
                await asyncio.sleep(0.4)
            except asyncio.TimeoutError as e:
                self._stt_err(AishaError("STT", "bir martalik so'rov javobsiz", code="timeout"))
                raise AishaError("STT", "bir martalik so'rov javobsiz", code="timeout") from e
        return ""

    @staticmethod
    async def _text_of(segs: list) -> str:
        texts = await asyncio.gather(*(asyncio.shield(s.task) for s in segs), return_exceptions=True)
        errors = [t for t in texts if isinstance(t, BaseException) and not isinstance(t, asyncio.CancelledError)]
        if errors:
            e = errors[0]
            raise e if isinstance(e, AishaError) else AishaError("STT", f"{type(e).__name__}: {str(e)[:120]}")
        return " ".join(" ".join(t.split()) for t in texts if isinstance(t, str) and t.strip())

    # ── bo'lish ──
    def _barge_in(self, utt: _Utt):
        utt.tentative = False
        act = self.active
        heard = self.player.is_audible(now())
        if act is not None and act.greeting and heard:
            self.greeting_barged = True
        # Javob endigina chalina boshlagan (< CONTINUE_WINDOW_SECS) — bu bo'lish emas, mijoz gapini davom ettirdi:
        # javob tashlanadi, uning gap bo'laklari yangi gapga qo'shiladi (POYDEVOR 4.7)
        if (act is not None and act.kind == "user" and act.t_audible is not None
                and now() - act.t_audible < CONTINUE_WINDOW_SECS):
            self.player.interrupt()
            utt.prefix = list(act.segs)
            utt.merged = True
            self._stop(act, "davom")
            return
        self.player.interrupt()
        if act is not None:
            self._stop(act, "bo'lindi" if heard else "davom")
        elif heard and self.playing is not None:
            # Javob allaqachon to'liq yozilgan (sintez tez), ovozi hali chalinayotgan edi: tarix va jurnalda faqat
            # eshitilgan qismi qolsin
            resp, self.playing = self.playing, None
            spoken = " ".join(resp.started)
            self.llm.amend_last_reply(spoken)
            if resp.turn_index is not None and resp.turn_index < len(self.turns):
                self.turns[resp.turn_index]["bot_text"] = (spoken + " [bo'lindi]").strip()
        if heard:
            self.barge_ins += 1
            self.log("✋ mijoz gapni bo'ldi — bot to'xtadi")

    # ── javoblar ──
    def _start(self, resp: Response):
        """Tasdiqlangan javob — faol (bittagina; avvalgisi to'xtatiladi). Oldindan javob faol emas: _activate."""
        if self.closing:
            return
        if resp.committed.is_set():
            self._activate(resp)
        self.responses.add(resp)
        resp.task = asyncio.create_task(self._respond(resp))

    def _activate(self, resp: Response):
        old = self.active
        if old is not None and old is not resp:
            self.player.interrupt()
            self._stop(old, "davom" if not old.started else "bo'lindi")
        self.active = resp
        self.playing = None
        resp.committed.set()
        if resp.lang_eval is not None:                   # mijoz gapi tasdiqlandi — til holati shundan keyin
            text, resp.lang_eval = resp.lang_eval, None
            self._eval_language(text)

    def _stop(self, resp: Response, why: str):
        """Darhol (sinxron): bu javobdan boshqa ovoz pleyerga tushmaydi; vazifa fonda bekor qilinadi."""
        if resp.done.is_set():
            return
        resp.stopped = True
        resp.cancelled_by = resp.cancelled_by or why
        if resp.task is not None and not resp.task.done():
            resp.task.cancel()

    async def _respond(self, resp: Response):
        try:
            if resp.kind == "fixed":
                await self._speak([resp.fixed], resp)
            else:
                turn = resp.turn
                if resp.segs:
                    text = await self._user_text(resp)
                    if not text.strip():
                        resp.noise = True               # gap yo'q (shovqin) — bot jim turadi
                        return
                    # Til holati faqat mijoz gapidan va faqat tasdiqlangan javobda (oldindan javob tashlanishi mumkin)
                    if resp.committed.is_set():
                        self._eval_language(text)
                    else:
                        resp.lang_eval = text
                    kind = guards.greeting_only(text)
                    if kind and not turn.system and not resp.note:
                        # "Alo" / "Salom" / "Eshityapsizmi?" — LLM'siz tayyor javob (keshdan, 0 ms)
                        reply = (guards.SALAAM_REPLIES if kind == "salom" else guards.GREETING_REPLIES)
                        reply = reply.get(self.language, reply["uz"])
                        turn.user_text = text
                        turn.contents = [{"role": "user", "content": text}, {"role": "assistant", "content": reply}]
                        turn.text = reply
                        self.log("[LLM] salom-shortcut (LLM'siz)")
                        await self._speak([reply], resp)
                        return
                    turn.user_text = text + (("\n" + resp.note) if resp.note else "")
                await self._speak_llm(turn, resp)
        except asyncio.CancelledError:
            pass
        except Exception as e:  # noqa: BLE001
            resp.failed = e
            self.log(f"[XATO] javob olinmadi: {redact(str(e) or type(e).__name__)[:160]}")
        finally:
            await self._finish(resp)

    async def _user_text(self, resp: Response) -> str:
        """Mijoz gapining matni (STT). Commit'dan keyin VL_STT_HOLD_SECS ichida kelmasa — "Bir soniya" (keshdan),
        keyin kutish davom etadi (POYDEVOR DR-8). Umumiy chegara: osilib qolgan ulanish qo'ng'iroqni band qilmasin."""
        task = asyncio.ensure_future(self._text_of(resp.segs))
        total = VL_STT_TIMEOUT_SECS + 6
        hold = VL_STT_HOLD_SECS if (VL_STT_HOLD_SECS > 0 and resp.turn is not None and not resp.turn.system) else 0
        try:
            if hold and hold < total:
                try:
                    return await asyncio.wait_for(asyncio.shield(task), hold)
                except asyncio.TimeoutError:
                    await resp.committed.wait()
                    if not resp.stopped and not task.done():
                        self.stt_holds += 1
                        resp.turn.held = True
                        self.log(f"[STT] matn {hold:.1f} s da kelmadi — \"Bir soniya\"")
                        await self._speak([HOLD_FILLERS.get(self.language, HOLD_FILLERS["uz"]).strip()], resp)
                total -= hold
            return await asyncio.wait_for(asyncio.shield(task), max(1.0, total))
        finally:
            if not task.done():
                task.cancel()

    def _allowed_numbers(self, turn: Turn | None) -> tuple[set[str], set[str]]:
        """Aytilishi mumkin bo'lgan raqamlar: mijoz raqami, mijoz aytgan raqam, kompaniya telefoni, tool natijalari."""
        digits = set()
        for src in (self.info.phone, self.ctx.lead.get("telefon", ""), business.CONTACTS.get("telefon", ""),
                    *getattr(business, "PHONES", ())):         # KUMUSH: kompaniyaning boshqa ochiq raqamlari (HR)
            d = re.sub(r"\D", "", str(src or ""))
            if len(d) >= 7:
                digits.add(d)
        if turn is not None:
            digits |= guards.digits_of(turn.user_text or "")
            for m in turn.contents:
                if m.get("role") == "tool":
                    digits |= guards.digits_of(str(m.get("content") or ""))
        spoken = set()
        for d in digits:
            spoken |= guards.spoken_forms(d)
        spoken.add(business.CONTACTS.get("telefon_spoken", "").lower())
        spoken.update(getattr(business, "PHONES_SPOKEN", ()))   # KUMUSH: ruscha og'zaki shakli (o'zbekchasi — yuqorida)
        return digits, spoken

    def _guard(self, piece: str, turn: Turn | None, state: dict) -> str | None:
        """LLM bo'lagi → telefon (POYDEVOR 4.9): kod/markup (qolgani zaharlanadi), aytib bo'lmaydigan belgilar,
        noma'lum raqam (keshdagi halol gap, qolgani tashlanadi), gaplar byudjeti, umumiy dum. None — tashlanadi."""
        if state.get("poisoned"):
            self.guard_drops += 1
            return None
        if state.get("lead"):                             # oldingi bo'lak "raqami:" bilan tugagan — birga tekshiriladi
            piece = state.pop("lead") + " " + piece
        elif VL_RAQAM_QORIQCHI and guards.phone_lead(piece):
            state["lead"] = piece
            return None
        goodbye = business.is_goodbye(piece)
        clean, poisoned = guards.tts_guard(piece)
        if poisoned:
            state["poisoned"] = True
            self.guard_drops += 1
            self.log(f"[GUARD] kod/markup tashlandi: {piece[:60]!r}")
            return None
        if not clean:
            self.guard_drops += 1
            return None
        if VL_RAQAM_QORIQCHI and not goodbye:
            if "allowed" not in state:
                state["allowed"] = self._allowed_numbers(turn)
            if guards.number_guard(clean, *state["allowed"]):
                state["poisoned"] = True
                self.guard_drops += 1
                self.log(f"[GUARD] noma'lum raqam tashlandi: {piece[:60]!r}")
                return guards.NUMBER_GUARD_TEXTS.get(self.language, guards.NUMBER_GUARD_TEXTS["uz"])
        budget: guards.SentenceBudget = state["budget"]
        if turn is not None and len(turn.tool_calls) != state.get("tools", 0):
            state["tools"] = len(turn.tool_calls)         # tool raundidan keyin qaytadan
            budget.reset()
            state["words"] = 0
        if VL_TAIL_DROP and state.get("words", 0) >= 4 and guards.is_tail(clean):
            self.guard_drops += 1
            return None
        if not budget.allow(clean, is_goodbye=goodbye):
            self.guard_drops += 1
            return None
        state["words"] = state.get("words", 0) + len(clean.split())
        return clean

    async def _speak_llm(self, turn: Turn, resp: Response):
        q: asyncio.Queue = asyncio.Queue()
        speaker = asyncio.create_task(self._speaker(q, resp))
        state = {"budget": guards.SentenceBudget(VL_MAX_SENTENCES), "words": 0, "tools": 0}
        said: list[str] = []
        try:
            agg = SentenceAggregator(FIRST_CHUNK_MIN_WORDS, MAX_WORDS)
            async for piece in self.llm.stream(turn, resp.committed):
                for s in agg.add(piece):
                    g = self._guard(s, turn, state)
                    if g:
                        said.append(g)
                        q.put_nowait(g)
            tail = agg.flush()
            if tail:
                g = self._guard(tail, turn, state)
                if g:
                    said.append(g)
                    q.put_nowait(g)
            if state.get("lead"):                         # ushlab turilgan bo'lak oxirgi bo'lib qoldi — o'zi tekshiriladi
                g = self._guard("", turn, state)
                if g and g.strip():
                    said.append(g)
                    q.put_nowait(g)
            if turn.text.strip() and not said and not turn.tool_calls and state.get("poisoned"):
                # Butun javob guard'dan o'tmadi — keshdagi halol gap, navbat xato hisoblanadi
                resp.guard_failed = True
                fb = guards.GUARD_FALLBACK_TEXTS.get(self.language, guards.GUARD_FALLBACK_TEXTS["uz"])
                said.append(fb)
                q.put_nowait(fb)
            q.put_nowait(None)
            await speaker
        finally:
            resp.guard_drops = state["budget"].dropped
            if " ".join(" ".join(said).split()) != " ".join(turn.text.split()):
                resp.guarded_text = " ".join(said)       # tarix va jurnalda — aytilgani, LLM yozgani emas
            if not speaker.done():
                speaker.cancel()
                await asyncio.gather(speaker, return_exceptions=True)

    async def _speak(self, sentences: list[str], resp: Response):
        q: asyncio.Queue = asyncio.Queue()
        for s in sentences:
            q.put_nowait(s)
        q.put_nowait(None)
        await self._speaker(q, resp)

    async def _speaker(self, q: asyncio.Queue, resp: Response):
        """Jumlalar → TTS (kesh) → pleyer. Tasdiqlanmaguncha ovoz yig'ilib turadi (pleyerga berilmaydi)."""
        pending: list[tuple[str, bytes, bool]] = []

        def play(sentence: str, chunk: bytes, first: bool):
            if resp.stopped:                                # bo'lingan / almashtirilgan — boshqa ovoz yo'q
                return

            def on_audible(t_audible, s=sentence):          # jumlaning birinchi bayti telefonga ketdi
                if resp.stopped:
                    return
                resp.started.append(s)
                if resp.t_audible is None:
                    resp.t_audible = t_audible
                if resp.latency_ms is None and resp.t_user_end is not None:
                    resp.latency_ms = (t_audible - resp.t_user_end) * 1000
                    note = "" if resp.latency_ms >= MIN_REAL_LATENCY_MS else " (noaniq)"
                    self.log(f"⚡ gap tugadi → telefonga ovoz: {resp.latency_ms:.0f} ms{note}")
                    if resp.turn_index is not None and resp.turn_index < len(self.turns):
                        self.turns[resp.turn_index]["latency_ms"] = f"{resp.latency_ms:.0f}"
            self.player.enqueue(chunk, on_audible if first else None)
            resp.audio_secs += len(chunk) / (OUTPUT_RATE * 2)

        def ready() -> bool:
            return resp.committed.is_set() and not resp.held

        def flush():
            while pending and not resp.stopped and ready():
                play(*pending.pop(0))

        resp.release = asyncio.Event()

        async def on_commit():                           # tasdiqlangan zahoti tayyor ovoz chaladi (LLM'ni kutmasdan)
            while True:
                await resp.committed.wait()
                if resp.held:
                    resp.release.clear()
                    await resp.release.wait()
                    continue
                flush()
                return

        flusher = asyncio.create_task(on_commit())
        try:
            while True:
                sentence = await q.get()
                if sentence is None or resp.stopped:
                    break
                first = True
                try:
                    async for chunk in self._tts().synthesize(sentence, self.language):    # KUMUSH: ROP ovozi
                        if resp.stopped:
                            break
                        if not chunk:
                            continue
                        if ready():
                            flush()
                            play(sentence, chunk, first)
                        else:
                            pending.append((sentence, chunk, first))
                        first = False
                except asyncio.CancelledError:
                    raise
                except Exception as e:  # noqa: BLE001 — bitta jumla aytilmasa ham suhbat davom etadi
                    resp.tts_errors += 1
                    self.log(f"[TTS] \"{sentence[:40]}\" aytilmadi: {redact(str(e))[:120]}")
            await resp.committed.wait()
            while resp.held and not resp.stopped:
                resp.release.clear()
                await resp.release.wait()
            flush()
            if not resp.stopped:
                self.player.enqueue(b"")                 # resampler qoldig'i
        finally:
            flusher.cancel()

    def _tts(self) -> TTSCache:
        """KUMUSH: ROP'ga o'tilgan bo'lsa — ROP ovozi (ishga tushgan va o'lik bo'lmasa), aks holda operator ovozi."""
        rop = getattr(self.stack, "tts_rop", None)
        if (self.rop and rop is not None and getattr(rop.tts, "started", False)
                and not getattr(rop.tts, "dead", False)):
            return rop
        return self.stack.tts

    async def _finish(self, resp: Response):
        if resp.done.is_set():
            return
        resp.done.set()
        self.responses.discard(resp)
        if self.active is resp:
            self.active = None
        if (getattr(self.ctx, "handoff", "") and not self.rop_started and not self.closing and resp.kind != "fixed"
                and resp.committed.is_set()):
            if resp.cancelled_by and not resp.started:
                # KUMUSH: rop_ulash bajarilgan, lekin o'tkazish iborasi eshitilmadi (mijoz gapini davom ettirdi —
                # javob tarixga ham yozilmaydi): persona almashmaydi, belgi qaytariladi — birlashgan gapga LLM yana
                # rop_ulash chaqiradi va ibora aytiladi (murojaat(rop) o'sha yozuvni yangilaydi)
                undo = getattr(_tools, "handoff_bekor", None)
                if undo is not None:
                    # BIOLIFE: bosh operatorga jonli ulash ham qoldiriladi (.next fayl o'chadi, go'shak so'rovi qaytadi)
                    try:
                        undo(self.ctx)
                    except Exception as e:  # noqa: BLE001 — qo'ng'iroqni buzmasin
                        self.log(f"[XATO] handoff_bekor: {e!r}")
                self.ctx.handoff = ""
                self.log("O'tkazish qoldirildi — o'tkazish iborasi aytilmadi (mijoz gapni davom ettirdi)")
            else:
                # KUMUSH: rop_ulash bajarildi — o'tkazish iborasi shu javobda aytildi; persona almashishi fonda (bu
                # funksiya tugagach: avval shu javob tarixga yoziladi)
                self.rop_started = True
                self._spawn(self._rop_handoff(), "ROP'ga o'tilmadi")
        if not resp.committed.is_set() and resp.kind == "user":
            return                                       # tashlangan oldindan javob — tarixga ham, logga ham yo'q
        cancelled = resp.cancelled_by
        if cancelled == "davom" and not resp.started:
            # Bot hech narsa aytmagan (mijoz gapni davom ettirdi / yangi javob keldi): matni keyingi gapga qo'shilgan —
            # tarixga ham, jurnalga ham yozilmaydi
            self._maybe_hangup()
            return
        self.last_activity = now()
        turn = resp.turn
        spoken = " ".join(resp.started) if cancelled else (
            resp.guarded_text if resp.guarded_text is not None else resp.text)   # to'xtatilgan — faqat eshitilgani
        user = (turn.user_text.split("\n[SYSTEM")[0] if turn and resp.kind == "user" else "")
        failed = (resp.failed is not None or resp.guard_failed or (turn is not None and turn.failed)
                  or (bool(resp.text.strip()) and not resp.audio_secs and resp.tts_errors > 0))
        if resp.failed is not None:
            self.last_error = redact(str(resp.failed))[:160]
        if resp.noise:
            self.log("🔇 gap emas (shovqin) — javob yo'q")
            self._maybe_hangup()
            return
        if resp.kind == "fixed":
            if spoken and (resp.started or resp.audio_secs):
                self.llm.add_model_text(spoken)
        elif turn is not None and turn.contents:
            self.llm.commit(turn, spoken if (cancelled or resp.guarded_text is not None) else None)
        if user:
            self.log(f"🗣️  Mijoz: {user}")
        bot_log = spoken + (" [bo'lindi]" if cancelled == "bo'lindi" else "")
        if bot_log.strip():
            self.log(f"🤖 Bot: {bot_log}")
        if user or bot_log.strip():
            ttft = ""
            if turn is not None and turn.t_request and turn.t_first_token:
                ttft = f"{(turn.t_first_token - turn.t_request) * 1000:.0f}"
            self.turns.append({"time": time.strftime("%H:%M:%S"),
                               "latency_ms": f"{resp.latency_ms:.0f}" if resp.latency_ms else "",
                               "ttft_ms": ttft,
                               "tool_ms": f"{sum(ms for _, ms in turn.tool_calls):.0f}" if turn and turn.tool_calls else "",
                               "tools": ",".join(n for n, _ in turn.tool_calls) if turn and turn.tool_calls else "",
                               "tts_backend": self._tts().last_backend, "interrupted": cancelled or "",
                               "user_text": user, "bot_text": bot_log.strip()})
            resp.turn_index = len(self.turns) - 1
            if user:
                self.crm.on_turn(self.turns, self.ctx.lead, self.ctx.calc)
        if not cancelled and resp.audio_secs:
            self.playing = resp                  # ovozi hali chalinayotgan bo'lishi mumkin (bo'lish uchun)
        if cancelled:
            self._maybe_hangup()                 # bo'lingan xayrlashuv ham go'shak bilan tugaydi
            return
        if failed and resp.kind != "fixed":
            self._on_failure(resp)
            return
        if resp.kind != "fixed":
            self.fail_streak = 0
        said = resp.text
        if not self.ctx.end_requested and business.is_goodbye(said):
            self.ctx.end_requested = True
            self.log("👋 xayrlashuv aytildi — go'shak qo'yiladi")
        self._maybe_hangup()

    async def _rop_handoff(self):
        """KUMUSH (QURILISH_REJASI §5): operator o'tkazish iborasini aytdi → shu qo'ng'iroqda ROP personasi: system
        prompt ROP varianti (tarix saqlanadi), ovoz VL_TTS_VOICE_ROP; ibora chalinib bo'lgach ~ROP_PAUZA_SECS pauza va
        ROP salomi (keshdan). Mijoz shu orada gapira boshlasa — salom o'rniga ROP uning gapiga javob beradi."""
        build = getattr(_prompts, "build_rop_prompt", None)
        persona = getattr(_personas, "ROP", None)
        greet = getattr(business, "rop_greeting", None)
        if build is None or persona is None or greet is None:
            return
        self.rop = True
        self.rop_persona = persona
        self.llm.system = build(persona, self.info.phone)
        self.llm.add_user_text(ROP_TRIGGER)
        rop_voice = getattr(self.stack, "voice_rop", None)
        self.log(f"👔 ROP: savdo bo'limi rahbariga o'tildi — prompt va ovoz almashdi "
                 f"({getattr(rop_voice, 'voice_label', '') or 'operator ovozi'})")
        # raqam yozilmaydi (events.jsonl uzoq saqlanadi): call_id orqali calls.phone bilan bog'lanadi
        alert.event("rop_ulandi", {"murojaat": (getattr(self.ctx, "murojaatlar", {}).get("rop") or {}).get("id")},
                    call_id=self.call_id)
        n0 = len(self.turns)                     # o'tkazish iborasi tarixda; bundan keyingi har javob — mijoz gapirgan
        await asyncio.sleep(0.2)
        while self.player.is_audible(now()) or (self.active is not None and self.active.kind == "fixed"):
            await asyncio.sleep(0.05)
        await asyncio.sleep(ROP_PAUZA_SECS)
        # 60 ms ovoz (shovqin, chertish) ham self.utt ni ochadi va keyin tashlanadi — shuni kutamiz (cheklangan), aks
        # holda salom butunlay tushib qolib, IDLE_TIMEOUT gacha jimlik bo'lardi
        t_end = time.monotonic() + VL_END_SILENCE_MS / 1000 + 2.0
        while self.utt is not None and not self.closing and time.monotonic() < t_end:
            await asyncio.sleep(0.05)
        if self.closing or self.ctx.end_requested:
            return
        if self.utt is not None or self.active is not None or len(self.turns) > n0:
            self.log("ROP salomi aytilmadi — mijoz gapiryapti, ROP shu gapga javob beradi")
            return
        text = greet(self.language if self.language in ("uz", "ru") else "uz")
        if not self._tts().cached(text, self.language):
            self.log("ROP salomi keshda yo'q — jonli sintez")
        resp = Response("fixed", fixed=text)
        resp.greeting = True
        self.last_activity = now()
        self._start(resp)

    def _maybe_hangup(self):
        """Xayrlashuv / end_call bo'lgan (javob bo'lingan bo'lsa ham) — ovoz tugagach go'shak (bir marta)."""
        if self.ctx.end_requested and not self.hangup_scheduled and not self.closing:
            self.hangup_scheduled = True
            self._spawn(self._hangup_after_playback("qutqaruv" if self.rescued else "bot"))

    def _on_failure(self, resp: Response):
        if resp.kind == "system":
            # Jimlik / OPENER / yakunlash eslatmasi javobsiz qoldi — mijoz hech narsa so'ramagan: "eshitmadim" deyilmaydi
            self.log("[XATO] tizim eslatmasiga javob bo'lmadi")
            return
        self.fail_streak += 1
        unhealthy = not self.stack.healthy
        self.log(f"[XATO] ketma-ket {self.fail_streak}-xato javob" + (" (VoiceLab sog' emas)" if unhealthy else ""))
        if (self.fail_streak >= VL_QUTQARUV_XATO or unhealthy) and not self.rescued:
            self._rescue()
            return                                       # go'shak — qutqaruv gapi tugagach (_finish → _maybe_hangup)
        texts = INFRA_FAIL_TEXTS if resp.failed is not None else LLM_FAIL_TEXTS
        self._start(Response("fixed", fixed=texts.get(self.language, texts["uz"])))

    def _rescue(self, immediate: bool = False):
        """Qutqaruv (POYDEVOR 3.4, 4.10): keshdagi uzr, raqam bo'lsa callback (Odoo + jurnal darhol), go'shak, alert."""
        self.rescued = True
        has_number = len("".join(ch for ch in (self.info.phone or "") if ch.isdigit())) >= 9
        reason = self.stack.health_reason() or self.last_error or "ketma-ket xato"
        if has_number:                                   # menejer qayta qo'ng'iroq qilsin (Odoo'ga yoziladi)
            self.ctx.lead.setdefault("keyingi_qadam", "qayta_qongiroq")
            izoh = self.ctx.lead.get("izoh", "")
            self.ctx.lead["izoh"] = (izoh + "; " if izoh else "") + "texnik nosozlik — qayta qo'ng'iroq qiling"
            self.crm.on_save(self.turns, self.ctx.lead, self.ctx.calc)
            self._spawn(asyncio.to_thread(jurnal.update_lead_data, self.call_id, self.ctx.lead, self.ctx.calc),
                        "lid jurnalga yozilmadi")
            self._callback_request("texnik nosozlik — mijozga qayta qo'ng'iroq qiling")       # KUMUSH
        self.log(f"🛟 Qutqaruv ({'ishga tushishda' if immediate else 'qo`ng`iroq ichida'}): {reason[:100]} — uzr, "
                 f"{'menejer qayta qo`ng`iroq qiladi' if has_number else 'raqam yo`q'}, go'shak")
        alert.event("rescue", {"phone": xotira.phone_key(self.info.phone), "reason": reason[:160],
                               "callback": has_number}, level="warn", call_id=self.call_id, interval=0,
                    text=f"Qutqaruv: {reason[:120]} — mijoz uzr eshitdi"
                         + (", callback yozildi (Odoo)" if has_number else ", raqam noma'lum"))
        self.ctx.end_requested = True
        texts = RESCUE_TEXTS if has_number else RESCUE_NO_NUMBER_TEXTS
        self._start(Response("fixed", fixed=texts.get(self.language, texts["uz"])))

    def _callback_request(self, sabab: str):
        """KUMUSH: menejer qayta qo'ng'iroq qilishi kerak (qutqaruv / tool'siz va'da) — murojaat(savol) fonda yoziladi
        (Sun'da bu Odoo lidi: crm.on_save). Kompaniya tools.qayta_qongiroq bermasa — hech narsa."""
        fn = getattr(_tools, "qayta_qongiroq", None)
        if fn is None:
            return
        try:
            fn(self.ctx, sabab, self.turns)
        except Exception as e:  # noqa: BLE001 — qo'ng'iroqni buzmasin
            self.log(f"[MUROJAAT] qayta qo'ng'iroq so'rovi yozilmadi: {e!r}")

    async def _hangup_after_playback(self, who: str):
        await asyncio.sleep(0.2)
        while self.player.is_audible(now()) or (self.active is not None and self.active.kind == "fixed"):
            await asyncio.sleep(0.1)
        await asyncio.sleep(HANGUP_AFTER_GOODBYE_SECS)
        self.ended_by = self.ended_by or who
        self.log("Operator go'shakni qo'ydi")
        self.hangup.set()

    # ── jimlik, chiquvchi OPENER, vaqt chegarasi ──
    async def monitor(self):
        t_open = now()
        while not self.hangup.is_set():
            await asyncio.sleep(0.1)
            t = now()
            busy = self.utt is not None or self.active is not None or self.player.is_audible(t)
            if not self.opened:                          # chiquvchi: mijoz "alo" demasa — o'zimiz boshlaymiz
                if not busy and t - t_open >= OUT_OPENER_WAIT_SECS:
                    self.log("chiquvchi: mijoz jim — OPENER (keshdan) bilan o'zimiz boshlaymiz")
                    self._say_opener()
                continue
            if self.ctx.end_requested:
                if not busy:
                    self._maybe_hangup()             # xayrlashuv aytilgan, lekin go'shak hali rejalanmagan
                continue
            if busy:
                self.last_activity = t
                continue
            if not self.wrap_up_sent and t - self.t0 >= VL_MAX_CALL_SECS - min(75, VL_MAX_CALL_SECS // 5):
                self.wrap_up_sent = True
                self.log("[LIMIT] suhbat vaqti tugayapti — yakunlash eslatmasi")
                self._system(WRAP_UP_PROMPT)
                continue
            if t - self.last_activity < IDLE_TIMEOUT:
                continue
            self.idle_count += 1
            if self.idle_count > MAX_IDLE_RETRIES:
                self.log("[IDLE] mijoz javob bermadi — go'shak qo'yilmoqda")
                self.ended_by = self.ended_by or "jim"
                self.hangup.set()
                return
            self.log(f"[IDLE] {self.idle_count}-urinish")
            self._system(f"[SYSTEM: {IDLE_PROMPTS.get(self.idle_count, IDLE_PROMPTS[MAX_IDLE_RETRIES])}]")

    def _system(self, text: str):
        self.last_activity = now()
        self._start(Response("system", turn=Turn(user_text=text, system=True)))

    # ── yakun ──
    def metrics(self) -> dict:
        """Qo'ng'iroq ko'rsatkichlari (POYDEVOR 6.4) — jurnal.calls.metrics (JSON) va xulosa qatori."""
        ch = self.stack.chat.stats
        return {
            "holds": self.llm.holds, "stt_holds": self.stt_holds, "llm_resumed": self.llm.resumed,
            "tts_resumed": self.stack.voice.resumed, "stt_fallbacks": self.stt.fallbacks,
            "stt_rechecks": self.stt.rechecks, "spec_started": self.spec_started, "spec_cancelled": self.spec_cancelled,
            "discarded": self.discarded, "barge_ins": self.barge_ins, "greeting_barged": self.greeting_barged,
            "guard_drops": self.guard_drops, "nudges": self.llm.nudges, "auto_promise": self.auto_promise,
            "idle_prompts": self.idle_count, "rescued": self.rescued, "lang": self.language,
            "lang_switches": self.lang_switches, "restored": self.restored, "fail_streak_max": self.fail_streak,
            "prompt_tok": ch.prompt_tok - self._tok0[0], "cached_tok": ch.cached_tok - self._tok0[1],
            "cache_hits": self.stack.tts.hits, "last_error": self.last_error,
            "rop": self.rop,                                                     # KUMUSH: ROP'ga o'tkazilganmi
        }

    def record(self, secs: float) -> dict:
        lat = [float(t["latency_ms"]) for t in self.turns
               if t["latency_ms"] and float(t["latency_ms"]) >= MIN_REAL_LATENCY_MS]
        system_failure = self.rescued or (bool(self.last_error) and not any(t.get("user_text") for t in self.turns))
        return {
            "id": self.call_id, "direction": self.info.direction, "started_at": self.started_at, "duration_s": secs,
            "phone": self.info.phone, "lead_id": self.info.lead_id, "job_id": self.info.job_id,
            "persona": self.persona.name, "turns": self.turns, "lead_data": self.ctx.lead, "calc": self.ctx.calc,
            "latency_p50_ms": statistics.median(lat) if lat else None, "barge_ins": self.barge_ins,
            "odoo_status": "kutmoqda", "ended_by": self.ended_by, "end_detail": self.end_detail[:200],
            "system_failure": system_failure, "lang": self.language, "metrics": self.metrics(),
        }

    def _settle_promise(self):
        """Bot "yozib qo'ydim / qo'ng'iroq qilamiz" dedi-yu lid_saqla chaqirilmagan (POYDEVOR 4.3.8, 11.1 #9): raqam
        bo'lsa callback avtomatik yoziladi va alert ketadi — va'da bajaruvchisiz qolmaydi."""
        if self.ctx.saves or self.rescued:
            return
        said = " ".join(t.get("bot_text", "") for t in self.turns)
        if not guards.promised(said):
            return
        has_number = len(re.sub(r"\D", "", self.info.phone or "")) >= 9 or self.ctx.lead.get("telefon")
        self.auto_promise += 1
        if has_number:
            self.ctx.lead.setdefault("keyingi_qadam", "qayta_qongiroq")
            izoh = self.ctx.lead.get("izoh", "")
            self.ctx.lead["izoh"] = (izoh + "; " if izoh else "") + "bot va'da berdi, lid saqlanmagan — tekshiring"
            self.crm.on_save(self.turns, self.ctx.lead, self.ctx.calc)
            self._callback_request("bot va'da berdi, murojaat saqlanmagan — tekshirib, qo'ng'iroq qiling")  # KUMUSH
        self.log("⚠ [VA'DA] bot va'da berdi, lid_saqla chaqirilmagan — "
                 + ("callback avtomatik yozildi" if has_number else "raqam yo'q"))
        alert.event("auto_promise", {"phone": xotira.phone_key(self.info.phone), "callback": bool(has_number)},
                    level="warn", call_id=self.call_id, interval=0,
                    text="Bot va'da berdi, lid saqlanmagan" + (" — callback avtomatik yozildi" if has_number
                                                                 else " — mijoz raqami noma'lum"))

    def _summary(self, secs: float):
        try:
            self._settle_promise()
        except Exception as e:  # noqa: BLE001
            self.log(f"[VA'DA] tekshirilmadi: {e!r}")
        self.crm.stop()
        if self.ctx.lead.get("keyingi_qadam") == "qayta_qongiroq" and not self.rescued and not self.auto_promise:
            alert.event("callback", {"phone": xotira.phone_key(self.info.phone),
                                     "vaqt": self.ctx.lead.get("keyingi_qadam_vaqti", "")}, level="warn",
                        call_id=self.call_id, interval=0,
                        text=f"Qayta qo'ng'iroq so'rovi: {self.ctx.lead.get('keyingi_qadam_vaqti') or 'vaqt aytilmadi'}"
                             f" (Odoo'ga yoziladi)")
        status = "tugadi" if self.ctx.end_requested and not self.rescued else (
            "qutqaruv" if self.rescued else xotira.closing_status(self.ended_by, self.turns))
        try:
            self._save_memory(status)
        except Exception as e:  # noqa: BLE001
            self.log(f"[XOTIRA] saqlanmadi: {e!r}")
        self.finalized = True
        rec = self.record(secs)
        lat = rec["latency_p50_ms"]
        ch = self.stack.chat.stats
        stt_lat = sorted(self.stt.lat_ms)
        m = rec["metrics"]
        extra = (f", STT commit→matn p50 {stt_lat[len(stt_lat) // 2]:.0f} ms" if stt_lat else "") + (
            f", STT zaxira {self.stt.fallbacks}" if self.stt.fallbacks else "") + (
            f", oldindan javob {self.spec_started} (tashlangan {self.spec_cancelled})") + (
            f", kesh {self.stack.tts.hits}") + (
            f", prefiks kesh {100 * m['cached_tok'] / m['prompt_tok']:.0f}%" if m["prompt_tok"] else "") + (
            f", hold {self.llm.holds + self.stt_holds}" if self.llm.holds + self.stt_holds else "") + (
            f", guard {self.guard_drops}" if self.guard_drops else "") + (
            f", nudge {self.llm.nudges}" if self.llm.nudges else "") + (
            f", uzilgan javob davom ettirildi {self.llm.resumed}" if self.llm.resumed else "") + (
            f", TTS gap o‘rtasidan tiklandi {self.stack.voice.resumed}" if self.stack.voice.resumed else "") + (
            f", xotira tiklandi ({self.restored})" if self.restored else "") + (
            f", til {self.language}" + (f" ({self.lang_switches} almashish)" if self.lang_switches else "")) + (
            f", tugatdi: {self.ended_by or '-'}") + (
            ", QUTQARUV" if self.rescued else "")
        self.log(f"Qo'ng'iroq tugadi: {secs:.0f} s, {len(self.turns)} ta turn, kechikish p50: "
                 f"{f'{lat:.0f} ms' if lat else '—'}, bo'lishlar: {self.barge_ins}, lid_saqla: "
                 f"{'ha' if self.ctx.lead else 'yo`q'}, LLM {self.stack.chat.label}{extra}")
        if self.turns:
            try:
                os.makedirs(LOG_DIR, exist_ok=True)
                path = os.path.join(LOG_DIR, f"vl_{time.strftime('%Y%m%d_%H%M%S')}_{self.tag}.csv")
                fields = ["time", "latency_ms", "ttft_ms", "tool_ms", "tools", "tts_backend", "interrupted",
                          "user_text", "bot_text"]
                with open(path, "w", newline="", encoding="utf-8-sig") as f:
                    w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
                    w.writeheader()
                    w.writerows([{k: t.get(k, "") for k in fields} for t in self.turns])
            except OSError as e:
                self.log(f"CSV yozilmadi: {e}")
        try:
            jurnal.finish_call(rec)
        except Exception as e:  # noqa: BLE001
            self.log(f"Jurnalga yozilmadi: {e!r}")
        try:
            tahlil.schedule(self.stack.text, rec, before=self._crm_done(rec))
        except Exception as e:  # noqa: BLE001
            self.log(f"Tahlil boshlanmadi: {e!r}")

    async def _crm_done(self, rec: dict):
        await self.crm.finish()
        if self.crm.lead_id:
            rec["odoo_lead_id"] = self.crm.lead_id
            try:
                await asyncio.to_thread(jurnal.set_odoo, self.call_id, "kutmoqda", lead_id=self.crm.lead_id)
            except Exception as e:  # noqa: BLE001
                self.log(f"jurnalga lid yozilmadi: {e!r}")


def _job_context(info: CallInfo) -> dict:
    if info.direction != "out" or not info.job_id:
        return {}
    try:
        return (jurnal.get_job(info.job_id) or {}).get("context") or {}
    except Exception:  # noqa: BLE001
        return {}


ACTIVE: set = set()


async def handle_connection(stack: VoiceLabStack, reader, writer):
    sock = writer.get_extra_info("socket")
    if sock is not None:
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
    task = asyncio.current_task()
    ACTIVE.add(task)
    try:
        try:
            kind, payload = await asyncio.wait_for(read_packet(reader), timeout=5)
        except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
            return                                   # health/dialer port tekshiruvi (UUID'siz ulanish) — shovqin emas
        if kind != KIND_UUID or len(payload) != 16:
            print(f"  Birinchi paket UUID emas (tur={kind:#x}), ulanish yopildi")
            return
        call_id = str(uuid.UUID(bytes=payload))
        rescue = not stack.healthy
        await VoiceLabCall(stack, reader, writer, call_id, pop_call_info(call_id)).run(rescue=rescue)
    except Exception as e:  # noqa: BLE001
        print(f"  [SIP] qo'ng'iroqda xato: {e!r}", flush=True)
    finally:
        ACTIVE.discard(task)
        try:
            if not writer.is_closing():
                writer.write(packet(KIND_HANGUP))
                await writer.drain()
            writer.close()
            await writer.wait_closed()
        except Exception:  # noqa: BLE001
            pass


async def prepare(stack: VoiceLabStack) -> bool:
    """Ulanish, ovoz, LLM isitish, kesh (salom, uzr, xayrlashuv). Qaytaradi: ovoz ishlayaptimi."""
    startup = getattr(_tools, "startup", None)       # KUMUSH: katalog snapshot'i RAM'ga (VoiceLab'ga bog'liq emas)
    if startup is not None:
        try:
            await startup()
        except Exception as e:  # noqa: BLE001
            print(f"  ⚠ [KATALOG] ishga tushmadi: {e!r}", flush=True)
    ok = await stack.start()
    if not ok:
        print(f"  ⚠ VoiceLab TTS ishga tushmadi: {redact(str(stack.voice.start_error))[:200]}", flush=True)
        return False
    ms = await stack.vl.ping()
    todo = [p for p in essential_phrases() if not stack.tts.cached(p, text_language(p, "uz"))]
    if todo:
        print(f"  💾 TTS kesh: {len(todo)} ta jumla bir marta sintez qilinadi", flush=True)
    made = await stack.tts.warm(todo)
    rop = getattr(stack, "tts_rop", None)            # KUMUSH: ROP salomi — ROP ovozida keshga
    if rop is not None and getattr(rop.tts, "started", False):
        made += await rop.warm([p for p in rop_phrases() if not rop.cached(p, text_language(p, "uz"))])
    if rop is not None:                              # KUMUSH: zaxira — ROP ovozi ishlamasa salom operator ovozida
        made += await stack.tts.warm([p for p in rop_phrases() if not stack.tts.cached(p, text_language(p, "uz"))])
    print(f"  VoiceLab: LLM {stack.chat.label}, ping {f'{ms:.0f} ms' if ms else '—'}, ovoz {stack.voice.voice_label}, "
          f"keshga yozildi {made}", flush=True)
    MEMORY.cleanup()
    return True


def rescue_cached(stack: VoiceLabStack) -> bool:
    """Qutqaruv rejimi mumkinmi: uzr gaplari keshda (VoiceLab o'lik bo'lsa ham mijoz uzr eshitadi)."""
    try:
        return all(stack.tts.cached(s, lang) for lang in ("uz",)
                   for t in (RESCUE_TEXTS[lang], RESCUE_NO_NUMBER_TEXTS[lang]) for s in split_like_llm(t))
    except Exception:  # noqa: BLE001
        return False


async def startup_check(stack: VoiceLabStack) -> str:
    """POYDEVOR 3.4/4.2: ping + haqiqiy 1 tokenli LLM so'rovi + ovoz + zarur iboralar keshi. "" — tayyor; aks holda
    sabab (port qutqaruv rejimida ochiladi yoki jarayon 60 s uxlab chiqadi — crash-loop yo'q)."""
    ok = await prepare(stack)
    if not ok:
        return f"TTS ishga tushmadi: {redact(str(stack.voice.start_error))[:120]}"
    if not await stack.vl.probe_llm():
        return f"LLM tekshiruvi o'tmadi: {(stack.vl.fatal or 'javob yo`q')[:120]}"
    missing = [p for p in essential_phrases()[:4] if not stack.tts.cached(p, text_language(p, "uz"))]
    if missing:
        return f"zarur iboralar keshga yozilmadi ({len(missing)} ta): {missing[0][:40]}"
    return ""


async def _health_loop(stack: VoiceLabStack):
    """Har HEALTH_POLL_SECS: sog'liq o'zgarishi — hodisa (provider_down / provider_up); qutqaruv rejimida har
    VL_START_RECHECK_SECS startup_check qayta — o'tsa restartsiz normal ishga qaytadi; heartbeat fayli."""
    was = stack.healthy
    last_recheck = time.monotonic()
    last_beat = 0.0
    while True:
        await asyncio.sleep(min(HEALTH_POLL_SECS, HEARTBEAT_SECS))
        t = time.monotonic()
        if t - last_beat >= HEARTBEAT_SECS:
            alert.heartbeat()
            last_beat = t
        if stack.start_failed and t - last_recheck >= VL_START_RECHECK_SECS:
            last_recheck = t
            reason = await startup_check(stack)
            if not reason:
                stack.start_failed = ""
                print("  ✅ [VoiceLab] qayta tekshiruv o'tdi — qutqaruv rejimidan normal ishga", flush=True)
            else:
                stack.start_failed = reason
        healthy = stack.healthy
        if healthy != was:
            was = healthy
            if healthy:
                print("  ✅ [VoiceLab] sog'lom — yangi qo'ng'iroqlar odatdagidek", flush=True)
                alert.event("provider_up", {}, level="ok", interval=0, text="VoiceLab tiklandi — operator ishlayapti")
            else:
                reason = stack.health_reason()
                print(f"  ⚠ [VoiceLab] sog' emas: {reason[:120]} — yangi qo'ng'iroqlar qutqaruv yo'liga", flush=True)
                alert.event("provider_down", {"reason": reason[:200]}, level="crit", interval=0,
                            text=f"VoiceLab ishlamayapti: {reason[:160]} — qo'ng'iroqlar uzr bilan tugaydi")


async def serve(stack: VoiceLabStack, host: str = BRIDGE_HOST, port: int = BRIDGE_PORT,
                drain_secs: int | None = None):
    try:
        n = jurnal.recover_stuck_calls()
        if n:
            print(f"  {n} ta tugallanmay qolgan qo'ng'iroq yopildi (lid ma'lumoti bo'lsa — Odoo'ga yoziladi)")
    except Exception as e:  # noqa: BLE001
        print(f"  jurnal tiklanmadi: {e!r}")
    if not alert.tg_configured():
        print("  ⚠ ALERT_TG_TOKEN / ALERT_TG_CHAT yo'q — ogohlantirishlar faqat data/events.jsonl ga", flush=True)
    reason = await startup_check(stack)
    if reason:
        if rescue_cached(stack):
            stack.start_failed = reason
            print(f"  🛟 QUTQARUV REJIMI: {reason} — port ochiladi, har qo'ng'iroq keshdagi uzr + callback; har "
                  f"{VL_START_RECHECK_SECS:.0f} s qayta tekshiriladi", flush=True)
            alert.event("start_failed", {"reason": reason}, level="crit", interval=0,
                        text=f"Operator ishga tushmadi: {reason} — qutqaruv rejimi (uzr + callback)")
        else:
            print(f"  ⛔ {reason} — uzr gaplari ham keshda yo'q; {VL_RESTART_DELAY_SECS:.0f} s dan keyin qayta "
                  f"uriniladi", flush=True)
            alert.event("start_failed", {"reason": reason}, level="crit", interval=0,
                        text=f"Operator ishga tushmadi: {reason} (kesh ham yo'q) — {VL_RESTART_DELAY_SECS:.0f} s "
                             f"dan keyin restart")
            await stack.close(20)
            await asyncio.sleep(VL_RESTART_DELAY_SECS)
            raise SystemExit(1)
    server = await asyncio.start_server(lambda r, w: handle_connection(stack, r, w), host, port)
    alert.heartbeat()
    ops = ", ".join(p.name for p in ALL_PERSONAS)
    print(f"\n  {business.COMPANY.upper()} — AI OPERATOR (VoiceLab: STT + LLM + TTS, SIP)\n  LLM {VL_LLM_MODEL} | gap tugashi: pauza "
          f"{VL_SPEC_PAUSE_MS} ms (oldindan), jimlik {VL_END_SILENCE_MS} ms | bo'lish {VL_BARGE_IN_MS} ms\n"
          f"  Operator: {ops} | suhbat xotirasi: {'yoqiq' if MEMORY.enabled else 'o‘chiq'} "
          f"({MEMORY.window / 60:.0f} daqiqa)\n  📞 AudioSocket server tayyor: {host}:{port}"
          f"{'' if not stack.start_failed else '  🛟 QUTQARUV REJIMI'}\n", flush=True)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    retry = asyncio.create_task(tahlil.retry_loop(stack.text))
    health = asyncio.create_task(_health_loop(stack))
    try:
        await stop.wait()
    finally:
        # Drenaj byudjeti (POYDEVOR 3.7): hammasi DRAIN_TOTAL_SECS ga sig'adi — systemd TimeoutStopSec dan kam
        total = float(drain_secs if drain_secs is not None else DRAIN_TOTAL_SECS)
        deadline = time.monotonic() + total
        server.close()
        retry.cancel()
        health.cancel()
        if ACTIVE:
            calls_budget = max(10.0, total - 40)
            print(f"  To'xtatish: {len(ACTIVE)} ta qo'ng'iroq tugashi kutilmoqda (≤{calls_budget:.0f} s)", flush=True)
            _, pending = await asyncio.wait(set(ACTIVE), timeout=calls_budget)
            for t in pending:
                t.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        if tahlil._background:
            await asyncio.wait(set(tahlil._background), timeout=max(5.0, deadline - time.monotonic() - 25))
        shutdown = getattr(_tools, "shutdown", None)  # KUMUSH: fondagi B2B Telegram / murojaat, katalog kuzatuvchisi
        if shutdown is not None:
            try:
                await shutdown(max(3.0, min(20.0, deadline - time.monotonic() - 22)))
            except Exception as e:  # noqa: BLE001
                print(f"  ⚠ [KUMUSH] to'xtatish ilgagi: {e!r}", flush=True)
        await asyncio.gather(retry, health, return_exceptions=True)
        await stack.close(max(20.0, deadline - time.monotonic()))
