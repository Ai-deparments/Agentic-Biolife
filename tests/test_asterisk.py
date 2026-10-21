"""Asterisk sozlamalari: bitta/ikki liniya, Adamari bilan umumiy server va toza server."""

import os
import tempfile
from pathlib import Path

from sunop.asterisk_conf import has_transport, lines_from_env, render_extensions, render_pjsip, write_all

ENV1 = {"SIP_IN_SERVER": "cc233.utel.uz", "SIP_IN_USER": "101", "SIP_IN_PASS": "p1", "BRIDGE_PORT": "9093"}
ENV2 = dict(ENV1, SIP_OUT_USER="102", SIP_OUT_PASS="p2")

ADAMARI_PJSIP = """; Adamari Call Center — SIP provayder trunki (PJSIP).
[global]
type=global
user_agent=Adamari

[transport-udp]
type=transport
protocol=udp
bind=0.0.0.0:5060

[provider]
type=endpoint
context=from-provider
"""
ADAMARI_EXT = "[general]\nstatic=yes\n\n[from-provider]\nexten => s,1,Goto(bot,s,1)\n"


def test_liniyalar():
    assert [x["name"] for x in lines_from_env(ENV1)] == ["sun-in"]
    two = lines_from_env(ENV2)
    assert [x["name"] for x in two] == ["sun-in", "sun-out"] and two[1]["server"] == "cc233.utel.uz"
    same = dict(ENV1, SIP_OUT_USER="101", SIP_OUT_PASS="p1")
    assert len(lines_from_env(same)) == 1


def test_pjsip_matni():
    t = render_pjsip(ENV2, with_transport=False)
    assert "[transport-udp]" not in t and t.count("type=registration") == 2
    assert "client_uri=sip:102@cc233.utel.uz" in t and "context=sun-kiruvchi" in t and "line=yes" in t
    t2 = render_pjsip(dict(ENV1, PUBLIC_IP="1.2.3.4"), with_transport=True)
    assert "[transport-udp]" in t2 and "external_media_address=1.2.3.4" in t2


def test_dialplan():
    e = render_extensions(ENV1)
    assert "[sun-kiruvchi]" in e and "[sun-chiquvchi]" in e and "127.0.0.1:9093" in e
    assert "=out|${FILTER(0-9,${SUN_PHONE})}|${FILTER(0-9,${SUN_LEAD})}|${FILTER(0-9a-f,${SUN_JOB})}" in e
    assert "=in|${FILTER(0-9+,${CALLERID(num)})}||" in e
    assert "{{" not in e and "}}}" not in e


def test_adamari_bilan_umumiy_server():
    d = tempfile.mkdtemp()
    Path(d, "pjsip.conf").write_text(ADAMARI_PJSIP)
    Path(d, "extensions.conf").write_text(ADAMARI_EXT)
    assert has_transport(ADAMARI_PJSIP)
    rep = write_all(ENV2, d)
    pj = Path(d, "pjsip.conf").read_text()
    assert pj.startswith(ADAMARI_PJSIP.rstrip("\n")) and pj.rstrip().endswith("#include pjsip_sun.conf")
    assert "[transport-udp]" not in Path(d, "pjsip_sun.conf").read_text()
    ext = Path(d, "extensions.conf").read_text()
    assert "[from-provider]" in ext and "#include extensions_sun.conf" in ext
    write_all(ENV2, d)                                        # ikkinchi marta — include takrorlanmaydi
    assert Path(d, "pjsip.conf").read_text().count("#include pjsip_sun.conf") == 1
    if os.name == "posix":
        assert oct(os.stat(Path(d, "pjsip_sun.conf")).st_mode)[-3:] == "640"
    assert any("umumiy" in r for r in rep)


def test_toza_server():
    d = tempfile.mkdtemp()
    Path(d, "pjsip.conf").write_text(";[transport-udp]\n;type=transport\n; namuna fayl\n")
    Path(d, "extensions.conf").write_text("[general]\n[default]\nexten => 1,1,Answer()\n")
    write_all(ENV1, d)
    assert Path(d, "pjsip.conf.orig").exists()                  # faqat izohdan iborat edi — asos yozildi
    assert not Path(d, "extensions.conf.orig").exists()         # faol dialplan — o'chirilmaydi, include qo'shiladi
    ext = Path(d, "extensions.conf").read_text()
    assert "[default]" in ext and "#include extensions_sun.conf" in ext
    assert "[transport-udp]" in Path(d, "pjsip_sun.conf").read_text()
    assert "#include pjsip_sun.conf" in Path(d, "pjsip.conf").read_text()
    assert "rtpstart=10000" in Path(d, "rtp.conf").read_text()
    write_all(ENV1, d)                                        # qayta ishga tushirish — transport bizda qoladi
    assert "[transport-udp]" in Path(d, "pjsip_sun.conf").read_text()
    assert Path(d, "pjsip.conf").read_text().count("#include pjsip_sun.conf") == 1


def test_parol_va_qualify():
    t = render_pjsip(dict(ENV1, SIP_IN_PASS="ab;cd", SIP_QUALIFY="0"), with_transport=False)
    assert "password=ab\\;cd" in t and "qualify_frequency=0" in t


def test_pjsip_tiklanish_va_rtp_timeout():
    t = render_pjsip(ENV2, with_transport=False)
    assert t.count("auth_rejection_permanent=no") == 2 and t.count("fatal_retry_interval=60") == 2
    assert t.count("rtp_timeout=30") == 2                        # standart: 30 s media yo'q — uziladi
    # registratsiya bo'limida (endpoint emas) bo'lsin
    reg = t.split("type=registration", 1)[1].split("type=auth", 1)[0]
    assert "auth_rejection_permanent=no" in reg and "fatal_retry_interval=60" in reg
    ep = t.split("type=endpoint", 1)[1]
    assert "rtp_timeout=30" in ep.split("[sun-out", 1)[0]
    assert "rtp_timeout=45" in render_pjsip(dict(ENV1, SIP_RTP_TIMEOUT="45"), with_transport=False)
    assert "rtp_timeout" not in render_pjsip(dict(ENV1, SIP_RTP_TIMEOUT="0"), with_transport=False)


def test_dialplan_h_extension():
    e = render_extensions(dict(ENV1, CALLS_DIR="/var/lib/asterisk/calls_sun"))
    h = ('exten => h,1,ExecIf($["${CALL_UUID}" != ""]?'
         'Set(FILE(/var/lib/asterisk/calls_sun/${CALL_UUID}.cause)=${HANGUPCAUSE}))')
    assert e.count(h) == 2
    kir = e.split("[sun-bot-kiruvchi]", 1)[1].split("[sun-chiquvchi]", 1)[0]
    chiq = e.split("[sun-chiquvchi]", 1)[1]
    assert h in kir and h in chiq
    assert "FILTER(0-9+,${CALLERID(num)})" in kir                # shell injection himoyasi saqlangan


UBUNTU_MODULES = """;
; Asterisk configuration file
;
[modules]
autoload=yes
;
; Any modules that need to be loaded before the Asterisk core has been
; initialized (just after the logger initialization) can be loaded
; using 'preload'.
;preload => func_strings.so
noload => chan_alsa.so
;noload => chan_sip.so

[global]
noload => chan_sip.so
"""


def test_modules_noload():
    from sunop.asterisk_conf import NOLOAD_MODULES, ensure_noload
    d = tempfile.mkdtemp()
    p = Path(d, "modules.conf")
    p.write_text(UBUNTU_MODULES)
    ch = ensure_noload(p)
    assert any("[global]" in c and "chan_sip.so" in c for c in ch)
    text = p.read_text()
    mods = text.split("[modules]", 1)[1].split("[global]", 1)[0]
    glob = text.split("[global]", 1)[1]
    for m in NOLOAD_MODULES:
        assert f"noload => {m}" in mods, m
        assert text.splitlines().count(f"noload => {m}") == 1, m
    assert "noload" not in glob                                 # [global] ostidagi chan_sip olib tashlandi
    lines = mods.splitlines()
    assert lines[1] == "autoload=yes" and lines[2] == "noload => chan_sip.so"   # autoload dan keyin darhol
    assert "noload => chan_alsa.so" in mods and ";noload => chan_sip.so" in mods  # boshqasiga tegilmaydi
    assert Path(d, "modules.conf.orig").read_text() == UBUNTU_MODULES
    assert ensure_noload(p) == [] and p.read_text() == text      # idempotent
    q = Path(d, "bosh.conf")                                     # [modules] yo'q — yaratiladi
    q.write_text("[global]\nnoload => chan_iax2.so\n")
    ensure_noload(q, ["chan_iax2.so"])
    assert q.read_text() == "[global]\n\n[modules]\nautoload=yes\nnoload => chan_iax2.so\n"


def test_hangup_cause():
    import asyncio
    from sunop.audiosocket import classify_cause, pop_hangup_cause
    d = tempfile.mkdtemp()
    Path(d, "abc.cause").write_text("16\n")
    assert asyncio.run(pop_hangup_cause("abc", d, 0.5)) == "16" and not Path(d, "abc.cause").exists()
    assert asyncio.run(pop_hangup_cause("yoq", d, 0.15)) is None

    async def kech():                                            # fayl 0,3 s dan keyin paydo bo'ladi
        async def yoz():
            await asyncio.sleep(0.3)
            Path(d, "kech.cause").write_text("34")
        t = asyncio.ensure_future(yoz())
        r = await pop_hangup_cause("kech", d, 1.5)
        await t
        return r
    assert asyncio.run(kech()) == "34"
    assert [classify_cause(c) for c in ("", "0", "16", " 16\n", "34", None)] == \
        ["mijoz", "mijoz", "mijoz", "mijoz", "uzildi", "uzildi"]


def _sine(n_frames: int, amp: float = 6000.0, hz: float = 440.0):
    import numpy as np
    t = np.arange(n_frames * 160) / 8000.0
    return (amp * np.sin(2 * np.pi * hz * t)).astype("<i2")


def test_inbound_codec_g711_latch():
    import numpy as np
    from sunop import rtp
    from sunop.audiosocket import InboundCodec
    for pt, law in ((0, "ulaw"), (8, "alaw")):
        pcm = _sine(8)
        enc = rtp.encode(pt, pcm.tobytes())
        frames = [enc[i * 160:(i + 1) * 160] for i in range(8)]
        logs = []
        c = InboundCodec("sinov", log=logs.append)
        outs = [c.feed(f) for f in frames]
        assert c.mode == law, (law, c.mode)
        assert all(o == f for o, f in zip(outs[:4], frames[:4]))     # latch'gacha o'zgarmaydi
        for o in outs[4:]:
            assert len(o) == 320
        dec = np.frombuffer(b"".join(outs[4:]), dtype="<i2").astype(np.float64)
        ref = pcm[4 * 160:].astype(np.float64)
        rms, ref_rms = float(np.sqrt(np.mean(dec ** 2))), float(np.sqrt(np.mean(ref ** 2)))
        assert abs(rms - ref_rms) / ref_rms < 0.05, (law, rms, ref_rms)
        assert len(logs) == 1 and c.warned
        for _ in range(3):                                            # ikkinchi ogohlantirish yo'q
            c.feed(frames[0])
        assert len(logs) == 1


def test_inbound_codec_slin_tegilmaydi():
    from sunop.audiosocket import InboundCodec
    c = InboundCodec("sinov", log=lambda m: None)
    slin = _sine(2).tobytes()[:320]
    assert c.feed(slin) is slin and c.mode is None
    noise = bytes(range(160))                                         # G.711 ga o'xshamaydi
    assert c.feed(noise) is noise and c.mode is None
    c.mode = "ulaw"                                                   # latch -> 50 ta slin kadr -> unlatch
    for _ in range(49):
        assert c.feed(slin) is slin
    assert c.mode == "ulaw"
    c.feed(slin)
    assert c.mode is None
    assert InboundCodec("x", log=lambda m: None).feed(None) is None   # xato — o'zgarmasdan
