"""
KUMUSH NUR AI operatori — telefon (Asterisk AudioSocket). Dvigatel Sun-Hightech'dan (sunop).

  VoiceLab (VOICELAB_API_KEY bo'lsa, OPERATOR=auto): STT + LLM + TTS — hammasi VoiceLab, realtime (sunop/vl_call.py)
  Gemini Live (OPERATOR=gemini yoki VoiceLab kaliti yo'q): avvalgidek (sunop/live.py)

    python sun_operator.py --sip              # servis shu buyruqni ishlatadi (deploy/kumush/systemd/kumush-operator.service)
    python sun_operator.py --tekshir          # VoiceLab: ovoz, LLM, STT haqiqatan ishlaydimi (TAYYOR / TAYYOR EMAS)
    python sun_operator.py --make-greeting    # salom va tayyor gaplarni oldindan keshga yozish (0 ms salom)

Telefonsiz sinov (matn bilan, xuddi shu prompt va tool'lar): python sun_chat.py
"""

import asyncio
import os
import sys
import time

from sunop.config import BRIDGE_HOST, BRIDGE_PORT, GOOGLE_API_KEY, OPERATOR, OUTPUT_RATE, VOICELAB_API_KEY


def _client():
    from google import genai

    if not GOOGLE_API_KEY:
        raise SystemExit("GOOGLE_API_KEY .env da yo'q!")
    return genai.Client(api_key=GOOGLE_API_KEY)


def run_sip():
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--sip", action="store_true")
    ap.add_argument("--host", default=BRIDGE_HOST)
    ap.add_argument("--port", type=int, default=BRIDGE_PORT)
    args = ap.parse_args()
    try:
        if OPERATOR == "voicelab":
            from sunop.vl_call import VoiceLabStack, serve as vl_serve

            if not VOICELAB_API_KEY:
                raise SystemExit("OPERATOR=voicelab, lekin VOICELAB_API_KEY .env da yo'q!")
            asyncio.run(vl_serve(VoiceLabStack(), args.host, args.port))
        else:
            from sunop.live import serve

            asyncio.run(serve(_client(), args.host, args.port))
    except KeyboardInterrupt:
        pass
    except SystemExit:
        raise
    except Exception as e:  # noqa: BLE001 — kutilmagan start xatosi (port band, import): crash-loop emas, 60 s + alert
        from sunop import alert
        from sunop.config import VL_RESTART_DELAY_SECS

        print(f"  ⛔ Operator ishga tushmadi: {e!r} — {VL_RESTART_DELAY_SECS:.0f} s dan keyin qayta", flush=True)
        alert.send("operator_crash", f"Operator ishga tushmadi: {str(e)[:160]} — {VL_RESTART_DELAY_SECS:.0f} s dan "
                   f"keyin restart", "crit", interval=0)
        time.sleep(VL_RESTART_DELAY_SECS)
        raise SystemExit(1)


async def _tekshir() -> bool:
    """Haqiqiy VoiceLab bilan: ovoz (TTS), LLM (Kumush prompti va tool'lari bilan bitta javob), STT (TTS ovozini qayta
    tanib olish). Mahsulot so'ralsa katalog snapshot'idan (KATALOG_SNAPSHOT) qidiriladi."""
    import numpy as np
    import soxr

    from sunop import business
    from sunop.personas import ALL
    from sunop.prompts import build_prompt
    from sunop.tools import ToolContext
    from sunop.vl_call import VoiceLabStack, essential_phrases
    from sunop.vl_llm import Turn, VoiceLabLLM
    from sunop.voicelab import redact

    if not VOICELAB_API_KEY:
        print("  ⛔ VOICELAB_API_KEY .env da yo'q (voicelab.uz → API keys)")
        return False
    stack = VoiceLabStack()
    ok = {"tts": False, "llm": False, "stt": False}
    try:
        await stack.vl.start()
        ms = await stack.vl.ping()
        print(f"  VoiceLab: {stack.vl.base_url}, ping {f'{ms:.0f} ms' if ms else 'javob yo`q'} ({stack.vl.proto})")
        t0 = time.perf_counter()
        if await stack.voice.start():
            pcm = b"".join([c async for c in stack.voice.synthesize("Salom, bu ovoz sinovi.")])
            ok["tts"] = len(pcm) > OUTPUT_RATE * 2 * 0.3
            print(f"  {'✅' if ok['tts'] else '⛔'} TTS: ovoz {stack.voice.voice_label} ({stack.voice.voice}), "
                  f"{len(pcm) / (OUTPUT_RATE * 2):.1f} s, {(time.perf_counter() - t0) * 1000:.0f} ms")
        else:
            print(f"  ⛔ TTS: {redact(str(stack.voice.start_error))[:200]}")
        llm = VoiceLabLLM(stack.chat, build_prompt(ALL[0], "in", "998901234567"), ToolContext(call_id="tekshir"),
                          hold_secs=0)
        llm.add_user_text("[SYSTEM: Mijoz qo'ng'iroq qildi.]")
        llm.add_model_text(business.greeting_in(ALL[0].name))
        turn = Turn(user_text="Assalomu alaykum, sement M besh yuz bormi, narxi qancha?")
        t0 = time.perf_counter()
        first = None
        try:
            async for _ in llm.stream(turn):
                first = first or (time.perf_counter() - t0) * 1000
            ok["llm"] = bool(turn.text.strip())
            print(f"  {'✅' if ok['llm'] else '⛔'} LLM {stack.chat.label}: birinchi so'z {first or 0:.0f} ms — "
                  f"\"{turn.text.strip()[:120]}\"")
        except Exception as e:  # noqa: BLE001
            print(f"  ⛔ LLM: {redact(str(e))[:200]}")
        if ok["tts"]:
            pcm24 = b"".join([c async for c in stack.voice.synthesize("Menga yigirmalik plastik quvur kerak.")])
            x = soxr.resample(np.frombuffer(pcm24, np.int16).astype(np.float32), OUTPUT_RATE, 16000)
            pcm16 = np.clip(x, -32768, 32767).astype(np.int16).tobytes()
            t0 = time.perf_counter()
            try:
                text = await stack.stt.transcribe(pcm16, "uz")
                ok["stt"] = bool(text.strip())
                print(f"  {'✅' if ok['stt'] else '⛔'} STT: \"{text}\" ({(time.perf_counter() - t0) * 1000:.0f} ms)")
            except Exception as e:  # noqa: BLE001
                print(f"  ⛔ STT: {redact(str(e))[:200]}")
            made = await stack.tts.warm(essential_phrases())
            print(f"  💾 kesh: {made} ta yangi jumla yozildi")
        else:
            print("  ⏭ STT: TTS ishlamagani uchun sinalmadi")
    finally:
        await stack.close()
    bad = [k.upper() for k, v in ok.items() if not v]
    print(f"\n  {'✅ TAYYOR' if not bad else '⛔ TAYYOR EMAS: ' + ', '.join(bad)}"
          + ("" if not bad else " — kalit ruxsatlari (LLM, Speech to text, Realtime STT, Text to speech, "
                                "Realtime TTS, Voices: read) va balansni tekshiring"))
    return not bad


def run_make_greeting():
    if OPERATOR == "voicelab":
        from sunop.vl_call import VoiceLabStack, prepare

        async def go():
            stack = VoiceLabStack()
            try:
                return await prepare(stack)
            finally:
                await stack.close(20)
        sys.exit(0 if asyncio.run(go()) else 1)
    from sunop.live import greeting_path, greeting_pcm, greeting_text, make_greeting_cache
    from sunop.personas import ALL

    client = _client()
    force = "--force" in sys.argv
    for p in ALL:
        print(f"  {p.name} ({p.voice}): {greeting_text(p)}")
        if greeting_pcm(p) and not force:
            print("  ✔ salom keshi bor")
            continue
        path = asyncio.run(make_greeting_cache(client, p))
        print(f"  💾 yozildi ({os.path.getsize(path) / (OUTPUT_RATE * 2):.1f} s) — {greeting_path(p)}")


if __name__ == "__main__":
    if "--make-greeting" in sys.argv:
        run_make_greeting()
    elif "--tekshir" in sys.argv:
        sys.exit(0 if asyncio.run(_tekshir()) else 1)
    elif "--sip" in sys.argv:
        run_sip()
    else:
        print(__doc__)
