"""
Asterisk AudioSocket: protokol, telefon pleyeri, liniya VAD'i va qo'ng'iroq ma'lumoti.
Adamari phone.py / audio_io.py dan (sinovdan o'tgan qismlar), kaskad (STT/TTS) bog'liqliklarisiz.

AudioSocket paketi: [1 bayt tur][2 bayt uzunlik, big-endian][payload]
  0x00 hangup, 0x01 UUID (16 bayt), 0x03 DTMF, 0x10 audio (slin 8 kHz 16-bit LE mono), 0xff xato

Qo'ng'iroq ma'lumoti: dialplan (extensions_sun.conf) CALLS_DIR/<uuid> fayliga yozadi:
  "in|<raqam>||"                   — kiruvchi
  "out|<raqam>|<lid_id>|<ish_id>"  — chiquvchi (sun_dialer.py boshlagan)
"""

import asyncio
import collections
import struct
import time
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import soxr

from .config import CALLS_DIR, ECHO_TAIL_SECS, OUTPUT_RATE, PHONE_PLAYOUT_LATENCY, PHONE_RATE

KIND_HANGUP = 0x00
KIND_UUID = 0x01
KIND_DTMF = 0x03
KIND_AUDIO = 0x10
KIND_ERROR = 0xFF

FRAME_BYTES = 320           # 20 ms @ 8 kHz, 16-bit
FRAME_SECS = 0.02
PHONE_BPS = PHONE_RATE * 2  # bayt/soniya

now = time.perf_counter


def packet(kind: int, payload: bytes = b"") -> bytes:
    return struct.pack(">BH", kind, len(payload)) + payload


async def read_packet(reader: asyncio.StreamReader) -> tuple[int, bytes]:
    kind, length = struct.unpack(">BH", await reader.readexactly(3))
    return kind, (await reader.readexactly(length) if length else b"")


def chunk_rms(data: bytes) -> float:
    samples = np.frombuffer(data[: len(data) - len(data) % 2], dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples * samples))) if samples.size else 0.0


class LineVAD:
    """Telefon liniyasida gapni aniqlash, fon shovqiniga moslashadi (SUN-HIGHTECH liniya sinovidan, Adamari).
    Chegara = max(min_threshold, shovqin sathi × ratio); shovqin sathi — oxirgi 3 s RMS ning 20-persentili."""

    def __init__(self, min_threshold: float, ratio: float = 2.5, window_frames: int = 150):
        self.min_threshold, self.ratio = min_threshold, ratio
        self.history: collections.deque = collections.deque(maxlen=window_frames)
        self.frames = 0
        self.floor = 0.0
        self.floors: list[float] = []

    @property
    def threshold(self) -> float:
        return max(self.min_threshold, self.floor * self.ratio)

    def is_voiced(self, rms: float) -> bool:
        self.history.append(rms)
        self.frames += 1
        if self.frames >= 25 and self.frames % 10 == 0:
            self.floor = float(np.percentile(self.history, 20))
            if self.frames % 50 == 0 and len(self.floors) < 10_000:
                self.floors.append(self.floor)
        return rms > self.threshold


class Resampler:
    """Oqimli int16 resampler (bo'laklar orasida klik yo'q). HQ — 24k→8k."""

    def __init__(self, in_rate: int, out_rate: int, quality: str = "HQ"):
        self.in_rate, self.out_rate, self.quality = in_rate, out_rate, quality
        self.reset()

    def reset(self):
        self._stream = soxr.ResampleStream(self.in_rate, self.out_rate, 1, dtype="int16", quality=self.quality)
        self._odd = b""

    def __call__(self, pcm: bytes, last: bool = False) -> bytes:
        pcm = self._odd + pcm
        cut = len(pcm) - len(pcm) % 2
        pcm, self._odd = pcm[:cut], pcm[cut:]
        return self._stream.resample_chunk(np.frombuffer(pcm, dtype=np.int16), last=last).tobytes()


class PhonePlayer:
    """Gemini'ning 24 kHz ovozini 8 kHz ga o'tkazib, 20 ms kadrlarda real vaqt tezligida AudioSocket'ga yozadi.
    on_start(t) — bo'lakning birinchi bayti telefonga ketgan payt (kechikish o'lchovi uchun)."""

    def __init__(self, writer: asyncio.StreamWriter):
        self.writer = writer
        self.output_latency = PHONE_PLAYOUT_LATENCY
        self.to_phone = Resampler(OUTPUT_RATE, PHONE_RATE)
        self.buf = bytearray()
        self.pos_in = 0
        self.pos_out = 0
        self.callbacks: collections.deque = collections.deque()
        self.audible_until = 0.0

    def _update_audible(self):
        self.audible_until = now() + (self.pos_in - self.pos_out) / PHONE_BPS + self.output_latency

    def enqueue(self, data: bytes, on_start=None):
        if data:
            pcm = self.to_phone(data)
        else:                               # javob tugadi — resampler qoldig'ini chiqaramiz
            pcm = self.to_phone(b"", last=True)
            self.to_phone.reset()
        pos = self.pos_in
        self.buf.extend(pcm)
        self.pos_in += len(pcm)
        if on_start:
            self.callbacks.append((pos, on_start))
        self._update_audible()

    def interrupt(self):
        self.buf.clear()
        self.callbacks.clear()
        self.pos_in = self.pos_out
        self.to_phone.reset()
        self.audible_until = min(self.audible_until, now() + self.output_latency)

    def is_audible(self, t: float) -> bool:
        return t < self.audible_until + ECHO_TAIL_SECS

    async def run(self):
        silence = bytes(FRAME_BYTES)
        next_at = time.monotonic()
        while not self.writer.is_closing():
            t = now()
            while self.callbacks and self.callbacks[0][0] < self.pos_out + FRAME_BYTES:
                pos, cb = self.callbacks.popleft()
                cb(t + max(0, pos - self.pos_out) / PHONE_BPS + self.output_latency)
            if self.buf:
                frame = bytes(self.buf[:FRAME_BYTES])
                del self.buf[:FRAME_BYTES]
                self.pos_out += len(frame)
                frame = frame.ljust(FRAME_BYTES, b"\0")
            else:
                frame = silence
            self.writer.write(packet(KIND_AUDIO, frame))
            await self.writer.drain()
            next_at += FRAME_SECS
            delay = next_at - time.monotonic()
            if delay > 0:
                await asyncio.sleep(delay)
            elif delay < -0.2:
                next_at = time.monotonic()


@dataclass
class CallInfo:
    direction: str = "in"          # in | out
    phone: str = ""
    lead_id: int | None = None
    job_id: str = ""


def parse_call_info(text: str) -> CallInfo:
    """'out|998901234567|42|ab12...' -> CallInfo. Eski format (faqat raqam) — kiruvchi."""
    text = (text or "").strip()
    if "|" not in text:
        return CallInfo("in", text)
    parts = (text.split("|") + ["", "", "", ""])[:4]
    direction = "out" if parts[0].strip().lower() == "out" else "in"
    lead = parts[2].strip()
    return CallInfo(direction, parts[1].strip(), int(lead) if lead.isdigit() and int(lead) > 0 else None,
                    parts[3].strip())


def pop_call_info(call_id: str, calls_dir: str = CALLS_DIR) -> CallInfo:
    path = Path(calls_dir) / call_id
    try:
        text = path.read_text()
    except OSError:
        return CallInfo()
    try:
        path.unlink()
    except OSError:
        pass
    return parse_call_info(text)


# ─────────────────────── Go'shak qo'yilish sababi (POYDEVOR 2.8) ───────────────────────
# Mijoz go'shakni qo'yganda Asterisk 0x00 yubormaydi — TCP'ni yopadi. Dialplan "h" extension'i (asterisk_conf.py)
# ${HANGUPCAUSE} ni CALLS_DIR/<uuid>.cause ga yozadi; bot uni shu yerda kutib o'qiydi.
HANGUP_CAUSE_WAIT_SECS = 1.5
HANGUP_NORMAL_CAUSES = ("", "0", "16")       # 16 — oddiy yakun (mijoz qo'ydi), 0/"" — sabab yo'q


async def pop_hangup_cause(call_id: str, calls_dir: str = CALLS_DIR,
                           wait_secs: float = HANGUP_CAUSE_WAIT_SECS) -> str | None:
    """<calls_dir>/<uuid>.cause ni har 0,1 s da wait_secs gacha kutadi, o'qiydi, o'chiradi. Fayl chiqmasa — None."""
    path = Path(calls_dir) / f"{call_id}.cause"
    deadline = time.monotonic() + max(0.0, wait_secs)
    retried_empty = False
    while True:
        try:
            text = path.read_text(errors="replace")
        except OSError:
            text = None
        if text is not None:
            if not text.strip() and not retried_empty and time.monotonic() < deadline:
                retried_empty = True             # Asterisk hali yozib bo'lmagan bo'lishi mumkin — bir marta qayta
                await asyncio.sleep(0.1)
                continue
            try:
                path.unlink()
            except OSError:
                pass
            return text.strip()
        if time.monotonic() >= deadline:
            return None
        await asyncio.sleep(0.1)


def classify_cause(cause: str | None) -> str:
    """HANGUPCAUSE -> "mijoz" (oddiy qo'yish) | "uzildi" (tarmoq/provayder yoki sabab noma'lum — None)."""
    if cause is None:
        return "uzildi"
    return "mijoz" if cause.strip() in HANGUP_NORMAL_CAUSES else "uzildi"


# ─────────────────────── G.711 anomaliyasi: InboundCodec (POYDEVOR 2.7) ───────────────────────
# Ba'zan Asterisk 320 baytli slin o'rniga 160 baytli xom G.711 (mu-law/A-law) kadr yuboradi — int16 deb o'qilsa
# kuchli shovqin, bot "kar" bo'ladi. Faqat 320 baytdan farqli kadrlar tekshiriladi; oddiy kadrlarga tegilmaydi.

def _alaw2lin(a: int) -> int:                # sunop/rtp.py dagi bilan bir xil (rtp import qilinsa 64K jadval quriladi)
    a ^= 0x55
    t = (a & 0x0F) << 4
    seg = (a & 0x70) >> 4
    if seg == 0:
        t += 8
    elif seg == 1:
        t += 0x108
    else:
        t = (t + 0x108) << (seg - 1)
    return t if a & 0x80 else -t


def _ulaw2lin(u: int) -> int:
    u = ~u & 0xFF
    t = (((u & 0x0F) << 3) + 0x84) << ((u & 0x70) >> 4)
    return (0x84 - t) if u & 0x80 else (t - 0x84)


G711_DEC = {"alaw": np.array([_alaw2lin(i) for i in range(256)], dtype="<i2"),
            "ulaw": np.array([_ulaw2lin(i) for i in range(256)], dtype="<i2")}
G711_IDLE = np.array([0xFF, 0x7F, 0xD5, 0x55], dtype=np.uint8)
G711_FRAME = FRAME_BYTES // 2                # 160 bayt = 20 ms G.711


def _rms(samples) -> float:
    s = np.asarray(samples, dtype=np.float64)
    return float(np.sqrt(np.mean(s * s))) if s.size else 0.0


class InboundCodec:
    """Kiruvchi kadrlarni doim 320 baytli slin qiladi. Ketma-ket LATCH_FRAMES ta G.711'ga o'xshash 160 baytli kadr —
    latch (A-law yoki mu-law); UNLATCH_FRAMES ta ketma-ket 320 baytli kadr — qaytadan slin. Xatoda kadr o'zgarmaydi."""

    LATCH_FRAMES = 5
    UNLATCH_FRAMES = 50

    def __init__(self, call_id: str = "", log=None):
        self.call_id = call_id
        self.log = log or (lambda msg: print(f"  [{time.strftime('%H:%M:%S')}] [{call_id[:8]}] {msg}", flush=True))
        self.mode: str | None = None             # None | "alaw" | "ulaw"
        self.streak = 0                          # ketma-ket G.711'ga o'xshash kadrlar
        self.slin_streak = 0                     # latch holatida ketma-ket 320 baytli kadrlar
        self.energy = {"alaw": 0.0, "ulaw": 0.0}
        self.warned = False

    @staticmethod
    def looks_g711(payload: bytes) -> bool:
        raw = np.frombuffer(payload, dtype=np.uint8)
        if raw.size == 0:
            return False
        idle = float(np.isin(raw, G711_IDLE).mean())
        zeros = float((raw == 0).mean())
        if idle >= 0.6 and zeros < 0.05:         # G.711 sukunati
            return True
        as_int16 = _rms(np.frombuffer(payload[: len(payload) - len(payload) % 2], dtype="<i2"))
        decoded = min(_rms(G711_DEC["alaw"][raw]), _rms(G711_DEC["ulaw"][raw]))
        return as_int16 > 2000 and decoded * 3 < as_int16

    def _decode(self, payload: bytes) -> bytes:
        return G711_DEC[self.mode][np.frombuffer(payload, dtype=np.uint8)].tobytes()

    def feed(self, payload: bytes) -> bytes:
        try:
            n = len(payload)
            if self.mode is None:
                if n == FRAME_BYTES:             # oddiy slin — tekshirilmaydi
                    self.streak = 0
                    return payload
                if n == G711_FRAME and self.looks_g711(payload):
                    raw = np.frombuffer(payload, dtype=np.uint8)
                    for law in ("alaw", "ulaw"):
                        d = G711_DEC[law][raw].astype(np.float64)
                        self.energy[law] += float(np.mean(d * d))
                    self.streak += 1
                    if self.streak >= self.LATCH_FRAMES:
                        self.mode = "alaw" if self.energy["alaw"] * 4 < self.energy["ulaw"] else "ulaw"
                        self.slin_streak = 0
                        if not self.warned:
                            self.warned = True
                            self.log(f"⚠ Asterisk slin o'rniga xom G.711 ({self.mode}, {n} bayt) yubormoqda — "
                                     f"dekodlanadi (POYDEVOR 2.7)")
                        return self._decode(payload)
                    return payload
                self.streak = 0
                self.energy = {"alaw": 0.0, "ulaw": 0.0}
                return payload
            if n == FRAME_BYTES:                 # latch holatida slin qaytdi
                self.slin_streak += 1
                if self.slin_streak >= self.UNLATCH_FRAMES:
                    self.mode, self.streak, self.slin_streak = None, 0, 0
                    self.energy = {"alaw": 0.0, "ulaw": 0.0}
                return payload
            self.slin_streak = 0
            return self._decode(payload)
        except Exception:  # noqa: BLE001 — kadr hech qachon yo'qolmasin
            return payload
