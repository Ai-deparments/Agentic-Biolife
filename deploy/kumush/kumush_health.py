"""
KUMUSH NUR: jarayondan tashqaridagi sog'liq tekshiruvi. Har daqiqa kumush foydalanuvchisi sifatida
(deploy/kumush/systemd/kumush-health.timer), bot jarayonidan TASHQARIDA.

Nega o'ram (wrapper), nega sun_health.py ning o'zi emas: sun_health.py port, heartbeat va data/ yo'llarini
sunop.config dan (ya'ni Kumush .env dan) oladi, lekin servis nomi ("sun-operator"), ixtiyoriy servislar (sun-dialer,
sun-wss — umumiy serverda Sun'niki yoqilgan bo'lishi mumkin!) va registratsiya nomlari (sun-in/sun-out) kod ichida
qattiq yozilgan, .env orqali o'zgarmaydi. Shuning uchun sun_health ni O'ZGARTIRMASDAN import qilamiz va faqat shu
nomlarni kumush_rejimi() ichida almashtiramiz: tekshiruv mantig'i (hysteresis, cooldown, crash-loop, SIGKILL, takror
alert) aynan Sun'niki. Qo'shimcha: katalog snapshoti (data/katalog.json) eskirsa — warn.

    python deploy/kumush/kumush_health.py                 # oddiy ishga tushirish (timer)
    python deploy/kumush/kumush_health.py --dry-run       # faqat ko'rsatadi: alert, restart, holat yozish yo'q
    python deploy/kumush/kumush_health.py --sinov "salom" # Telegram'ga sinov xabari (ALERT_TG_* tekshiruvi)

Root kerak emas: restart — /etc/sudoers.d/kumush-health (faqat kumush-operator), SIP holati — kumush-watchdog (root)
yozadigan /run/kumush-watchdog/registrations.
"""

import contextlib
import os
import sys

APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if APP not in sys.path:
    sys.path.insert(0, APP)

import sun_health  # noqa: E402

OPERATOR = "kumush-operator"
REG_NAME = "kumush-in"
WATCHDOG_REG_FILE = "/run/kumush-watchdog/registrations"
SUN_OPTIONAL = ("sun-dialer", "sun-wss")                 # Sun'niki: Kumush health ularga qaramaydi
SVC_TEXT = {"kumush-operator": "AI operator (kumush-operator)", "asterisk": "Asterisk"}
# sun_health matnlaridagi Sun nomlari (journalctl maslahatlari) Kumush'nikiga
TEXT_FIXES = (("sun-watchdog", "kumush-watchdog"), ("sun_health", "kumush_health"),
              ("journalctl -u kumush-operator", "journalctl --namespace=kumush -u kumush-operator"))   # LogNamespace
KATALOG_WARN_SOAT = 3.0


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip().strip('"').strip("'")


def _fix(text: str) -> str:
    for old, new in TEXT_FIXES:
        text = text.replace(old, new)
    return text


class KumushHealth(sun_health.Health):
    """sun_health.Health — faqat Kumush nomlari va katalog yangiligi tekshiruvi bilan."""

    def svc_enabled(self, unit: str) -> bool:
        if unit in SUN_OPTIONAL:
            return False
        return super().svc_enabled(unit)

    def expected_registrations(self) -> list[str]:
        if _env("SIP_USUL", "reg").lower() == "ip":
            return []                            # IP-auth: registratsiya yo'q (Uztelecom IP orqali yuboradi)
        if not _env("SIP_IN_SERVER") or not _env("SIP_IN_USER"):
            return []                            # SIP varaqasi hali kelmagan
        return [REG_NAME]

    def put(self, key: str, status: str, text: str) -> None:
        super().put(key, status, _fix(text))

    def send(self, key: str, text: str, level: str) -> str:
        return super().send(key, _fix(text), level)

    def check_resources(self) -> None:
        super().check_resources()
        self.check_katalog()

    def katalog_path(self) -> str:
        """Bot o'qiydigan fayl: sunop.config.KATALOG_SNAPSHOT (bo'lsa), aks holda .env yoki data/katalog.json."""
        p = getattr(sun_health.config, "KATALOG_SNAPSHOT", "") or _env("KATALOG_SNAPSHOT") or \
            os.path.join(sun_health.config.DATA_DIR, "katalog.json")
        return p if os.path.isabs(p) else os.path.join(sun_health.config.BASE_DIR, p)

    def check_katalog(self) -> None:
        """POYDEVOR oltin qoida 7: sinxron jim to'xtasa ham bilinsin. Faqat kumush-sync.timer yoqilgan bo'lsa."""
        if not self.systemd or not self.svc_enabled("kumush-sync.timer"):
            self.put("katalog", "ok", "kumush-sync.timer o'chiq — katalog yangiligi tekshirilmadi")
            return
        try:
            limit = float(_env("KUMUSH_KATALOG_MAX_SOAT", str(KATALOG_WARN_SOAT)).replace(",", "."))
        except ValueError:
            limit = KATALOG_WARN_SOAT
        path = self.katalog_path()
        try:
            age = self.now - os.path.getmtime(path)
        except OSError:
            self.put("katalog", "warn", f"Katalog snapshoti yo'q ({path}) — bot narx va qoldiqni ayta olmaydi. "
                                        f"journalctl --namespace=kumush -u kumush-sync -n 50")
            return
        if age > limit * 3600:
            self.put("katalog", "warn", f"Katalog eskirdi: oxirgi yangilanish {age / 3600:.1f} soat oldin "
                                        f"(> {limit:g} soat) — OX sinxroni ishlamayapti. journalctl --namespace=kumush -u kumush-sync -n 50")
        else:
            self.put("katalog", "ok", f"katalog {age / 60:.0f} daqiqa oldin yangilangan")


@contextlib.contextmanager
def kumush_rejimi():
    """sun_health modul darajasidagi nomlarni vaqtincha Kumush'nikiga almashtiradi (chiqishda qaytaradi — bitta
    jarayonda Sun testlari bilan birga ishlasa ham ta'sir qilmaydi)."""
    names = ("OPERATOR", "SVC_TEXT", "WATCHDOG_REG_FILE", "Health")
    saved = {n: getattr(sun_health, n) for n in names}
    sun_health.OPERATOR = OPERATOR
    sun_health.SVC_TEXT = dict(sun_health.SVC_TEXT, **SVC_TEXT)
    sun_health.WATCHDOG_REG_FILE = os.getenv("KUMUSH_WATCHDOG_REG_FILE", WATCHDOG_REG_FILE)
    sun_health.Health = KumushHealth
    try:
        yield
    finally:
        for n, v in saved.items():
            setattr(sun_health, n, v)


def main(argv: list[str] | None = None) -> int:
    with kumush_rejimi():
        return sun_health.main(argv)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 — health o'zi buzilsa ham xabar bersin
        import traceback

        traceback.print_exc()
        try:
            sun_health.alert.send("health_xato", f"kumush_health.py o'zi xato berdi: {type(exc).__name__}: "
                                  f"{str(exc)[:200]}", "warn", interval=3600)
            sun_health._wait_alert_threads()
        except Exception:  # noqa: BLE001
            pass
        sys.exit(1)
