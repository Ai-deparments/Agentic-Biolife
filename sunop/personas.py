"""
Operator(lar): ism, ovoz, jins. Bir nechta bo'lsa — og'irlik bo'yicha silliq navbat (Adamari personas.py).
PERSONAS="Gulnoza:Kore:ayol"  PERSONA_WEIGHTS="1"   (KUMUSH: bitta ayol operator; ism — OPERATOR_ISMI)

KUMUSH: ROP — savdo bo'limi rahbari (AI agent, QURILISH_REJASI §5): operator rop_ulash chaqirganda shu qo'ng'iroqning
o'zida persona almashadi (vl_call). Ovozi VL_TTS_VOICE_ROP (standart Lola), ismi ROP_ISMI (bo'sh — faqat lavozim).
"""

from dataclasses import dataclass

from .config import PERSONA_WEIGHTS, PERSONAS, ROP_ISMI, ROP_JINS, VL_TTS_VOICE_ROP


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
        out = [Persona("Gulnoza", "Kore", "ayol")]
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

# KUMUSH: ROP personasi (ism bo'sh bo'lishi mumkin — prompt va salom lavozim bilan tanishtiradi)
ROP = Persona(ROP_ISMI, VL_TTS_VOICE_ROP, "erkak" if ROP_JINS == "erkak" else "ayol")


def next_persona() -> Persona:
    return _rotator.next()
