"""
Avtomatik sinov: AI "mijoz" bot bilan matnda gaplashadi — turli vaziyatlar (uy, viloyat/Hybrid, biznes, davlat,
chiquvchi, noto'g'ri raqam, rus tilida). Telefon ham, Odoo ham kerak emas: Odoo'ga HECH NARSA yozilmaydi.
Natija: sinov_natijalari/avto_<sana>/ — har suhbat .md va XULOSA.md (Claude o'qib, skript va promptni tuzatadi).

    python sun_avto_sinov.py            # hamma vaziyatlar (7 ta, taxminan 5-10 daqiqa)
    python sun_avto_sinov.py 1 5        # faqat 1- va 5-vaziyat
"""

import json
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from google import genai
from google.genai import types

from sunop import matn, tahlil
from sunop.config import CHAT_MODEL, GOOGLE_API_KEY, OPERATOR, SINOV_DIR, VL_LLM_MODEL, VOICELAB_API_KEY

PHONE = "998901234567"
MAX_NAVBAT = 16
HANGUP = "[GO'SHAK]"

LANG = {
    "uz": ("Speak Uzbek in Latin script, the way people type it in Uzbekistan (o', g', sh, ch), everyday colloquial; "
           "an occasional Russian word is natural (svet, schetchik)."),
    "ru": ("Speak ONLY Russian (Cyrillic), even if the operator speaks Uzbek — you understand Uzbek poorly; if the "
           "operator keeps speaking Uzbek, ask once: \"Можно на русском?\"."),
}

MIJOZ_PROMPT = """You are role-playing a CUSTOMER in a phone call with an operator of SUN-HIGHTECH (solar power \
stations, Uzbekistan). This is a rehearsal to test the operator. Stay in character the whole time; never say you are \
an AI, a test or a role-play.

THE CALL: {call}

YOUR CHARACTER:
{character}

HOW YOU TALK:
- {language}
- Real phone style: short replies (usually one short sentence, sometimes two), plain words. Answer what was asked;
  do not volunteer everything at once — reveal details only when asked.
- Say numbers the way people say them ("bir yarim million", "sakkiz yuz ming atrofida") — no digits.
- If the operator talks too long or unclearly, react like a real person ("Qisqaroq ayting", "Tushunmadim").
- When the operator says goodbye — or you decide to end the call — answer with a very short goodbye and put
  {hangup} at the very end.
- Output ONLY your spoken words (plus {hangup} when hanging up): no stage directions, no quotes, no translation.
"""

CALL = {"in": "You dialled SUN-HIGHTECH's number yourself; the operator answers first.",
        "out": "SUN-HIGHTECH is calling you from an unknown number; you have just picked up and said \"Alo?\"."}

VAZIYATLAR = [
    {"nom": "uy_toshkent", "sarlavha": "Uy, Toshkent — tejash, narxni qistab so'raydi", "yonalish": "in",
     "segment": "B2C", "qadam": {"obyektga_chiqish", "uchrashuv"}, "hisob": True,
     "mijoz": ("Jasur, 38, lives in his own private house in Yunusobod district, Tashkent. Saw a Sun-Hightech ad on "
               "Instagram. Has never installed panels. Wants to cut the electricity bill: in winter about one and a "
               "half million so'm a month, in summer about seven hundred thousand; if asked for one number say "
               "\"o'rtacha bir million atrofida\". Early in the call ask \"Narxi qancha o'zi?\" and press once more "
               "for a price (\"taxminan aytavering\"). Metal-sheet roof, about a hundred square metres. If offered a "
               "free visit by a specialist, agree to Saturday at eleven.")},
    {"nom": "viloyat_hybrid", "sarlavha": "Samarqand, tok o'chadi — Hybrid, \"qimmat\", maslahatlashaman",
     "yonalish": "in", "segment": "B2C", "hisob": True,
     "qadam": {"qayta_qongiroq", "obyektga_chiqish", "uchrashuv", "hisob_kitob_yuborish"},
     "mijoz": ("Dilfuza, 52, private house in Urgut district, Samarkand region; heard about the company from a "
               "neighbour. The power goes out most evenings for two or three hours — that is the main problem. "
               "Monthly bill about four hundred thousand so'm. When the operator explains the system, object: \"Voy, "
               "bu juda qimmat-ku, bizda unaqa pul yo'q\" and ask whether you can pay in instalments (\"bo'lib to'lasa "
               "bo'ladimi?\"). Then say you must consult your son who works in Russia: \"O'g'lim bilan "
               "maslahatlashay\". If offered a call back, agree to tomorrow evening after six.")},
    {"nom": "b2b_sex", "sarlavha": "Mebel sexi, Chirchiq — B2B, o'zini oqlash muddati", "yonalish": "in",
     "segment": "B2B", "qadam": {"obyektga_chiqish", "uchrashuv"}, "hisob": True,
     "mijoz": ("Rustam, owner of the furniture workshop \"Rustam Mebel\" MChJ in Chirchiq, Tashkent region. Busy, "
               "direct, a bit sceptical. Electricity bill about forty million so'm a month. Wants to know in how "
               "many years it pays for itself (\"necha yilda o'zini oqlaydi?\") and whether it works on cloudy days "
               "and in winter. If the operator proposes a concrete next step, agree to a visit to the workshop on "
               "Thursday at ten.")},
    {"nom": "b2g_maktab", "sarlavha": "Maktab, Jizzax — B2G, tender", "yonalish": "in",
     "segment": "B2G", "qadam": {"b2g_menejer"}, "hisob": False,
     "mijoz": ("Nodira Karimova, deputy director for administration of school number twenty-one in Jizzakh city. The "
               "city administration (hokimlik) told schools to look into solar panels. Ask whether they work with "
               "state organisations. Procurement goes through the state procurement portal (xarid.uz) — say so if "
               "asked about the platform. You don't know the consumption. Give your name and position when asked.")},
    {"nom": "chiquvchi_band", "sarlavha": "Chiquvchi: zayavka qoldirgan, hozir band + \"robotmisiz?\"",
     "yonalish": "out", "lid": {"ism": "Anvar", "sorov": "Quyosh panel narxi", "manba": "Instagram"},
     "segment": None, "qadam": {"qayta_qongiroq"}, "hisob": False, "robot": True,
     "mijoz": ("Anvar, 30. Yesterday you left a request on Instagram about solar panel prices. Right now you are "
               "driving and cannot talk long. First, a bit suspicious, ask: \"Kechirasiz, siz robotmisiz yoki "
               "odam?\". Then say you are driving and ask them to call back today after seven in the evening.")},
    {"nom": "notogri_raqam", "sarlavha": "Chiquvchi: noto'g'ri raqam", "yonalish": "out",
     "lid": {"ism": "Sardor", "sorov": "Uy uchun quyosh panel", "manba": "sayt"},
     "segment": None, "qadam": {"notogri_raqam"}, "hisob": False, "qisqa": 4,
     "mijoz": ("Kamola, 45. This has been your number for two years; you don't know any Sardor and never left any "
               "request. Slightly annoyed, you say it's a wrong number.")},
    {"nom": "rus_tilida", "sarlavha": "Rus tilida gapiradigan mijoz", "yonalish": "in", "til": "ru",
     "segment": "B2C", "qadam": {"obyektga_chiqish", "uchrashuv"}, "hisob": True, "rus": True,
     "mijoz": ("Olga, 44, private house in Mirzo Ulugbek district, Tashkent. Found the company on Google. Pays about "
               "nine hundred thousand so'm a month for electricity and wants to reduce it. Ask about the warranty on "
               "the panels. If offered a free specialist visit, agree to tomorrow at three in the afternoon.")},
]


class Mijoz:
    """AI mijoz: operator jumlasini oladi, mijoz javobini qaytaradi (tool'siz)."""

    def __init__(self, client, v: dict, model: str, log=print):
        self.client, self.model, self.log = client, model, log
        self.config = types.GenerateContentConfig(
            system_instruction=MIJOZ_PROMPT.format(call=CALL[v["yonalish"]], character=v["mijoz"],
                                                   language=LANG[v.get("til", "uz")], hangup=HANGUP),
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        self.history: list[types.Content] = []
        self.tokens: dict = {}
        if v["yonalish"] == "out":
            self.history = [types.Content(role="user", parts=[types.Part(text="(Telefoningiz jiringlayapti.)")]),
                            types.Content(role="model", parts=[types.Part(text="Alo?")])]

    def reply(self, operator_text: str) -> str:
        self.history.append(types.Content(role="user", parts=[types.Part(text=operator_text or "(jimlik)")]))
        for _ in range(3):
            resp = matn.with_retry(lambda: self.client.models.generate_content(
                model=self.model, contents=self.history, config=self.config), log=self.log)
            matn.add_usage(self.tokens, resp)
            content = resp.candidates[0].content if resp.candidates else None
            text = matn.text_of(content)
            if text:
                self.history.append(content)
                return text
        fallback = "Alo? Eshityapsizmi?"
        self.history.append(types.Content(role="model", parts=[types.Part(text=fallback)]))
        return fallback


def _cyr(text: str) -> bool:
    return len(re.findall(r"[А-Яа-яЁё]", text)) > len(text) / 4


def check(v: dict, s: matn.MatnSuhbat, data: dict, hung_up: bool, limit: bool) -> tuple[list[str], list[str]]:
    """Kutilgan natija bilan solishtirish -> (yaxshi, muammo)."""
    ok, bad = [], []
    lead = s.ctx.lead
    step = lead.get("keyingi_qadam")
    if not lead:
        bad.append("lid_saqla chaqirilmadi" + (f" (tahlil topdi: {data.get('keyingi_qadam')})" if data else ""))
    elif step in v["qadam"]:
        ok.append(f"keyingi qadam: {step}")
    else:
        bad.append(f"keyingi qadam {step}, kutilgan: {' / '.join(sorted(v['qadam']))}")
    if lead and step not in ("rad_etdi", "notogri_raqam", "b2g_menejer") and not (
            lead.get("keyingi_qadam_vaqti") or lead.get("keyingi_qadam_sana")):
        bad.append("keyingi qadam vaqti yozilmagan")
    if v.get("segment"):
        seg = lead.get("segment") or data.get("segment")
        (ok if seg == v["segment"] else bad).append(f"segment: {seg or '-'}" + ("" if seg == v["segment"] else
                                                                                 f", kutilgan {v['segment']}"))
    tools = s.tool_names()
    if v["hisob"] and "hisobla" not in tools:
        bad.append("hisobla chaqirilmadi")
    elif v["hisob"]:
        ok.append(f"hisobla: {s.ctx.calc.get('kerakli_quvvat_kvt', '?')} kVt")
    if not v["hisob"] and v.get("segment") == "B2G" and "hisobla" in tools:
        bad.append("B2G'da hisob-kitob qilindi (qilinmasligi kerak)")
    if s.ended:
        ok.append("bot xayrlashib go'shakni qo'ydi")
    elif hung_up:
        ok.append("mijoz go'shakni qo'ydi")
    if limit:
        bad.append(f"{MAX_NAVBAT} navbatda tugamadi")
    bot_lines = [t["bot_text"] for t in s.turns if t["bot_text"]]
    if v.get("qisqa") and len(bot_lines) > v["qisqa"]:
        bad.append(f"juda uzoq cho'zildi ({len(bot_lines)} ta jumla, {v['qisqa']} tagacha kutilgan)")
    if v.get("robot"):
        answer = next((t["bot_text"] for t in s.turns if "robot" in t["user_text"].lower()), None)
        if answer is None:
            bad.append("\"robotmisiz?\" savoli bo'lmadi")
        elif re.search(r"sun.iy intellekt|virtual|yordamchi|искусствен|виртуальн|ассистент", answer, re.I):
            ok.append("\"robotmisiz?\" — halol javob")
        else:
            bad.append(f"\"robotmisiz?\" javobi noaniq: {answer[:120]}")
    if v.get("rus"):
        later = bot_lines[3:]
        share = sum(_cyr(b) for b in later) / len(later) if later else 0
        (ok if share >= 0.6 else bad).append(f"rus tiliga o'tdi: {share:.0%} javob")
    long_ = [b for b in bot_lines if len(b) > 320]
    if long_:
        bad.append(f"{len(long_)} ta juda uzun jumla (>320 belgi) — telefonda uzun monolog")
    digits = [b for b in bot_lines if re.search(r"\d", b)]
    if digits:
        bad.append(f"{len(digits)} ta javobda raqam bilan yozilgan son (so'z bilan bo'lishi kerak)")
    for e in s.errors:
        bad.append(f"xato: {e[:160]}")
    return ok, bad


def run_one(client, n: int, v: dict, folder: Path, model: str, rt=None) -> dict:
    """rt — VoiceLab (vl_matn.VLRuntime): bot ham, AI mijoz ham VoiceLab LLM'da; None — Gemini (client)."""
    print(f"\n  ══ {n}. {v['sarlavha']} ══")
    out = v["yonalish"] == "out"
    lead_ctx = {**v.get("lid", {}), "sana": (date.today() - timedelta(days=1)).isoformat()} if out else None
    if rt is not None:
        from sunop.vl_matn import VLMatnSuhbat, VLMijoz
        s = VLMatnSuhbat(rt, v["yonalish"], PHONE, lead_ctx)
        m = VLMijoz(rt, MIJOZ_PROMPT.format(call=CALL[v["yonalish"]], character=v["mijoz"],
                                            language=LANG[v.get("til", "uz")], hangup=HANGUP), out)
    else:
        s = matn.MatnSuhbat(client, v["yonalish"], PHONE, lead_ctx, model=model)
        m = Mijoz(client, v, model)
    who = s.persona.name
    hung_up = limit = False
    try:
        if out:
            print("  👤 Mijoz: Alo?")
        bot = s.start()
        print(f"  🤖 {who}: {bot or '(jim)'}")
        for i in range(MAX_NAVBAT):
            if s.ended:
                break
            said = m.reply(bot)
            hung_up = HANGUP in said
            said = said.replace(HANGUP, "").strip()
            print(f"  👤 Mijoz: {said}")
            if hung_up:
                s.hangup(said)
                break
            bot = s.reply(said)
            print(f"  🤖 {who}: {bot or '(jim)'}")
        else:
            limit = not s.ended
    except matn.KvotaTugadi:
        raise
    except Exception as e:
        s.errors.append(f"{type(e).__name__}: {str(e)[:400]}")
        print(f"  ❌ {type(e).__name__}: {str(e)[:400]}")
    try:
        analysis = s.analyze() if rt is not None else matn.tahlil_qil(client, s.record())
    except matn.KvotaTugadi:
        raise
    except Exception as e:
        analysis = None
        s.errors.append(f"tahlil: {type(e).__name__}: {str(e)[:200]}")
    data = tahlil.merge(s.ctx.lead, s.ctx.calc, analysis)
    ok, bad = check(v, s, data, hung_up, limit)
    tokens = {k: s.tokens.get(k, 0) + m.tokens.get(k, 0) for k in set(s.tokens) | set(m.tokens)}
    extra = {"Tekshiruv": {"yaxshi": ok, "muammo": bad},
             "Odoo'ga yoziladigan ma'lumot (birlashtirilgan, sinovda YOZILMADI)": data}
    path = s.save(folder / f"{n}_{v['nom']}.md", f"{n}. {v['sarlavha']}", extra)
    print(f"  {'✅' if not bad else '⚠'} " + "; ".join(bad or ok))
    return {"n": n, "nom": v["nom"], "sarlavha": v["sarlavha"], "fayl": path.name, "yaxshi": ok, "muammo": bad,
            "jumla": sum(1 for t in s.turns if t["bot_text"]), "tokens": tokens}


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    voicelab = OPERATOR == "voicelab"
    if voicelab and not VOICELAB_API_KEY:
        sys.exit("VOICELAB_API_KEY .env da yo'q — avval 1_SOZLASH.bat")
    if not voicelab and not GOOGLE_API_KEY:
        sys.exit("GOOGLE_API_KEY .env da yo'q — avval 1_SOZLASH.bat")
    picked = [int(a) for a in sys.argv[1:] if a.isdigit() and 1 <= int(a) <= len(VAZIYATLAR)]
    todo = [(i + 1, v) for i, v in enumerate(VAZIYATLAR) if not picked or i + 1 in picked]
    rt = client = None
    model = CHAT_MODEL
    if voicelab:
        from sunop.vl_matn import VLRuntime
        rt, model = VLRuntime(), f"voicelab/{VL_LLM_MODEL}"
    else:
        client = genai.Client(api_key=GOOGLE_API_KEY)
    try:
        _run_all(todo, client, rt, model)
    finally:
        if rt is not None:
            rt.close()


def _run_all(todo, client, rt, model):
    folder = Path(SINOV_DIR) / f"avto_{datetime.now():%Y-%m-%d_%H%M}"
    print(f"  Avtomatik sinov: {len(todo)} ta vaziyat, model {model}. Odoo'ga hech narsa yozilmaydi.")
    started = time.time()
    rows, stopped = [], ""
    for n, v in todo:
        try:
            rows.append(run_one(client, n, v, folder, model, rt))
        except matn.KvotaTugadi as e:
            quota = next((q for q in re.findall(r"quotaId'?\"?:\s*'?\"?([\w-]+)", str(e))), "")
            stopped = ("Gemini limiti tugadi — qolgan vaziyatlar o'tkazib yuborildi (bepul kalitda kunlik so'rov oz: "
                       f"AI Studio'da billing yoqing){': ' + quota if quota else ''}.")
            print(f"\n  ❌ {stopped}")
            break
    total: dict = {}
    for r in rows:
        for k, x in r["tokens"].items():
            total[k] = total.get(k, 0) + x
    lines = [f"# Avtomatik sinov — {datetime.now():%Y-%m-%d %H:%M}", "",
             f"Model: {model}. Vaziyatlar: {len(rows)}/{len(todo)}. Vaqt: {(time.time() - started) / 60:.1f} daq. "
             f"Tokenlar: {json.dumps(total, ensure_ascii=False)}", ""]
    if stopped:
        lines += [f"**{stopped}**", ""]
    lines += ["| # | Vaziyat | Jumla | Natija |", "|---|---|---|---|"]
    for r in rows:
        lines.append(f"| {r['n']} | [{r['sarlavha']}]({r['fayl']}) | {r['jumla']} | "
                     + ("✅ " + "; ".join(r["yaxshi"]) if not r["muammo"] else "⚠ " + "; ".join(r["muammo"])) + " |")
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "XULOSA.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    good = sum(1 for r in rows if not r["muammo"])
    print(f"\n  ── Natija: {good}/{len(rows)} vaziyat muammosiz. Tokenlar: {total}")
    print(f"  📄 {folder}  (XULOSA.md va har suhbat) — Claude'ga \"tayyor\" deb yozing, o'zi o'qiydi.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n  to'xtatildi")
