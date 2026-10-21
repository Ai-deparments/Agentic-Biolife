"""
Oddiy SIP (UDP 5060) orqali REGISTER sinovi — Asterisk "Rejected" desa, server aynan nima javob berganini ko'rsatadi.
Parolni ekranga chiqarmaydi. .env dagi SIP_IN_SERVER / SIP_IN_USER / SIP_IN_PASS ni ishlatadi.

    python udp_sip_sinov.py
"""

import os
import re
import socket
import sys
import uuid

from ws_sip_sinov import _digest, _headers  # xuddi shu (RFC test-vektori bilan tekshirilgan) digest

PORT = int(os.getenv("SIP_PORT", "5060") or 5060)


def _local_ip(server: str) -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect((server, PORT))
        return s.getsockname()[0]
    finally:
        s.close()


def _msg(user, domain, lip, lport, call_id, cseq, tag, auth=None):
    branch = "z9hG4bK" + uuid.uuid4().hex[:16]
    lines = [
        f"REGISTER sip:{domain} SIP/2.0",
        f"Via: SIP/2.0/UDP {lip}:{lport};branch={branch};rport",
        "Max-Forwards: 70",
        f"To: <sip:{user}@{domain}>",
        f"From: <sip:{user}@{domain}>;tag={tag}",
        f"Call-ID: {call_id}",
        f"CSeq: {cseq} REGISTER",
        f"Contact: <sip:{user}@{lip}:{lport}>",
        "Expires: 60",
        "User-Agent: SunHightech-UDP-Sinov/0.1",
    ]
    if auth:
        lines.append(auth)
    lines.append("Content-Length: 0")
    return ("\r\n".join(lines) + "\r\n\r\n").encode()


def _show(resp: str):
    print("\n".join("    " + ln for ln in resp.split("\r\n") if ln))


def main():
    server = os.getenv("SIP_IN_SERVER", "").strip().split(":")[0]
    user = os.getenv("SIP_IN_USER", "").strip()
    password = os.getenv("SIP_IN_PASS", "").strip()
    if not (server and user and password):
        sys.exit("  .env da SIP_IN_SERVER / SIP_IN_USER / SIP_IN_PASS to'liq emas")

    lip = _local_ip(server)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("0.0.0.0", 0))            # Asterisk 5060 da turibdi — biz boshqa portdan
    sock.settimeout(6)
    lport = sock.getsockname()[1]
    call_id, tag = str(uuid.uuid4()), uuid.uuid4().hex[:16]
    print(f"  UDP REGISTER: {user}@{server}:{PORT} (parol: {len(password)} belgi)  mahalliy {lip}:{lport}")

    def send_recv(cseq, auth=None):
        sock.sendto(_msg(user, server, lip, lport, call_id, cseq, tag, auth), (server, PORT))
        while True:
            data, _ = sock.recvfrom(65535)
            txt = data.decode(errors="replace")
            first = txt.split("\r\n", 1)[0]
            if " 100 " in first:          # Trying — asl javobni kutamiz
                continue
            return txt, first

    try:
        resp, st = send_recv(1)
    except socket.timeout:
        sys.exit("  ❌ Javob yo'q (timeout) — UDP 5060 bizning IP uchun hali yopiq")
    print(f"  1-javob: {st}")
    if " 401 " in st or " 407 " in st:
        h = _headers(resp)
        www = h.get("WWW-Authenticate") or h.get("Proxy-Authenticate", "")
        realm = re.search(r'realm="([^"]+)"', www).group(1)
        nonce = re.search(r'nonce="([^"]+)"', www).group(1)
        m_op = re.search(r'opaque="([^"]+)"', www)
        qop = "auth" if re.search(r'qop="?[^",]*auth', www) else None
        uri, nc, cnonce = f"sip:{server}", "00000001", uuid.uuid4().hex[:16]
        rh = _digest(user, realm, password, nonce, "REGISTER", uri, qop=qop, nc=nc, cnonce=cnonce)
        hdr = "Proxy-Authorization" if " 407 " in st else "Authorization"
        auth = (f'{hdr}: Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", '
                f'response="{rh}", algorithm=MD5')
        if m_op:
            auth += f', opaque="{m_op.group(1)}"'
        if qop:
            auth += f', qop={qop}, nc={nc}, cnonce="{cnonce}"'
        try:
            resp, st = send_recv(2, auth)
        except socket.timeout:
            sys.exit("  ❌ Auth'dan keyin javob kelmadi")
        print(f"  auth'dan keyingi javob: {st}")
    if " 200 " in st:
        print("  ✅✅✅ UDP orqali RO'YXATDAN O'TDI — parol va port to'g'ri, muammo Asterisk sozlamasida")
        # darhol bekor qilamiz (Expires: 0 emas, 60s da o'zi o'chadi) — Asterisk'ga xalaqit bermasin
        return
    print("  ❌ Rad etildi. Serverning to'liq javobi:")
    _show(resp)


if __name__ == "__main__":
    main()
