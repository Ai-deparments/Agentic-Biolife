"""
Joylar (KOMPANIYA.md §2) va OX lokatsiyasini bizning kodga moslash.

Kodlar: office (ofis, qoldiq yo'q), hub (markaziy omborxona va 1-do'kon), spoke2 (2-do'kon). Snapshot'dagi
stock kalitlari faqat shu kodlar. Bazaga birinchi marta yoziladi (ON CONFLICT DO NOTHING): keyin manba baza.

OX_LOCATION_MAP (JSON): {"hub": "<ox_location_id>", "spoke2": ["<id>", "<OX'dagi nomi>"]}. API qoldig'i FAQAT shu
xarita bo'yicha bog'lanadi (id yoki /locations dagi aniq nom). Excel'da ustun/katak nomi bo'ladi, shuning uchun u
yerda xarita qiymatlari + quyidagi standart nomlar (manzillardan) ishlatiladi. Bog'lanmagan joy qoldig'i snapshot'ga
tushmaydi (raw._unmapped_stock), ogohlantirish chiqadi.
"""

import json

from .models import compact

STORE_HOURS = "08:00-21:00"         # do'konlar, haftada 7 kun [?] egasi tasdiqlaydi (SAVOLLAR.md T6)

DEFAULT_LOCATIONS = [
    {"code": "office", "name_uz": "Ofis", "name_ru": "Офис",
     "address_uz": "Toshkent shahri, Yashnobod tumani, Cho'lpon ko'chasi, 18A-uy",
     "address_ru": "г. Ташкент, Яшнабадский район, ул. Чулпон, дом 18А",
     "landmark": None, "hours": None, "lat": None, "lon": None},          # ofis ish vaqti [?] egasi tasdiqlaydi
    {"code": "hub", "name_uz": "Markaziy omborxona va 1-do'kon", "name_ru": "Центральный склад и магазин №1",
     "address_uz": "Toshkent shahri, Yashnobod tumani, Cho'lpon ko'chasi, 15A-uy",
     "address_ru": "г. Ташкент, Яшнабадский район, ул. Чулпон, дом 15А",
     "landmark": None, "hours": STORE_HOURS, "lat": None, "lon": None},   # mo'ljal va xarita nuqtasi [?]
    {"code": "spoke2", "name_uz": "2-do'kon", "name_ru": "Магазин №2",
     "address_uz": "Toshkent shahri, Yashnobod tumani, Amir Temur MFY, Ohangaron shoh ko'chasi, 55/2-uy",
     "address_ru": "г. Ташкент, Яшнабадский район, МСГ Амир Темур, ул. Ахангарон шох, дом 55/2",
     "landmark": None, "hours": STORE_HOURS, "lat": None, "lon": None},
]
LOCATION_CODES = tuple(loc["code"] for loc in DEFAULT_LOCATIONS)

# Excel ustun/katak nomlari uchun standart moslik (manzil va atamalardan). Xarita qiymatlari bulardan ustun.
DEFAULT_ALIASES = {
    "hub": ["hub", "spoke1", "spoke 1", "markaziy ombor", "markaziy omborxona", "центральный склад", "1-do'kon",
            "1 do'kon", "1-sonli", "магазин 1", "магазин №1", "cho'lpon 15", "чулпон 15", "chulpon 15"],
    "spoke2": ["spoke2", "spoke 2", "2-do'kon", "2 do'kon", "2-sonli", "магазин 2", "магазин №2", "ohangaron",
               "ахангарон", "axangaron", "55/2"],
}


def parse_location_map(value) -> dict[str, list[str]]:
    """OX_LOCATION_MAP -> {"hub": ["12"], ...}. Bo'sh -> {}. Noto'g'ri JSON -> ValueError (sinxron xato)."""
    if value is None:
        return {}
    if isinstance(value, dict):
        data = value
    else:
        s = str(value).strip()
        if not s:
            return {}
        try:
            data = json.loads(s)
        except ValueError as e:
            raise ValueError(f"OX_LOCATION_MAP noto'g'ri JSON: {e.msg}") from None
        if not isinstance(data, dict):
            raise ValueError("OX_LOCATION_MAP JSON obyekt bo'lishi kerak: {\"hub\": \"<ox_id>\"}")
    out: dict[str, list[str]] = {}
    for code, ids in data.items():
        vals = ids if isinstance(ids, (list, tuple)) else [ids]
        clean = [str(v).strip() for v in vals if v is not None and str(v).strip()]
        if clean:
            out[str(code).strip()] = clean
    return out


class LocationMatcher:
    """OX lokatsiya id/nomi yoki Excel sarlavhasi -> bizning kod."""

    def __init__(self, location_map: dict | None = None, *, known_codes=LOCATION_CODES, use_defaults: bool = True):
        self.map = parse_location_map(location_map or {})
        self.known = tuple(known_codes)
        self._exact: dict[str, str] = {}            # xarita qiymati (id yoki nom) -> kod
        for code, vals in self.map.items():
            for v in vals:
                self._exact[v] = code
                self._exact.setdefault(compact(v), code)
        self._contains: list[tuple[str, str]] = []  # (alias kaliti, kod) — uzunlari oldin
        for code, vals in self.map.items():         # Excel: xaritadagi nom ('Чулпон') ustun nomi ichida bo'lsa
            for v in vals:
                c = compact(v)
                if len(c) >= 4 and not c.isdigit():
                    self._contains.append((c, code))
        if use_defaults:
            for code, names in DEFAULT_ALIASES.items():
                for n in names:
                    self._contains.append((compact(n), code))
        for code in set(self.known) | set(self.map):
            self._contains.append((compact(code), code))
        self._contains.sort(key=lambda t: -len(t[0]))

    def unknown_codes(self) -> list[str]:
        """Xaritadagi, lekin joylar ro'yxatida yo'q kodlar (ogohlantirish uchun)."""
        return sorted(c for c in self.map if c not in self.known)

    def by_ox_id(self, ox_location_id, name=None) -> str | None:
        """API: faqat xarita bo'yicha (id yoki /locations dagi aniq nom). Taxmin qilinmaydi."""
        if ox_location_id is not None:
            code = self._exact.get(str(ox_location_id).strip())
            if code:
                return code
        if name:
            code = self._exact.get(str(name).strip())
            if code:
                return code
            c = compact(name)
            if c:
                return self._exact.get(c)
        return None

    def match_text(self, label) -> str | None:
        """Excel: ustun yoki katak nomi ('Остаток Чулпон 15А', 'Markaziy ombor') -> kod."""
        if label is None:
            return None
        raw = str(label).strip()
        if raw in self._exact:
            return self._exact[raw]
        c = compact(raw)
        if not c:
            return None
        if c in self._exact:
            return self._exact[c]
        for alias, code in self._contains:
            if alias and alias in c:
                return code
        return None
