"""Kichik DOCX yozuvchi (python-docx kerak emas): sarlavhalar, oddiy va rangli kartochka-paragraflar.

Bot senariylarini Word'da ochish/chop etish uchun ("DOCX yuklab olish"). Faqat standart kutubxona: zipfile + XML.
"""

from __future__ import annotations

import io
import zipfile
from xml.sax.saxutils import escape

_CT = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.styles+xml"/>
</Types>"""
_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""
_DOC_RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>
</Relationships>"""
_W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
_STYLES = f"""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<w:styles {_W}>
<w:docDefaults><w:rPrDefault><w:rPr><w:rFonts w:ascii="Calibri" w:hAnsi="Calibri" w:cs="Calibri"/><w:sz w:val="22"/>
</w:rPr></w:rPrDefault><w:pPrDefault><w:pPr><w:spacing w:after="80" w:line="264" w:lineRule="auto"/></w:pPr>
</w:pPrDefault></w:docDefaults>
<w:style w:type="paragraph" w:default="1" w:styleId="Normal"><w:name w:val="Normal"/></w:style>
<w:style w:type="paragraph" w:styleId="Title"><w:name w:val="Title"/><w:basedOn w:val="Normal"/><w:pPr>
<w:spacing w:after="120"/></w:pPr><w:rPr><w:b/><w:color w:val="0B4F8A"/><w:sz w:val="40"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/><w:basedOn w:val="Normal"/><w:pPr>
<w:keepNext/><w:pageBreakBefore/><w:spacing w:before="120" w:after="120"/><w:outlineLvl w:val="0"/></w:pPr><w:rPr><w:b/>
<w:color w:val="0B4F8A"/><w:sz w:val="32"/></w:rPr></w:style>
<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/><w:basedOn w:val="Normal"/><w:pPr>
<w:keepNext/><w:spacing w:before="240" w:after="60"/><w:outlineLvl w:val="1"/></w:pPr><w:rPr><w:b/><w:sz w:val="26"/>
</w:rPr></w:style>
</w:styles>"""


class Hujjat:
    def __init__(self):
        self._p: list[str] = []

    @staticmethod
    def _run(matn: str, *, qalin=False, kursiv=False, rang="", olcham=0) -> str:
        pr = "".join(x for x in ("<w:b/>" if qalin else "", "<w:i/>" if kursiv else "",
                                 f'<w:color w:val="{rang}"/>' if rang else "",
                                 f'<w:sz w:val="{olcham}"/>' if olcham else ""))
        return (f"<w:r>{f'<w:rPr>{pr}</w:rPr>' if pr else ''}"
                f'<w:t xml:space="preserve">{escape(matn)}</w:t></w:r>')

    def sarlavha(self, matn: str, daraja: int = 1) -> None:
        uslub = {0: "Title", 1: "Heading1", 2: "Heading2"}[daraja]
        self._p.append(f'<w:p><w:pPr><w:pStyle w:val="{uslub}"/></w:pPr>{self._run(matn)}</w:p>')

    def matn(self, matn: str, *, kursiv=False, rang="") -> None:
        self._p.append(f"<w:p>{self._run(matn, kursiv=kursiv, rang=rang)}</w:p>")

    def karta(self, yorliq: str, matn: str, rang: str, chekinish: int = 0) -> None:
        """Chap chizig'i rangli paragraf: «YORLIQ  matn» (ProAudit kartochkalari kabi)."""
        ppr = (f'<w:pPr><w:pBdr><w:left w:val="single" w:sz="24" w:space="8" w:color="{rang}"/></w:pBdr>'
               f'<w:shd w:val="clear" w:color="auto" w:fill="F6F8FB"/><w:ind w:left="{200 + chekinish}"/>'
               '<w:spacing w:after="60"/></w:pPr>')
        self._p.append(f"<w:p>{ppr}{self._run(yorliq.upper() + '   ', qalin=True, rang=rang, olcham=16)}"
                       f"{self._run(matn)}</w:p>")

    def bayt(self) -> bytes:
        body = "".join(self._p)
        doc = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?><w:document {_W}><w:body>{body}'
               '<w:sectPr><w:pgSz w:w="11906" w:h="16838"/><w:pgMar w:top="1134" w:right="1134" w:bottom="1134" '
               'w:left="1134" w:header="708" w:footer="708" w:gutter="0"/></w:sectPr></w:body></w:document>')
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("[Content_Types].xml", _CT)
            z.writestr("_rels/.rels", _RELS)
            z.writestr("word/_rels/document.xml.rels", _DOC_RELS)
            z.writestr("word/document.xml", doc)
            z.writestr("word/styles.xml", _STYLES)
        return buf.getvalue()


RANG = {"bosqich": "D97706", "operator": "2563EB", "mijoz": "9333EA", "javob": "0891B2"}


def senariylar_docx(senariylar: list[tuple[str, dict, bool]], sana: str) -> bytes:
    """[(sarlavha, senariy, o'zgartirilganmi)] -> .docx baytlari."""
    h = Hujjat()
    h.sarlavha("Biolife — bot skripti (senariylar)", 0)
    h.matn(f"AI operator Gulnoza telefonda shu senariylar bo'yicha gaplashadi. Holat: {sana}.", kursiv=True,
           rang="5E6F82")
    for i, (nom, s, ozg) in enumerate(senariylar, 1):
        h.sarlavha(f"{i}. {nom}", 1)
        if s.get("maqsad"):
            h.matn(f"Maqsad: {s['maqsad']}", kursiv=True)
        h.matn("O'zgartirilgan (egasi tahrir qilgan)" if ozg else "Standart senariy", rang="5E6F82")
        for n, q in enumerate(s.get("qadamlar") or [], 1):
            h.sarlavha(f"{n}-bosqich. {q.get('bosqich', '')}", 2)
            if q.get("operator"):
                h.karta("Operator gapi", q["operator"], RANG["operator"])
            for j in q.get("javoblar") or []:
                h.karta("Mijoz javobi", j.get("mijoz") or "…", RANG["mijoz"], 360)
                h.karta("Operator javobi", j.get("operator") or "…", RANG["javob"], 720)
    return h.bayt()
