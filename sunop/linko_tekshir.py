"""
BIOLIFE: kompaniyalar ro'yxatidagi raqam Linko'da (RITM) mavjud mijozmi — faqat O'QISH (sales/client/?search=).
2026-11-24: Golden Pages yoki boshqa Excel'dagi kompaniyalardan Biolife'ning mavjud mijozlari (savdo agentlarining
do'konlari, ofislar, onlayn mijozlar) chiqariladi — ularga sovuq qo'ng'iroq ketmasin (egasi: B2B agentlar hududi).
.env: LINKO_TOKEN, LINKO_URL. Token bo'lmasa yoki Linko 3 marta javob bermasa — tekshiruvsiz (xabarda aytiladi).
"""
from __future__ import annotations

import json
import os
import re
import urllib.parse
import urllib.request


class LinkoTekshir:
    def __init__(self, url: str | None = None, token: str | None = None, opener=None):
        self.url = (url if url is not None else os.getenv("LINKO_URL", "")).strip().rstrip("/")
        self.token = (token if token is not None else os.getenv("LINKO_TOKEN", "")).strip()
        self.opener = opener or urllib.request.urlopen
        self.xato = 0

    @property
    def ishlaydi(self) -> bool:
        return bool(self.url and self.token) and self.xato < 3

    def __call__(self, tel9: str) -> bool:
        """Raqam (9 xona) Linko mijozlarida bormi. Linko raqamni "90 123 45 67" ko'rinishida topadi (sinov 11-24)."""
        if not self.ishlaydi or len(tel9) != 9:
            return False
        for v in (f"{tel9[:2]} {tel9[2:5]} {tel9[5:7]} {tel9[7:]}", tel9):
            req = urllib.request.Request(
                f"{self.url}/ru/api/v1/sales/client/?search={urllib.parse.quote(v)}&page_size=10",
                headers={"Authorization": f"Token {self.token}"})
            try:
                with self.opener(req, timeout=20) as r:
                    res = json.loads(r.read()).get("results") or []
            except Exception:  # noqa: BLE001
                self.xato += 1
                return False
            # qidiruv matn bo'lagi bo'yicha (icontains) — faqat natija matnida AYNAN shu raqam bo'lsa mijoz
            for c in res:
                raqamlar = re.sub(r"\D", "", json.dumps(c, ensure_ascii=False))
                if tel9 in raqamlar:
                    return True
        return False


def linko_filtr(items: list[dict], tekshir: LinkoTekshir | None = None) -> tuple[list[dict], int, bool]:
    """(qolganlar, Linko mijozi deb chiqarilganlar soni, tekshiruv ishladimi). Har kompaniyaning 2 ta raqami tekshiriladi."""
    t = tekshir or LinkoTekshir()
    if not t.ishlaydi:
        return items, 0, False
    out, chiq = [], 0
    for it in items:
        if any(t(p) for p in it.get("telefonlar", [])[:2]):
            chiq += 1
        else:
            out.append(it)
    return out, chiq, t.ishlaydi
