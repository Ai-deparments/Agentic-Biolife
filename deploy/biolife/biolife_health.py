"""
BIOLIFE: jarayondan tashqaridagi sog'liq tekshiruvi. Har daqiqa biolife foydalanuvchisi sifatida
(deploy/biolife/systemd/biolife-health.timer), bot jarayonidan TASHQARIDA.

Nega o'ram (wrapper), nega sun_health.py ning o'zi emas: sun_health.py port, heartbeat va data/ yo'llarini
sunop.config dan (ya'ni Biolife .env dan) oladi, lekin servis nomi ("sun-operator"), ixtiyoriy servislar (sun-dialer,
sun-wss — umumiy serverda Sun'niki yoqilgan bo'lishi mumkin!) va registratsiya nomlari (sun-in/sun-out) kod ichida
qattiq yozilgan, .env orqali o'zgarmaydi. Shuning uchun sun_health ni O'ZGARTIRMASDAN import qilamiz va faqat shu
nomlarni biolife_rejimi() ichida almashtiramiz (Kumush'ning kumush_health.py naqshi): tekshiruv mantig'i (hysteresis,
cooldown, crash-loop, SIGKILL, takror alert) aynan Sun'niki. Biolife'da chiquvchi bor: sun_health'ning "sun-dialer"
tekshiruvi biolife-dialer ga yo'naltiriladi (yoqilgan bo'lsagina, warn); sun-wss — tekshirilmaydi.

    python deploy/biolife/biolife_health.py                 # oddiy ishga tushirish (timer)
    python deploy/biolife/biolife_health.py --dry-run       # faqat ko'rsatadi: alert, restart, holat yozish yo'q
    python deploy/biolife/biolife_health.py --sinov "salom" # Telegram'ga sinov xabari (ALERT_TG_* tekshiruvi)

Root kerak emas: restart — /etc/sudoers.d/biolife-health (faqat biolife-operator), SIP holati — biolife-watchdog
(root) yozadigan /run/biolife-watchdog/registrations.
"""

import contextlib
import os
import sys

APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if APP not in sys.path:
    sys.path.insert(0, APP)

import sun_health  # noqa: E402

OPERATOR = "biolife-operator"
DIALER = "biolife-dialer"
REG_NAME = "biolife-in"
WATCHDOG_REG_FILE = "/run/biolife-watchdog/registrations"
# sun_health'dagi qattiq nomlar -> Biolife unitlari (None — Biolife'da yo'q, tekshirilmaydi)
UNIT_MAP = {"sun-operator": OPERATOR, "sun-dialer": DIALER, "sun-wss": None}
SVC_TEXT = {OPERATOR: "AI operator (biolife-operator)", "asterisk": "Asterisk",
            "sun-dialer": "chiquvchi dialer (biolife-dialer)"}
# sun_health matnlaridagi Sun nomlari (journalctl maslahatlari) Biolife'nikiga; bot va dialer — LogNamespace=biolife
TEXT_FIXES = (("sun-watchdog", "biolife-watchdog"), ("sun_health", "biolife_health"),
              ("sun-dialer", DIALER),
              ("journalctl -u biolife-operator", "journalctl --namespace=biolife -u biolife-operator"),
              ("journalctl -u biolife-dialer", "journalctl --namespace=biolife -u biolife-dialer"))


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip().strip('"').strip("'")


def _fix(text: str) -> str:
    for old, new in TEXT_FIXES:
        text = text.replace(old, new)
    return text


def _unit(unit: str) -> str | None:
    return UNIT_MAP.get(unit, unit)


class BiolifeHealth(sun_health.Health):
    """sun_health.Health — faqat Biolife nomlari bilan."""

    def svc_enabled(self, unit: str) -> bool:
        real = _unit(unit)
        if real is None:
            return False
        return super().svc_enabled(real)

    def svc_state(self, unit: str) -> str:
        real = _unit(unit)
        return super().svc_state(real) if real else "inactive"

    def expected_registrations(self) -> list[str]:
        if _env("SIP_USUL", "reg").lower() == "ip":
            return []                            # IP-auth: registratsiya yo'q (utel IP orqali yuboradi)
        user = _env("SIP_IN_USER")
        if not _env("SIP_IN_SERVER") or not user or "<" in user:
            return []                            # anketadagi SIP login hali .env ga yozilmagan
        return [REG_NAME]

    def put(self, key: str, status: str, text: str) -> None:
        super().put(key, status, _fix(text))

    def send(self, key: str, text: str, level: str) -> str:
        return super().send(key, _fix(text), level)


@contextlib.contextmanager
def biolife_rejimi():
    """sun_health modul darajasidagi nomlarni vaqtincha Biolife'nikiga almashtiradi (chiqishda qaytaradi — bitta
    jarayonda Sun testlari bilan birga ishlasa ham ta'sir qilmaydi)."""
    names = ("OPERATOR", "SVC_TEXT", "WATCHDOG_REG_FILE", "Health")
    saved = {n: getattr(sun_health, n) for n in names}
    sun_health.OPERATOR = OPERATOR
    sun_health.SVC_TEXT = dict(sun_health.SVC_TEXT, **SVC_TEXT)
    sun_health.WATCHDOG_REG_FILE = os.getenv("BIOLIFE_WATCHDOG_REG_FILE", WATCHDOG_REG_FILE)
    sun_health.Health = BiolifeHealth
    try:
        yield
    finally:
        for n, v in saved.items():
            setattr(sun_health, n, v)


def main(argv: list[str] | None = None) -> int:
    with biolife_rejimi():
        return sun_health.main(argv)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 — health o'zi buzilsa ham xabar bersin
        import traceback

        traceback.print_exc()
        try:
            sun_health.alert.send("health_xato", f"biolife_health.py o'zi xato berdi: {type(exc).__name__}: "
                                  f"{str(exc)[:200]}", "warn", interval=3600)
            sun_health._wait_alert_threads()
        except Exception:  # noqa: BLE001
            pass
        sys.exit(1)
