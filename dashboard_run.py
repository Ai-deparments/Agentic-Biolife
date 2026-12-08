"""
Biolife — AI operator dashboard serveri (FastAPI + uvicorn). Bot jarayonidan alohida ishlaydi.

    python dashboard_run.py                  # DASHBOARD_HOST:DASHBOARD_PORT (standart 127.0.0.1:8096)
    python dashboard_run.py --parol-hash     # parolni so'raydi va .env uchun DASHBOARD_PAROL_HASH qatorini chiqaradi
    python dashboard_run.py --host 127.0.0.1 --port 8096

.env: DASHBOARD_USER, DASHBOARD_PAROL_HASH (majburiy), DASHBOARD_COOKIE_SECURE=1 (HTTPS orqasida), LID_API_TOKEN
(POST /api/lid uchun; bo'sh bo'lsa o'chiq), YOZUV_DIR (qo'ng'iroq yozuvlari),
DASHBOARD_SESSIYA_SOAT (standart 8). Tashqaridan faqat nginx (HTTPS) yoki SSH tunnel orqali kiring.
"""

import argparse
import getpass
import logging
import os
import sys


def parol_hash_cli() -> int:
    from dashboard.auth import parol_hash
    try:
        p1 = getpass.getpass("Yangi parol: ")
        p2 = getpass.getpass("Yana bir marta: ")
    except (EOFError, KeyboardInterrupt):
        print("\nbekor qilindi", file=sys.stderr)
        return 1
    if p1 != p2:
        print("parollar bir xil emas", file=sys.stderr)
        return 1
    if len(p1) < 10:
        print("parol kamida 10 belgi bo'lsin", file=sys.stderr)
        return 1
    print("\n.env ga yozing (parolning o'zi hech qayerda saqlanmaydi):")
    print(f"DASHBOARD_PAROL_HASH={parol_hash(p1)}")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="Biolife — AI operator dashboard")
    ap.add_argument("--parol-hash", action="store_true", help="parol hash'ini yaratish (.env uchun)")
    ap.add_argument("--host", default=None)
    ap.add_argument("--port", type=int, default=None)
    a = ap.parse_args()
    if a.parol_hash:
        return parol_hash_cli()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    import uvicorn

    from dashboard.app import Sozlama, create_app

    s = Sozlama.muhitdan()
    host = a.host or os.getenv("DASHBOARD_HOST", "127.0.0.1").strip() or "127.0.0.1"
    try:
        port = a.port or int(os.getenv("DASHBOARD_PORT", "8096").strip() or 8096)
    except ValueError:
        port = 8096
    log = logging.getLogger("dashboard")
    if not s.sozlangan:
        log.warning("DASHBOARD_USER yoki DASHBOARD_PAROL_HASH yo'q/noto'g'ri — kirish yopiq "
                    "(python dashboard_run.py --parol-hash)")
    if host not in ("127.0.0.1", "localhost", "::1") and not s.cookie_secure:
        log.warning("dashboard %s da ochiq, lekin DASHBOARD_COOKIE_SECURE=0: faqat HTTPS proksi orqasida ishlating",
                    host)
    log.info("dashboard: http://%s:%s (jurnal: %s)", host, port, os.path.basename(s.db_path))
    # uvicorn'ning o'z access log'i o'chiq: URL'dagi telefon raqami logga to'liq tushmasin (dashboard.kirish
    # logi raqamni yashirib yozadi)
    # X-Forwarded-For/Proto ga faqat nginx bloki o'rnatilgan bo'lsa ishoniladi (DASHBOARD_PROXY=1, ORNATISH.md §7):
    # aks holda shu serverdagi istalgan jarayon 127.0.0.1 dan soxta IP bilan kirish cheklovini aylanib o'tardi
    proxy = os.getenv("DASHBOARD_PROXY", "0").strip().lower() in ("1", "true", "yes", "ha")
    uvicorn.run(create_app(s), host=host, port=port, access_log=False, server_header=False,
                proxy_headers=proxy, forwarded_allow_ips="127.0.0.1" if proxy else None, log_level="info")
    return 0


if __name__ == "__main__":
    sys.exit(main())
