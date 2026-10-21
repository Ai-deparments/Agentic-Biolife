"""
SUN-HIGHTECH: chiquvchi qo'ng'iroqlar (Odoo zayavkalari -> bot qo'ng'iroq qiladi). Batafsil: sunop/dialer.py

    python sun_dialer.py                  # doimiy ish (deploy/sun-dialer.service)
    python sun_dialer.py --navbat         # Odoo'dan navbatni yangilab, ko'rsatadi (qo'ng'iroq qilmaydi)
    python sun_dialer.py --sinov 901234567 [Ism]   # shu raqamga bitta sinov qo'ng'iroq (ish vaqtidan qat'i nazar)

To'xtatish (SIGTERM / Ctrl+C): yangi qo'ng'iroq boshlanmaydi, davom etayotganining natijasi STOP_GRACE_SECS gacha
kutiladi; ulgurmasa ish "qayta" holatiga qaytariladi ("terilmoqda" da qolib ketmaydi). Ikkinchi signal — darhol.
"""

import signal
import sys

from sunop import jurnal
from sunop.dialer import STOPPED, Dialer, dial_format_warning, log


def install_signals(d: Dialer) -> None:
    def on_signal(signum, _frame):
        first = not d.stopping
        d.request_stop()
        log("to'xtatish so'raldi — davom etayotgan qo'ng'iroq natijasi kutilmoqda" if first
            else "ikkinchi signal — darhol to'xtayapman")

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            signal.signal(sig, on_signal)
        except (ValueError, OSError, AttributeError):    # asosiy oqim emas / platformada yo'q
            pass


def main():
    d = Dialer()
    if "--navbat" in sys.argv:
        added = d.refresh()
        print(f"  yangi: {added}; navbat holati: {jurnal.jobs_summary()}")
        return
    install_signals(d)
    if "--sinov" in sys.argv:
        i = sys.argv.index("--sinov")
        phone = sys.argv[i + 1] if len(sys.argv) > i + 1 else ""
        name = sys.argv[i + 2] if len(sys.argv) > i + 2 else ""
        warn = dial_format_warning()
        if warn:
            log(warn)
        job_id = jurnal.add_job(phone, name, None, {"ism": name, "izoh": "SINOV qo'ng'irog'i"})
        if not job_id:
            print("  Bu raqam 7 kun ichida navbatda bo'lgan — boshqa raqam bering yoki data/sun.db ni tekshiring")
            return
        job = jurnal.get_job(job_id)
        jurnal.update_job(job_id, status="terilmoqda")
        try:
            name_ = d.place(job)
        except (ValueError, OSError) as e:
            jurnal.update_job(job_id, status="xato", last_result=str(e)[:200])
            print(f"  call-file yozilmadi: {e}")
            return
        log(f"sinov qo'ng'irog'i: {phone} ({name_})")
        outcome = d.wait_result(job, name_)
        if outcome == STOPPED:                           # sinov qo'ng'irog'i keyin o'zi qayta terilmasin
            jurnal.update_job(job_id, status="bekor", last_result=outcome)
        else:
            d.handle(dict(job, attempts=99), outcome)   # sinovda qayta urinish yo'q
        print(f"  natija: {outcome}")
        return
    d.run_forever()


if __name__ == "__main__":
    main()
