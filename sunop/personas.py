"""
Operator(lar): ism, ovoz, jins. Bir nechta bo'lsa — og'irlik bo'yicha silliq navbat (Adamari personas.py).
PERSONAS="Madina:Kore:ayol"  PERSONA_WEIGHTS="1"   (BIOLIFE: bitta ayol operator Madina; ism — OPERATOR_ISMI)

Biolife'da ROP (AI rahbar) personasi YO'Q: eskalatsiya — odam (bosh operator), tools.operator_ulash. Dvigateldagi
KUMUSH ROP ilgaklari `personas.ROP` ni getattr bilan o'qiydi — nom yo'qligi uchun ishlamaydi.
"""

from dataclasses import dataclass

from .config import PERSONA_WEIGHTS, PERSONAS


@dataclass(frozen=True)
class Persona:
    name: str
    voice: str
    gender: str        # ayol | erkak


def parse(spec: str = PERSONAS, weights: str = PERSONA_WEIGHTS) -> list[tuple[Persona, int]]:
    out = []
    for item in [x.strip() for x in spec.split(",") if x.strip()]:
        parts = [p.strip() for p in item.split(":")]
        out.append(Persona(parts[0], parts[1] if len(parts) > 1 and parts[1] else "Kore",
                           parts[2] if len(parts) > 2 and parts[2] else "ayol"))
    if not out:
        out = [Persona("Madina", "Kore", "ayol")]
    ws = [x.strip() for x in weights.split(",")] if weights.strip() else []
    return [(p, max(0, int(ws[i])) if i < len(ws) and ws[i].isdigit() else 1) for i, p in enumerate(out)]


class Rotator:
    def __init__(self, items: list[tuple[Persona, int]]):
        self.items = [(p, w) for p, w in items if w > 0] or items[:1]
        self.current = [0] * len(self.items)

    def next(self) -> Persona:
        total = sum(w for _, w in self.items)
        for i, (_, w) in enumerate(self.items):
            self.current[i] += w
        best = max(range(len(self.items)), key=lambda i: self.current[i])
        self.current[best] -= total
        return self.items[best][0]


ALL = [p for p, _ in parse()]
_rotator = Rotator(parse())


def next_persona() -> Persona:
    return _rotator.next()
