"""
BIOLIFE: dialplan iboralari uchun ovoz fayllari (Asterisk sounds/biolife/*.sln24) — botning o'z VoiceLab TTS'i bilan
(o'sha ovoz: VL_TTS_VOICE). Fayl 24 kHz, 16-bit, mono xom PCM (VoiceLab TTS keshi formati) = Asterisk "sln24".

    band           — BIOLIFE_MAX_CALLS to'lganda (bot ulanmaydi)
    operator_band  — bosh operatorga ulashda javob bo'lmasa (OPERATOR_ULASH=1)

Faqat QO'LDA, biolife sifatida (VOICELAB_API_KEY .env dan; tarmoq kerak):

    cd /opt/biolife && sudo -u biolife venv/bin/python deploy/biolife/ovoz_yasash.py data/ovoz
    sudo install -d -o root -g asterisk -m 755 /var/lib/asterisk/sounds/biolife
    sudo install -o root -g asterisk -m 644 /opt/biolife/data/ovoz/*.sln24 /var/lib/asterisk/sounds/biolife/

Avval tinglab ko'ring (masalan: sox -t raw -r 24000 -e signed -b 16 -c 1 band.sln24 band.wav). Matnni o'zgartirish:
--matn band="..." (bir necha marta). Iboralar va'da bermaydi: band-* fayllarini hozircha hech kim o'qimaydi, shuning
uchun "o'zimiz qayta qo'ng'iroq qilamiz" deyilmaydi (POYDEVOR 11.1 #6); operator_band paytida murojaat va guruh xabari
allaqachon yozilgan (QURILISH_REJASI §6), shuning uchun "bosh operatorimiz bog'lanadi" va'dasining egasi bor.
"""

import argparse
import asyncio
import os
import sys

APP = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

IBORALAR = {
    "band": "Assalomu alaykum. Hozir barcha operatorlarimiz band. Iltimos, bir necha daqiqadan keyin qayta "
            "qo'ng'iroq qiling.",
    "operator_band": "Bosh operatorimiz hozir javob bera olmadi. Murojaatingiz yozib olindi, u siz bilan tez orada "
                     "bog'lanadi. Rahmat.",
}
NOMLAR = tuple(IBORALAR)
MIN_BAYT = 24000 * 2 // 2                 # 0,5 s dan qisqa — sintez buzilgan


def yoz(pcm: bytes, path: str) -> None:
    """PCM -> .sln24 (atomar: vaqtinchalik fayl -> os.replace). Juda qisqa/toq uzunlik — xato."""
    if len(pcm) < MIN_BAYT or len(pcm) % 2:
        raise ValueError(f"{os.path.basename(path)}: ovoz juda qisqa yoki buzilgan ({len(pcm)} bayt)")
    tmp = f"{path}.tmp"
    with open(tmp, "wb") as f:
        f.write(pcm)
    os.replace(tmp, path)


def iboralar(qoshimcha: list[str]) -> dict[str, str]:
    out = dict(IBORALAR)
    for item in qoshimcha:
        nom, sep, matn = item.partition("=")
        if not sep or nom not in NOMLAR or not matn.strip():
            raise ValueError(f"--matn {item!r}: {', '.join(NOMLAR)}=\"...\" ko'rinishida bo'lsin")
        out[nom] = matn.strip()
    return out


async def yasash(chiqish: str, matnlar: dict[str, str]) -> list[str]:
    if APP not in sys.path:
        sys.path.insert(0, APP)
    from sunop.vl_call import VoiceLabStack

    stack = VoiceLabStack()
    yozildi = []
    try:
        if not await stack.start():
            raise RuntimeError("VoiceLab TTS ishga tushmadi (VOICELAB_API_KEY, ruxsatlar, balans)")
        for nom, matn in matnlar.items():
            pcm = bytearray()
            async for chunk in stack.tts.synthesize(matn, "uz"):
                pcm += chunk
            path = os.path.join(chiqish, f"{nom}.sln24")
            yoz(bytes(pcm), path)
            yozildi.append(f"{path} ({len(pcm) / 48000:.1f} s): {matn}")
    finally:
        await stack.close(20)
    return yozildi


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    ap = argparse.ArgumentParser(description="BIOLIFE: band / operator_band ovoz fayllari (.sln24)")
    ap.add_argument("chiqish", help="papka (masalan data/ovoz)")
    ap.add_argument("--matn", action="append", default=[], help='nom="matn" (standart iboralar o\'rniga)')
    ap.add_argument("--korsat", action="store_true", help="faqat matnlarni ko'rsatadi (sintez yo'q)")
    a = ap.parse_args(argv)
    try:
        matnlar = iboralar(a.matn)
    except ValueError as e:
        print(f"  ⛔ {e}")
        return 2
    if a.korsat:
        for nom, matn in matnlar.items():
            print(f"  {nom}: {matn}")
        return 0
    os.makedirs(a.chiqish, exist_ok=True)
    try:
        for qator in asyncio.run(yasash(a.chiqish, matnlar)):
            print(f"  💾 {qator}")
    except Exception as e:  # noqa: BLE001 — sabab ekranga (kalit chiqmaydi: VoiceLab xatolari redact qilingan)
        print(f"  ⛔ {type(e).__name__}: {str(e)[:200]}")
        return 1
    print("  Keyin (root): install -o root -g asterisk -m 644 <papka>/*.sln24 /var/lib/asterisk/sounds/biolife/")
    return 0


if __name__ == "__main__":
    sys.exit(main())
