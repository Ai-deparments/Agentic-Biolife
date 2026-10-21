"""
SIP-over-WebSocket ro'yxatdan o'tish (REGISTER) sinovi.

Nega kerak: Sun-Hightech'ning PBX'i (dcregocloud.uz) faqat WebSocket (wss://...:8089/ws) orqali SIP qabul
qiladi (Odoo'dagi brauzer softfon ham shu orqali ishlaydi) — oddiy SIP (UDP/TCP 5060-5061) tashqariga yopiq.
Asterisk esa chiquvchi WebSocket ulanish orqali ro'yxatdan o'ta olmaydi (bu Asterisk'ning o'zida umuman yo'q
imkoniyat). Shuning uchun bu — alohida, to'g'ridan-to'g'ri Python bilan yozilgan SIP-over-WS mijoz: birinchi
qadam sifatida faqat REGISTER'ni sinaydi (parol to'g'rimi, server qanday javob beradi) — hali qo'ng'iroq va
audio bilan ishlamaydi, bu keyingi bosqich.

    python ws_sip_sinov.py

.env / sozlamalar.env'dan SIP_IN_SERVER/USER/PASS va SIP_OUT_SERVER/USER/PASS o'qiydi (bot ishlatgan xuddi
shu qiymatlar). Hech qanday parolni ekranga chiqarmaydi.
"""

import asyncio
import hashlib
import os
import re
import sys
import uuid

import websockets
from dotenv import load_dotenv

HERE = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(HERE, "sozlamalar.env"))
load_dotenv(os.path.join(HERE, ".env"))


def _md5(s: str) -> str:
    return hashlib.md5(s.encode()).hexdigest()


def _digest(user: str, realm: str, password: str, nonce: str, method: str, uri: str,
            qop: str | None = None, nc: str = "00000001", cnonce: str = "") -> str:
    ha1 = _md5(f"{user}:{realm}:{password}")
    ha2 = _md5(f"{method}:{uri}")
    if qop:
        # RFC 2617 qop="auth": javob HA1:nonce:nc:cnonce:qop:HA2 bo'yicha hisoblanadi (oddiy formuladan farqli).
        return _md5(f"{ha1}:{nonce}:{nc}:{cnonce}:{qop}:{ha2}")
    return _md5(f"{ha1}:{nonce}:{ha2}")


def _headers(msg: str) -> dict:
    out = {}
    for line in msg.split("\r\n")[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            out[k.strip()] = v.strip()
    return out


def _register_msg(user: str, domain: str, contact: str, call_id: str, cseq: int, branch: str, tag: str,
                   auth: str | None = None, expires: int = 60) -> str:
    lines = [
        f"REGISTER sip:{domain} SIP/2.0",
        f"Via: SIP/2.0/WSS {domain};branch={branch};rport",
        "Max-Forwards: 70",
        f"To: <sip:{user}@{domain}>",
        f"From: <sip:{user}@{domain}>;tag={tag}",
        f"Call-ID: {call_id}",
        f"CSeq: {cseq} REGISTER",
        f"Contact: <{contact}>",
        f"Expires: {expires}",
        "Allow: INVITE, ACK, CANCEL, BYE, OPTIONS, INFO, UPDATE",
        "Supported: outbound",
        "User-Agent: SunHightech-WS-Sinov/0.1",
    ]
    if auth:
        lines.append(auth)
    lines.append("Content-Length: 0")
    return "\r\n".join(lines) + "\r\n\r\n"


async def sinov(server: str, user: str, password: str, label: str) -> bool:
    ws_url = f"wss://{server}:8089/ws"
    contact = f"sip:{user}@{uuid.uuid4().hex[:12]}.invalid;transport=ws"
    call_id = str(uuid.uuid4())
    tag = uuid.uuid4().hex[:16]
    print(f"\n  [{label}] {ws_url} (foydalanuvchi {user}, parol: {len(password)} belgi, "
          f"boshi '{password[:2]}***', oxiri '***{password[-2:]}')")
    try:
        async with websockets.connect(ws_url, subprotocols=["sip"], open_timeout=10) as ws:
            print(f"  [{label}] ✅ WebSocket ulandi (subprotocol: {ws.subprotocol})")
            branch = "z9hG4bK" + uuid.uuid4().hex[:16]
            await ws.send(_register_msg(user, server, contact, call_id, 1, branch, tag))
            resp = await asyncio.wait_for(ws.recv(), timeout=10)
            status = resp.split("\r\n", 1)[0]
            print(f"  [{label}] 1-javob: {status}")

            if " 401 " in status or " 407 " in status:
                h = _headers(resp)
                www = h.get("WWW-Authenticate") or h.get("Proxy-Authenticate", "")
                m_realm = re.search(r'realm="([^"]+)"', www)
                m_nonce = re.search(r'nonce="([^"]+)"', www)
                if not (m_realm and m_nonce):
                    print(f"  [{label}] ❌ 401/407 keldi, lekin realm/nonce topilmadi:\n    {www}")
                    return False
                realm, nonce = m_realm.group(1), m_nonce.group(1)
                m_qop = re.search(r'qop="?([^",]+)"?', www)
                qop = "auth" if (m_qop and "auth" in m_qop.group(1)) else None
                m_opaque = re.search(r'opaque="([^"]+)"', www)
                opaque = m_opaque.group(1) if m_opaque else None
                uri = f"sip:{server}"
                nc = "00000001"
                cnonce = uuid.uuid4().hex[:16] if qop else ""
                rhash = _digest(user, realm, password, nonce, "REGISTER", uri, qop=qop, nc=nc, cnonce=cnonce)
                auth = (f'Authorization: Digest username="{user}", realm="{realm}", nonce="{nonce}", '
                        f'uri="{uri}", response="{rhash}", algorithm=MD5')
                if opaque:
                    auth += f', opaque="{opaque}"'
                if qop:
                    auth += f', qop={qop}, nc={nc}, cnonce="{cnonce}"'
                branch2 = "z9hG4bK" + uuid.uuid4().hex[:16]
                await ws.send(_register_msg(user, server, contact, call_id, 2, branch2, tag, auth=auth))
                resp2 = await asyncio.wait_for(ws.recv(), timeout=10)
                status2 = resp2.split("\r\n", 1)[0]
                print(f"  [{label}] auth'dan keyingi javob: {status2}")
                if " 200 " in status2:
                    print(f"  [{label}] ✅✅✅ RO'YXATDAN O'TDI!")
                    return True
                print(f"  [{label}] ❌ Rad etildi. To'liq javob:")
                print("\n".join("    " + ln for ln in resp2.split("\r\n") if ln))
                return False

            if " 200 " in status:
                print(f"  [{label}] ✅✅✅ RO'YXATDAN O'TDI (auth so'ralmadi)!")
                return True

            print(f"  [{label}] ❌ Kutilmagan javob. To'liq:")
            print("\n".join("    " + ln for ln in resp.split("\r\n") if ln))
            return False
    except asyncio.TimeoutError:
        print(f"  [{label}] ❌ Javob kelmadi (timeout) — server SIP-over-WS'ni bu shaklda kutmayotgan bo'lishi mumkin")
        return False
    except Exception as e:
        print(f"  [{label}] ❌ Xato: {type(e).__name__}: {e}")
        return False


async def main():
    s_in, u_in, p_in = (os.getenv(k, "").strip() for k in ("SIP_IN_SERVER", "SIP_IN_USER", "SIP_IN_PASS"))
    s_out = os.getenv("SIP_OUT_SERVER", "").strip() or s_in
    u_out, p_out = (os.getenv(k, "").strip() for k in ("SIP_OUT_USER", "SIP_OUT_PASS"))

    print("  SIP-over-WebSocket REGISTER sinovi (audio yo'q, faqat ro'yxatdan o'tish)")
    ok_in = ok_out = False
    if s_in and u_in and p_in:
        ok_in = await sinov(s_in, u_in, p_in, "KIRUVCHI(206)")
    else:
        print("  ⚠ SIP_IN_SERVER/USER/PASS to'liq emas — o'tkazib yuborildi")
    if s_out and u_out and p_out:
        ok_out = await sinov(s_out, u_out, p_out, "CHIQUVCHI(204)")
    else:
        print("  ⚠ SIP_OUT_SERVER/USER/PASS to'liq emas — o'tkazib yuborildi")

    print(f"\n  Natija: kiruvchi={'✅' if ok_in else '❌'}  chiquvchi={'✅' if ok_out else '❌'}")
    sys.exit(0 if (ok_in or ok_out) else 1)


if __name__ == "__main__":
    asyncio.run(main())
