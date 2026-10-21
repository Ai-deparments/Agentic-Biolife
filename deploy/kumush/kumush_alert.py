"""
KUMUSH NUR: systemd OnFailure= ogohlantirishi. Oneshot unit (kumush-sync, kumush-specs, kumush-backup) xato bilan
tugasa systemd kumush-alert@<unit>.service ni ishga tushiradi, u esa shu skript orqali Telegram'ga yozadi (sunop.alert,
ALERT_TG_TOKEN/ALERT_TG_CHAT). POYDEVOR oltin qoida 7: davriy ish xatoda jim qolmasin.

    python deploy/kumush/kumush_alert.py kumush-sync.service

systemd 251+ MONITOR_SERVICE_RESULT / MONITOR_EXIT_CODE / MONITOR_EXIT_STATUS ni beradi — bo'lsa matnga qo'shiladi.
Bitta unit bo'yicha 30 daqiqada ko'pi bilan bitta xabar (sunop.alert throttle, jarayonlar uchun umumiy).
"""

import os
import re
import sys
import threading

APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if APP not in sys.path:
    sys.path.insert(0, APP)

UNIT_RE = re.compile(r"^kumush-[a-z0-9-]+\.service$")
# LogNamespace=kumush bilan ishlaydigan unitlar (raqam/suhbat — umumiy journal'da emas)
NAMESPACE_UNITS = ("kumush-operator.service", "kumush-dashboard.service", "kumush-sync.service", "kumush-specs.service")
INTERVAL = 1800.0
WHAT = {
    "kumush-sync.service": "OX katalog sinxroni — bot eski narx/qoldiq bilan ishlayapti",
    "kumush-specs.service": "mahsulot tarkibi yig'uvchisi",
    "kumush-backup.service": "tungi zaxira — bugungi zaxira yo'q",
}


def matn(unit: str, env: dict | None = None) -> str:
    env = os.environ if env is None else env
    if not UNIT_RE.match(unit or ""):
        unit = "kumush-?"
    name = unit.removesuffix(".service")
    parts = [p for p in (env.get("MONITOR_SERVICE_RESULT"), env.get("MONITOR_EXIT_CODE"),
                         env.get("MONITOR_EXIT_STATUS")) if p]
    why = f" (natija: {', '.join(parts)[:80]})" if parts else ""
    what = WHAT.get(unit, "davriy ish")
    ns = "--namespace=kumush " if unit in NAMESPACE_UNITS else ""          # LogNamespace=kumush (alohida journal)
    return f"{unit} xato bilan tugadi{why}: {what}. Tekshirish: journalctl {ns}-u {name} -n 50"


def main(argv: list[str]) -> int:
    from sunop import alert

    unit = argv[1] if len(argv) > 1 else ""
    key = f"unit_{unit.removesuffix('.service')}" if UNIT_RE.match(unit) else "unit_nomalum"
    ok = alert.send(key, matn(unit), "warn", interval=INTERVAL)
    for t in threading.enumerate():               # Telegram alohida oqimda — chiqishdan oldin kutamiz
        if t is not threading.main_thread():
            t.join(20)
    print(f"  {matn(unit)} -> {'yuborildi' if ok else 'yuborilmadi (throttle yoki Telegram sozlanmagan)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
