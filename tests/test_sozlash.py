"""sozlash_windows.py: .env (kalitlar) va sozlamalar.env (kalitsiz, ustun) — yozish va o'qish tartibi."""

import tempfile
from pathlib import Path

import sozlash_windows as S


def test_env_va_sozlamalar():
    d = Path(tempfile.mkdtemp())
    env, soz = d / ".env", d / "sozlamalar.env"
    env.write_text("GOOGLE_API_KEY=\n# CHAT_MODEL=gemini-x\nODOO_BOSQICH_B2C=\nODOO_USER=eski\n", encoding="utf-8")
    old = S.ENV, S.SOZ
    S.ENV, S.SOZ = env, soz
    try:
        S.set_env("GOOGLE_API_KEY", "kalit")
        S.set_env("ODOO_USER", "operator5")
        S.set_env("CHAT_MODEL", "gemini-3.5-flash", S.SOZ)
        S.set_env("ODOO_BOSQICH_B2C", "Квалификация", S.SOZ)
        S.set_env("ODOO_BOSQICH_B2C", "12", S.SOZ)
        e, z = env.read_text(encoding="utf-8"), soz.read_text(encoding="utf-8")
        assert "GOOGLE_API_KEY=kalit" in e and "ODOO_USER=operator5" in e and "eski" not in e
        assert "# CHAT_MODEL=gemini-x" in e and "ODOO_BOSQICH_B2C=\n" in e        # .env ga kalitsizlar tegmaydi
        assert z.startswith("# Kalitsiz") and "kalit" not in z.replace("Kalitsiz", "").split("YOZILMAYDI")[1]
        assert z.count("ODOO_BOSQICH_B2C=") == 1 and "ODOO_BOSQICH_B2C=12" in z
        cur = S.read_env()
        assert cur["ODOO_BOSQICH_B2C"] == "12" and cur["CHAT_MODEL"] == "gemini-3.5-flash"
        assert cur["GOOGLE_API_KEY"] == "kalit"
    finally:
        S.ENV, S.SOZ = old


def test_env_example_maxfiysiz():
    """.env.example git'da — unda kalit/parol/token qiymati bo'lmasligi kerak (faqat bo'sh namunalar)."""
    import re
    path = Path(__file__).resolve().parent.parent / ".env.example"
    bad = []
    for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        m = re.match(r"^\s*(?:export\s+)?([A-Za-z0-9_]+)\s*=\s*(.*)$", line)
        if m and re.search(r"(KEY|PASS|TOKEN|SECRET)$", m.group(1).upper()):
            if m.group(2).split(" #", 1)[0].strip().strip('"').strip("'"):
                bad.append(f"{n}: {m.group(1)}")
    assert not bad, f".env.example da maxfiy qiymat bor: {bad}"


def test_sozlash_linux_env_nusxa_0600():
    """sozlash_linux: .env.example ko'chirilmaydi (nusxa olinadi), .env 0600 bilan yaratiladi."""
    import os
    import sozlash_linux as L
    d = Path(tempfile.mkdtemp())
    (d / ".env.example").write_text("ALERT_TG_TOKEN=\nSIP_IN_PASS=\n", encoding="utf-8")
    old = L.HERE, L.ENV
    L.HERE, L.ENV = d, d / ".env"
    try:
        L.ensure_env()
        assert (d / ".env.example").exists() and (d / ".env").read_text(encoding="utf-8").startswith("ALERT_TG")
        L.set_env("SIP_IN_PASS", "x")
        if os.name == "posix":
            assert oct(os.stat(d / ".env").st_mode)[-3:] == "600"
    finally:
        L.HERE, L.ENV = old
