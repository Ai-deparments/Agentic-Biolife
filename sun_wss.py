"""
SUN-HIGHTECH: WebSocket-SIP ko'prigi (Asterisk'siz).

Nega: PBX (dcregocloud) tashqariga faqat WebSocket (wss://...:8089/ws) ochiq — Odoo'dagi brauzer telefoni ham shu
yo'l bilan ishlaydi; oddiy SIP (UDP/TCP 5060) yopiq. Asterisk esa WebSocket orqali tashqi serverga ulana olmaydi.
Shuning uchun bu ko'prik o'zi brauzer telefoni kabi ishlaydi:

    PBX  ⇄  WSS SIP + WebRTC ovoz (aiortc)  ⇄  ko'prik  ⇄  AudioSocket (127.0.0.1:9093)  ⇄  bot (sun-operator)

Bot uchun hech narsa o'zgarmaydi: u Asterisk'dan kelgandek xuddi shu AudioSocket paketlarini oladi.

    sudo -u sunop /opt/sunhightech/venv/bin/python /opt/sunhightech/sun_wss.py               # kiruvchini kutadi
    sudo -u sunop /opt/sunhightech/venv/bin/python /opt/sunhightech/sun_wss.py --call 901234567   # sinov qo'ng'iroq

.env: SIP_IN_SERVER, SIP_IN_USER, SIP_IN_PASS. Ixtiyoriy: SIP_WSS_URL (standart wss://<server>:8089/ws),
SIP_STUN (standart stun:stun.l.google.com:19302; bo'sh — STUN'siz).
"""

import argparse
import asyncio
import fractions
import hashlib
import json
import os
import re
import signal
import socket
import sys
import time
import uuid
from pathlib import Path

import numpy as np
import websockets
from aiortc import RTCConfiguration, RTCIceServer, RTCPeerConnection, RTCSessionDescription
from aiortc.mediastreams import MediaStreamError, MediaStreamTrack
from av import AudioFrame, AudioResampler

import logging

import aiortc.rtcdtlstransport as _dtls
from cryptography.hazmat.primitives import hashes as _hashes

from sunop import rtp as RTP
from sunop.audiosocket import KIND_AUDIO, KIND_ERROR, KIND_HANGUP, KIND_UUID, packet, read_packet
from sunop.config import BRIDGE_HOST, BRIDGE_PORT, CALLS_DIR, _s

# Asterisk'ning ko'p WebRTC sozlamalarida dtls_fingerprint=sha-1; aiortc esa faqat sha-256/384/512 ni biladi va
# sha-1 barmoq izini ko'rsa DTLS'ni darhol "failed" qiladi → qo'ng'iroq 1 s da uziladi. sha-1 ni ham qo'shamiz.
_dtls.X509_DIGEST_ALGORITHMS.setdefault("sha-1", _hashes.SHA1())

# aiortc DTLS shifrlarini faqat ECDHE-ECDSA bilan cheklaydi. Asterisk'da odatda RSA sertifikat (keys/asterisk.pem) —
# umumiy shifr yo'q → "DTLS handshake failed (error [])". Brauzerlar kabi RSA shifrlarini ham taklif qilamiz.
_WIDE_CIPHERS = (b"ECDHE-ECDSA-AES128-GCM-SHA256:ECDHE-RSA-AES128-GCM-SHA256:ECDHE-ECDSA-AES256-GCM-SHA384:"
                 b"ECDHE-RSA-AES256-GCM-SHA384:ECDHE-ECDSA-CHACHA20-POLY1305:ECDHE-RSA-CHACHA20-POLY1305:"
                 b"ECDHE-ECDSA-AES128-SHA:ECDHE-RSA-AES128-SHA:ECDHE-ECDSA-AES256-SHA:ECDHE-RSA-AES256-SHA:"
                 b"AES128-GCM-SHA256:AES256-GCM-SHA384:AES128-SHA:AES256-SHA:@SECLEVEL=1")
_orig_ssl_ctx = _dtls.RTCCertificate._create_ssl_context


def _wide_ssl_ctx(self, srtp_profiles):
    ctx = _orig_ssl_ctx(self, srtp_profiles)
    ctx.set_cipher_list(_WIDE_CIPHERS)
    if os.getenv("SIP_DEBUG", "").strip() in ("1", "true", "ha", "yes"):
        def _info(conn, where, ret):
            if where & 0x4000:                      # SSL_CB_ALERT
                logging.getLogger("dtls").warning("DTLS alert (%s): %s", "yuborildi" if where & 0x8 else "keldi",
                                                  conn.get_state_string().decode(errors="replace"))
        ctx.set_info_callback(_info)
    return ctx


_dtls.RTCCertificate._create_ssl_context = _wide_ssl_ctx

logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s: %(message)s", datefmt="%H:%M:%S")
if os.getenv("SIP_DEBUG", "").strip() in ("1", "true", "ha", "yes"):
    logging.getLogger("aiortc.rtcdtlstransport").setLevel(logging.DEBUG)
    logging.getLogger("aiortc.rtcicetransport").setLevel(logging.DEBUG)
    logging.getLogger("aioice.ice").setLevel(logging.INFO)

UA = "SunHightech-WSS/1.0"
ALLOW = "INVITE, ACK, CANCEL, BYE, OPTIONS, INFO, NOTIFY, UPDATE"
EXPIRES = 120                                 # qisqa: qayta ishga tushganda eski ulanish tez tozalanadi
FRAME = 320                                   # 20 ms @ 8 kHz, 16-bit mono — AudioSocket kadri
MAX_TX_BUF = 8000 * 2 * 1                     # botdan kelgan ovoz navbati ≤1 s (undan ko'pi — eskisi tashlanadi)


_SUBS: set = set()          # --call mijozlari (boshqaruv porti) — loglar ularga ham uzatiladi
CONTROL_PORT = int(_s("SIP_CONTROL_PORT", "9094") or 9094)


def log(msg: str):
    line = time.strftime("%H:%M:%S ") + msg
    print(line, flush=True)
    for w in list(_SUBS):
        try:
            w.write((line + "\n").encode())
        except Exception:
            _SUBS.discard(w)


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def _hex(n: int = 16) -> str:
    return uuid.uuid4().hex[:n]


# ─────────────────────────── SIP xabarlari ───────────────────────────

COMPACT = {"v": "via", "f": "from", "t": "to", "i": "call-id", "m": "contact", "l": "content-length",
           "c": "content-type", "k": "supported"}


class Msg:
    def __init__(self, raw: str):
        head, _, self.body = raw.partition("\r\n\r\n")
        lines = head.split("\r\n")
        self.first = lines[0].strip()
        self.headers: list[tuple[str, str]] = []
        for ln in lines[1:]:
            if ln[:1] in (" ", "\t") and self.headers:
                k, v = self.headers[-1]
                self.headers[-1] = (k, v + " " + ln.strip())
            elif ":" in ln:
                k, v = ln.split(":", 1)
                self.headers.append((k.strip(), v.strip()))
        self.is_response = self.first.startswith("SIP/2.0")
        if self.is_response:
            p = self.first.split(" ", 2)
            self.code, self.reason, self.method = int(p[1]), (p[2] if len(p) > 2 else ""), ""
        else:
            p = self.first.split(" ")
            self.method, self.uri, self.code = p[0].upper(), (p[1] if len(p) > 1 else ""), 0

    def all(self, name: str) -> list[str]:
        name = name.lower()
        out = []
        for k, v in self.headers:
            kl = COMPACT.get(k.lower(), k.lower()) if len(k) == 1 else k.lower()
            if kl == name:
                out += [x.strip() for x in v.split(",")] if name == "via" else [v]
        return out

    def get(self, name: str, default: str = "") -> str:
        v = self.all(name)
        return v[0] if v else default

    @property
    def branch(self) -> str:
        m = re.search(r"branch=([^;,\s]+)", self.get("via"))
        return m.group(1) if m else ""

    @property
    def cseq_method(self) -> str:
        p = self.get("cseq").split()
        return p[1].upper() if len(p) > 1 else ""


def build(first: str, headers: list[tuple[str, str]], body: str = "") -> str:
    lines = [first] + [f"{k}: {v}" for k, v in headers] + [f"Content-Length: {len(body.encode())}"]
    return "\r\n".join(lines) + "\r\n\r\n" + body


def uri_of(nameaddr: str) -> str:
    m = re.search(r"<([^>]+)>", nameaddr)
    return (m.group(1) if m else nameaddr.split(";")[0]).strip()


def tag_of(nameaddr: str) -> str:
    m = re.search(r";\s*tag=([^;>\s]+)", nameaddr.split(">")[-1] if ">" in nameaddr else nameaddr)
    return m.group(1) if m else ""


def number_of(nameaddr: str) -> str:
    m = re.search(r"sips?:([^@;>]+)@", nameaddr)
    return re.sub(r"[^0-9+]", "", m.group(1)) if m else ""


def sdp_summary(sdp: str) -> str:
    """Ovoz taklifining qisqa tavsifi (diagnostika uchun): protokol, kodeklar, ICE nomzodlari, DTLS."""
    m = re.search(r"^m=audio\s+(\d+)\s+(\S+)", sdp, re.M)
    cands = [f"{c[3]} {c[1]}:{c[2]}/{c[0]}" for c in
             re.findall(r"^a=candidate:\S+ \d+ (\S+) \d+ (\S+) (\d+) typ (\S+)", sdp, re.M)]
    fps = sorted(set(x.lower() for x in re.findall(r"^a=fingerprint:(\S+)", sdp, re.M)))
    setup = re.findall(r"^a=setup:(\S+)", sdp, re.M)
    codecs = re.findall(r"^a=rtpmap:\d+ ([^/\s]+)", sdp, re.M)
    lite = " ice-lite" if "a=ice-lite" in sdp else ""
    return (f"{m.group(2) if m else '?'} | kodek: {','.join(codecs[:6])} | nomzodlar: {'; '.join(cands) or 'YO`Q'} | "
            f"barmoq izi: {','.join(fps) or 'YO`Q'} | setup: {','.join(setup) or '-'}{lite}")


def fix_offer(sdp: str) -> str:
    """Asterisk SDP'sini aiortc uchun xavfsizroq qiladi: mid va end-of-candidates bo'lmasa qo'shadi."""
    sdp = sdp.replace("\r\n", "\n").replace("\n", "\r\n")
    parts = re.split(r"(?=^m=)", sdp, flags=re.M)
    out = [parts[0]]
    for i, sec in enumerate(parts[1:]):
        if "a=mid:" not in sec:
            first, _, rest = sec.partition("\r\n")
            sec = f"{first}\r\na=mid:{i}\r\n{rest}"
        if "a=candidate:" in sec and "a=end-of-candidates" not in sec:
            sec = sec.rstrip("\r\n") + "\r\na=end-of-candidates\r\n"
        out.append(sec)
    return "".join(out)


def clean_local(sdp: str) -> str:
    """Bizning SDP'ni brauzernikiga o'xshatadi: aiortc sha-256/384/512 barmoq izlarini yuboradi, Asterisk 18 esa
    faqat sha-1/sha-256 ni biladi va notanishini ko'rsa butun taklifni 488 bilan rad etadi."""
    lines = [ln for ln in sdp.split("\r\n") if not re.match(r"a=fingerprint:sha-(384|512)\b", ln, re.I)]
    return "\r\n".join(lines)


# ─────────────────────────── Ovoz ───────────────────────────

class BotTrack(MediaStreamTrack):
    """Botdan (AudioSocket) kelgan 8 kHz ovozni WebRTC'ga 20 ms kadrlarda, real vaqtda beradi."""
    kind = "audio"

    def __init__(self):
        super().__init__()
        self.buf = bytearray()
        self._t0 = None
        self._pts = 0

    def push(self, pcm: bytes):
        self.buf += pcm
        if len(self.buf) > MAX_TX_BUF:
            del self.buf[: len(self.buf) - MAX_TX_BUF]

    async def recv(self) -> AudioFrame:
        if self.readyState != "live":
            raise MediaStreamError
        if self._t0 is None:
            self._t0 = time.time()
        else:
            wait = self._t0 + self._pts / 8000 - time.time()
            if wait > 0:
                await asyncio.sleep(wait)
        chunk = bytes(self.buf[:FRAME])
        del self.buf[:FRAME]
        if len(chunk) < FRAME:
            chunk += b"\x00" * (FRAME - len(chunk))
        frame = AudioFrame.from_ndarray(np.frombuffer(chunk, dtype="<i2").reshape(1, -1), format="s16", layout="mono")
        frame.sample_rate = 8000
        frame.pts = self._pts
        frame.time_base = fractions.Fraction(1, 8000)
        self._pts += FRAME // 2
        return frame


class Call:
    def __init__(self, ua: "SipUA", direction: str, number: str, mode: str = "webrtc"):
        self.ua, self.direction, self.number, self.mode = ua, direction, number, mode
        self.id = uuid.uuid4()
        self.tx = BotTrack()                 # botdan kelgan ovoz navbati (ikkala rejimda ham)
        self.pc: RTCPeerConnection | None = None
        self.rtp: RTP.RtpSession | None = None
        self._rx_buf = bytearray()
        self.bot_w: asyncio.StreamWriter | None = None
        self.ended = asyncio.Event()
        self.acked = asyncio.Event()
        self.tasks: list[asyncio.Task] = []
        self.rx_bytes = 0
        self.tx_bytes = 0
        # dialog
        self.call_id = str(uuid.uuid4())
        self.local = ""          # bizning From/To (tag bilan)
        self.remote = ""         # ularning From/To (tag bilan)
        self.target = ""         # ularning Contact URI (BYE shu yerga)
        self.cseq = 0
        self.local_sdp = ""
        if mode == "webrtc":
            self._init_webrtc()

    def _init_webrtc(self):
        stun = _s("SIP_STUN", "stun:stun.l.google.com:19302")
        cfg = RTCConfiguration(iceServers=[RTCIceServer(urls=stun)] if stun else [])
        self.pc = RTCPeerConnection(cfg)
        self.pc.addTrack(self.tx)

        @self.pc.on("track")
        def _on_track(track):
            if track.kind == "audio":
                self.tasks.append(asyncio.create_task(self._rx(track)))

        @self.pc.on("connectionstatechange")
        async def _on_state():
            log(f"  [ovoz] holat: {self.pc.connectionState}")
            if self.pc.connectionState == "failed":
                det = f"ICE: {self.pc.iceConnectionState}"
                try:
                    dt = self.pc.getTransceivers()[0].sender.transport
                    det += f", DTLS: {dt.state}, ICE transport: {dt.transport.state}"
                except Exception:
                    pass
                log(f"  [ovoz] ❌ WebRTC ulanmadi ({det}) — qo'ng'iroq tugatiladi")
                await self.hangup(send_bye=True)

    # --- SDP: rejimga qarab ---
    async def _open_rtp(self):
        self.rtp = RTP.RtpSession(self._to_bot, self._from_bot, log)
        await self.rtp.open(self.ua.domain)

    async def make_offer(self) -> str:
        if self.mode == "rtp":
            await self._open_rtp()
            self.local_sdp = RTP.build_sdp(*self.rtp.public, [8, 0], 101)
        else:
            await self.pc.setLocalDescription(await self.pc.createOffer())
            self.local_sdp = clean_local(self.pc.localDescription.sdp)
        return self.local_sdp

    async def make_answer(self, offer: str) -> str:
        if self.mode == "rtp":
            ip, port, pts, te = RTP.parse_sdp(offer)
            pt = next((p for p in pts if p in (8, 0)), None)
            if pt is None:
                raise ValueError(f"G.711 (PCMA/PCMU) taklif qilinmadi: {pts}")
            await self._open_rtp()
            self.local_sdp = RTP.build_sdp(*self.rtp.public, [pt], te)
            self.rtp.start(ip, port, pt)
            log(f"  [rtp] kodek {RTP.NAMES[pt]}, server {ip}:{port}")
        else:
            await self.pc.setRemoteDescription(RTCSessionDescription(sdp=fix_offer(offer), type="offer"))
            await self.pc.setLocalDescription(await self.pc.createAnswer())
            self.local_sdp = clean_local(self.pc.localDescription.sdp)
        return self.local_sdp

    async def apply_answer(self, answer: str):
        if self.mode == "rtp":
            ip, port, pts, _ = RTP.parse_sdp(answer)
            pt = next((p for p in pts if p in (8, 0)), 8)
            self.rtp.start(ip, port, pt)
            log(f"  [rtp] kodek {RTP.NAMES[pt]}, server {ip}:{port}")
        else:
            await self.pc.setRemoteDescription(RTCSessionDescription(sdp=fix_offer(answer), type="answer"))

    # --- oddiy RTP ovoz oqimi ---
    def _to_bot(self, pcm: bytes):
        self._rx_buf += pcm
        while len(self._rx_buf) >= FRAME:
            chunk = bytes(self._rx_buf[:FRAME])
            del self._rx_buf[:FRAME]
            if self.bot_w and not self.bot_w.is_closing():
                self.bot_w.write(packet(KIND_AUDIO, chunk))
                self.rx_bytes += FRAME

    def _from_bot(self) -> bytes:
        chunk = bytes(self.tx.buf[:FRAME])
        del self.tx.buf[:FRAME]
        return chunk + b"\x00" * (FRAME - len(chunk))

    async def _rx(self, track):
        """Mijoz ovozi (opus 48k yoki PCMU/PCMA 8k) → 8 kHz slin → AudioSocket (botga)."""
        rs = AudioResampler(format="s16", layout="mono", rate=8000)
        buf = bytearray()
        try:
            while not self.ended.is_set():
                frame = await track.recv()
                for f in rs.resample(frame):
                    buf += f.to_ndarray().astype("<i2").tobytes()
                while len(buf) >= FRAME:
                    chunk = bytes(buf[:FRAME])
                    del buf[:FRAME]
                    if self.bot_w and not self.bot_w.is_closing():
                        self.bot_w.write(packet(KIND_AUDIO, chunk))
                        self.rx_bytes += FRAME
        except (MediaStreamError, asyncio.CancelledError):
            pass
        except Exception as e:
            log(f"  [ovoz] qabul xatosi: {e!r}")

    async def run_bot(self):
        """Botga AudioSocket orqali ulanadi (Asterisk o'rniga)."""
        try:
            d = Path(CALLS_DIR)
            try:
                (d / str(self.id)).write_text(f"{self.direction}|{re.sub(r'[^0-9]', '', self.number)}||")
            except OSError as e:
                log(f"  ⚠ qo'ng'iroq ma'lumoti yozilmadi ({d}): {e} — bot raqamsiz ishlaydi")
            r, w = await asyncio.open_connection(BRIDGE_HOST, BRIDGE_PORT)
            self.bot_w = w
            w.write(packet(KIND_UUID, self.id.bytes))
            await w.drain()
            log(f"  [bot] ulandi {BRIDGE_HOST}:{BRIDGE_PORT} (qo'ng'iroq {self.id})")
            while not self.ended.is_set():
                kind, payload = await read_packet(r)
                if kind == KIND_AUDIO:
                    self.tx.push(payload)
                    self.tx_bytes += len(payload)
                elif kind in (KIND_HANGUP, KIND_ERROR):
                    log("  [bot] qo'ng'iroqni tugatdi")
                    break
        except (asyncio.IncompleteReadError, ConnectionError) as e:
            log(f"  [bot] ulanish uzildi: {type(e).__name__}")
        except OSError as e:
            log(f"  [bot] ❌ botga ulanib bo'lmadi ({BRIDGE_HOST}:{BRIDGE_PORT}): {e} — sun-operator ishlayaptimi?")
        finally:
            await self.hangup(send_bye=True)

    async def hangup(self, send_bye: bool):
        if self.ended.is_set():
            return
        self.ended.set()
        if self.ua.call is self:                    # darhol bo'shatamiz — keyingi qo'ng'iroq "band" olmasin
            self.ua.call = None
        log(f"  Qo'ng'iroq tugadi: mijozdan {self.rx_bytes // 16000} s ovoz, botdan {self.tx_bytes // 16000} s")
        if send_bye and self.target:
            try:
                await self.ua.send_bye(self)
            except Exception as e:
                log(f"  BYE yuborilmadi: {e!r}")
        if self.bot_w and not self.bot_w.is_closing():
            try:
                self.bot_w.write(packet(KIND_HANGUP))
                self.bot_w.close()
            except Exception:
                pass
        try:
            (Path(CALLS_DIR) / str(self.id)).unlink(missing_ok=True)
        except OSError:
            pass
        self.tx.stop()
        me = asyncio.current_task()
        for t in self.tasks:
            if t is not me:                         # hangup run_bot ichidan chaqirilsa — o'zini bekor qilmasin
                t.cancel()
        if self.rtp:
            self.rtp.close()
        if self.pc:
            try:
                await self.pc.close()
            except Exception:
                pass


# ─────────────────────────── SIP UA (WebSocket) ───────────────────────────

class SipUA:
    def __init__(self, server: str, user: str, password: str, url: str = ""):
        self.domain = server.split(":")[0].strip()
        self.user, self.password = user, password
        self.url = url or f"wss://{self.domain}:8089/ws"
        # barqaror Contact: qayta ishga tushganda server uni "o'sha qurilma" deb taniydi (yangi ulanish emas → 403 yo'q)
        self.host = _md5(f"{user}@{socket.gethostname()}")[:12] + ".invalid"
        self.contact = f"<sip:{user}@{self.host};transport=ws>"
        self.aor = f"<sip:{user}@{self.domain}>"
        self.ws = None
        self.pending: dict[str, asyncio.Queue] = {}
        self.acks: dict[str, str] = {}          # Call-ID -> ACK (2xx qayta kelsa, ACK qayta yuboriladi)
        self.call: Call | None = None
        self.nc = 0
        self.reg_call_id, self.reg_tag, self.reg_cseq = str(uuid.uuid4()), _hex(), 0
        self.registered = asyncio.Event()

    # --- yuborish/qabul ---
    def _dump(self, arrow: str, text: str):
        """SIP_DEBUG=1: to'liq SIP xabarlari (Authorization qatori yashiriladi)."""
        if _s("SIP_DEBUG") not in ("1", "true", "ha", "yes"):
            return
        safe = re.sub(r"^((?:Proxy-)?Authorization:).*$", r"\1 ***", text, flags=re.M | re.I)
        log(f"  ---- {self.user} {arrow} ----\n" + "\n".join("    | " + ln for ln in safe.split("\r\n")))

    async def _send(self, text: str):
        self._dump("→ server", text)
        await self.ws.send(text)

    def _auth(self, resp: Msg, method: str, uri: str) -> tuple[str, str]:
        proxy = resp.code == 407
        www = resp.get("proxy-authenticate" if proxy else "www-authenticate")
        realm = re.search(r'realm="([^"]*)"', www).group(1)
        nonce = re.search(r'nonce="([^"]*)"', www).group(1)
        opaque = re.search(r'opaque="([^"]*)"', www)
        qop = "auth" if re.search(r'qop="?[^",]*auth', www) else None
        ha1, ha2 = _md5(f"{self.user}:{realm}:{self.password}"), _md5(f"{method}:{uri}")
        val = f'Digest username="{self.user}", realm="{realm}", nonce="{nonce}", uri="{uri}", algorithm=MD5'
        if qop:
            self.nc += 1
            nc, cnonce = f"{self.nc:08x}", _hex()
            val += f', response="{_md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")}", qop={qop}, nc={nc}, cnonce="{cnonce}"'
        else:
            val += f', response="{_md5(f"{ha1}:{nonce}:{ha2}")}"'
        if opaque:
            val += f', opaque="{opaque.group(1)}"'
        return ("Proxy-Authorization" if proxy else "Authorization", val)

    async def request(self, method: str, ruri: str, hdrs: list, body: str = "", timeout: float = 32,
                      on_prov=None) -> tuple[Msg, str]:
        branch = "z9hG4bK" + _hex()
        text = build(f"{method} {ruri} SIP/2.0",
                     [("Via", f"SIP/2.0/WSS {self.host};branch={branch};rport"), ("Max-Forwards", "70")] + hdrs, body)
        q: asyncio.Queue = asyncio.Queue()
        self.pending[branch] = q
        try:
            await self._send(text)
            while True:
                r = await asyncio.wait_for(q.get(), timeout)
                if r.code < 200:
                    if on_prov:
                        on_prov(r)
                    continue
                return r, branch
        finally:
            self.pending.pop(branch, None)

    def response(self, req: Msg, code: int, reason: str, extra: list | None = None, body: str = "",
                 to_tag: str = "") -> str:
        hdrs = [("Via", v) for v in req.all("via")]
        to = req.get("to")
        if to_tag and not tag_of(to):
            to += f";tag={to_tag}"
        hdrs += [("From", req.get("from")), ("To", to), ("Call-ID", req.get("call-id")), ("CSeq", req.get("cseq")),
                 ("User-Agent", UA)] + (extra or [])
        if body:
            hdrs.append(("Content-Type", "application/sdp"))
        return build(f"SIP/2.0 {code} {reason}", hdrs, body)

    async def reader(self):
        async for raw in self.ws:
            if isinstance(raw, bytes):
                raw = raw.decode(errors="replace")
            if not raw.strip():
                continue
            self._dump("← server", raw)
            try:
                m = Msg(raw)
            except Exception:
                continue
            if m.is_response:
                q = self.pending.get(m.branch)
                if q:
                    q.put_nowait(m)
                elif m.code // 100 == 2 and m.cseq_method == "INVITE" and m.get("call-id") in self.acks:
                    await self._send(self.acks[m.get("call-id")])
            else:
                asyncio.create_task(self.on_request(m))

    # --- ro'yxatdan o'tish ---
    async def register(self, expires: int = EXPIRES, wildcard: bool = False) -> bool:
        """wildcard=True: "Contact: *" + Expires: 0 — shu raqamdagi BARCHA eski ulanishlarni o'chiradi (tarmoq
        almashsa yoki servis qayta ishga tushsa, eski ulanish 2 daqiqa 403 bermasin)."""
        auth = None
        for _ in range(3):
            self.reg_cseq += 1
            hdrs = [("To", self.aor), ("From", f"{self.aor};tag={self.reg_tag}"), ("Call-ID", self.reg_call_id),
                    ("CSeq", f"{self.reg_cseq} REGISTER"),
                    ("Contact", "*" if wildcard else f"{self.contact};expires={expires}"),
                    ("Expires", "0" if wildcard else str(expires)), ("Allow", ALLOW), ("Supported", "path, outbound"), ("User-Agent", UA)]
            if auth:
                hdrs.append(auth)
            r, _ = await self.request("REGISTER", f"sip:{self.domain}", hdrs, timeout=10)
            if r.code in (401, 407):
                auth = self._auth(r, "REGISTER", f"sip:{self.domain}")
                continue
            if r.code == 200:
                if wildcard or expires == 0:
                    return True
                if not self.registered.is_set():
                    log(f"✅ Ro'yxatdan o'tdi: {self.user}@{self.domain} (WebSocket)")
                self.registered.set()
                return True
            if not wildcard:
                log(f"❌ REGISTER rad etildi: {r.code} {r.reason}")
            return False
        if not wildcard:
            log("❌ REGISTER: parol qabul qilinmadi (401) — SIP_IN_PASS ni tekshiring")
        return False

    # --- kiruvchi so'rovlar ---
    async def on_request(self, req: Msg):
        cid = req.get("call-id")
        call = self.call
        in_dialog = call is not None and call.call_id == cid
        if req.method == "OPTIONS":
            await self._send(self.response(req, 200, "OK", [("Allow", ALLOW), ("Accept", "application/sdp")]))
        elif req.method == "INVITE":
            if in_dialog:                                   # re-INVITE — o'sha SDP bilan tasdiqlaymiz
                self._reoffer(call, req, "re-INVITE")
                await self._send(self.response(req, 200, "OK", [("Contact", self.contact)], call.local_sdp,
                                               to_tag=tag_of(call.local)))
            elif call is not None:
                await self._send(self.response(req, 486, "Busy Here", to_tag=_hex()))
            else:
                await self.on_invite(req)
        elif req.method == "ACK":
            if in_dialog:
                call.acked.set()
        elif req.method == "BYE":
            await self._send(self.response(req, 200, "OK"))
            if in_dialog:
                why = "; ".join(f"{k}: {v}" for k, v in req.headers
                                if k.lower() in ("reason", "x-asterisk-hangupcause", "x-asterisk-hangupcausecode"))
                log("  Mijoz go'shakni qo'ydi (BYE)" + (f" — {why}" if why else ""))
                await call.hangup(send_bye=False)
        elif req.method == "CANCEL":
            await self._send(self.response(req, 200, "OK"))
            if in_dialog and not call.acked.is_set():
                log("  Qo'ng'iroq bekor qilindi (CANCEL)")
                await call.hangup(send_bye=False)
        elif req.method == "UPDATE" and in_dialog and req.body.strip():
            self._reoffer(call, req, "UPDATE")
            await self._send(self.response(req, 200, "OK", [("Contact", self.contact)], call.local_sdp))
        else:                                               # INFO, NOTIFY, UPDATE, MESSAGE...
            await self._send(self.response(req, 200, "OK"))

    def _reoffer(self, call: "Call", req: Msg, what: str):
        log(f"  {what} keldi (qo'ng'iroq o'rtasida server sozlamani yangiladi)")
        if call.mode == "rtp" and call.rtp and req.body.strip():
            ip, port, _, _ = RTP.parse_sdp(req.body)
            call.rtp.retarget(ip, port)

    async def on_invite(self, req: Msg):
        number = number_of(req.get("from"))
        log(f"📞 Kiruvchi qo'ng'iroq ({self.user} raqamiga): {number or '(raqamsiz)'}")
        await self._send(self.response(req, 100, "Trying"))
        mode = "rtp" if RTP.is_plain_rtp(req.body) else "webrtc"
        log(f"  Ovoz rejimi: {'oddiy RTP (G.711)' if mode == 'rtp' else 'WebRTC'}")
        log(f"  [sdp] server taklifi: {sdp_summary(req.body)}")
        call = Call(self, "in", number, mode)
        self.call = call
        call.call_id = req.get("call-id")
        to_tag = _hex()
        call.local = f"{req.get('to')};tag={to_tag}" if not tag_of(req.get("to")) else req.get("to")
        call.remote = req.get("from")
        call.target = uri_of(req.get("contact")) or uri_of(req.get("from"))
        try:
            await call.make_answer(req.body)
        except Exception as e:
            log(f"  ❌ SDP qabul qilinmadi: {e!r}")
            await self._send(self.response(req, 488, "Not Acceptable Here", to_tag=to_tag))
            await call.hangup(send_bye=False)
            return
        ok = self.response(req, 200, "OK", [("Contact", self.contact), ("Allow", ALLOW)], call.local_sdp,
                           to_tag=to_tag)
        await self._send(ok)
        log("  Javob berildi (200 OK) — bot ulanmoqda")
        call.tasks.append(asyncio.create_task(self._retransmit_ok(call, ok)))
        call.tasks.append(asyncio.create_task(call.run_bot()))

    async def _retransmit_ok(self, call: Call, ok: str):
        delay = 0.5
        for _ in range(7):
            try:
                await asyncio.wait_for(call.acked.wait(), delay)
                return
            except asyncio.TimeoutError:
                if call.ended.is_set():
                    return
                await self._send(ok)
                delay = min(delay * 2, 4)
        if not call.acked.is_set():
            log("  ⚠ ACK kelmadi — ovoz baribir boshlanishi mumkin")

    # --- chiquvchi (sinov) ---
    async def dial(self, number: str, direction: str = "out") -> Call | None:
        pref = _s("SIP_MEDIA", "auto").lower()          # auto | webrtc | rtp
        modes = {"rtp": ["rtp"], "webrtc": ["webrtc"]}.get(pref, ["webrtc", "rtp"])
        for i, mode in enumerate(modes):
            call, code = await self._dial_once(number, mode, direction)
            if call:
                return call
            if code == 488 and i + 1 < len(modes):
                log("  ↻ Server WebRTC ovozni qabul qilmadi — oddiy RTP (G.711) bilan qayta urinilmoqda")
                continue
            break
        return None

    async def _dial_once(self, number: str, mode: str, direction: str = "out") -> tuple[Call | None, int]:
        # "out" — bot chiquvchi salom bilan boshlaydi (o'zini tanishtiradi); "in" — kiruvchi salomi (sinov)
        call = Call(self, "in" if direction == "in" else "out", number, mode)
        self.call = call
        await call.make_offer()
        ruri = f"sip:{number}@{self.domain}"
        call.local = f"{self.aor};tag={_hex()}"
        to = f"<{ruri}>"
        auth = None
        code = 0
        log(f"📞 Qo'ng'iroq qilinmoqda: {number} ({'WebRTC' if mode == 'webrtc' else 'oddiy RTP'})")
        for _ in range(3):
            call.cseq += 1
            hdrs = [("From", call.local), ("To", to), ("Call-ID", call.call_id), ("CSeq", f"{call.cseq} INVITE"),
                    ("Contact", self.contact), ("Allow", ALLOW), ("Supported", "outbound"), ("User-Agent", UA),
                    ("Content-Type", "application/sdp")]
            if auth:
                hdrs.append(auth)
            r, branch = await self.request("INVITE", ruri, hdrs, call.local_sdp, timeout=90,
                                           on_prov=lambda p: log(f"  … {p.code} {p.reason}"))
            code = r.code
            if r.code >= 300:                               # xato javobga ACK (o'sha branch)
                ack = build(f"ACK {ruri} SIP/2.0",
                            [("Via", f"SIP/2.0/WSS {self.host};branch={branch};rport"), ("Max-Forwards", "70"),
                             ("From", call.local), ("To", r.get("to")), ("Call-ID", call.call_id),
                             ("CSeq", f"{call.cseq} ACK")])
                await self._send(ack)
            if r.code in (401, 407) and auth is None:
                auth = self._auth(r, "INVITE", ruri)
                continue
            if r.code // 100 == 2:
                call.remote = r.get("to")
                call.target = uri_of(r.get("contact")) or ruri
                ack = build(f"ACK {call.target} SIP/2.0",
                            [("Via", f"SIP/2.0/WSS {self.host};branch=z9hG4bK{_hex()};rport"), ("Max-Forwards", "70"),
                             ("From", call.local), ("To", call.remote), ("Call-ID", call.call_id),
                             ("CSeq", f"{call.cseq} ACK"), ("User-Agent", UA)])
                self.acks[call.call_id] = ack
                await self._send(ack)
                call.acked.set()
                log(f"  [sdp] server javobi: {sdp_summary(r.body)}")
                await call.apply_answer(r.body)
                log("  Ko'tarildi (200 OK) — bot ulanmoqda")
                call.tasks.append(asyncio.create_task(call.run_bot()))
                return call, 200
            log(f"  ❌ Qo'ng'iroq bo'lmadi: {r.code} {r.reason}")
            for k, v in r.headers:                          # sabab odatda Warning/Reason sarlavhasida
                if k.lower() in ("warning", "reason", "x-asterisk-hangupcause", "x-asterisk-hangupcausecode"):
                    log(f"     {k}: {v}")
            break
        await call.hangup(send_bye=False)
        return None, code

    async def send_bye(self, call: Call):
        auth = None
        for _ in range(2):
            call.cseq += 1
            hdrs = [("From", call.local), ("To", call.remote), ("Call-ID", call.call_id),
                    ("CSeq", f"{call.cseq} BYE"), ("User-Agent", UA)]
            if auth:
                hdrs.append(auth)
            r, _ = await self.request("BYE", call.target, hdrs, timeout=8)
            if r.code in (401, 407) and auth is None:
                auth = self._auth(r, "BYE", call.target)
                continue
            return

    # --- asosiy sikl ---
    async def run(self, dial_number: str = "", forever: bool = False):
        backoff = 2
        while True:
            try:
                async with websockets.connect(self.url, subprotocols=["sip"], open_timeout=15,
                                              ping_interval=20, ping_timeout=20, max_size=2 ** 20) as ws:
                    self.ws = ws
                    log(f"WebSocket ulandi ({self.user}): {self.url}")
                    rd = asyncio.create_task(self.reader())
                    try:                                        # eski (o'lik) ulanishlarni tozalash
                        if await asyncio.wait_for(self.register(wildcard=True), 10):
                            log(f"  {self.user}: eski ulanishlar tozalandi")
                    except Exception:
                        pass
                    if not await self.register():
                        rd.cancel()
                        if not forever:
                            return 2
                        log(f"  {self.user}: 30 s dan keyin qayta urinaman (403 bo'lsa — eski ulanish muddati "
                            f"tugashi kerak, ≤{EXPIRES} s)")
                        backoff = 30
                        raise ConnectionError("register")
                    backoff = 2
                    if dial_number:
                        call = await self.dial(dial_number)
                        if call:
                            await call.ended.wait()
                        await self.register(expires=0)
                        rd.cancel()
                        return 0
                    log(f"Kiruvchi qo'ng'iroqlar kutilmoqda ({self.user})…")
                    while not rd.done():
                        done, _ = await asyncio.wait({rd}, timeout=EXPIRES * 0.8)
                        if not done:
                            await self.register()
                    rd.result()
            except (OSError, websockets.WebSocketException, asyncio.TimeoutError) as e:
                if str(e) != "register":
                    log(f"⚠ WebSocket uzildi ({self.user}): {type(e).__name__}: {e} — {backoff} s dan keyin qayta ulanadi")
            finally:
                self.registered.clear()
                if self.call:
                    await self.call.hangup(send_bye=False)
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, 60) if backoff < 30 else 30


# ─────────────────────────── Servis: ikki liniya + boshqaruv porti ───────────────────────────

async def control(r: asyncio.StreamReader, w: asyncio.StreamWriter, ua: SipUA):
    """--call mijozi: {"call": "901234567"} — fondagi servis o'zi qo'ng'iroq qiladi (ikkinchi REGISTER yo'q → 403 yo'q).
    Mijoz uzilsa (Ctrl+C) — go'shak BYE bilan qo'yiladi."""
    try:
        req = json.loads((await asyncio.wait_for(r.readline(), 5)).decode() or "{}")
        number = re.sub(r"[^0-9+]", "", str(req.get("call", "")))
        if not number:
            w.write("XATO: raqam yo'q\n".encode())
            return
        if not ua.registered.is_set():
            w.write(f"XATO: chiquvchi liniya ({ua.user}) hali ro'yxatdan o'tmagan\n".encode())
            return
        if ua.call:
            w.write(f"XATO: {ua.user} liniyasida hozir qo'ng'iroq bor — tugashini kuting\n".encode())
            return
        _SUBS.add(w)
        call = await ua.dial(number, "in" if req.get("dir") == "in" else "out")
        if call:
            gone = asyncio.create_task(r.read())                # b"" — mijoz uzildi
            ended = asyncio.create_task(call.ended.wait())
            done, _ = await asyncio.wait({gone, ended}, return_when=asyncio.FIRST_COMPLETED)
            if gone in done and not call.ended.is_set():
                log("  Sinov to'xtatildi (Ctrl+C) — go'shak qo'yilmoqda")
                await call.hangup(send_bye=True)
            for t in (gone, ended):
                t.cancel()
    except Exception as e:
        try:
            w.write(f"XATO: {e!r}\n".encode())
        except Exception:
            pass
    finally:
        _SUBS.discard(w)
        try:
            w.write(b"__END__\n")
            await w.drain()
            w.close()
        except Exception:
            pass


async def serve(uas: list[SipUA], out_ua: SipUA):
    try:
        await asyncio.start_server(lambda r, w: control(r, w, out_ua), "127.0.0.1", CONTROL_PORT)
    except OSError as e:
        log(f"⚠ boshqaruv porti {CONTROL_PORT} band: {e} — --call sinovi servis orqali ishlamaydi")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except (NotImplementedError, RuntimeError):
            pass
    tasks = [asyncio.create_task(ua.run(forever=True)) for ua in uas]
    await stop.wait()
    log("To'xtatilmoqda: qo'ng'iroqlar yopiladi, raqamlardan chiqiladi (unregister)")
    for ua in uas:
        try:
            if ua.call:
                await asyncio.wait_for(ua.call.hangup(send_bye=True), 4)
            if ua.registered.is_set() and ua.ws is not None:
                await asyncio.wait_for(ua.register(expires=0), 4)
        except Exception:
            pass
    for t in tasks:
        t.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)


async def client_call(number: str) -> int | None:
    """Servis ishlayotgan bo'lsa — qo'ng'iroqni unga topshiradi. Servis yo'q — None (o'zimiz qilamiz)."""
    try:
        r, w = await asyncio.open_connection("127.0.0.1", CONTROL_PORT)
    except OSError:
        return None
    print(f"  (fondagi sun-wss servisi orqali; to'xtatish — Ctrl+C)", flush=True)
    w.write(json.dumps({"call": number}).encode() + b"\n")
    await w.drain()
    rc = 0
    while True:
        line = await r.readline()
        if not line or line.strip() == b"__END__":
            break
        text = line.decode(errors="replace")
        if text.startswith("XATO"):
            rc = 1
        print(text, end="", flush=True)
    return rc


def main():
    ap = argparse.ArgumentParser(description="SUN-HIGHTECH WebSocket-SIP ko'prigi")
    ap.add_argument("--call", default="", help="sinov: shu raqamga qo'ng'iroq qilish (masalan 901234567)")
    a = ap.parse_args()
    number = re.sub(r"[^0-9+]", "", a.call)
    if number:
        try:
            rc = asyncio.run(client_call(number))
        except KeyboardInterrupt:
            print("\n  to'xtatildi (go'shak qo'yiladi)")
            sys.exit(0)
        if rc is not None:
            sys.exit(rc)
    server, user, pw = _s("SIP_IN_SERVER"), _s("SIP_IN_USER"), _s("SIP_IN_PASS")
    if not (server and user and pw):
        sys.exit("  .env da SIP_IN_SERVER / SIP_IN_USER / SIP_IN_PASS to'liq emas (python sozlash_linux.py)")
    url = _s("SIP_WSS_URL")
    in_ua = SipUA(server, user, pw, url)
    o_user, o_pw = _s("SIP_OUT_USER"), _s("SIP_OUT_PASS")
    out_ua = in_ua
    if o_user and o_pw and o_user != user:
        out_ua = SipUA(_s("SIP_OUT_SERVER") or server, o_user, o_pw, url)
    log(f"SUN-HIGHTECH WebSocket ko'prigi: kiruvchi {in_ua.user}, chiquvchi {out_ua.user} "
        f"@{in_ua.domain} → bot {BRIDGE_HOST}:{BRIDGE_PORT}")
    try:
        if number:                                          # servis ishlamayapti — o'zimiz ulanamiz
            sys.exit(asyncio.run(out_ua.run(number)))
        uas = [in_ua] + ([out_ua] if out_ua is not in_ua else [])
        asyncio.run(serve(uas, out_ua))
    except KeyboardInterrupt:
        print("\n  to'xtatildi")


if __name__ == "__main__":
    main()
