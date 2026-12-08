"""Chiquvchi dialer: ish vaqti, call-file, Asterisk natijasi (soxta spool papkalari), qayta urinish."""

import os
import tempfile
from datetime import datetime

from sunop import dialer as D
from sunop import jurnal
from sunop.business import TASHKENT_TZ


def test_ish_vaqti():
    assert D.parse_days("1-6") == {1, 2, 3, 4, 5, 6} and D.parse_days("1,3,7") == {1, 3, 7}
    assert D.parse_hours("09:00-20:00") == (540, 1200)
    wed_10 = datetime(2026, 9, 23, 10, 0, tzinfo=TASHKENT_TZ)
    sun_10 = datetime(2026, 9, 27, 10, 0, tzinfo=TASHKENT_TZ)
    wed_21 = datetime(2026, 9, 23, 21, 0, tzinfo=TASHKENT_TZ)
    assert D.within_hours(wed_10, "09:00-20:00", "1-6")
    assert not D.within_hours(sun_10, "09:00-20:00", "1-6")
    assert not D.within_hours(wed_21, "09:00-20:00", "1-6")


def test_call_file():
    job = {"id": "ab" * 16, "phone": "+998 93 111 22 33", "lead_id": 42}
    t = D.callfile_text(job, "sun-out", ring=40, callerid="", fmt="998{raqam9}")
    assert t.splitlines()[0] == "Channel: PJSIP/998931112233@sun-out"
    # BIOLIFE: Context sozlanadi (DIALER_CONTEXT) — Biolife standarti biolife-chiquvchi (Sun'da sun-chiquvchi)
    assert D.CALL_CONTEXT == "biolife-chiquvchi" and D.CALL_PREFIX == "biolife_"
    assert f"Context: {D.CALL_CONTEXT}" in t and f"Setvar: SUN_JOB={'ab' * 16}" in t and "Setvar: SUN_LEAD=42" in t
    assert "Setvar: SUN_PHONE=931112233" in t and "Archive: yes" in t and "MaxRetries: 0" in t
    assert D.dial_string("931112233", "{raqam9}") == "931112233"
    try:
        D.callfile_text({"id": "x", "phone": "12"}, "sun-out")
        raise AssertionError
    except ValueError:
        pass


class FakeAsterisk:
    """Dialer sleep() chaqirganda "Asterisk" ishlaydi: call-file'ni o'qib, natijani arxivga qo'yadi."""

    def __init__(self, dialer, status: str, talk: str | None, ring_secs: float = 30, alive: bool = True):
        self.d, self.status, self.talk, self.t = dialer, status, talk, 0.0
        self.ring_secs, self.alive = ring_secs, alive

    def mono(self):
        return self.t

    def sleep(self, secs):
        self.t += secs
        if not self.alive:
            return
        for name in os.listdir(self.d.outgoing):
            self.t += self.ring_secs
            path = os.path.join(self.d.outgoing, name)
            text = open(path).read()
            job = [ln.split("=", 1)[1] for ln in text.splitlines() if ln.startswith("Setvar: SUN_JOB=")][0]
            os.rename(path, os.path.join(self.d.done, name))
            with open(os.path.join(self.d.done, name), "a") as f:
                f.write(f"StartRetry: 1 1 (1)\nStatus: {self.status}\n")
            if self.talk:                                       # bot suhbatni jurnalga yozdi (live.py)
                cid = f"call-{job[:6]}"
                jurnal.start_call(cid, "out", "931112233", None, job, "Dilnoza")
                jurnal.finish_call({"id": cid, "direction": "out", "job_id": job,
                                    "turns": [{"user_text": "alo" if self.talk == "tugadi" else "",
                                               "bot_text": "Assalomu alaykum"}]})


def _dialer(status, talk, **kw):
    root = tempfile.mkdtemp()
    dirs = [os.path.join(root, x) for x in ("out", "done", "tmp")]
    for x in dirs:
        os.makedirs(x)
    d = D.Dialer(*dirs, source="csv")          # soat: sinovda DIALER_SOAT=00:00-23:59, hamma kun
    fake = FakeAsterisk(d, status, talk, **kw)
    d.sleep, d.mono = fake.sleep, fake.mono
    return d


def test_javob_berdi_gaplashdi():
    d = _dialer("Completed", "tugadi")
    job_id = jurnal.add_job("931112233", "Bobur", None, {"ism": "Bobur"})
    job = jurnal.get_job(job_id)
    name = d.place(job)
    assert os.path.exists(os.path.join(d.outgoing, name)) and not os.listdir(d.tmp)
    out = d.wait_result(job, name)
    assert out == "gaplashildi"
    d.handle(job, out)
    assert jurnal.get_job(job_id)["status"] == "gaplashildi"


def test_javob_bermadi_qayta_urinish():
    d = _dialer("Expired", None)
    job_id = jurnal.add_job("931112244", "Ali", None, {})
    assert jurnal.add_job("931112244", "Ali", None, {}) is None        # 7 kun ichida takror navbatga tushmaydi
    job = jurnal.get_job(job_id)
    out = d.wait_result(job, d.place(job))
    assert out == "javobsiz"
    d.handle(job, out)
    j = jurnal.get_job(job_id)
    assert j["status"] == "qayta" and j["attempts"] == 1 and j["next_at"] > jurnal.now_iso()
    for _ in range(2):
        d.handle(jurnal.get_job(job_id), "javobsiz")
    assert jurnal.get_job(job_id)["status"] == "javobsiz"


def test_kotarib_jim_turdi():
    d = _dialer("Completed", "jim")
    job_id = jurnal.add_job("931112255", "", None, {})
    job = jurnal.get_job(job_id)
    assert d.wait_result(job, d.place(job)) == "jim"


def test_step_bot_ishlamasa_qongiroq_qilmaydi():
    d = _dialer("Completed", "tugadi")
    D.bridge_alive = lambda *a, **k: False
    jurnal.add_job("931112266", "", None, {})
    assert d.step() == "bot_ishlamayapti"
    assert not os.listdir(d.outgoing)


def test_tizim_xatosi_urinish_hisoblanmaydi_va_tanaffus():
    d = _dialer("Expired", None, ring_secs=0.5)          # jiringlamasdan darhol — liniya/format xatosi
    job_id = jurnal.add_job("931113301", "", None, {})
    job = jurnal.get_job(job_id)
    out = d.wait_result(job, d.place(job))
    assert out == "xato"
    d.handle(job, out)
    j = jurnal.get_job(job_id)
    assert j["attempts"] == 0 and j["errors"] == 1 and j["status"] == "qayta"
    d.handle(jurnal.get_job(job_id), "xato")
    d.handle(jurnal.get_job(job_id), "xato")
    assert d.step() == "tanaffus"                        # 3 ta ketma-ket xato — 30 daqiqa tanaffus


def test_asterisk_olmasa_fayl_ochiriladi():
    d = _dialer("Completed", None, alive=False)
    job_id = jurnal.add_job("931113302", "", None, {})
    job = jurnal.get_job(job_id)
    name = d.place(job)
    assert d.wait_result(job, name) == "xato"
    assert not os.path.exists(os.path.join(d.outgoing, name))     # keyin hammasi birdan terilib ketmasin


def test_oldingi_fayl_bor_bolsa_kutadi():
    d = _dialer("Completed", "tugadi")
    open(os.path.join(d.outgoing, "sun_boshqa_1_1.call"), "w").close()     # BIOLIFE: Sun dialerining fayli — bizniki emas
    open(os.path.join(d.outgoing, f"{D.CALL_PREFIX}eski_1_1.call"), "w").close()
    assert d.step() == "kutilmoqda" and d.pending_files() == [f"{D.CALL_PREFIX}eski_1_1.call"]


def test_bir_raqamga_bir_marta():
    assert jurnal.add_job("931113303", "", 777, {})
    assert jurnal.add_job("931113303", "", 778, {}) is None       # boshqa lid, lekin o'sha raqam
    jurnal.start_call("kir-1", "in", "998931113304", None, "", "Dilnoza")
    jurnal.finish_call({"id": "kir-1", "direction": "in", "phone": "998931113304",
                        "turns": [{"user_text": "salom", "bot_text": "ha"}]})
    assert jurnal.add_job("931113304", "", None, {}) is None      # o'zi yaqinda qo'ng'iroq qilib gaplashgan


def test_callerid_sip_hisobdan():
    job = {"id": "cd" * 16, "phone": "931112233", "lead_id": None}
    old = {k: os.environ.get(k) for k in ("SIP_OUT_USER", "SIP_IN_USER")}
    try:
        os.environ.update(SIP_OUT_USER="", SIP_IN_USER="206")
        assert "CallerID: <206>" in D.callfile_text(job, "sun-in")          # CALLERID bo'sh — SIP_IN_USER
        os.environ["SIP_OUT_USER"] = "300"
        assert "CallerID: <300>" in D.callfile_text(job, "sun-out")         # chiquvchi hisob ustun
        assert "CallerID" not in D.callfile_text(job, "sun-out", callerid="")   # "" — ataylab yo'q
        assert 'CallerID: "Sun" <998555067888>' in D.callfile_text(job, "sun-out", callerid='"Sun" <998555067888>')
        os.environ.update(SIP_OUT_USER="sun_trunk", SIP_IN_USER="")
        assert D.default_callerid() == ""                                    # raqam emas — ishlatilmaydi
    finally:
        for k, v in old.items():
            os.environ[k] = v if v is not None else ""


def test_utel_dial_format_ogohlantirish():
    assert "BOSHQA abonent" in D.dial_format_warning("998{raqam9}", "cc233.utel.uz")
    assert D.dial_format_warning("{raqam9}", "cc233.utel.uz") == ""
    assert D.dial_format_warning("998{raqam9}", "sunhitech.dcregocloud.uz") == ""


def test_toxtatish_natija_kutiladi_ish_qaytadi():
    """SIGTERM: qo'ng'iroq davom etyapti (Asterisk faylni oldi, lekin tugamadi) — grace tugagach ish "qayta"."""
    root = tempfile.mkdtemp()
    dirs = [os.path.join(root, x) for x in ("out", "done", "tmp")]
    for x in dirs:
        os.makedirs(x)
    d = D.Dialer(*dirs, source="csv")
    clock = {"t": 0.0}

    def sleep(secs):
        clock["t"] += secs
        for n in os.listdir(d.outgoing):                 # Asterisk oldi — jiringlayapti/gaplashyapti
            p = os.path.join(d.outgoing, n)
            if "StartRetry" not in open(p).read():
                with open(p, "a") as f:
                    f.write("StartRetry: 1 1 (1)\n")
    d.sleep, d.mono = sleep, (lambda: clock["t"])
    job_id = jurnal.add_job("931114401", "", None, {})
    jurnal.update_job(job_id, status="terilmoqda")
    job = jurnal.get_job(job_id)
    name = d.place(job)
    d.request_stop(grace=30)
    assert d.wait_result(job, name) == D.STOPPED and 30 <= clock["t"] < 40
    d.handle(job, D.STOPPED)
    j = jurnal.get_job(job_id)
    assert j["status"] == "qayta" and j["attempts"] == 0 and j["next_at"] > jurnal.now_iso()
    assert d.step() == D.STOPPED                         # yangi qo'ng'iroq boshlanmaydi
    d.run_forever()                                      # darhol qaytadi (osilib qolmaydi)
