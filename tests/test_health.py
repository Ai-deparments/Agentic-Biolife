"""sun_health.py: SIP grace va takrorlash, tiklanish xabari, provayder hodisalari, heartbeat restart (soxta buyruqlar)."""

import os
import time

import sun_health as H
from sunop import alert

REG_BAD = " sun-in/sip:x.utel.uz   sun-in-auth   Rejected\n provider/sip:y.uz  provider-auth  Registered\n"
REG_OK = " sun-in/sip:x.utel.uz   sun-in-auth   Registered        (exp. 233s)\n"


class Patch:
    def __init__(self, obj, **attrs):
        self.obj, self.attrs, self.old = obj, attrs, {}

    def __enter__(self):
        for k, v in self.attrs.items():
            self.old[k] = getattr(self.obj, k)
            setattr(self.obj, k, v)
        return self

    def __exit__(self, *exc):
        for k, v in self.old.items():
            setattr(self.obj, k, v)


def _health(now, state, dry=True, allow=False):
    h = H.Health(dry_run=dry, allow_restart=allow, now=now)
    h.state = state
    h.state.setdefault("checks", {})
    h.systemd = h.asterisk = True
    return h


def test_sip_grace_takror_va_tiklanish():
    out = {"reg": REG_BAD}
    old_env = {k: os.environ.get(k) for k in ("SIP_IN_SERVER", "SIP_IN_USER")}
    os.environ.update(SIP_IN_SERVER="x.utel.uz", SIP_IN_USER="101")
    try:
        with Patch(H, run=lambda cmd, timeout=0: (0, out["reg"]), _is_root=lambda: True):
            state: dict = {}
            t0 = 1_000_000.0
            h = _health(t0, state)
            h.check_sip()
            assert h.results["sip_sun-in"]["status"] == "ok"            # 270 s grace (watchdog ulgursin)
            assert h.dispatch([]) == []
            h = _health(t0 + 300, state)
            h.check_sip()
            assert h.results["sip_sun-in"]["status"] == "crit" and "sip_provider" not in h.results
            sent = h.dispatch([])
            assert len(sent) == 1 and "crit sip_sun-in" in sent[0]
            h = _health(t0 + 400, state)
            h.check_sip()
            assert h.dispatch([]) == []                                  # 1800 s ichida takrorlanmaydi
            h = _health(t0 + 300 + H.CRIT_REPEAT, state)
            h.check_sip()
            assert len(h.dispatch([])) == 1                              # 1800 s dan keyin yana
            out["reg"] = REG_OK
            h = _health(t0 + 2500, state)
            h.check_sip()
            sent = h.dispatch([])
            assert len(sent) == 1 and "ok sip_sun-in" in sent[0] and "Tiklandi" in sent[0]
            h = _health(t0 + 2560, state)
            h.check_sip()
            assert h.dispatch([]) == []                                  # "ok" faqat bir marta
    finally:
        for k, v in old_env.items():
            os.environ[k] = v if v is not None else ""


def _ev(kind, ago, now, **extra):
    return {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(now - ago)), "kind": kind, **extra}


def test_provayder_va_qutqaruv():
    now = time.time()
    events = [_ev("provider_down", 100, now, provider="stt"),
              _ev("rescue", 30, now, call_id="abcd1234", text="2 ta javob chiqmadi")]
    with Patch(alert, recent_events=lambda seconds=0, path=None: list(events)):
        state: dict = {}
        h = _health(now, state)
        fw = h.check_events()
        assert h.results["provider"]["status"] == "crit" and "stt" in h.results["provider"]["text"]
        assert len(fw) == 1 and fw[0][0] == "rescue" and "abcd1234" in fw[0][1]
        h = _health(now + 5, state)
        assert h.check_events() == []                                    # o'sha qutqaruv qayta yuborilmaydi
        events.append({"ts": _ev("x", 10, now)["ts"], "kind": "alert", "key": "provider_up", "level": "ok"})
        h = _health(now + 10, state)
        h.check_events()
        assert h.results["provider"]["status"] == "ok"
        events[:] = [_ev("provider_down", 20, now)]                     # 45 s dan kam — hali crit emas
        h = _health(now, {})
        h.check_events()
        assert h.results["provider"]["status"] == "ok"


def test_heartbeat_qotgan_restart():
    calls = []

    def run(cmd, timeout=0):
        calls.append(" ".join(cmd))
        return 0, "active\n"
    with Patch(H, run=run, port_open=lambda *a, **k: True), Patch(alert, heartbeat_age=lambda path=None: 40.0):
        state: dict = {}
        h = _health(1_000_000.0, state, dry=False, allow=True)
        h.operator_uptime = lambda: 3600.0
        h.check_port_and_heartbeat()
        assert h.results["heartbeat"]["status"] == "crit"
        assert any("restart --no-block sun-operator" in c for c in calls)
        n = len(calls)
        h = _health(1_000_060.0, state, dry=False, allow=True)           # cooldown ichida — qayta restart yo'q
        h.operator_uptime = lambda: 3600.0
        h.check_port_and_heartbeat()
        assert not any("restart" in c for c in calls[n:])
        h = _health(1_000_000.0, {}, dry=False, allow=True)              # fayl oldingi jarayondan — restart yo'q
        h.operator_uptime = lambda: 5.0
        calls.clear()
        h.check_port_and_heartbeat()
        assert h.results["heartbeat"]["status"] == "ok" and not calls
    with Patch(H, port_open=lambda *a, **k: True), Patch(alert, heartbeat_age=lambda path=None: None):
        h = _health(1.0, {}, dry=True)
        h.check_port_and_heartbeat()
        assert h.results["heartbeat"]["status"] == "ok"                 # heartbeat yozmaydigan bot — restart yo'q
