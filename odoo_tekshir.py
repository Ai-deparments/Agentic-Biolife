"""
Odoo ulanishini tekshirish va sozlash uchun ma'lumot (hech narsa o'zgartirmaydi, --sinov dan tashqari).
Chiqishda kalit va parol yo'q — natijani Claude'ga ko'rsatsa bo'ladi (1_SOZLASH.bat uni odoo_tekshir_natija.txt ga
yozadi): shundan bosqich, jamoa, mas'ul va maxsus maydonlar sozlanadi (sozlamalar.env).

    python odoo_tekshir.py              # versiya, bosqichlar, jamoalar, foydalanuvchilar, teglar, maydonlar, sozlamalar
    python odoo_tekshir.py --chiquvchi  # dialer qaysi lidlarga qo'ng'iroq qilishini ko'rsatadi
    python odoo_tekshir.py --sinov      # SINOV lidi yaratadi (keyin Odoo'da o'chirib tashlang)
"""

import sys

from sunop import odoo_sync
from sunop.config import (
    ODOO_BOSQICH, ODOO_CHIQUVCHI_BOSQICH, ODOO_CHIQUVCHI_TEG, ODOO_HOLAT, ODOO_HOLAT_MAYDONI, ODOO_JAMOA,
    ODOO_MASUL, ODOO_URL,
)
from sunop.odoo import OdooError


def _section(title: str, fn) -> None:
    print(f"\n  {title}")
    try:
        fn()
    except Exception as e:                   # huquq yetmasa ham qolgan bo'limlar chiqsin
        print(f"    ⚠ o'qib bo'lmadi: {type(e).__name__}: {str(e)[:200]}")


def main(argv: list | None = None, cli=None):
    argv = sys.argv[1:] if argv is None else argv
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if cli is None:
        if not odoo_sync.configured():
            sys.exit("  .env da ODOO_URL va ODOO_API_KEY yo'q (1_SOZLASH.bat yoki ORNATISH.md, 3-qadam)")
        try:
            cli = odoo_sync.client()
        except OdooError as e:
            sys.exit(f"  ❌ Ulanmadi: {e}")
    ver = ".".join(str(x) for x in cli.version) or "noma'lum"
    print(f"  ✅ Ulandi: {cli.url or ODOO_URL} | Odoo {ver} | API: {cli.mode}" + (f" | baza: {cli.db}" if cli.db else ""))
    if cli.mode == "xmlrpc" and cli.uid:
        try:
            me = cli.read("res.users", [cli.uid], ["name"])
            print(f"  Bot shu foydalanuvchi nomidan ishlaydi: {me[0]['name'] if me else '?'} (ID {cli.uid})")
        except Exception:
            pass

    def stages():
        rows = cli.search_read("crm.stage", [], ["id", "name", "sequence", "is_won"], order="sequence")
        for s in rows:
            try:
                n = cli.search_count("crm.lead", [("stage_id", "=", s["id"])])
            except Exception:
                n = "?"
            print(f"    {s['id']:>4}  {s['name']:<40} lidlar: {n}{'  (yutuq)' if s.get('is_won') else ''}")
    _section("Bosqichlar (crm.stage) — ODOO_BOSQICH_* ga nom yoki ID:", stages)

    def teams():
        for t in cli.search_read("crm.team", [], ["id", "name"]):
            print(f"    {t['id']:>4}  {t['name']}")
    _section("Savdo jamoalari (crm.team) — ODOO_JAMOA_*:", teams)

    def users():
        for u in cli.search_read("res.users", [("share", "=", False)], ["id", "name"], order="name"):
            print(f"    {u['id']:>4}  {u['name']}")
    _section("Foydalanuvchilar (lid kimga biriktirilsin) — ODOO_MASUL_*:", users)

    def tags():
        rows = cli.search_read("crm.tag", [], ["id", "name"], limit=80)
        print("    " + (", ".join(f"{t['name']} ({t['id']})" for t in rows) or "— yo'q"))
    _section("Teglar (crm.tag) — ODOO_CHIQUVCHI_TEG:", tags)

    fields = {}

    def custom():
        fields.update(odoo_sync.lead_fields(cli))
        found = {k: v for k, v in fields.items() if k.startswith("x_")}
        print(f"    jami {len(found)} ta")
        for k, v in sorted(found.items()):
            ro = " [faqat o'qish]" if v.get("readonly") else ""
            sel = f" {[s[0] for s in v.get('selection') or []]}" if v.get("type") == "selection" else ""
            print(f"    {k:<40} {v.get('type'):<10} {v.get('string')}{ro}{sel}")
        mapping = odoo_sync.custom_field_map(fields)
        print("\n  Bot to'ldiradigan maxsus maydonlar (avtomatik topildi / ODOO_MAYDONLAR):")
        for key, fname in mapping.items():
            print(f"    {key:<32} -> {fname} ({fields[fname].get('string')})")
        if not mapping:
            print("    — topilmadi (ma'lumot lid tavsifi va chatter'ga yoziladi; kerak bo'lsa ODOO_MAYDONLAR bilan)")
    _section("crm.lead maxsus maydonlari:", custom)

    def settings():
        for label, conf, model in (("ODOO_BOSQICH", ODOO_BOSQICH, "crm.stage"), ("ODOO_JAMOA", ODOO_JAMOA, "crm.team"),
                                   ("ODOO_MASUL", ODOO_MASUL, "res.users")):
            for seg, val in conf.items():
                if not val:
                    continue
                rid = odoo_sync.resolve(cli, model, val)
                print(f"    {label}_{seg} = {val!r} -> {'ID ' + str(rid) if rid else '❌ TOPILMADI'}")
        if not any(ODOO_BOSQICH.values()):
            print("    bosqich berilmagan — lid bosqichi o'zgarmaydi (yangi lid Odoo'ning birinchi bosqichiga tushadi)")
        if ODOO_CHIQUVCHI_BOSQICH or ODOO_CHIQUVCHI_TEG:
            print(f"    Chiquvchi: bosqich {ODOO_CHIQUVCHI_BOSQICH or '-'}, teg {ODOO_CHIQUVCHI_TEG or '-'}")
        else:
            print("    ⚠ ODOO_CHIQUVCHI_BOSQICH / ODOO_CHIQUVCHI_TEG berilmagan — chiquvchi qo'ng'iroq qilinmaydi")
        if ODOO_HOLAT_MAYDONI:
            if ODOO_HOLAT_MAYDONI in fields:
                print(f"    Pipeline holati: {ODOO_HOLAT_MAYDONI} ({fields[ODOO_HOLAT_MAYDONI].get('string')}) "
                      f"— {len(ODOO_HOLAT)} qadam sozlangan: {ODOO_HOLAT}")
            else:
                print(f"    ❌ ODOO_HOLAT_MAYDONI={ODOO_HOLAT_MAYDONI!r} — bunday maydon crm.lead'da yo'q")
    _section("Sozlamalar tekshiruvi (sozlamalar.env / .env):", settings)

    if "--chiquvchi" in argv:
        def outbound():
            leads = odoo_sync.leads_to_call(limit=20)
            print(f"    {len(leads)} ta")
            for r in leads:
                print(f"    lid {r['lead_id']:>6}  {r['phone']}  {r['name'] or '-'}  — "
                      f"{r['context'].get('sorov', '')[:60]}")
        _section("Qo'ng'iroq qilinadigan lidlar:", outbound)

    if "--sinov" in argv:
        rec = {"id": "sinov", "direction": "in", "started_at": "", "duration_s": 120, "phone": "998900000000",
               "turns": [{"user_text": "Uyimga quyosh panel qo'ymoqchiman", "bot_text": "Juda yaxshi!"}]}
        data = {"ism": "SINOV (o'chirib tashlang)", "segment": "B2C", "viloyat": "Toshkent", "tizim": "on-grid",
                "oylik_tolov_som": 4100000, "oylik_kvtsoat": 3160, "kerakli_quvvat_kvt": 30,
                "keyingi_qadam": "obyektga_chiqish", "keyingi_qadam_vaqti": "ertaga soat 15:00",
                "xulosa": "AI operator sinovi — bu lidni o'chirib tashlang.", "sotuv_ehtimoli": 50}
        res = odoo_sync.push(rec, data)
        print(f"\n  SINOV lidi yaratildi: ID {res['lead_id']} (bosqich {res.get('bosqich')}, "
              f"maydonlar {res.get('maydonlar')}, faoliyat {res.get('activity_id')}) — Odoo'da ko'rib, o'chirib tashlang")


if __name__ == "__main__":
    main()
