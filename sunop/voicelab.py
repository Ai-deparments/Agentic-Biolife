"""
VoiceLab mijozlari (Sun-Hightech): STT ("quloq"), LLM ("miya") va TTS ("og'iz") — hammasi api.voicelab.uz.
Adamari'ning Aisha operatoridan (adamari/aisha.py, sinovdan o'tgan) ko'chirilgan; Aisha Space va Gemini qismlari yo'q.

  STT: realtime WebSocket (wss://api.voicelab.uz/v1/stt/stream), PCM 16 kHz; gap davomida audio oqib boradi,
       pauzada faqat {"type":"commit"} — matn audio yuklanishini kutmaydi.
  LLM: /v1/chat/completions (SSE oqim; VoiceLab'da LLM uchun WebSocket yo'q), doimiy ulanish, Idempotency-Key,
       bekor qilingan so'rov oxirigacha o'qiladi ("usage_pending" bo'lmasin), oqim o'rtasida uzilsa —
       llm_request_incomplete (vl_llm.VoiceLabLLM javobni aytilgan joyidan davom ettiradi).
  TTS: realtime WebSocket (wss://api.voicelab.uz/v1/tts/stream), 24 kHz PCM oqim, ulanishlar oldindan ochilgan (pool),
       gap o'rtasida uzilsa — qolgan qismi yangi ulanish bilan (eshitilgan qismi tashlanadi).
"""

import asyncio
import collections
import io
import json
import os
import re
import time
import uuid
import wave
from dataclasses import dataclass, field
from typing import AsyncIterator

import aiohttp
import numpy as np
import soxr

from . import config as _c
AISHA_API_KEY = _c.VL_API_KEY
AISHA_BASE_URL = _c.VL_BASE_URL
AISHA_CACHE_DIR = _c.VL_CACHE_DIR
AISHA_KEEPALIVE_SECS = _c.VL_KEEPALIVE_SECS
AISHA_LANGUAGE = _c.VL_LANGUAGE
AISHA_LLM_CONCURRENCY = _c.VL_LLM_CONCURRENCY
AISHA_LLM_HTTP_READ_SECS = _c.VL_LLM_HTTP_READ_SECS
AISHA_LLM_MAX_TOKENS = _c.VL_LLM_MAX_TOKENS
AISHA_LLM_MODEL = _c.VL_LLM_MODEL
AISHA_LLM_MODEL_FALLBACK = _c.VL_LLM_MODEL_FALLBACK
AISHA_LLM_ON_CANCEL = _c.VL_LLM_ON_CANCEL
AISHA_LLM_REASONING = _c.VL_LLM_REASONING
AISHA_LLM_TEMPERATURE = _c.VL_LLM_TEMPERATURE
AISHA_LLM_THINKING = _c.VL_LLM_THINKING
AISHA_LLM_TIMEOUT_SECS = _c.VL_LLM_TIMEOUT_SECS
AISHA_LLM_TTFT_MAX_MS = _c.VL_LLM_TTFT_MAX_MS
AISHA_MEDIA_RETRY_SECS = _c.VL_MEDIA_RETRY_SECS
AISHA_SALOM_BOSH_MS = _c.VL_SALOM_BOSH_MS
AISHA_SALOM_PAUZA_MS = _c.VL_SALOM_PAUZA_MS
AISHA_SALOM_TEZLIK = _c.VL_SALOM_TEZLIK
AISHA_STT_MODE = _c.VL_STT_MODE
AISHA_STT_TIMEOUT_SECS = _c.VL_STT_TIMEOUT_SECS
AISHA_TTS_GAIN_DB = _c.VL_TTS_GAIN_DB
AISHA_TTS_MAX_CONNS = _c.VL_TTS_MAX_CONNS
AISHA_TTS_MODEL = _c.VL_TTS_MODEL
AISHA_TTS_MOOD = _c.VL_TTS_MOOD
AISHA_TTS_POOL = _c.VL_TTS_POOL
AISHA_TTS_SPEAKER = _c.VL_TTS_SPEAKER
AISHA_TTS_SPEED = _c.VL_TTS_SPEED
AISHA_TTS_TIMEOUT_SECS = _c.VL_TTS_TIMEOUT_SECS
AISHA_TTS_VOICE = _c.VL_TTS_VOICE
AISHA_TTS_VOICE_RU = _c.VL_TTS_VOICE_RU
AISHA_TTS_VOICE_EN = _c.VL_TTS_VOICE_EN
AISHA_TTS_VOICE_STRICT = _c.VL_TTS_VOICE_STRICT
AISHA_TTS_WS_URL = _c.VL_TTS_WS_URL
AISHA_WS_CONNECT_SECS = _c.VL_WS_CONNECT_SECS
HTTP2 = _c.HTTP2
INPUT_RATE = _c.INPUT_RATE
MAX_UTTERANCE_SECS = _c.MAX_UTTERANCE_SECS
OUTPUT_RATE = _c.OUTPUT_RATE
TTS_LEAD_MS = _c.TTS_LEAD_MS
VOICELAB_API_KEY = _c.VOICELAB_API_KEY
VOICELAB_BASE_URL = _c.VOICELAB_BASE_URL
VL_TTS_AUDIO_VER = _c.VL_TTS_AUDIO_VER
from . import lang as _lang
from .nutq import detect_language, normalize_for_tts  # noqa: F401 — normalize_for_tts tashqarida ham import qilinadi

now = time.perf_counter
_CYRILLIC = re.compile(r"[А-Яа-яЁё]")
CHUNK_BYTES = int(OUTPUT_RATE * 2 * 0.1)          # 100 ms lik bo'laklar (kesh bilan bir xil)
STT_MIN_BYTES = int(INPUT_RATE * 2 * 0.1)         # VoiceLab: har commit kamida 100 ms audio
# Oqim "gap yo'q" (bo'sh matn) desa-yu, bo'lakda shuncha soniya aniq ovoz bo'lsa — bir martalik so'rov bilan qayta
# tekshiriladi (2026-10-12 19:22: mijoz gapirdi, bot faqat "Meni eshityapsizmi?" dedi). Qisqa javoblar ("Ha", "Allo")
# telefon yo'lidan keyin ~0,2–0,5 s ovozli — shuning uchun past. Qayta tekshiruv vaqti cheklangan: LLM matnni
# AISHA_STT_TIMEOUT_SECS + 3 s kutadi (commit + qayta tekshiruv shunga sig'sin, aks holda "eshitmadim" + xato hisobi)
STT_RECHECK_VOICED_SECS = 0.2
STT_EMPTY_VOICED_SECS = 0.15          # bo'sh matn shundan ovozli bo'lakda — "STT bo'sh" hisobiga (tashxis)
STT_RECHECK_TIMEOUT_SECS = 1.8


def loud_secs(pcm: bytes, rate: int = INPUT_RATE, frame_ms: int = 20, rms: float = 500.0) -> float:
    """Ovozli (RMS > rms) 20 ms kadrlar jami — bo'lakda haqiqatan gap bormi (jimlik/past shovqin emasmi)."""
    x = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], np.int16).astype(np.float32)
    n = int(rate * frame_ms / 1000)
    if x.size < n:
        return 0.0
    frames = x[: x.size - x.size % n].reshape(-1, n)
    return float((np.sqrt((frames * frames).mean(axis=1)) > rms).sum()) * frame_ms / 1000
STT_MAX_BYTES = int(INPUT_RATE * 2 * 34)          # ... va ko'pi bilan 35 s
WS_MAX_MSG = 32 * 1024 * 1024


# URL'dagi maxfiy parametrlar: Space realtime ?token=KALIT, VoiceLab ?ticket=... (aiohttp xatosi URL'ni to'liq yozadi)
_SECRET_QS = re.compile(r"((?:token|ticket|api[_-]?key|key)=)[^&\s'\")]+", re.I)


def redact(text) -> str:
    """Xato matnidan kalit va tokenlar olib tashlanadi — kalit ekranga, journalctl'ga, CRM'ga tushmasin."""
    out = _SECRET_QS.sub(r"\1***", str(text))
    for k in (AISHA_API_KEY, VOICELAB_API_KEY):
        if k and len(k) >= 8:
            out = out.replace(k, "***")
    return out


def text_language(text: str, default: str = AISHA_LANGUAGE) -> str:
    """'uz' | 'ru' | 'en' (nutq.detect_language: so'zlar bo'yicha; aniq bo'lmasa — default)."""
    return detect_language(text, default if default in ("uz", "ru", "en") else "uz")


class AishaError(RuntimeError):
    """Aisha/VoiceLab xatosi. engine.report_error buni Gemini kvotasi bilan adashtirmaydi (provider belgisi)."""

    provider = "aisha"

    def __init__(self, service: str, message: str, code: str = "", status: int = 0, retryable: bool = False,
                 retry_after: float | None = None):
        message = redact(message)
        super().__init__(message)
        self.service, self.message, self.code, self.status = service, message, code, status
        self.retryable, self.retry_after = retryable, retry_after

    def __str__(self) -> str:
        where = f"HTTP {self.status}" if self.status else ""
        tag = ", ".join(x for x in (self.code, where) if x)
        return f"{self.service}: {self.message}" + (f" [{tag}]" if tag else "")


def _error_from_body(service: str, status: int, body: bytes | str, headers=None) -> AishaError:
    """VoiceLab ikki xil xato shakli: {"message", "error": {"code"}} va LLM: {"error": {"message", "code"}}."""
    text = body.decode("utf-8", "replace") if isinstance(body, bytes) else (body or "")
    code, message = "", text[:200] or f"HTTP {status}"
    if text.lstrip()[:1] == "<":                   # nginx/proxy HTML sahifasi (504 Gateway Time-out ...) — logga HTML emas
        title = re.search(r"<title>\s*(.*?)\s*</title>", text, re.I | re.S)
        message = f"{title.group(1) if title else f'HTTP {status}'} (VoiceLab serveri/proksisi)"
    try:
        obj = json.loads(text)
        err = obj.get("error") if isinstance(obj, dict) else None
        if isinstance(err, dict):
            code = str(err.get("code") or err.get("type") or "")
            message = str(err.get("message") or obj.get("message") or message)
            if err.get("fields"):                   # 422: qaysi maydon qabul qilinmadi (thinking, temperature ...)
                message = f"{message} (fields: {json.dumps(err['fields'], ensure_ascii=False)[:160]})"
        elif isinstance(obj, dict):
            code = str(obj.get("code") or "")
            message = str(obj.get("message") or obj.get("detail") or message)
    except (ValueError, AttributeError):
        pass
    retry_after = None
    if headers is not None:
        try:
            retry_after = float(headers.get("Retry-After"))
        except (TypeError, ValueError):
            retry_after = None
    hints = {401: "kalit noto'g'ri yoki o'chirilgan", 402: "balans tugagan (kredit yo'q)",
             403: "kalitga bu ruxsat berilmagan (permissions) yoki kalitning IP ro'yxatida server yo'q"}
    if status in hints and hints[status] not in message:
        message = f"{message} — {hints[status]}"
    retryable = status in (429, 500, 502, 503) and code not in ("llm_model_temporarily_unavailable", "llm_usage_pending")
    return AishaError(service, message, code=code, status=status, retryable=retryable, retry_after=retry_after)


# Realtime (WebSocket) xatolarida HTTP status yo'q — kod bo'yicha: zaxiraga o'tish va qayta sinash vaqti shunga qarab
CODE_STATUS = {"invalid_api_key": 401, "unauthorized": 401, "insufficient_credits": 402, "api_key_credit_limit": 402,
               "insufficient_scope": 403, "forbidden": 403, "voice_not_found": 404, "voice_unavailable": 404}


def _event_error(service: str, ev: dict, default: str = "xato") -> "AishaError":
    code = str(ev.get("code") or "")
    return AishaError(service, str(ev.get("message") or code or default), code=code, status=CODE_STATUS.get(code, 0))


def _http_client(timeout_secs: float = 30.0):
    import httpx

    limits = httpx.Limits(max_connections=64, max_keepalive_connections=16, keepalive_expiry=600)
    timeout = httpx.Timeout(timeout_secs, connect=8.0)
    if HTTP2:
        try:
            return httpx.AsyncClient(http2=True, limits=limits, timeout=timeout), "HTTP/2"
        except ImportError:
            pass
    return httpx.AsyncClient(limits=limits, timeout=timeout), "HTTP/1.1"


# ══ Audio yordamchilari ════════════════════════════════════════════════════════════════════════════════════════
def wav_to_pcm(data: bytes) -> tuple[bytes, int]:
    """WAV (16-bit) -> (mono int16 PCM, chastota). WAV emas bo'lsa ValueError."""
    with wave.open(io.BytesIO(data)) as w:
        if w.getsampwidth() != 2:
            raise ValueError(f"{8 * w.getsampwidth()}-bit WAV")
        frames = w.readframes(w.getnframes())
        ch = w.getnchannels()
        rate = w.getframerate()
    pcm = np.frombuffer(frames[: len(frames) - len(frames) % (2 * ch)], dtype="<i2")
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1).astype("<i2")
    return pcm.tobytes(), rate


def pcm_to_wav(pcm: bytes, rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


def _wav_data_size(header: bytes) -> int | None:
    """RIFF sarlavhasidan audio (data) hajmi; topilmasa None. Bir nechta bo'lak bo'lib kelgan WAV uchun."""
    if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
        return None
    pos = 12
    while pos + 8 <= len(header):
        cid, size = header[pos:pos + 4], int.from_bytes(header[pos + 4:pos + 8], "little")
        if cid == b"data":
            return pos + 8 + size if size not in (0, 0xFFFFFFFF) else None
        pos += 8 + size + (size & 1)
    return None


# ══ TTS ovoz ishlovi (POYDEVOR "a2") ═══════════════════════════════════════════════════════════════════════════
# Hammasi 10 ms oynalarda (24 kHz: 240 namuna), oqim bilan: oyna chegaralari oqim boshidan hisoblanadi — bo'laklar
# qanday kelmasin natija bir xil (gap o'rtasidan tiklashda "skip" baytlari mos keladi)
WIN_MS = 10
ONSET_DBFS = -35          # gap boshi: 10 ms oyna RMS shundan baland ...
ONSET_HOLD_MS = 30        # ... ketma-ket shuncha (bitta chertish/nafas boshlanish emas)
ONSET_MAX_MS = 700        # shu ichida gap boshi topilmasa — eski usul (|namuna| > threshold) bilan kesiladi
FADE_IN_MS = 5
TARGET_DBFS = -21         # faol nutq o'rtacha balandligi (barcha ovozlar, hamma tillar bir xil eshitiladi)
GAIN_MIN_DB, GAIN_MAX_DB = -24, 6
GAIN_EST_MS = 150         # balandlik gap boshidan shuncha vaqtdagi faol oynalardan baholanadi
GAIN_STEP_DB = 0.25       # kuchaytirish oynaga ko'pi bilan shuncha o'zgaradi ...
GAIN_ADAPT_MS = 2000      # ... va faqat gapning birinchi 2 soniyasida (keyin qotadi)
PEAK_DBFS = -3            # cho'qqi chegarasi: oshsa oyna pasaytiriladi (kesilmaydi — xirillash yo'q)
GATE_DBFS = -42           # shundan past oynalar (nafas, shovqin so'zlar orasida) ...
GATE_RANGE_DB = 22        # ... ko'pi bilan shuncha pasaytiriladi
GATE_RELEASE_MS = 40      # yopilish shuncha vaqtda (ochilish — darhol)
TAIL_MS = 220             # oxiridagi jimlik shundan uzun bo'lsa kesiladi
FADE_OUT_MS = 10


def tts_audio_key() -> str:
    """TTS kesh kalitining ovoz ishlovi qismi: versiya yoki sozlama o'zgarsa eski kesh ishlatilmaydi."""
    return (f"{VL_TTS_AUDIO_VER}:lead{TTS_LEAD_MS}:on{ONSET_DBFS}:tgt{TARGET_DBFS}:tail{TAIL_MS}"
            f":pk{PEAK_DBFS}:g{GATE_DBFS}/{GATE_RANGE_DB}")


def _dbfs(rms):
    return 20.0 * np.log10(np.maximum(rms, 1e-3) / 32768.0)


class PcmShaper:
    """TTS chiqishi -> 24 kHz int16, oqim bilan (feed ... flush):
      - chastota o'zgartiriladi (soxr, oqimli);
      - gap boshi topiladi (10 ms oyna RMS >= ONSET_DBFS, 30 ms davomida), oldidagi jimlik kesiladi (TTS_LEAD_MS
        qoladi, 5 ms ochilish) — birinchi tovush tezroq; 700 ms ichida topilmasa — |namuna| > threshold usuli;
      - balandlik: gap boshidan 150 ms dagi faol nutq bo'yicha TARGET_DBFS ga (+AISHA_TTS_GAIN_DB), [-24, +6] dB,
        birinchi 2 s da oynaga <= 0,25 dB moslashadi; cho'qqi PEAK_DBFS dan oshmaydi;
      - shovqin darvozasi: GATE_DBFS dan past oynalar GATE_RANGE_DB gacha pasaytiriladi (40 ms yopilish);
      - oxiri (flush): TAIL_MS dan uzun jimlik kesiladi, 10 ms so'nish."""

    def __init__(self, in_rate: int, out_rate: int = OUTPUT_RATE, gain_db: float = AISHA_TTS_GAIN_DB,
                 trim: bool = True, threshold: int = 200):
        self.in_rate, self.out_rate = in_rate, out_rate
        self.resampler = soxr.ResampleStream(in_rate, out_rate, 1, dtype="int16", quality="HQ") \
            if in_rate != out_rate else None
        self.gain_db = float(gain_db or 0.0)
        self.gain = 10 ** (self.gain_db / 20) if self.gain_db else 1.0
        self.target = TARGET_DBFS + self.gain_db
        self.trimming = trim
        self.threshold = threshold
        self.lead = int(out_rate * TTS_LEAD_MS / 1000)
        self.win = max(1, int(out_rate * WIN_MS / 1000))
        self.peak = 32768.0 * 10 ** (PEAK_DBFS / 20)
        self._odd = b""
        self._buf = np.zeros(0, np.float32)     # hali ishlanmagan namunalar (gap boshi kutilmoqda / chala oyna)
        self._mode = "onset" if trim else "run"  # onset → (fallback →) run
        self._pos = 0                           # navbatdagi oynaning gap boshiga nisbatan o'rni (namuna)
        self._ran = 0                           # chiqishga ishlangan namunalar (ochilish uchun)
        self._fade_in = 0
        self._g: float | None = None            # joriy kuchaytirish (dB)
        self._g0: float | None = None           # gap boshi oynalaridan dastlabki baho
        self._est_pow, self._est_n = 0.0, 0
        self._att = 0.0                         # darvoza pasaytirishi (dB)
        self._prev_total: float | None = None
        self._silent = 0                        # ketma-ket jim namunalar
        self._spoke = False                     # darvozadan baland oyna bo'lganmi (butunlay past ovoz kesilmasin)
        self._held: list[np.ndarray] = []       # TAIL_MS dan ortiq jimlik: gap davom etsa chiqariladi, oxirida tashlanadi
        self._hold = np.zeros(0, np.float32)    # oxirgi FADE_OUT_MS (flush'da so'nish uchun ushlab turiladi)

    def _ms(self, ms: float) -> int:
        return int(self.out_rate * ms / 1000)

    # ── oqim ──
    def feed(self, pcm: bytes) -> bytes:
        pcm = self._odd + pcm
        cut = len(pcm) - len(pcm) % 2
        pcm, self._odd = pcm[:cut], pcm[cut:]
        if not pcm:
            return b""
        return self._process(np.frombuffer(pcm, dtype="<i2"))

    def flush(self) -> bytes:
        return self._process(np.zeros(0, np.int16), last=True)

    def _process(self, x: np.ndarray, last: bool = False) -> bytes:
        if self.resampler is not None:
            x = self.resampler.resample_chunk(x, last=last)
        if x.size:
            self._buf = np.concatenate([self._buf, np.asarray(x, np.float32)])
        out: list[np.ndarray] = []
        if self._mode == "onset":
            self._find_onset(last)
        if self._mode == "fallback":
            self._fallback_trim()
        if self._mode == "run":
            self._run(out, last)
        if last:
            self._held.clear()                                   # oxiridagi uzun jimlik — kesiladi
            if self._hold.size:
                out.append(self._hold * np.linspace(1.0, 0.0, self._hold.size, dtype=np.float32))
                self._hold = np.zeros(0, np.float32)
        if not out:
            return b""
        y = np.concatenate(out) if len(out) > 1 else out[0]
        return np.clip(np.round(y), -32768, 32767).astype("<i2").tobytes()

    # ── gap boshi ──
    def _start(self, onset: int, g0: float | None):
        """Gap boshidan TTS_LEAD_MS oldingi joydan ishlov boshlanadi."""
        p0 = max(0, onset - self.lead)
        self._buf = self._buf[p0:]
        self._pos = p0 - onset
        self._g0 = g0
        self._fade_in = self._ms(FADE_IN_MS)
        self._mode = "run"

    def _find_onset(self, last: bool):
        w, k = self.win, max(1, ONSET_HOLD_MS // WIN_MS)
        n = self._buf.size // w
        if n >= k:
            frames = self._buf[: n * w].reshape(n, w)
            pw = (frames * frames).mean(axis=1)
            loud = (_dbfs(np.sqrt(pw)) >= ONSET_DBFS).astype(np.int32)
            run = np.convolve(loud, np.ones(k, np.int32), mode="valid")
            hits = np.flatnonzero(run == k)
            if hits.size:
                i = int(hits[0])
                est = float(_dbfs(np.sqrt(pw[i:i + k].mean())))
                self._start(i * w, float(np.clip(self.target - est, GAIN_MIN_DB, GAIN_MAX_DB)))
                return
        if last or self._buf.size >= self._ms(ONSET_MAX_MS):
            self._mode = "fallback"

    def _fallback_trim(self):
        """Eski usul: birinchi |namuna| > threshold dan (TTS_LEAD_MS oldin). Topilmasa — oxirgi TTS_LEAD_MS qoladi."""
        loud = np.flatnonzero(np.abs(self._buf) > self.threshold)
        if loud.size == 0:
            self._buf = self._buf[-self.lead:] if self.lead else np.zeros(0, np.float32)
            return
        self._start(int(loud[0]), None)

    # ── oynalar ──
    def _run(self, out: list, last: bool):
        w = self.win
        end = self._buf.size if last else (self._buf.size // w) * w
        if end == 0:
            return
        data, self._buf = self._buf[:end], self._buf[end:]
        est_len, adapt_len, tail = self._ms(GAIN_EST_MS), self._ms(GAIN_ADAPT_MS), self._ms(TAIL_MS)
        close_step = GATE_RANGE_DB * WIN_MS / GATE_RELEASE_MS
        for a in range(0, end, w):
            f = data[a:a + w]
            rms = float(np.sqrt((f * f).mean()))
            in_db = float(_dbfs(rms))
            pos = self._pos
            if 0 <= pos < est_len and in_db >= ONSET_DBFS:     # faol nutq — balandlik bahosi
                self._est_pow += rms * rms
                self._est_n += 1
            if self._g is None:
                self._g = self._g0 if self._g0 is not None else 0.0
            if self._est_n:
                want = float(np.clip(self.target - _dbfs(np.sqrt(self._est_pow / self._est_n)),
                                     GAIN_MIN_DB, GAIN_MAX_DB))
            else:
                want = self._g
            if pos < adapt_len:
                self._g += float(np.clip(want - self._g, -GAIN_STEP_DB, GAIN_STEP_DB))
            lvl = in_db + self._g
            # darvoza: ochilish darhol, yopilish GATE_RELEASE_MS da
            att = min(GATE_RANGE_DB, GATE_DBFS - lvl) if lvl < GATE_DBFS else 0.0
            self._att = att if att <= self._att else min(att, self._att + close_step)
            total = self._g - self._att
            prev = self._prev_total
            start = total if prev is None or total > prev else prev  # ko'tarilish — darhol, pasayish — oyna ichida
            self._prev_total = total
            if start == total:
                y = f * np.float32(10 ** (total / 20))
            else:
                y = f * (10 ** (np.linspace(start, total, f.size, dtype=np.float32) / 20))
            pk = float(np.abs(y).max(initial=0.0))
            if pk > self.peak:                                   # cho'qqi chegarasi — oyna pasaytiriladi
                y = y * np.float32(self.peak / pk)
            if self._ran < self._fade_in:                        # boshida 5 ms ochilish
                m = min(y.size, self._fade_in - self._ran)
                y[:m] *= np.arange(self._ran, self._ran + m, dtype=np.float32) / self._fade_in
            self._ran += f.size
            self._pos += f.size
            if lvl < GATE_DBFS:                                  # jim oyna
                if self._silent < tail or not self._spoke:
                    self._emit(y, out)
                else:
                    self._held.append(y)
                self._silent += f.size
            else:
                for h in self._held:                             # jimlikdan keyin gap davom etdi — pauza saqlanadi
                    self._emit(h, out)
                self._held.clear()
                self._silent = 0
                self._spoke = True
                self._emit(y, out)

    def _emit(self, y: np.ndarray, out: list):
        """Oxirgi FADE_OUT_MS doim ushlab turiladi — flush'da so'nish shunga qo'llanadi."""
        keep = self._ms(FADE_OUT_MS)
        h = np.concatenate([self._hold, y]) if self._hold.size else y
        if h.size > keep:
            out.append(h[: h.size - keep])
            self._hold = h[h.size - keep:]
        else:
            self._hold = h


def voiced_secs(pcm: bytes, rate: int = OUTPUT_RATE, threshold: int = 300) -> float:
    """Birinchi va oxirgi ovozli namuna orasidagi vaqt (boshidagi/oxiridagi jimliksiz) — gap qanchalik tez aytilgan."""
    x = np.abs(np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], np.int16).astype(np.int32))
    loud = np.flatnonzero(x > threshold)
    return (int(loud[-1]) - int(loud[0])) / rate if loud.size > 1 else 0.0


def time_stretch(pcm: bytes, factor: float, rate: int = OUTPUT_RATE) -> bytes:
    """Nutqni ohangini o'zgartirmasdan cho'zish (WSOLA): factor > 1 — sekinroq. VoiceLab "speed" ni e'tiborsiz
    qoldirsa salom shu bilan sekinlatiladi."""
    x = np.frombuffer(pcm[: len(pcm) - len(pcm) % 2], np.int16).astype(np.float32)
    frame, tol = int(rate * 0.03), int(rate * 0.01)
    if abs(factor - 1.0) < 0.02 or x.size < frame * 4:
        return pcm
    n_in, want = x.size, int(round(x.size * factor))
    x = np.concatenate([x, np.zeros(2 * frame + 2 * tol, np.float32)])     # dumi ham ishlansin (kesilmasin)
    hop_out = frame // 2
    hop_in = hop_out / factor
    win = np.hanning(frame).astype(np.float32)
    out = np.zeros(want + 3 * frame, np.float32)
    norm = np.zeros_like(out)
    pos_in, pos_out, prev = 0.0, 0, None
    while pos_out + frame <= out.size and pos_in < n_in:
        center = int(round(pos_in))
        if center + frame + tol >= x.size:
            break
        if prev is None:
            best = center
        else:                                   # oldingi bo'lakning tabiiy davomiga eng o'xshash joy
            lo, hi = max(0, center - tol), min(x.size - frame, center + tol)
            corr = np.correlate(x[lo:hi + frame], prev, mode="valid")
            best = lo + int(np.argmax(corr))
        out[pos_out:pos_out + frame] += x[best:best + frame] * win
        norm[pos_out:pos_out + frame] += win
        prev = x[best + hop_out:best + hop_out + frame]
        if prev.size < frame:
            break
        pos_in += hop_in
        pos_out += hop_out
    y = out[:want]
    w = norm[:want]
    w[w == 0] = 1.0                             # faqat oyna umuman tegmagan joy (u yerda out ham 0) — sakrash yo'q
    y = y / w
    fade = min(y.size, int(rate * 0.005))     # oxirida 5 ms so'nish — chertish bo'lmasin
    if fade:
        y[-fade:] *= np.linspace(1.0, 0.0, fade)
    return np.clip(y, -32768, 32767).astype("<i2").tobytes()


def _chunks(data: bytes, size: int = CHUNK_BYTES):
    for i in range(0, len(data), size):
        yield data[i:i + size]


# ══ VoiceLab: umumiy ulanish (HTTP/2 + WebSocket) ═════════════════════════════════════════════════════════════════
class VoiceLab:
    """Bitta jarayonga bitta: LLM, STT, TTS shu ulanishlardan foydalanadi. Jim tursa isitiladi (keepalive)."""

    def __init__(self, api_key: str = VOICELAB_API_KEY, base_url: str = VOICELAB_BASE_URL):
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.ws_base = re.sub(r"^http", "ws", self.base_url)
        self.http = None
        self.proto = ""
        self.ws: aiohttp.ClientSession | None = None
        self.last_use = 0.0
        self.last_ping_ms: float | None = None
        self._keepalive: asyncio.Task | None = None
        self._ping_inflight = False
        self.ws_auth = "header"          # header (xvl-api-key) | ticket — header rad etilsa ticket'ga o'tiladi
        # Sog'liq: ketma-ket muvaffaqiyatsiz tekshiruvlar va "kalit/balans/ruxsat" xatosi. Sog'lom bo'lmasa
        # yangi qo'ng'iroqlarda bu ko'rinadi (sun_operator.py --tekshir)
        self.fail_streak = 0
        self.fatal = ""
        self.fatal_llm = False           # LLM'ning o'zi rad etdi (balans, ruxsat, model bloki) — /v1/models buni tuzatmaydi
        self.probe_model = AISHA_LLM_MODEL
        self.probe_chat = None           # jonli qo'ng'iroqlar LLM'i: tekshiruv shu ishlatayotgan modelni sinaydi
        self.last_ping_at = 0.0
        self.last_probe_at = 0.0
        # STT ("quloq") sog'lig'i: ketma-ket 3 xato yoki kalit/balans/ruxsat xatosi — port AISHA_MEDIA_RETRY_SECS ga
        # yopiladi (LLM ishlab tursa ham: mijoz "eshitmadim" degan botga tushmasin), keyin qayta sinaladi
        self.stt_fail = 0
        self.stt_fail_at = 0.0
        self.stt_error = ""
        # Qayta ochilish gisterezisi: sog'lom bo'lmagan port bitta muvaffaqiyatli ping bilan ochilmaydi — kamida 10 s
        # oraliqdagi ikkita muvaffaqiyat kerak (VoiceLab "tebranib" tursa qo'ng'iroqlar yarim yo'lda uzilmasin).
        # Haqiqiy LLM so'rovi (probe_llm) o'tsa — darhol (kuchli dalil)
        self.ok_streak = 0
        self.last_ok_at = 0.0
        self.recovered_at = 0.0          # oxirgi marta sog'lom holatga qaytgan payt (TTS pool kutishini bekor qiladi)
        self._probe_log_at = 0.0

    REOPEN_GAP_SECS = 10.0

    @property
    def enabled(self) -> bool:
        return bool(self.api_key)

    async def start(self):
        if self.http is None:
            self.http, self.proto = _http_client(15.0)
        if self.ws is None:
            self.ws = aiohttp.ClientSession(trust_env=True, timeout=aiohttp.ClientTimeout(total=None, sock_connect=8))
        if self._keepalive is None and self.enabled:
            self._keepalive = asyncio.create_task(self._keepalive_loop())

    async def close(self):
        if self._keepalive:
            self._keepalive.cancel()
            await asyncio.gather(self._keepalive, return_exceptions=True)
            self._keepalive = None
        if self.ws:
            await self.ws.close()
            self.ws = None
        if self.http:
            await self.http.aclose()
            self.http = None

    def headers(self, extra: dict | None = None) -> dict:
        h = {"Authorization": f"Bearer {self.api_key}", "User-Agent": "adamari-operator/aisha"}
        if extra:
            h.update(extra)
        return h

    def touch(self):
        self.last_use = time.monotonic()

    @property
    def healthy(self) -> bool:
        return self.enabled and not self.fatal and self.fail_streak < 3

    def healthy_reason(self) -> str:
        """Nega sog'lom emas (qisqa); sog'lom bo'lsa — "". STT ishlamayotgani ham ko'rsatiladi."""
        if not self.enabled:
            return "kalit yo'q"
        if self.fatal:
            return self.fatal[:160]
        if self.fail_streak >= 3:
            return f"ping xatolari {self.fail_streak}"
        if self.stt_down:
            return "STT down" + (f": {self.stt_error[:100]}" if self.stt_error else "")
        return ""

    def _mark_ok(self, strong: bool = False, was: bool | None = None):
        """Muvaffaqiyatli tekshiruv. Sog'lom emas edi (ketma-ket >= 3 xato) — oddiy ping bilan faqat 10 s oraliqdagi
        ikkinchi muvaffaqiyatda ochiladi; strong (haqiqiy LLM javobi) — darhol."""
        t = time.monotonic()
        was = self.healthy if was is None else was
        if self.fail_streak >= 3 and not strong:
            if self.ok_streak == 0:
                self.ok_streak, self.last_ok_at = 1, t
            elif t - self.last_ok_at >= self.REOPEN_GAP_SECS:
                self.fail_streak, self.ok_streak = 0, 0
        else:
            self.fail_streak, self.ok_streak = 0, 0
        if not was and self.healthy:
            self.recovered_at = t
            print("  ✅ [VoiceLab] yana ishlayapti — port ochildi", flush=True)

    def stt_result(self, e: Exception | None = None):
        if e is None:
            self.stt_fail = 0
            return
        hard = isinstance(e, AishaError) and (e.status in (401, 402, 403) or e.code in self.FATAL_CODES)
        self.stt_fail = max(self.stt_fail + 1, 3 if hard else 0)
        self.stt_fail_at = time.monotonic()
        self.stt_error = redact(str(e))[:160]

    @property
    def stt_down(self) -> bool:
        return self.stt_fail >= 3 and time.monotonic() - self.stt_fail_at < AISHA_MEDIA_RETRY_SECS

    FATAL_CODES = ("llm_model_temporarily_unavailable", "llm_usage_pending", "insufficient_credits",
                   "api_key_credit_limit", "invalid_api_key", "insufficient_scope")

    def mark_error(self, e: Exception, llm: bool = False):
        """Kalit/balans/ruxsat xatosi (401/402/403) yoki model bloki — tuzalmaguncha sog'lom emas. LLM'dan kelgan
        bo'lsa faqat haqiqiy (1 tokenli) LLM so'rovi tuzaldi deydi: /v1/models bepul, u balans bo'lmasa ham ishlaydi."""
        if isinstance(e, AishaError) and (e.status in (401, 402, 403) or e.code in self.FATAL_CODES):
            if not self.fatal:
                print(f"  ⛔ [VoiceLab] {e}", flush=True)
            self.fatal = str(e)
            self.fatal_llm = self.fatal_llm or llm

    async def probe_llm(self) -> bool:
        """1 tokenli haqiqiy LLM so'rovi (oqimsiz — oxirigacha o'qiladi): kalit, ruxsat, balans va model ishlaydimi.
        Muvaffaqiyat — barcha xato belgilari tozalanadi."""
        self.last_probe_at = time.monotonic()
        await self.start()
        chat = self.probe_chat
        try:
            for _ in range(2):
                model = chat.model if chat is not None else self.probe_model
                body = {"model": model, "messages": [{"role": "user", "content": "ok"}], "max_tokens": 1,
                        "stream": False}
                r = await self.http.post(self.base_url + "/v1/chat/completions", json=body,
                                         headers=self.headers({"Idempotency-Key": uuid.uuid4().hex}),
                                         timeout=AISHA_LLM_HTTP_READ_SECS)
                self.touch()
                if r.status_code == 200:
                    break
                err = _error_from_body("LLM", r.status_code, r.content, r.headers)
                # Tanlangan model bloklangan (hold) — zaxira model bilan tekshiriladi: Comet ishlasa servis sog'lom
                if chat is not None and model == chat.primary_model and chat._maybe_degrade(err, model) \
                        and chat.model != model:
                    continue
                self.mark_error(err, llm=True)
                return False
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self.fail_streak += 1
            self.ok_streak = 0
            t = time.monotonic()
            if t - self._probe_log_at >= 60:
                self._probe_log_at = t
                print(f"  [VoiceLab] LLM tekshiruvi: {type(e).__name__}: {redact(str(e))[:120]}", flush=True)
            return False
        was = self.healthy
        self.fatal, self.fatal_llm = "", False
        self._mark_ok(strong=True, was=was)
        return True

    async def get_json(self, path: str, timeout: float = 10.0) -> dict:
        await self.start()
        r = await self.http.get(self.base_url + path, headers=self.headers(), timeout=timeout)
        self.touch()
        if r.status_code != 200:
            raise _error_from_body("VoiceLab", r.status_code, r.content, r.headers)
        return r.json()

    async def ping(self) -> float | None:
        """Yengil, bepul so'rov (GET /v1/models) — ulanish iliq turadi. Qaytaradi: ms yoki None."""
        if self._ping_inflight or not self.enabled:
            return None
        self._ping_inflight = True
        self.last_ping_at = time.monotonic()
        t0 = now()
        try:
            await self.get_json("/v1/models", timeout=8)
            self.last_ping_ms = (now() - t0) * 1000
            was = self.healthy
            if not self.fatal_llm:
                self.fatal = ""                 # kalit/ruxsat xatosi: shu kalit bilan ro'yxat ochildi — tuzalgan
            self._mark_ok(was=was)
            return self.last_ping_ms
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001
            self.fail_streak += 1
            self.ok_streak = 0                  # tiklanish ketma-ketligi uzildi
            self.mark_error(e)
            if self.fail_streak in (1, 3, 10, 100):
                print(f"  [VoiceLab] tekshiruv xatosi ({self.fail_streak}): {redact(str(e))[:160]}", flush=True)
            # /v1/models (ro'yxat) ishlamasligi LLM ishlamayapti degani emas (2026-10-12: /v1/models 504, LLM javob
            # berdi): port yopilishidan oldin haqiqiy 1 tokenli so'rov bilan tasdiqlanadi — o'tsa hisob nolga tushadi
            if self.fail_streak >= 2 and not self.fatal and await self.probe_llm():
                print("  [VoiceLab] ro'yxat javob bermadi, lekin LLM ishlayapti — port ochiq qoladi", flush=True)
            return None
        finally:
            self._ping_inflight = False

    def poke(self, idle_secs: float = 8.0):
        """Mijoz gapira boshladi: ulanish sovigan bo'lsa fonda isitamiz (javobni kutdirmaydi)."""
        if time.monotonic() - self.last_use >= idle_secs and not self._ping_inflight and self.enabled:
            try:
                asyncio.get_running_loop().create_task(self.ping())
            except RuntimeError:
                pass

    async def _keepalive_loop(self):
        while True:
            await asyncio.sleep(2.0)
            t = time.monotonic()
            if self.fatal_llm:
                if t - self.last_probe_at >= 60:      # LLM rad etgan — minutiga bir marta haqiqiy so'rov bilan
                    await self.probe_llm()
            elif ((AISHA_KEEPALIVE_SECS > 0 and t - self.last_use >= AISHA_KEEPALIVE_SECS)
                  or (not self.healthy and t - self.last_ping_at >= 5)):
                await self.ping()

    async def ws_connect(self, path: str, service: str) -> aiohttp.ClientWebSocketResponse:
        """Realtime WebSocket: server-tomon `xvl-api-key` sarlavhasi (hujjat bo'yicha), rad etilsa — qisqa ticket."""
        await self.start()
        if self.ws_auth == "header":
            try:
                ws = await _bounded(self.ws.ws_connect(self.ws_base + path, headers={"xvl-api-key": self.api_key},
                                                       heartbeat=15, max_msg_size=WS_MAX_MSG, autoping=True),
                                    f"VoiceLab {service}")
                self.touch()
                return ws
            except AishaError as e:
                if e.code != WS_HANDSHAKE or e.status not in (400, 401, 403):
                    raise
                print(f"  [VoiceLab] xvl-api-key qabul qilinmadi ({e.status}) — ticket bilan ulanadi", flush=True)
                self.ws_auth = "ticket"
        r = await self.http.post(self.base_url + "/v1/ticket", headers=self.headers(),
                                 json={"transport": "websocket", "service": service}, timeout=8)
        if r.status_code not in (200, 201):
            raise _error_from_body(f"VoiceLab {service} ticket", r.status_code, r.content, r.headers)
        t = r.json()
        url = t.get("websocket_url") or (self.ws_base + path)
        sep = "&" if "?" in url else "?"
        from urllib.parse import quote
        ws = await _bounded(self.ws.ws_connect(f"{url}{sep}ticket={quote(t['ticket'], safe='')}", heartbeat=15,
                                               max_msg_size=WS_MAX_MSG), f"VoiceLab {service}")
        self.touch()
        return ws


WS_HANDSHAKE = "ws_handshake"      # WebSocket ulanmadi (server upgrade'ni rad etdi) — kalit/balans xatosi emas


async def _bounded(coro, service: str):
    """WebSocket ulanishi (TCP + TLS + upgrade) — vaqt chegarasi bilan: server osilib qolsa qo'ng'iroq kutib qolmasin.
    aiohttp xatolari AishaError'ga aylanadi: ularning matnida URL (Space: ?token=KALIT) bor — tashqariga chiqmasin."""
    try:
        return await asyncio.wait_for(coro, AISHA_WS_CONNECT_SECS)
    except asyncio.TimeoutError as e:
        raise AishaError(service, f"WebSocket {AISHA_WS_CONNECT_SECS:.0f} s ichida ulanmadi") from e
    except aiohttp.WSServerHandshakeError as e:
        raise AishaError(service, f"WebSocket ulanmadi: {e.message}", code=WS_HANDSHAKE, status=e.status) from None
    except aiohttp.ClientError as e:
        raise AishaError(service, f"WebSocket ulanmadi: {type(e).__name__}: {e}") from None


async def _ws_json(ws: aiohttp.ClientWebSocketResponse, timeout: float) -> dict:
    msg = await asyncio.wait_for(ws.receive(), timeout)
    if msg.type == aiohttp.WSMsgType.TEXT:
        try:
            obj = json.loads(msg.data)
        except ValueError as e:
            raise AishaError("WebSocket", f"noto'g'ri JSON: {msg.data[:80]}") from e
        return obj if isinstance(obj, dict) else {"event": "?", "data": obj}
    if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSING, aiohttp.WSMsgType.CLOSED,
                    aiohttp.WSMsgType.ERROR):
        raise AishaError("WebSocket", f"ulanish yopildi ({ws.close_code})")
    raise AishaError("WebSocket", "JSON o'rniga audio keldi")


# ══ LLM: VoiceLab /v1/chat/completions (SSE) ═══════════════════════════════════════════════════════════════════
def openai_tools(gemini_tools: list) -> list[dict]:
    """tools.TOOLS (Gemini function_declarations) -> OpenAI uslubi [{"type": "function", "function": {...}}]."""
    out = []
    for group in gemini_tools or []:
        for fd in group.get("function_declarations", []):
            fn = {"name": fd["name"], "description": fd.get("description", "")}
            fn["parameters"] = fd.get("parameters") or {"type": "object", "properties": {}}
            out.append({"type": "function", "function": fn})
    return out


async def sse_events(chunks: AsyncIterator[str]) -> AsyncIterator[str]:
    """SSE: hodisalar bo'sh qator bilan ajraladi; bitta o'qish bir nechta hodisani yoki yarim hodisani berishi mumkin.
    Har hodisaning `data:` qatorlari (birlashtirilgan) qaytariladi."""
    buf = ""
    async for chunk in chunks:
        buf += chunk.replace("\r\n", "\n").replace("\r", "\n")
        while "\n\n" in buf:
            block, buf = buf.split("\n\n", 1)
            data = [line[5:].lstrip(" ") if line.startswith("data:") else None for line in block.split("\n")]
            data = [d for d in data if d is not None]
            if data:
                yield "\n".join(data)
    tail = buf.strip()
    if tail:
        data = [line[5:].lstrip(" ") for line in tail.split("\n") if line.startswith("data:")]
        if data:
            yield "\n".join(data)


@dataclass
class ChatStats:
    requests: int = 0
    drained: int = 0
    aborted: int = 0
    errors: int = 0
    waits: int = 0                 # bo'sh joy (concurrency) kutilgan so'rovlar
    empty: int = 0                 # bo'sh javob (matn ham, tool ham yo'q — masalan, fikrlash butun limitni yedi)
    degraded: int = 0              # tanlangan model ishlamay zaxira modelga o'tilgan marta
    prompt_tok: int = 0
    cached_tok: int = 0            # prefiks keshidan (birinchi so'zni tezlatadi; narx o'zgarmaydi)
    ttft_ms: collections.deque = field(default_factory=lambda: collections.deque(maxlen=200))
    gateway_retries: int = 0       # VoiceLab 502/503/504 dan keyin qayta urinishlar
    reasoning_tok: collections.deque = field(default_factory=lambda: collections.deque(maxlen=200))


# Fikrlash boshqaruvi — so'rovda ko'pi bilan bittasi (VoiceLab hujjati). Comet'da thinking:false fikrlashni o'chiradi;
# Orbit/Halo'da faqat "low" ga tushiradi, effort none/minimal esa "model qo'llasa" qabul qilinadi (aks holda 422).
# Fikrlash tokenlari birinchi so'zdan OLDIN ishlab chiqiladi va max_tokens dan yeydi — telefon uchun eng kami kerak
REASONING_VARIANTS = {
    "thinking:false": {"thinking": False},
    "effort:none": {"reasoning_effort": "none"},
    "effort:minimal": {"reasoning_effort": "minimal"},
    "reasoning:off": {"reasoning": {"enabled": False}},
    "effort:low": {"reasoning_effort": "low"},
    "thinking:true": {"thinking": True},
    "none": {},                    # hech narsa yuborilmaydi — model standarti (Orbit/Halo'da eng sekin)
}


def default_reasoning() -> str:
    if AISHA_LLM_REASONING in REASONING_VARIANTS:
        return AISHA_LLM_REASONING
    if AISHA_LLM_REASONING:
        print(f"  [LLM] AISHA_LLM_REASONING='{AISHA_LLM_REASONING}' noma'lum — thinking:false "
              f"(bor: {', '.join(REASONING_VARIANTS)})", flush=True)
        return "thinking:false"
    return {0: "thinking:false", 1: "thinking:true"}.get(AISHA_LLM_THINKING, "none")


def next_reasoning(model: str, current: str) -> str:
    """422 (model bu fikrlash sozlamasini qabul qilmadi) — keyingi pog'ona; "" — boshqa yo'q. Jimgina model standartiga
    (eng sekin) tushib qolmaydi: thinking:false hamma modelda qabul qilinadi (hujjat), u ham rad etilsa — effort:low."""
    if current in ("effort:none", "effort:minimal", "reasoning:off"):
        return "thinking:false"
    if current == "thinking:false":
        return "none" if "comet" in model else "effort:low"
    if current in ("effort:low", "thinking:true"):
        return "none"
    return ""


def _reasoning_tokens(usage) -> int:
    return int(((usage or {}).get("completion_tokens_details") or {}).get("reasoning_tokens") or 0)


def _cached_tokens(usage) -> int:
    return int(((usage or {}).get("prompt_tokens_details") or {}).get("cached_tokens") or 0)


class _Slots:
    """VoiceLab chegarasi: hisobga bir vaqtda N generatsiya. Tasdiqlangan javob ustun: oldindan (spekulyativ) so'rov
    oxirgi bo'sh joyni olmaydi — u tasdiqlangan javob uchun qoladi; joy bo'lmasa oldindan so'rov tasdiqlanishini
    (yoki joy bo'shashini) kutadi. Aks holda tashlab yuborilgan (fonda o'qilayotgan) javoblar haqiqiy javobni to'sardi."""

    def __init__(self, n: int):
        self.n = max(1, n)
        self.used = 0
        self._changed: asyncio.Event | None = None

    def can(self, committed: bool) -> bool:
        return self.used < self.n - (0 if committed else 1)

    async def acquire(self, commit_event: "asyncio.Event | None", state: dict) -> bool:
        """True — joy olindi; False — kutayotganda kerak bo'lmay qoldi (state["abandoned"])."""
        while True:
            if state["abandoned"]:
                return False
            committed = commit_event is None or commit_event.is_set()
            if self.can(committed):
                self.used += 1
                return True
            if self._changed is None:
                self._changed = asyncio.Event()
            waits = [asyncio.ensure_future(self._changed.wait())]
            if not committed:
                waits.append(asyncio.ensure_future(commit_event.wait()))
            try:
                await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for w in waits:
                    w.cancel()

    def release(self):
        self.used -= 1
        ev, self._changed = self._changed, None
        if ev is not None:
            ev.set()


class VoiceLabChat:
    """LLM so'rovlari. Bitta jarayonga bitta (hamma qo'ng'iroqlar uchun umumiy navbat — VoiceLab chegarasi hisobga).

    Model qo'riqchisi: tanlangan model (masalan aisha-halo) jonli ishda sekinlashsa (oxirgi 8 javob birinchi so'zi
    medianasi > 1,5 × AISHA_LLM_TTFT_MAX_MS), ketma-ket 2 marta bo'sh javob bersa yoki VoiceLab uni bloklasa (503 hold,
    usage_pending) — 15 daqiqaga AISHA_LLM_MODEL_FALLBACK (aisha-comet) ga o'tiladi, keyin asosiysi qayta sinaladi.
    Qo'shimcha pullik so'rov yo'q — haqiqiy qo'ng'iroqlar o'lchanadi."""

    _END = object()
    DEGRADE_SECS = 900.0

    def __init__(self, vl: VoiceLab, model: str = AISHA_LLM_MODEL, concurrency: int = AISHA_LLM_CONCURRENCY,
                 on_cancel: str = AISHA_LLM_ON_CANCEL, reasoning: str | None = None, live: bool = True,
                 fallback_model: str | None = AISHA_LLM_MODEL_FALLBACK):
        self.vl = vl
        self.primary_model = model
        self.primary_reasoning = reasoning or default_reasoning()
        self.fallback_model = fallback_model if fallback_model and fallback_model != model else ""
        self.fallback_reasoning = "thinking:false"
        self.on_cancel = on_cancel
        self.concurrency = max(1, concurrency)
        self.slots = _Slots(self.concurrency)
        self.no_temperature: set[str] = set()           # temperature'ni rad etgan modellar (422)
        self.idle_timeout: float | None = None         # mijoz kutadigan muddat; None — AISHA_LLM_TIMEOUT_SECS
        self.stats = ChatStats()
        self._background: set[asyncio.Task] = set()
        self._inflight: set[asyncio.Task] = set()      # hamma so'rovlar (to'xtatishda oxirigacha kutiladi)
        self.closing = False
        self._degraded_until = 0.0
        self._empty_streak = 0
        self._recent_ttft: collections.deque = collections.deque(maxlen=8)
        if live:                                        # tekshiruv/o'lchov uchun yaratilganlari jonli modelni almashtirmasin
            vl.probe_model = model
            vl.probe_chat = self

    # ── faol model (asosiy yoki vaqtincha zaxira) ──
    @property
    def degraded(self) -> bool:
        return bool(self.fallback_model) and time.monotonic() < self._degraded_until

    @property
    def model(self) -> str:
        return self.fallback_model if self.degraded else self.primary_model

    @model.setter
    def model(self, value: str):
        self.primary_model = value

    @property
    def reasoning(self) -> str:
        return self.fallback_reasoning if self.degraded else self.primary_reasoning

    @reasoning.setter
    def reasoning(self, value: str):
        if self.degraded:
            self.fallback_reasoning = value
        else:
            self.primary_reasoning = value

    @property
    def label(self) -> str:
        return f"{self.model} ({self.reasoning})" + (f" — zaxira, asosiysi {self.primary_model}" if self.degraded else "")

    def _degrade(self, why: str):
        self._degraded_until = time.monotonic() + self.DEGRADE_SECS
        self._recent_ttft.clear()
        self._empty_streak = 0
        self.stats.degraded += 1
        print(f"  ⚠ [LLM] {self.primary_model}: {why} — {self.DEGRADE_SECS / 60:.0f} daqiqaga {self.fallback_model} ga "
              f"o'tildi (qo'ng'iroqlar davom etadi)", flush=True)

    # Asosiy model qabul qilmagan (yuborilmagan — "not dispatched") so'rov: zaxira modelga darhol qayta yuborish xavfsiz
    MODEL_HOLD_CODES = ("llm_model_temporarily_unavailable", "llm_usage_pending", "llm_request_unsupported")

    def _maybe_degrade(self, e: Exception, used: str | None = None) -> bool:
        """True — xato tanlangan (asosiy) modelning o'ziniki: zaxira modelga o'tildi yoki allaqachon o'tilgan — servis
        sog'lom qoladi. used — so'rov aslida qaysi modelga ketgan (parallel so'rovlar: biri o'tkazgandan keyin ikkinchisining
        xatosi ham asosiy modelniki). Zaxira modelning o'z xatosi — False (port sog'lig'i hal qiladi)."""
        if not self.fallback_model or not isinstance(e, AishaError) or (used or self.primary_model) != self.primary_model:
            return False
        if e.code in self.MODEL_HOLD_CODES:
            if not self.degraded:
                self._degrade(f"{e.code} ({redact(str(e))[:100]})")
            return True
        if e.code == "empty_reply":
            if not self.degraded:
                self._empty_streak += 1
                if self._empty_streak >= 2:
                    self._degrade("ketma-ket 2 marta bo'sh javob (fikrlash limitni yeydi)")
            return True
        return False

    def _set_reasoning(self, model: str, old: str, new: str) -> bool:
        """422 dan keyin: shu MODEL uchun fikrlash pog'onasi (faqat hali o'zgarmagan bo'lsa — parallel so'rov allaqachon
        o'tkazgan bo'lsa qayta tushirilmaydi). Qaysi model — so'rov yuborilgan model (zaxira holati o'zgargan bo'lsa ham)."""
        slot = "primary_reasoning" if model == self.primary_model else "fallback_reasoning"
        if getattr(self, slot) != old:
            return False
        setattr(self, slot, new)
        print(f"  [LLM] {model}: fikrlash sozlamasi '{old}' qabul qilinmadi — '{new}'", flush=True)
        return True

    def _note_ttft(self, ms: float):
        self.stats.ttft_ms.append(ms)
        self._empty_streak = 0
        if not self.fallback_model or self.degraded:
            return
        self._recent_ttft.append(ms)
        if len(self._recent_ttft) == self._recent_ttft.maxlen:
            med = sorted(self._recent_ttft)[len(self._recent_ttft) // 2]
            if med > 1.5 * AISHA_LLM_TTFT_MAX_MS:
                self._degrade(f"sekin: oxirgi {len(self._recent_ttft)} javob birinchi so'zi medianasi {med:.0f} ms")

    def body(self, messages: list[dict], tools: list | None, max_tokens: int, temperature: float | None,
             model: str | None = None, reasoning: str | None = None) -> dict:
        model = model or self.model
        b = {"model": model, "messages": messages, "stream": True, "stream_options": {"include_usage": True},
             "max_tokens": max(1, min(4096, int(max_tokens)))}
        if temperature is not None and model not in self.no_temperature:
            b["temperature"] = temperature
        if tools:
            b["tools"] = tools
            b["tool_choice"] = "auto"
        b.update(REASONING_VARIANTS.get(reasoning or self.reasoning, {}))
        return b
    async def stream(self, messages: list[dict], tools: list | None = None, max_tokens: int = AISHA_LLM_MAX_TOKENS,
                     temperature: float | None = AISHA_LLM_TEMPERATURE,
                     commit_event: "asyncio.Event | None" = None) -> AsyncIterator[dict]:
        """Hodisalar: {"type": "text", "text"} ... {"type": "tool_calls", "calls": [...]}, {"type": "done", ...}.
        commit_event — oldindan boshlangan javob tasdiqlanganmi (None — tasdiqlangan): joy kam bo'lsa kutadi.
        Iste'molchi to'xtasa (bekor qilinsa) — on_cancel=drain: so'rov oxirigacha fonda o'qiladi, natija tashlanadi.
        AISHA_LLM_TIMEOUT_SECS ichida hech narsa kelmasa — AishaError (dvigatel uzr aytadi), so'rov fonda tugaydi."""
        q: asyncio.Queue = asyncio.Queue()
        state = {"abandoned": False, "sent": False}
        task = asyncio.create_task(self._run(messages, tools, max_tokens, temperature, q, state, commit_event))
        self._inflight.add(task)
        task.add_done_callback(self._inflight.discard)
        finished = False
        try:
            while True:
                limit = self.idle_timeout or AISHA_LLM_TIMEOUT_SECS
                try:
                    ev = await asyncio.wait_for(q.get(), limit)
                except asyncio.TimeoutError:
                    if commit_event is not None and not commit_event.is_set() and not state["sent"]:
                        continue                        # tasdiqlanmagan va hali navbatda — bu kechikish emas
                    raise AishaError("LLM", f"{limit:.0f} s ichida javob kelmadi", code="timeout")
                if ev is self._END:
                    finished = True
                    return
                if isinstance(ev, BaseException):
                    finished = True
                    raise ev
                yield ev
        finally:
            if not finished and not task.done():
                state["abandoned"] = True              # hali yuborilmagan bo'lsa — umuman yuborilmaydi
                if self.on_cancel == "abort" or not state["sent"]:
                    self.stats.aborted += 1
                    task.cancel()
                else:
                    self.stats.drained += 1          # fonda oxirigacha o'qiladi, javob hech kimga bormaydi
                self._background.add(task)
                task.add_done_callback(self._background.discard)

    async def _run(self, messages, tools, max_tokens, temperature, q: asyncio.Queue, state: dict, commit_event=None):
        acquired = False
        try:
            if self.closing:
                raise AishaError("LLM", "servis to'xtayapti — yangi so'rov yuborilmaydi")
            if not self.slots.can(commit_event is None or commit_event.is_set()):
                self.stats.waits += 1
            acquired = await self.slots.acquire(commit_event, state)
            if not acquired or state["abandoned"]:
                return                                  # navbatda kutayotganda kerak bo'lmay qoldi
            await self._request(messages, tools, max_tokens, temperature, q, state)
        except asyncio.CancelledError:
            q.put_nowait(AishaError("LLM", "so'rov bekor qilindi"))
            raise
        except Exception as e:  # noqa: BLE001 — iste'molchiga yetkaziladi
            self.stats.errors += 1
            if not self._maybe_degrade(e, state.get("model")):
                self.vl.mark_error(e, llm=True)
            q.put_nowait(e if isinstance(e, AishaError) else AishaError("LLM", f"{type(e).__name__}: {redact(str(e))[:160]}"))
        finally:
            if acquired:
                self.slots.release()
            q.put_nowait(self._END)

    # VoiceLab gateway (nginx) xatolari — 2026-10-12 serverda ko'p bo'ldi: qisqa pauzadan keyin o'sha kalit bilan qayta
    GATEWAY_STATUS = (502, 503, 504)

    async def _request(self, messages, tools, max_tokens, temperature, q: asyncio.Queue, state: dict):
        import httpx

        await self.vl.start()
        url = self.vl.base_url + "/v1/chat/completions"
        t0 = now()
        # Idempotency-Key (VoiceLab hujjati): transport qayta urinishida — o'sha kalit va o'sha body (ikkinchi generatsiya
        # va to'lov bo'lmaydi); body o'zgarsa (model, fikrlash, temperature) — yangi kalit. 409 request_already_submitted —
        # oldingi urinish serverga yetgan-u, javobi kelmagan (saqlanmaydi): yangi kalit bilan yangi generatsiya
        key, last_sig, gateway, transport = uuid.uuid4().hex, None, 0, 0
        for attempt in range(8):
            # Har urinishda joriy holatdan: zaxira modelga o'tilgan bo'lsa — o'sha; 422 dan keyin — yangi pog'ona
            sent_model, sent_reasoning = self.model, self.reasoning
            body = self.body(messages, tools, max_tokens, temperature, sent_model, sent_reasoning)
            sig = (sent_model, sent_reasoning, "temperature" in body)
            if last_sig is not None and sig != last_sig:
                key = uuid.uuid4().hex
            last_sig = sig
            state["model"] = sent_model
            payload = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode()
            headers = self.vl.headers({"Content-Type": "application/json", "Accept": "text/event-stream",
                                       "Idempotency-Key": key})
            # O'qish muddati uzun (VoiceLab: 120 s): qisqa muddat so'rovni yuborilgandan keyin uzib, "usage_pending"
            # qoldirardi. Mijoz kutadigan muddat iste'molchida (stream: AISHA_LLM_TIMEOUT_SECS)
            timeout = httpx.Timeout(AISHA_LLM_HTTP_READ_SECS, connect=8.0, write=10.0, pool=8.0)
            if state["abandoned"]:
                return
            self.stats.requests += 1
            self.vl.touch()
            state["sent"] = True
            got_response = False
            try:
                async with self.vl.http.stream("POST", url, content=payload, headers=headers, timeout=timeout) as r:
                    got_response = True
                    if r.status_code != 200:
                        err = _error_from_body("LLM", r.status_code, await r.aread(), r.headers)
                        blob = f"{err.message} {err.code}"
                        # 422 — model shu sozlamani qabul qilmadi (tasdiqlashda rad etilgan so'rov hisobga yozilmaydi):
                        # temperature — shu modelga yuborilmaydi; fikrlash — keyingi pog'ona (jimgina eng sekin
                        # standartga emas). Hammasi YUBORILGAN so'rov bo'yicha (parallel so'rovlar bir-birini buzmasin)
                        if r.status_code == 422 and attempt < 6:
                            if "temperature" in body and re.search(r"temperature", blob, re.I):
                                if sent_model not in self.no_temperature:
                                    print(f"  [LLM] {sent_model} 'temperature' ni qabul qilmadi — usiz", flush=True)
                                    self.no_temperature.add(sent_model)
                                continue
                            if re.search(r"think|reason|effort", blob, re.I):
                                nxt = next_reasoning(sent_model, sent_reasoning)
                                if nxt:
                                    self._set_reasoning(sent_model, sent_reasoning, nxt)
                                    continue
                        # Asosiy model bloklangan (503 hold, usage_pending) yoki sozlamani umuman qabul qilmaydi: so'rov
                        # qabul qilinmagan — zaxira modelga darhol qayta yuboriladi (mijoz uzr eshitmaydi)
                        if (sent_model == self.primary_model and self.fallback_model and attempt < 6
                                and err.code in self.MODEL_HOLD_CODES):
                            if not self.degraded:
                                self._degrade(f"{err.code} ({redact(err.message)[:100]})")
                            continue
                        if r.status_code == 409 and err.code == "request_already_submitted" and attempt < 6:
                            key = uuid.uuid4().hex
                            continue
                        if (err.status in self.GATEWAY_STATUS and err.code not in self.MODEL_HOLD_CODES
                                and gateway < 2 and attempt < 6):
                            gateway += 1
                            self.stats.gateway_retries += 1
                            print(f"  [LLM] VoiceLab {err.status} ({err.message[:60]}) — {gateway}-marta qayta "
                                  f"(o'sha kalit bilan)", flush=True)
                            await asyncio.sleep(0.3 * gateway)
                            continue
                        if err.status == 429 and err.retryable and attempt < 4 and (err.retry_after or 0) <= 2:
                            await asyncio.sleep(err.retry_after or 0.4)       # hali qabul qilinmagan
                            continue
                        raise err
                    await self._read(r, q, t0)
                    return
            except httpx.TransportError as e:
                # Javob kelmasdan ulanish uzildi (ulanmadi, server yopdi): o'sha kalit bilan bir marta qayta. Javob
                # kelgandan keyingi uzilish (oqim o'rtasida) — bu yerda qayta yuborilmaydi (allaqachon aytilgan bo'lishi
                # mumkin): "to'liq emas" deb belgilanadi, AishaLLM javobni aytilgan joyidan davom ettiradi
                if got_response:
                    raise AishaError("LLM", f"oqim o'rtasida uzildi ({type(e).__name__})",
                                     code="llm_request_incomplete") from e
                if transport >= 1 or state["abandoned"]:
                    raise
                transport += 1
                await asyncio.sleep(0.3)

    async def _read(self, r, q: asyncio.Queue, t0: float):
        calls: dict[int, dict] = {}
        finish, usage, first, done = None, None, True, False
        rid = r.headers.get("X-LLM-Request-ID", "")
        async for data in sse_events(r.aiter_text()):
            if data.strip() == "[DONE]":
                done = True
                break
            try:
                obj = json.loads(data)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("error"):
                err = obj["error"] if isinstance(obj["error"], dict) else {"message": str(obj["error"])}
                raise AishaError("LLM", str(err.get("message") or "oqim xatosi"), code=str(err.get("code") or ""))
            for ch in obj.get("choices") or []:
                delta = ch.get("delta") or {}
                text = delta.get("content")            # delta.reasoning_content (yashirin fikrlash) aytilmaydi
                if text:
                    if first:
                        first = False
                        self._note_ttft((now() - t0) * 1000)
                    q.put_nowait({"type": "text", "text": text})
                for tc in delta.get("tool_calls") or []:
                    slot = calls.setdefault(int(tc.get("index", len(calls))), {"id": "", "name": "", "arguments": ""})
                    slot["id"] = tc.get("id") or slot["id"]
                    fn = tc.get("function") or {}
                    slot["name"] += fn.get("name") or ""
                    slot["arguments"] += fn.get("arguments") or ""
                if ch.get("finish_reason"):
                    finish = ch["finish_reason"]
            if obj.get("usage"):
                usage = obj["usage"]
        if not done:
            raise AishaError("LLM", "oqim [DONE] siz tugadi (to'liq emas)", code="llm_request_incomplete")
        reasoning = _reasoning_tokens(usage)
        if usage:
            self.stats.reasoning_tok.append(reasoning)
            self.stats.prompt_tok += int(usage.get("prompt_tokens") or 0)
            self.stats.cached_tok += _cached_tokens(usage)
        if first and not calls:
            # Matn ham, tool ham yo'q (masalan fikrlash max_tokens ni yeb qo'ydi): jim qolmaslik uchun xato — dvigatel
            # "Kechirasiz..." deydi. Oqim oxirigacha o'qilgan ([DONE]) — usage_pending xavfi yo'q
            self.stats.empty += 1
            raise AishaError("LLM", f"bo'sh javob ({self.model}, finish={finish}, fikrlash {reasoning} token)",
                             code="empty_reply")
        if calls:
            ordered = [calls[i] for i in sorted(calls)]
            for i, c in enumerate(ordered):
                c["id"] = c["id"] or f"call_{uuid.uuid4().hex[:12]}_{i}"
            q.put_nowait({"type": "tool_calls", "calls": ordered, "finish_reason": finish})
        q.put_nowait({"type": "done", "finish_reason": finish, "usage": usage, "request_id": rid,
                      "ms": (now() - t0) * 1000, "model": self.model, "reasoning_tokens": reasoning})

    async def drain_all(self, timeout: float = 15.0):
        """Jarayon tugashidan oldin: yangi so'rov yuborilmaydi, yuborilganlarining HAMMASI (fondagi ham, hali javob
        berayotgani ham) oxirigacha o'qiladi — uzilgan so'rov VoiceLab'da "usage_pending" bo'lib qoladi."""
        self.closing = True
        deadline = time.monotonic() + timeout
        while True:
            pending = [t for t in (self._background | self._inflight) if not t.done()]
            left = deadline - time.monotonic()
            if not pending or left <= 0:
                if pending:
                    print(f"  [LLM] {len(pending)} ta so'rov {timeout:.0f} s ichida tugamadi", flush=True)
                return
            await asyncio.wait(pending, timeout=left)


# ══ STT ═════════════════════════════════════════════════════════════════════════════════════════════════════════
class VoiceLabSTTConn:
    """Bitta realtime STT WebSocket: ketma-ket gaplar — start → audio (PCM16 16 kHz) → commit → final."""

    def __init__(self, vl: VoiceLab):
        self.vl = vl
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.rate = INPUT_RATE
        self.busy = False
        self.created = 0.0
        self._final: asyncio.Future | None = None
        self._reader: asyncio.Task | None = None

    @property
    def closed(self) -> bool:
        return self.ws is None or self.ws.closed or (self._reader is not None and self._reader.done())

    async def connect(self):
        try:
            self.ws = await self.vl.ws_connect("/v1/stt/stream", "stt")
        except (AishaError, asyncio.TimeoutError) as e:
            self.vl.stt_result(e)               # ulanmadi — STT xatosi (ulanish muvaffaqiyati hisobni nolga tushirmaydi)
            raise
        self.created = time.monotonic()
        try:
            ready = await _ws_json(self.ws, AISHA_WS_CONNECT_SECS)
            if ready.get("event") == "error":
                raise _event_error("STT", ready, "ulanish xatosi")
            if ready.get("event") != "ready":
                raise AishaError("STT", f"'ready' kutilgandi: {str(ready)[:80]}")
            self.rate = int(ready.get("sample_rate") or INPUT_RATE)
            if self.rate != INPUT_RATE or str(ready.get("audio_format", "pcm_s16le")) != "pcm_s16le":
                raise AishaError("STT", f"kutilmagan audio format: {ready}")
        except BaseException as e:                  # bekor qilinsa ham (go'shak) — ulanish ochiq qolmasin
            await self.close()
            if isinstance(e, (AishaError, asyncio.TimeoutError)):
                self.vl.stt_result(e)
            raise
        self._reader = asyncio.create_task(self._read())
        return self

    async def _read(self):
        try:
            async for msg in self.ws:
                if msg.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    ev = json.loads(msg.data)
                except ValueError:
                    continue
                fut = self._final
                if fut is None or fut.done():
                    continue
                kind = ev.get("event")
                if kind == "final":
                    fut.set_result(str(ev.get("text") or ""))
                elif kind == "interrupted":
                    fut.set_result("")
                elif kind == "error":
                    code = str(ev.get("code") or "")
                    if code == "no_speech_detected":
                        fut.set_result("")
                    else:
                        fut.set_exception(_event_error("STT", ev))
        finally:
            fut = self._final
            if fut is not None and not fut.done():
                fut.set_exception(AishaError("STT", f"ulanish yopildi ({self.ws.close_code if self.ws else '-'})"))

    async def begin(self, language: str):
        self.busy = True
        self._final = asyncio.get_running_loop().create_future()
        self._final.add_done_callback(lambda f: f.exception() if not f.cancelled() else None)   # kuzatilmagan xato yo'q
        await self.ws.send_str(json.dumps({"type": "start", "language": language, "audio_format": "pcm_s16le",
                                           "sample_rate": INPUT_RATE, "channels": 1,
                                           # 2026-10-12 dan VoiceLab false'ni rad etadi ("word_timestamps must be true
                                           # for realtime STT"); so'z vaqtlari kelsa ham matn "text" dan olinadi
                                           "word_timestamps": True}))

    async def send(self, pcm: bytes):
        if pcm:
            await self.ws.send_bytes(pcm)

    async def commit(self, timeout: float = AISHA_STT_TIMEOUT_SECS) -> str:
        """Matn (bo'sh — gap yo'q). Natija vl.stt_result ga yoziladi (ketma-ket 3 xato — vl.stt_down); mijoz tomonidan
        bekor qilish (CancelledError) hisobga olinmaydi."""
        await self.ws.send_str('{"type":"commit"}')
        try:
            text = await asyncio.wait_for(asyncio.shield(self._final), timeout)
        except asyncio.CancelledError:
            raise
        except (AishaError, asyncio.TimeoutError) as e:
            self.vl.stt_result(e)
            raise
        finally:
            self.busy = False
        self.vl.stt_result(None)
        return text

    async def interrupt(self):
        try:
            await self.ws.send_str('{"action":"interrupt"}')
            await asyncio.wait_for(asyncio.shield(self._final), 2)
        except Exception:  # noqa: BLE001
            await self.close()
        finally:
            self.busy = False

    async def close(self):
        if self._reader:
            self._reader.cancel()
        if self.ws is not None and not self.ws.closed:
            try:
                await self.ws.close()
            except Exception:  # noqa: BLE001
                pass


class VoiceLabSTT:
    """Realtime STT (oqim bilan). transcribe() — bitta gap uchun (zaxira yo'li: yangi ulanish)."""

    name = "voicelab"
    streaming = True

    def __init__(self, vl: VoiceLab):
        self.vl = vl

    async def connect(self) -> VoiceLabSTTConn:
        return await VoiceLabSTTConn(self.vl).connect()

    async def transcribe(self, pcm16: bytes, language: str = AISHA_LANGUAGE) -> str:
        """Bitta gap. Natija vl.stt_result ga: ulanish xatosi — connect(), matn/xato — commit() yozadi."""
        if len(pcm16) < STT_MIN_BYTES:
            return ""
        conn = await self.connect()
        try:
            await conn.begin(language)
            for i in range(0, min(len(pcm16), STT_MAX_BYTES), 32000):
                await conn.send(pcm16[i:i + 32000])
            return await conn.commit()
        finally:
            await conn.close()


# ══ TTS ═════════════════════════════════════════════════════════════════════════════════════════════════════════
class _ReadyConn:
    def __init__(self, ws, rate: int):
        self.ws, self.rate, self.created = ws, rate, time.monotonic()


POOL_MAX_AGE = 40.0       # pool'dagi tayyor ulanish shundan eski bo'lsa fonda yangisi bilan almashtiriladi
_RETRYABLE = (AishaError, aiohttp.ClientError, ConnectionError, asyncio.TimeoutError, ValueError, RuntimeError)


class VoiceLabTTS:
    """VoiceLab realtime TTS (wss://api.voicelab.uz/v1/tts/stream): bitta ulanish = bitta matn, javob 24 kHz PCM16
    bo'laklari oqim bilan. Ulanishlar oldindan ochib ('ready' olingan) pool'da turadi — jumla kutmaydi. Pool fonda
    yangilanadi (eski ulanishlar almashtiriladi). Ulanish yaroqsiz chiqsa (ovoz kelmasdan xato) — bir marta yangi
    ulanish bilan qayta uriniladi."""

    name = "voicelab"

    def __init__(self, vl: VoiceLab, voice: str = AISHA_TTS_VOICE, voice_ru: str = AISHA_TTS_VOICE_RU,
                 voice_en: str = AISHA_TTS_VOICE_EN,
                 pool: int = AISHA_TTS_POOL, speed: float = AISHA_TTS_SPEED, strict: bool = AISHA_TTS_VOICE_STRICT):
        self.vl = vl
        self.voice_spec, self.voice_ru_spec, self.voice_en_spec = voice, voice_ru, voice_en
        self.voice, self.voice_ru, self.voice_en = voice, voice_ru, ""
        self.strict = strict
        self.voice_label = ""            # katalogdagi nomi (bannerda: "TTS voicelab (Lola)")
        self._starting: asyncio.Task | None = None
        self.recovered = False           # fonda qayta ishga tushdi — TTS zaxira oynasini kutmay asosiyga qaytadi
        self.closed = False
        self.pool_size = max(0, pool)
        self.speed = min(2.0, max(0.5, speed or 1.0))
        self._pool: collections.deque = collections.deque()
        self._opening = 0
        self._maint: asyncio.Task | None = None
        self.started = False
        self.start_error: Exception | None = None
        # start() xatosidan keyin qayta urinish kutishi: 401/402/403/404 — 5 daqiqa, boshqasi 2, 4, 8 ... 60 s
        self.start_fail_n = 0
        self.start_error_at = 0.0
        self._start_log_at = 0.0
        # Pool to'ldirish xatosi: kutish 2, 4, 8 ... 60 s, xato paytida bittadan ulanish, log minutiga bir marta
        self.fail_n = 0
        self.retry_at = 0.0
        self.fail_at = 0.0
        self._last_log_at = 0.0
        # Ketma-ket ovozsiz qolgan jumlalar (ikkala urinishdan keyin ham 0 bayt) — dead: TTS amalda ishlamayapti
        self.dead_streak = 0
        self.last_dead_at = 0.0
        self.retries = 0
        self.resumed = 0                 # gap o'rtasida uzilib, qolgan qismi yangi ulanish bilan aytilgan
        # Shu jumlalar gap o'rtasidan tiklangan (ikki sintez ulangan) — keshga yozilmasin (vl_call.TTSCache)
        self.spliced: set[str] = set()
        # "ovoz|tezlik" -> VoiceLab shu tezlikda nutqni haqiqatan necha marta sekinlatadi (o'lchangan; salom uchun)
        self.speed_ratio: dict[str, float] = {}
        self._memo_load()

    # Oxirgi aniqlangan ovoz ID'lari (kesh papkasida). VoiceLab ishga tushishda javob bermasa (balans 402, 504) ham kesh
    # kaliti o'sha ID bilan qoladi — qutqaruv gapi va boshqa tayyor jumlalar keshdan topiladi (aks holda kalit
    # "Gulnoza,Lola" bo'lib, butun kesh "yo'q" ko'rinardi)
    MEMO = "voicelab_ovozlar.json"

    def _memo_path(self) -> str:
        return os.path.join(AISHA_CACHE_DIR, self.MEMO)

    def _memo_load(self):
        try:
            with open(self._memo_path(), encoding="utf-8") as f:
                m = json.load(f)
        except (OSError, ValueError):
            return
        if isinstance(m, dict) and isinstance(m.get("speed_ratio"), dict):
            self.speed_ratio = {str(k): float(v) for k, v in m["speed_ratio"].items()
                                if isinstance(v, (int, float)) and 0.3 <= v <= 3}
        if not isinstance(m, dict) or m.get("spec") != self.voice_spec or not str(m.get("id", "")).startswith("voice_"):
            return
        self.voice, self.voice_label = m["id"], str(m.get("label") or m["id"])
        if m.get("ru_spec") == self.voice_ru_spec:
            self.voice_ru = str(m.get("ru_id") or "")
        if m.get("en_spec") == self.voice_en_spec:
            self.voice_en = str(m.get("en_id") or "")

    def _memo_save(self):
        path = self._memo_path()
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = f"{path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"spec": self.voice_spec, "id": self.voice, "label": self.voice_label,
                           "ru_spec": self.voice_ru_spec, "ru_id": self.voice_ru, "en_spec": self.voice_en_spec,
                           "en_id": self.voice_en, "speed_ratio": self.speed_ratio}, f,
                          ensure_ascii=False)
            os.replace(tmp, path)
        except OSError:
            pass

    @property
    def voice_id(self) -> str:
        return self.voice_id_for("")

    def voice_id_for(self, text: str, lang: str = "uz") -> str:
        """Kesh kaliti — faqat shu gapni aytadigan ovoz (ruscha ovoz o'zgarsa o'zbekcha kesh qayta yozilmaydi). Salom
        o'z uslubi bilan (sekinroq, pauzali) — sozlamasi kalitda: o'zgarsa keshdan eskisi emas, yangisi aytiladi.
        lang — suhbat tili (gap tili aniq bo'lmasa shu). Ovoz ishlovi (PcmShaper) versiyasi va sozlamalari ham kalitda."""
        voice = self.voice_for(text_language(text, lang))
        key = f"voicelab|{voice}|{self.speed}|{AISHA_TTS_GAIN_DB}|{tts_audio_key()}"
        style = self.greeting_style(text)
        if not style:
            return key
        return key + f"|salom{style[0]}:{style[1]}:{style[2]}:x{self.stretch_for(style[0]) or '?'}"

    def voice_for(self, lang: str) -> str:
        """Til ovozi: ruscha / inglizcha gap — o'sha tilning ovozi (bo'lmasa asosiy ovoz)."""
        return {"ru": self.voice_ru, "en": self.voice_en}.get(lang) or self.voice

    def stretch_for(self, speed: float) -> float | None:
        """Salomni qo'shimcha lokal cho'zish koeffitsienti: kerakli sekinlashish (1/speed) / VoiceLab bergani (o'lchangan).
        None — hali o'lchanmagan (cho'zilmaydi; o'lchangach kesh kaliti o'zgaradi va salom qaytadan yoziladi)."""
        if speed >= 0.97:
            return 1.0
        r = self.speed_ratio.get(f"{self.voice}|{speed}")
        if r is None:
            return None
        target = 1.0 / speed
        return 1.0 if r >= 0.95 * target else round(min(1.6, target / max(r, 0.5)), 2)

    @staticmethod
    def greeting_style(text: str) -> tuple[float, int, int] | None:
        """Salom gapi (o'zbekcha "Assalomu alaykum, ..."): (tezlik, gaplar orasidagi pauza ms, boshidagi jimlik ms)."""
        if not text.lstrip().lower().startswith("assalomu alaykum"):
            return None
        if AISHA_SALOM_TEZLIK == 1.0 and not AISHA_SALOM_PAUZA_MS and not AISHA_SALOM_BOSH_MS:
            return None
        return AISHA_SALOM_TEZLIK, AISHA_SALOM_PAUZA_MS, AISHA_SALOM_BOSH_MS

    @staticmethod
    def _find(wants: list[str], voices: list[dict]) -> tuple[str, str] | None:
        for want in wants:
            w = want.lower()
            for v in voices:                             # aniq ID yoki nom
                if w in (str(v.get("display_name", "")).lower(), str(v.get("id", "")).lower()):
                    return v["id"], str(v.get("display_name") or v["id"])
            if want.startswith("voice_"):
                continue
            for v in voices:                             # nomi yoki tavsifida ("Lola · Polite, ... female")
                text = " ".join(str(v.get(k) or "") for k in ("display_name", "name", "description",
                                                               "short_description"))
                if w in text.lower():
                    return v["id"], str(v.get("display_name") or v["id"])
        return None

    async def _resolve(self, spec: str, language: str, strict: bool = False,
                       any_language: bool = False) -> tuple[str, str]:
        """Ovoz → (ID, nomi). spec — ID (voice_...) yoki nom, vergul bilan bir nechta ("Gulnoza,Lola"): katalogda birinchi
        topilgani. strict: hech biri topilmasa xato (boshqa ovoz bilan gapirmaslik uchun), aks holda katalogdagi birinchi
        ovoz. ID ham katalog bilan tekshiriladi (katalogda yo'q ID — xato yoki boshqa hisobniki).
        any_language: shu til katalogida topilmasa — butun katalogdan (hamma til). VoiceLab TTS o'zbekcha ovoz bilan
        ruscha/inglizcha matnni ham o'qiydi (2026-10-14 sinaldi: Gulnoza ruscha gapirdi) — VL_TTS_VOICE_RU=Gulnoza."""
        wants = [w.strip() for w in spec.split(",") if w.strip()]
        try:
            data = await self.vl.get_json(f"/v1/voices?language={language}")
        except AishaError as e:
            ids = [w for w in wants if w.startswith("voice_")]
            if ids and e.status == 403:                  # kalitda voices:read yo'q — ID tekshirilmasdan ishlatiladi
                print(f"  [TTS] ovozlar ro'yxati olinmadi ({e.status}) — {ids[0]} tekshirilmasdan", flush=True)
                return ids[0], ids[0]
            raise
        voices = [v for v in data.get("data", []) if isinstance(v, dict) and v.get("id")]
        found = self._find(wants, voices)
        if found:
            return found
        if wants and any_language:
            try:
                data = await self.vl.get_json("/v1/voices")
            except AishaError:
                data = {}
            found = self._find(wants, [v for v in data.get("data", []) if isinstance(v, dict) and v.get("id")])
            if found:
                print(f"  [TTS] '{found[1]}' {language} katalogida yo'q — boshqa til ovozi {language} matnni o'qiydi",
                      flush=True)
                return found
        names = ", ".join(f"{v.get('display_name')}" for v in voices[:12]) or "yo'q"
        ids = [w for w in wants if w.startswith("voice_")]
        if ids and not strict and voices:
            # Aniq ID berilgan (voice_...) va u hech bir katalogda yo'q — boshqa ovoz bilan jimgina gapirmaymiz
            # (nomlar — "Gulnoza,Lola" — avvalgidek katalogdagi birinchi ovozga tushadi)
            try:
                every = await self.vl.get_json("/v1/voices")
                known = {str(v.get("id", "")).lower() for v in every.get("data", []) if isinstance(v, dict)}
            except AishaError:
                known = None                             # tekshirib bo'lmadi — avvalgidek
            if known is not None and not any(i.lower() in known for i in ids):
                raise AishaError("TTS", f"VoiceLab'da '{', '.join(ids)}' ovozi hech bir katalogda yo'q ({language}); "
                                 f"bor: {names}", code="voice_not_found", status=404)
        if wants and (strict or not voices):
            raise AishaError("TTS", f"VoiceLab'da '{', '.join(wants)}' ovozi yo'q ({language}); bor: {names}",
                             code="voice_not_found", status=404)
        if not voices:
            return "", ""
        if wants:
            print(f"  [TTS] VoiceLab'da '{', '.join(wants)}' topilmadi ({language}) — "
                  f"'{voices[0].get('display_name')}' ishlatiladi; bor: {names}", flush=True)
        return voices[0]["id"], str(voices[0].get("display_name") or voices[0]["id"])

    def start_retry_delay(self) -> float:
        """start() xatosidan keyin qancha kutiladi: ruxsat/balans/ovoz (401/402/403/404) — 300 s, boshqasi 2, 4 ... 60 s."""
        if getattr(self.start_error, "status", 0) in (401, 402, 403, 404):
            return 300.0
        return float(min(60, 2 * 2 ** min(max(self.start_fail_n, 1) - 1, 5)))

    @property
    def start_retry_at(self) -> float:
        """Keyingi start() qachon mumkin (time.monotonic); 0 — xato bo'lmagan, darhol."""
        if self.start_error is None or not self.start_error_at:
            return 0.0
        return self.start_error_at + self.start_retry_delay()

    def _start_failed(self, e: Exception, msg: str):
        self.start_error = e
        self.start_fail_n += 1
        self.start_error_at = t = time.monotonic()
        if t - self._start_log_at >= 60:                 # minutiga bir marta (har jumlada emas)
            self._start_log_at = t
            print(f"  [TTS] {msg} — {self.start_retry_delay():.0f} s dan keyin qayta (urinish {self.start_fail_n})",
                  flush=True)

    async def start(self) -> bool:
        if not self.vl.enabled:
            self._start_failed(AishaError("TTS", "VOICELAB_API_KEY yo'q", status=401),
                               "VOICELAB_API_KEY yo'q — VoiceLab TTS ishlamaydi")
            return False
        try:
            self.voice, self.voice_label = await self._resolve(self.voice_spec, "uz", strict=self.strict)
        except Exception as e:  # noqa: BLE001
            self._start_failed(e, f"VoiceLab ovozi tayyor emas: {redact(str(e))[:200]}")
            return False
        if not self.voice:
            self._start_failed(AishaError("TTS", "VoiceLab'da o'zbekcha ovoz yo'q", status=404),
                               "VoiceLab'da o'zbekcha ovoz yo'q")
            return False
        # Ruscha gaplar: berilmagan bo'lsa — o'sha ovoz (ruscha katalogda bo'lsa; persona ovozi o'zgarmasin), bo'lmasa
        # ruscha katalogdagi shu nomli yoki birinchi ovoz. VL_TTS_VOICE_RU aniq berilsa (masalan Gulnoza) — ruscha
        # katalogda bo'lmasa ham butun katalogdan olinadi: o'zbekcha ovoz ruscha matnni o'qiydi
        ru_spec = self.voice_ru_spec or f"{self.voice},{self.voice_label}"
        self.voice_ru = ""
        for _ in range(2):
            try:
                self.voice_ru = (await self._resolve(ru_spec, "ru", any_language=bool(self.voice_ru_spec)))[0]
                break
            except Exception:  # noqa: BLE001
                self.voice_ru = ""
        # Inglizcha gaplar: VL_TTS_VOICE_EN (bo'lmasa inglizcha katalogdagi ayol ovozlari, keyin birinchisi)
        self.voice_en = ""
        for _ in range(2):
            try:
                self.voice_en = (await self._resolve(self.voice_en_spec or "Jane,Maya,Claire Sterling", "en",
                                                     any_language=bool(self.voice_en_spec)))[0]
                break
            except Exception:  # noqa: BLE001
                self.voice_en = ""
        if self.voice.startswith("voice_"):
            self._memo_save()
        # Realtime ulanish haqiqatan ochiladimi (kalitda tts:realtime ruxsati, IP ro'yxati, hisobda realtime yoqilgan) —
        # ochilmasa asosiy emas: TTS zaxiraga o'tadi va keyinroq qayta sinaladi
        try:
            first = await self._open()
        except Exception as e:  # noqa: BLE001
            self._start_failed(e, f"VoiceLab realtime ulanmadi: {redact(str(e))[:200]}")
            return False
        if self.closed:                          # to'xtatish paytida fonda tugagan start — hech narsa tiklanmaydi
            await first.ws.close()
            return False
        self._pool.append(first)
        self.recovered = self.start_error is not None
        self.start_error = None
        self.start_fail_n, self.start_error_at = 0, 0.0
        self.started = True
        self._refill()
        if self._maint is None:
            self._maint = asyncio.create_task(self._maintain())
        # Salom tezligi (bir marta; eslab qolinadi) — salom keshga yozilishidan oldin, to'g'ri sekinlikda yozilsin
        await self.measure_speed()
        return True

    async def close(self):
        self.closed = True
        self.started = False
        if self._starting is not None and not self._starting.done():
            self._starting.cancel()
            await asyncio.gather(self._starting, return_exceptions=True)
        if self._maint:
            self._maint.cancel()
            await asyncio.gather(self._maint, return_exceptions=True)
            self._maint = None
        while self._pool:
            c = self._pool.popleft()
            try:
                await c.ws.close()
            except Exception:  # noqa: BLE001
                pass

    async def _open(self) -> _ReadyConn:
        ws = await self.vl.ws_connect("/v1/tts/stream", "tts")
        try:
            ready = await _ws_json(ws, AISHA_WS_CONNECT_SECS)
            if ready.get("event") != "ready":
                raise _event_error("TTS", ready, f"'ready' kutilgandi: {str(ready)[:80]}")
        except BaseException:
            await ws.close()
            raise
        self._pool_ok()                                  # har qanday muvaffaqiyatli ulanish — kutish bekor
        return _ReadyConn(ws, int(ready.get("sample_rate") or OUTPUT_RATE))

    def _pool_ok(self):
        if self.fail_n:
            print(f"  [TTS] VoiceLab ulanishlari tiklandi ({self.fail_n} xatodan keyin)", flush=True)
        self.fail_n, self.retry_at = 0, 0.0

    def _refill(self):
        if not self.started:
            return
        t = time.monotonic()
        if self.fail_n and self.vl.recovered_at > self.fail_at:
            self.fail_n, self.retry_at = 0, 0.0          # VoiceLab sog'lom holatga qaytdi — darhol to'ldiriladi
        if t < self.retry_at:
            return
        need = self.pool_size - len(self._pool) - self._opening
        if self.fail_n:                                  # xato holatida — bittadan (sinov ulanishi)
            need = min(need, 1 - self._opening)
        for _ in range(max(0, need)):
            self._opening += 1
            asyncio.create_task(self._fill_one())

    async def _fill_one(self):
        try:
            conn = await self._open()
            if self.started:
                self._pool.append(conn)
            else:
                await conn.ws.close()
        except Exception as e:  # noqa: BLE001
            t = time.monotonic()
            self.fail_n += 1
            self.fail_at = t
            delay = min(60, 2 * 2 ** min(self.fail_n - 1, 5))
            self.retry_at = t + delay
            if t - self._last_log_at >= 60:              # minutiga bir marta
                self._last_log_at = t
                print(f"  [TTS] VoiceLab ulanishi ochilmadi ({self.fail_n}-marta): {redact(str(e))[:120]} — "
                      f"{delay:.0f} s dan keyin qayta", flush=True)
        finally:
            self._opening -= 1

    @property
    def dead(self) -> bool:
        """Ketma-ket 3+ jumla ovozsiz qoldi (yaqinda) — TTS amalda ishlamayapti."""
        return self.dead_streak >= 3 and time.monotonic() - self.last_dead_at < AISHA_MEDIA_RETRY_SECS

    def _note_dead(self):
        self.dead_streak += 1
        self.last_dead_at = time.monotonic()

    async def _maintain(self):
        """Har 5 s: yopilgan yoki eski ulanishlar chiqarib tashlanadi, pool to'ldiriladi — jim turgandan keyingi
        birinchi jumla ham tayyor ulanish oladi."""
        while self.started:
            await asyncio.sleep(5)
            t = time.monotonic()
            keep = [c for c in self._pool if not c.ws.closed and t - c.created < POOL_MAX_AGE]
            for c in self._pool:
                if c not in keep:
                    asyncio.create_task(c.ws.close())
            self._pool.clear()
            self._pool.extend(keep)
            self._refill()

    async def _take(self) -> _ReadyConn:
        while self._pool:
            c = self._pool.popleft()
            if not c.ws.closed and time.monotonic() - c.created < POOL_MAX_AGE + 5:
                return c
            asyncio.create_task(c.ws.close())
        return await self._open()

    async def synthesize(self, text: str, lang: str = "uz") -> AsyncIterator[bytes]:
        """Jumla → 24 kHz PCM16 bo'laklari. lang — suhbat tili: gap tili aniq bo'lmasa (raqam, "Ok") shu til ovozi."""
        if not self.started:
            if self.closed:
                raise AishaError("TTS", "VoiceLab TTS to'xtatilgan")
            # Qayta ishga tushirish FONDA (ovozlar ro'yxati + ulanish — bir necha soniya): jonli jumla kutmaydi, uni
            # zaxira TTS aytadi. Xatodan keyin kutish bilan: 401/402/403/404 (ruxsat, balans, ovoz yo'q) — 5 daqiqa,
            # boshqasi 2, 4 ... 60 s (har jumlada qayta start() emas)
            if (self._starting is None or self._starting.done()) and time.monotonic() >= self.start_retry_at:
                self._starting = asyncio.create_task(self.start())
            e = self.start_error
            if isinstance(e, AishaError):
                raise AishaError("TTS", e.message, code=e.code, status=e.status)
            raise AishaError("TTS", f"VoiceLab TTS ishga tushmadi: {redact(str(e))[:120]}" if e
                             else "VoiceLab TTS hali tayyor emas", code="starting" if e is None else "")
        style = self.greeting_style(text)
        if style is None:
            async for chunk in self._synth_one(text, self.speed, lang):
                yield chunk
            return
        # Salom: boshida jimlik, har gap alohida (sekinroq), orasida pauza — shoshilmay, aniq eshitiladi
        speed, pause_ms, lead_ms = style
        silence = lambda ms: bytes(int(OUTPUT_RATE * ms / 1000) * 2)    # noqa: E731
        # Jimlik faqat haqiqiy ovoz bilan birga: birinchi gap umuman chiqmasa (402, uzilish) — hech narsa yuborilmagan
        # bo'ladi va TTS zanjiri salomni zaxira ovoz bilan aytadi (oldindan jimlik yuborilsa, "ovoz bor edi" deb
        # zaxiraga o'tilmasdi). Har gap butunligicha olinadi (salom keshga bir marta yoziladi — kechikish yo'q)
        pending = silence(lead_ms) if lead_ms else b""
        parts = [p for p in re.split(r"(?<=[.!?])\s+", text.strip()) if p.strip()]
        for i, part in enumerate(parts):
            if i and pause_ms:
                pending += silence(pause_ms)
            audio = b"".join([c async for c in self._synth_one(part, speed, lang)])
            if part in self.spliced:
                self.spliced.discard(part)
                self.spliced.add(text)                  # salom butunligicha keshlanadi — u ham yozilmasin
            factor = self.stretch_for(speed) or 1.0
            if factor > 1.02:
                audio = time_stretch(audio, factor)     # VoiceLab tezlikni to'liq qo'llamaydi — qolganini o'zimiz
            if audio:
                yield pending + audio
                pending = b""

    SPEED_PROBE = "Assalomu alaykum! Quyosh stansiyalari bo'yicha sizga qanday yordam beray?"

    async def measure_speed(self, force: bool = False):
        """VoiceLab salom tezligini (AISHA_SALOM_TEZLIK) haqiqatan qancha qo'llaydi: bir gap tabiiy (1.0) va salom
        tezligida aytilib, davomiyliklar nisbati eslab qolinadi (ovoz bo'yicha bir marta, kesh papkasida). O'lchab
        bo'lmasa — noma'lum qoladi (keyingi ishga tushishda yana)."""
        style = self.greeting_style("Assalomu alaykum")
        if not style or style[0] >= 0.97:
            return
        key = f"{self.voice}|{style[0]}"
        if key in self.speed_ratio and not force:
            return
        try:
            native = b"".join([c async for c in self._synth_one(self.SPEED_PROBE, 1.0, "uz")])
            slow = b"".join([c async for c in self._synth_one(self.SPEED_PROBE, style[0], "uz")])
        except Exception as e:  # noqa: BLE001
            print(f"  [TTS] salom tezligi o'lchanmadi: {redact(str(e))[:100]}", flush=True)
            return
        a, b = voiced_secs(native), voiced_secs(slow)
        if not a or not b:
            return
        self.speed_ratio[key] = round(b / a, 3)
        factor = self.stretch_for(style[0])
        print(f"  [TTS] VoiceLab tezlik {style[0]}: {a:.2f} s → {b:.2f} s (×{b / a:.2f}, kerak ×{1 / style[0]:.2f})"
              f"{f' — salom qo`shimcha ×{factor} lokal sekinlatiladi' if factor and factor > 1.02 else ''}",
              flush=True)
        self._memo_save()

    async def _synth_one(self, text: str, speed: float, lang: str = "uz") -> AsyncIterator[bytes]:
        lang = text_language(text, lang)                 # gap tili; aniq bo'lmasa — suhbat tili
        voice = self.voice_for(lang)
        # Uchala til: raqam, vaqt, foiz so'z bilan; o'zbekcha kirill — lotinga (lang.normalize_for_tts)
        clean = _lang.normalize_for_tts(text, lang)
        if not clean.strip():
            return
        sent = 0                                        # pleyerga berilgan bayt (shakllangan, 8 kHz) — hamma urinishlarda
        skip = 0                                        # qayta urinishda: shuncha bayt allaqachon aytilgan — tashlanadi
        try:
            for attempt in (1, 2):
                conn = await (self._take() if attempt == 1 else self._open())
                self._refill()
                got, ok = False, False
                try:
                    await conn.ws.send_str(json.dumps({"text": clean, "language": lang, "voice_id": voice,
                                                       "speed": speed}, ensure_ascii=False))
                    shaper = PcmShaper(conn.rate)
                    buf = b""
                    while True:
                        msg = await asyncio.wait_for(conn.ws.receive(), AISHA_TTS_TIMEOUT_SECS)
                        if msg.type == aiohttp.WSMsgType.BINARY:
                            buf += shaper.feed(msg.data)
                            if skip and buf:                          # gap o'rtasidan tiklash: aytilgan qismi tashlanadi
                                cut = min(skip, len(buf))
                                buf, skip = buf[cut:], skip - cut
                            if len(buf) >= CHUNK_BYTES // 2:          # ~50 ms yig'ilishi bilan darhol pleyerga
                                got = True
                                sent += len(buf)
                                yield buf
                                buf = b""
                            continue
                        if msg.type != aiohttp.WSMsgType.TEXT:
                            raise AishaError("TTS", f"ulanish yopildi ({conn.ws.close_code})")
                        ev = json.loads(msg.data)
                        kind = ev.get("event")
                        if kind in ("done", "interrupted"):
                            break
                        if kind == "error":
                            raise _event_error("TTS", ev)
                    buf += shaper.flush()
                    if skip and buf:
                        cut = min(skip, len(buf))
                        buf, skip = buf[cut:], skip - cut
                    if buf:
                        got = True
                        sent += len(buf)
                        yield buf
                    ok = True
                    if sent:
                        self.dead_streak = 0
                    else:
                        self._note_dead()                       # "done" keldi, lekin ovoz yo'q
                    return
                except _RETRYABLE as e:
                    if attempt == 2 or getattr(e, "status", 0) in (401, 402, 403, 404):
                        raise                                   # balans/ruxsat/ovoz — yangi ulanish ham tuzatmaydi
                    self.retries += 1
                    if sent:
                        # Gap o'rtasida uzildi (2026-10-13): jumla yangi ulanish bilan qayta sintez qilinadi va mijoz
                        # eshitgan qismi tashlanadi — gap uzilib qolmaydi va boshidan takrorlanmaydi
                        skip = sent
                        self.resumed += 1
                        if len(self.spliced) > 200:
                            self.spliced.clear()
                        self.spliced.add(text)
                        print(f"  🔁 [TTS] VoiceLab gap o'rtasida uzildi ({redact(str(e))[:80]}) — qolgan qismi yangi "
                              f"ulanish bilan", flush=True)
                    else:
                        print(f"  [TTS] VoiceLab ulanishi yaroqsiz ({redact(str(e))[:80]}) — yangi ulanish bilan qayta",
                              flush=True)
                finally:
                    if not ok and not conn.ws.closed:
                        try:
                            await conn.ws.send_str('{"action":"interrupt"}')
                        except Exception:  # noqa: BLE001
                            pass
                    asyncio.create_task(conn.ws.close())      # bitta ulanish = bitta matn (hujjat)
        except Exception:                               # CancelledError/GeneratorExit (mijoz to'xtatdi) — hisoblanmaydi
            if not sent:
                self._note_dead()                       # ikkala urinishdan keyin ham ovoz chiqmadi
            raise
