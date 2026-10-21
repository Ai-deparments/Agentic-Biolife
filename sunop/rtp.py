"""
Oddiy RTP ovoz (shifrsiz, G.711) — PBX'dagi raqam WebRTC emas, oddiy SIP (MicroSIP kabi) qilib sozlangan bo'lsa.
sun_wss.py ishlatadi: signalizatsiya baribir WebSocket orqali, ovoz esa to'g'ridan-to'g'ri UDP RTP.

  - G.711 A-law/µ-law (numpy jadvallari; audioop Python 3.13+ da yo'q) — Sun g711.c algoritmi
  - STUN (tashqi IP:port ni bilish, SDP'ga yozish uchun)
  - symmetric RTP: birinchi kelgan paket manziliga javob beradi (NAT uchun), darhol "sukut" yuborib NAT'ni ochadi
"""

import asyncio
import os
import random
import re
import socket
import struct

import numpy as np

# ─────────────────────────── G.711 ───────────────────────────

_SEG_AEND = [0x1F, 0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF]
_SEG_UEND = [0x3F, 0x7F, 0xFF, 0x1FF, 0x3FF, 0x7FF, 0xFFF, 0x1FFF]


def _seg(val: int, table: list[int]) -> int:
    for i, end in enumerate(table):
        if val <= end:
            return i
    return len(table)


def _lin2alaw(pcm: int) -> int:
    pcm >>= 3
    if pcm >= 0:
        mask = 0xD5
    else:
        mask = 0x55
        pcm = -pcm - 1
    seg = _seg(pcm, _SEG_AEND)
    if seg >= 8:
        return 0x7F ^ mask
    aval = seg << 4
    aval |= ((pcm >> 1) if seg < 2 else (pcm >> seg)) & 0x0F
    return aval ^ mask


def _lin2ulaw(pcm: int) -> int:
    pcm >>= 2
    if pcm < 0:
        pcm, mask = -pcm, 0x7F
    else:
        mask = 0xFF
    pcm = min(pcm, 8159) + 0x21
    seg = _seg(pcm, _SEG_UEND)
    if seg >= 8:
        return 0x7F ^ mask
    return ((seg << 4) | ((pcm >> (seg + 1)) & 0x0F)) ^ mask


def _alaw2lin(a: int) -> int:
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


_ALL = np.arange(-32768, 32768)
ENC = {8: np.array([_lin2alaw(int(v)) for v in _ALL], dtype=np.uint8),
       0: np.array([_lin2ulaw(int(v)) for v in _ALL], dtype=np.uint8)}
DEC = {8: np.array([_alaw2lin(i) for i in range(256)], dtype="<i2"),
       0: np.array([_ulaw2lin(i) for i in range(256)], dtype="<i2")}
NAMES = {8: "PCMA", 0: "PCMU"}


def encode(pt: int, pcm: bytes) -> bytes:
    s = np.frombuffer(pcm, dtype="<i2").astype(np.int32) + 32768
    return ENC[pt][s].tobytes()


def decode(pt: int, data: bytes) -> bytes:
    return DEC[pt][np.frombuffer(data, dtype=np.uint8)].tobytes()


# ─────────────────────────── SDP ───────────────────────────

def is_plain_rtp(sdp: str) -> bool:
    m = re.search(r"^m=audio\s+\d+\s+(\S+)", sdp or "", re.M)
    return bool(m) and "SAVP" not in m.group(1).upper() and "TLS" not in m.group(1).upper()


def parse_sdp(sdp: str) -> tuple[str, int, list[int], int | None]:
    """(ip, port, [payload turlari], telephone-event pt)"""
    ip = ""
    for m in re.finditer(r"^c=IN IP4 (\S+)", sdp, re.M):
        ip = m.group(1)                 # media darajasidagi c= sessiyanikidan keyin keladi — oxirgisi to'g'ri
    m = re.search(r"^m=audio\s+(\d+)\s+\S+\s+([\d ]+)", sdp, re.M)
    port = int(m.group(1)) if m else 0
    pts = [int(x) for x in m.group(2).split()] if m else []
    te = re.search(r"^a=rtpmap:(\d+)\s+telephone-event/8000", sdp, re.M | re.I)
    return ip, port, pts, (int(te.group(1)) if te else None)


def build_sdp(ip: str, port: int, pts: list[int], te: int | None) -> str:
    sid = random.randint(10 ** 9, 2 * 10 ** 9)
    fmt = pts + ([te] if te is not None else [])
    lines = ["v=0", f"o=- {sid} {sid} IN IP4 {ip}", "s=SunHightech", f"c=IN IP4 {ip}", "t=0 0",
             f"m=audio {port} RTP/AVP {' '.join(map(str, fmt))}"]
    lines += [f"a=rtpmap:{p} {NAMES[p]}/8000" for p in pts]
    if te is not None:
        lines += [f"a=rtpmap:{te} telephone-event/8000", f"a=fmtp:{te} 0-16"]
    lines += ["a=ptime:20", "a=sendrecv"]
    return "\r\n".join(lines) + "\r\n"


# ─────────────────────────── RTP sessiya ───────────────────────────

class _Proto(asyncio.DatagramProtocol):
    def __init__(self, owner: "RtpSession"):
        self.owner = owner

    def datagram_received(self, data, addr):
        self.owner._on_packet(data, addr)


class RtpSession:
    """UDP RTP: botga ketadigan 320 baytli slin kadrlarni on_audio(pcm) ga beradi; source() dan olib yuboradi."""

    def __init__(self, on_audio, source, log=print):
        self.on_audio, self.source, self.log = on_audio, source, log
        self.transport = None
        self.local_port = 0
        self.public = ("", 0)
        self.remote: tuple[str, int] | None = None
        self.latched = False
        self.pt = 8
        self.seq = random.randint(0, 65535)
        self.ts = random.randint(0, 2 ** 31)
        self.ssrc = random.randint(1, 2 ** 31)
        self._stun_fut: asyncio.Future | None = None
        self._stun_tid = b""
        self._task: asyncio.Task | None = None
        self.rx_packets = 0
        self.last_rx = 0.0
        self._gap_logged = False

    async def open(self, server_host: str):
        loop = asyncio.get_running_loop()
        self.transport, _ = await loop.create_datagram_endpoint(lambda: _Proto(self), local_addr=("0.0.0.0", 0))
        self.local_port = self.transport.get_extra_info("sockname")[1]
        lip = _local_ip(server_host)
        self.public = (lip, self.local_port)
        stun = os.getenv("SIP_STUN", "stun:stun.l.google.com:19302").strip()
        if stun:
            got = await self._stun(stun)
            if got:
                self.public = got
        self.log(f"  [rtp] mahalliy port {self.local_port}, SDP'da: {self.public[0]}:{self.public[1]}")

    async def _stun(self, url: str):
        m = re.match(r"(?:stun:)?([^:]+)(?::(\d+))?", url)
        host, port = m.group(1), int(m.group(2) or 3478)
        try:
            addr = (socket.gethostbyname(host), port)
        except OSError:
            return None
        self._stun_tid = os.urandom(12)
        self._stun_fut = asyncio.get_running_loop().create_future()
        req = struct.pack("!HHI", 0x0001, 0, 0x2112A442) + self._stun_tid
        for _ in range(3):
            self.transport.sendto(req, addr)
            try:
                return await asyncio.wait_for(asyncio.shield(self._stun_fut), 0.7)
            except asyncio.TimeoutError:
                continue
        self.log("  [rtp] ⚠ STUN javob bermadi — SDP'ga mahalliy IP yoziladi (symmetric RTP baribir yordam beradi)")
        return None

    def _stun_parse(self, data: bytes):
        pos = 20
        while pos + 4 <= len(data):
            atype, alen = struct.unpack("!HH", data[pos:pos + 4])
            val = data[pos + 4:pos + 4 + alen]
            if atype in (0x0020, 0x0001) and len(val) >= 8 and val[1] == 1:
                port = struct.unpack("!H", val[2:4])[0]
                ip = struct.unpack("!I", val[4:8])[0]
                if atype == 0x0020:
                    port ^= 0x2112
                    ip ^= 0x2112A442
                return socket.inet_ntoa(struct.pack("!I", ip)), port
            pos += 4 + alen + ((4 - alen % 4) % 4)
        return None

    def _on_packet(self, data: bytes, addr):
        if len(data) >= 20 and data[:2] == b"\x01\x01" and data[8:20] == self._stun_tid:
            if self._stun_fut and not self._stun_fut.done():
                self._stun_fut.set_result(self._stun_parse(data))
            return
        if len(data) < 12 or (data[0] >> 6) != 2:
            return
        now = asyncio.get_running_loop().time()
        if not self.latched:                     # symmetric RTP: haqiqiy manba manzilga javob beramiz (NAT)
            self.log(f"  [rtp] ✅ serverdan ovoz kela boshladi: {addr[0]}:{addr[1]}")
            self.remote, self.latched = addr, True
        elif addr != self.remote:                # server boshqa portdan yubora boshladi — o'shanga ergashamiz
            self.log(f"  [rtp] ↪ ovoz manbasi o'zgardi: {self.remote[0]}:{self.remote[1]} → {addr[0]}:{addr[1]}")
            self.remote = addr
        if self._gap_logged:
            self.log(f"  [rtp] ovoz qayta keldi ({now - self.last_rx:.1f} s tanaffusdan keyin)")
            self._gap_logged = False
        self.last_rx = now
        pt = data[1] & 0x7F
        cc = data[0] & 0x0F
        off = 12 + cc * 4
        if data[0] & 0x10 and len(data) >= off + 4:
            off += 4 + struct.unpack("!H", data[off + 2:off + 4])[0] * 4
        payload = data[off:]
        if data[0] & 0x20 and payload:           # padding
            payload = payload[: -payload[-1]]
        if pt in DEC and payload:
            self.rx_packets += 1
            self.on_audio(decode(pt, payload))

    def start(self, remote_ip: str, remote_port: int, pt: int):
        self.pt = pt
        if not self.latched:
            self.remote = (remote_ip, remote_port)
        self._task = asyncio.create_task(self._tx())
        self._watch = asyncio.create_task(self._watchdog())

    async def _watchdog(self):
        await asyncio.sleep(4)
        if self.rx_packets == 0:
            self.log("  [rtp] ⚠ 4 s o'tdi, serverdan birorta ham ovoz paketi kelmadi. Biz yuboryapmiz "
                     f"({self.public[0]}:{self.public[1]} dan) — server javob ovozini bizga yubora olmayapti (NAT). "
                     "Yechim: PBX'da 300 ga rtp_symmetric=yes (yoki 300 ni WebRTC qilish).")
            return
        self.log(f"  [rtp] ovoz oqimi: 4 s da {self.rx_packets} paket keldi (normal ≈200)")
        loop = asyncio.get_running_loop()
        while True:                              # qo'ng'iroq davomida: serverdan ovoz to'xtasa — logga
            await asyncio.sleep(1)
            if self.latched and not self._gap_logged and loop.time() - self.last_rx > 3:
                self._gap_logged = True
                self.log(f"  [rtp] ⚠ serverdan ovoz 3 s dan beri kelmayapti (jami {self.rx_packets} paket)")

    def retarget(self, ip: str, port: int):
        """re-INVITE/UPDATE: server ovoz manzilini o'zgartirdi."""
        if ip and port and (ip, port) != self.remote:
            self.log(f"  [rtp] ↪ server yangi SDP yubordi: ovoz endi {ip}:{port} ga")
            self.remote, self.latched = (ip, port), False

    async def _tx(self):
        loop = asyncio.get_running_loop()
        t0 = loop.time()
        n = 0
        first = True
        while True:
            pcm = self.source()
            hdr = struct.pack("!BBHII", 0x80, (0x80 if first else 0) | self.pt, self.seq, self.ts, self.ssrc)
            if self.remote:
                self.transport.sendto(hdr + encode(self.pt, pcm), self.remote)
            first = False
            self.seq = (self.seq + 1) & 0xFFFF
            self.ts = (self.ts + 160) & 0xFFFFFFFF
            n += 1
            await asyncio.sleep(max(0.0, t0 + n * 0.02 - loop.time()))

    def close(self):
        for t in (self._task, getattr(self, "_watch", None)):
            if t:
                t.cancel()
        if self.transport:
            self.transport.close()


def _local_ip(host: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((host, 9))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()
