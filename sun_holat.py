"""
Bugungi qo'ng'iroqlar va chiquvchi navbat (jurnal: data/sun.db).

    python sun_holat.py          # bugun
    python sun_holat.py 7        # oxirgi 7 kun
    python sun_holat.py --matn <id boshi>   # bitta suhbatning to'liq matni
"""

import sys

from sunop import jurnal


def main():
    if "--matn" in sys.argv:
        prefix = sys.argv[sys.argv.index("--matn") + 1]
        for c in jurnal.recent_calls(days=60):
            if c["id"].startswith(prefix):
                print(f"  {c['id']}  {c['started_at']}  {c['direction']}  {c['phone']}")
                for t in c["turns"]:
                    if t.get("user_text"):
                        print(f"    Mijoz: {t['user_text']}")
                    if t.get("bot_text"):
                        print(f"    Bot:   {t['bot_text']}")
                a = c.get("analysis") or {}
                if a.get("ai"):
                    print(f"\n  Xulosa: {a['ai'].get('xulosa')}\n  Keyingi qadam: {a['lid'].get('keyingi_qadam')}"
                          f" {a['lid'].get('keyingi_qadam_vaqti') or ''}")
                return
        print("  topilmadi")
        return
    days = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 1
    calls = jurnal.recent_calls(days)
    print(f"  Qo'ng'iroqlar ({days} kun): {len(calls)}")
    for c in calls:
        a = c.get("analysis") or {}
        lid = a.get("lid") or c.get("lead_data") or {}
        yon = "→" if c["direction"] == "out" else "←"
        lat = f"{c['latency_p50_ms']:.0f}ms" if c.get("latency_p50_ms") else "-"
        print(f"  {c['started_at'][5:16]} {yon} {c['phone'] or '-':<13} {c['duration_s'] or 0:>4.0f}s {lat:>6}  "
              f"{c['status']:<9} {lid.get('segment', '-'):<5} {lid.get('keyingi_qadam', '-'):<20} "
              f"odoo: {c['odoo_status'] or '-'} {c.get('odoo_lead_id') or ''}  [{c['id'][:8]}]")
    print(f"\n  Chiquvchi navbat: {jurnal.jobs_summary() or 'bo`sh'}")


if __name__ == "__main__":
    main()
