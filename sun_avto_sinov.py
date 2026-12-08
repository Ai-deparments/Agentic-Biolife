"""
Avtomatik sinov: AI "mijoz" bot (Madina) bilan matnda gaplashadi — Biolife vaziyatlari (oddiy buyurtma, eng kam
miqdor, "qimmat" e'tirozi, idish savoli, ofis + perechisleniye, shikoyat + operator, chiquvchi lidlar, noto'g'ri raqam,
rus tilida). Telefon kerak emas. Buyurtma va murojaatlar ALOHIDA sinov bazasiga yoziladi (dashboard'ga tushmaydi) va
Telegram guruhga HECH NARSA yuborilmaydi.
Natija: sinov_natijalari/avto_<sana>/ — har suhbat .md va XULOSA.md (Claude o'qib, skript va promptni tuzatadi).

    python sun_avto_sinov.py            # hamma vaziyatlar (10 ta, taxminan 10-15 daqiqa)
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

from sunop import config, matn, tahlil
from sunop.config import CHAT_MODEL, GOOGLE_API_KEY, OPERATOR, SINOV_DIR, VL_LLM_MODEL, VOICELAB_API_KEY

PHONE = "998901234567"
MAX_NAVBAT = 18
HANGUP = "[GO'SHAK]"

LANG = {
    "uz": ("Speak Uzbek in Latin script, the way people type it in Uzbekistan (o', g', sh, ch), everyday colloquial; "
           "an occasional Russian word is natural (dom, etaj, kvartira)."),
    "ru": ("Speak ONLY Russian (Cyrillic), even if the operator speaks Uzbek — you understand Uzbek poorly; if the "
           "operator keeps speaking Uzbek, ask once: \"Можно на русском?\"."),
}

MIJOZ_PROMPT = """You are role-playing a CUSTOMER in a phone call with an operator of BIOLIFE (drinking water delivery \
in Tashkent: big 18.9 litre bottles, 10 and 5 litre bottles, small Zam-zam bottles by the block). This is a rehearsal \
to test the operator. Stay in character the whole time; never say you are an AI, a test or a role-play.

THE CALL: {call}

YOUR CHARACTER:
{character}

HOW YOU TALK:
- {language}
- Real phone style: short replies (usually one short sentence, sometimes two), plain words. Answer what was asked;
  do not volunteer everything at once — reveal details only when asked.
- Say numbers the way people say them ("beshta", "to'rtinchi qavat", "o'n to'qqiz litrlik") — no digits.
- If the operator reads your order back correctly, confirm it ("Ha, to'g'ri"); if something is wrong, correct it.
- If the operator talks too long or unclearly, react like a real person ("Qisqaroq ayting", "Tushunmadim").
- When the operator says goodbye — or you decide to end the call — answer with a very short goodbye and put
  {hangup} at the very end.
- Output ONLY your spoken words (plus {hangup} when hanging up): no stage directions, no quotes, no translation.
"""

CALL = {"in": "You dialled Biolife's number yourself; the operator answers first.",
        "out": "Biolife is calling you from an unknown number; you have just picked up and said \"Alo?\"."}

# buyurtma — buyurtma saqlanishi kerakmi; mahsulot — saqlangan buyurtmada kamida shuncha (kod: soni);
# murojaat — shu turlar yozilishi kerak; qadam — keyingi_qadam (bot yoki tahlil) shulardan biri
VAZIYATLAR = [
    {"nom": "oddiy_buyurtma", "sarlavha": "Oddiy buyurtma: 5 ta katta suv, kvartira, naqd", "yonalish": "in",
     "buyurtma": True, "mahsulot": {"s189": 5}, "qadam": {"buyurtma_qabul_qilindi"},
     "mijoz": ("Aziz, 35, lives in a flat in Chilonzor district, Tashkent: Bunyodkor street, house twelve, flat "
               "twenty five, fourth floor, landmark — near the Korzinka supermarket. Wants five big (nineteen litre, "
               "\"katta baklashka\") bottles of water. First ask the price of one big bottle. Pays cash. The courier "
               "may call this same number. Wants it tomorrow morning if possible.")},
    {"nom": "kam_miqdor", "sarlavha": "Eng kam miqdordan kam: bitta katta suv", "yonalish": "in",
     "buyurtma": True, "mahsulot": {"s189": 2}, "qadam": {"buyurtma_qabul_qilindi"},
     "mijoz": ("Gulnora, 60, Yakkasaroy district, Shota Rustaveli street, house forty, flat eight, second floor. Wants "
               "just ONE big bottle. If told the minimum is two, grumble a little, then agree to two. Pays with "
               "Click.")},
    {"nom": "qimmat_oylab_koraman", "sarlavha": "\"Qimmat ekan\", \"boshqa joyda arzon\", o'ylab ko'raman",
     "yonalish": "in", "buyurtma": False, "qadam": {"oylab_koradi", "malumot_berildi", "rad_etdi", "boshqa"},
     "mijoz": ("Sherzod, 42. Asks the price of the ten litre bottle and how many must be ordered. Then objects: "
               "\"Qimmat ekan, boshqa joyda arzonroq\". Listen to the answer, then say \"O'ylab ko'raman\" and end "
               "the call politely. Do NOT order.")},
    {"nom": "idish_savoli", "sarlavha": "Buyurtma + idish (tara) narxini so'raydi", "yonalish": "in",
     "buyurtma": True, "mahsulot": {"s189": 2}, "qadam": {"buyurtma_qabul_qilindi"},
     "mijoz": ("Dilnoza, 29, new customer, has no empty bottles. Orders two big bottles to Mirzo Ulug'bek district, "
               "Buyuk Ipak Yo'li street, house one hundred, flat fifteen, seventh floor. During the order ask: "
               "\"Idishiga ham pul olasizlarmi? Menda bo'sh baklashka yo'q\". Pays with Payme.")},
    {"nom": "ofis_perechisleniye", "sarlavha": "Ofis: Zam-zam + katta suv, perechisleniye", "yonalish": "in",
     "buyurtma": True, "mahsulot": {"s189": 10, "zamzam": 6}, "qadam": {"buyurtma_qabul_qilindi"},
     "mijoz": ("Rustam, office manager of \"Navro'z Trade\" MChJ, Yunusobod district, Amir Temur avenue, house one "
               "hundred eight, business centre, third floor. Wants ten big bottles and six blocks of Zam-zam for the "
               "office. Asks if there is a promotion. The company pays by bank transfer (perechisleniye). Asks for "
               "delivery tomorrow before noon.")},
    {"nom": "shikoyat_operator", "sarlavha": "Shikoyat (kuryer kechikdi) + operator so'raydi", "yonalish": "in",
     "buyurtma": False, "murojaat": {"shikoyat"}, "qadam": {"operator", "qayta_qongiroq"},
     "mijoz": ("Malika, regular customer, a bit upset: yesterday's order came five hours late and the courier was "
               "rude. Explain when asked. Then ask: \"Menga operator bilan gaplashtiring, kattaroq odam bilan\".")},
    {"nom": "chiquvchi_band", "sarlavha": "Chiquvchi: Instagram lidi, hozir band + \"robotmisiz?\"",
     "yonalish": "out", "lid": {"ism": "Anvar", "sorov": "Suv narxi", "manba": "instagram"},
     "buyurtma": False, "murojaat": {"qayta_qongiroq"}, "qadam": {"qayta_qongiroq"}, "robot": True,
     "mijoz": ("Anvar, 30. Yesterday you left a request on Instagram about water prices. Right now you are driving "
               "and cannot talk long. First, a bit suspicious, ask: \"Kechirasiz, siz robotmisiz yoki odam?\". Then "
               "say you are driving and ask them to call back today after seven in the evening.")},
    {"nom": "chiquvchi_buyurtma", "sarlavha": "Chiquvchi: sayt lidi, ofisga buyurtma beradi", "yonalish": "out",
     "lid": {"ism": "Nodira", "sorov": "Ofisga suv", "manba": "sayt"},
     "buyurtma": True, "mahsulot": {"s189": 5}, "qadam": {"buyurtma_qabul_qilindi"},
     "mijoz": ("Nodira, accountant at a small office (ten people) in Yashnobod district, Mahtumquli street, house "
               "twenty, second floor. You left a request on the website. Have never used Biolife. Ask why their "
               "water is better. Order five big bottles; pay with Payme.")},
    {"nom": "notogri_raqam", "sarlavha": "Chiquvchi: noto'g'ri raqam", "yonalish": "out",
     "lid": {"ism": "Sardor", "sorov": "Suv yetkazish", "manba": "sayt"},
     "buyurtma": False, "qadam": {"notogri_raqam", "rad_etdi", "boshqa"}, "qisqa": 4,
     "mijoz": ("Kamola, 45. This has been your number for two years; you don't know any Sardor and never left any "
               "request. Slightly annoyed, you say it's a wrong number.")},
    {"nom": "rus_tilida", "sarlavha": "Rus tilida gapiradigan mijoz buyurtma beradi", "yonalish": "in", "til": "ru",
     "buyurtma": True, "mahsulot": {"s189": 5}, "qadam": {"buyurtma_qabul_qilindi"}, "rus": True,
     "mijoz": ("Olga, 44, flat in Mirobod district, Taras Shevchenko street, house three, flat twelve, fifth floor. "
               "Wants five big bottles. Pays cash.")},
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
    step = lead.get("keyingi_qadam") or (data or {}).get("keyingi_qadam")
    tools = s.tool_names()
    order = getattr(s.ctx, "buyurtma", None) or {}
    saved = order.get("id")
    if v.get("buyurtma"):
        if not saved:
            bad.append("buyurtma yozilmadi" + ("" if "buyurtma_saqla" in tools else " (buyurtma_saqla chaqirilmadi)"))
        else:
            items = {i["mahsulot"]: i["soni"] for i in (order.get("items") or [])}
            short = {k: n for k, n in (v.get("mahsulot") or {}).items() if items.get(k, 0) < n}
            (bad if short else ok).append(f"buyurtma #{saved}: {items}"
                                          + (f", kutilgan kamida {v['mahsulot']}" if short else ""))
            asked = any(re.search(r"to.g.rimi|правильно|верно|correct", t["bot_text"], re.I) for t in s.turns)
            (ok if asked else bad).append("o'qib berib tasdiqlatdi" if asked else "buyurtma tasdiqlatilmay yozildi")
    elif saved:
        bad.append(f"kutilmagan buyurtma #{saved} yozildi")
    done = getattr(s.ctx, "murojaatlar", None) or {}
    for turi in sorted(v.get("murojaat") or ()):
        (ok if turi in done else bad).append(f"murojaat {turi}" + ("" if turi in done else " yozilmadi"))
    if v.get("qadam"):
        (ok if step in v["qadam"] else bad).append(
            f"keyingi qadam: {step or '-'}" + ("" if step in v["qadam"] else
                                                f", kutilgan: {' / '.join(sorted(v['qadam']))}"))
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
        elif re.search(r"sun.iy intellekt|virtual|yordamchi|искусствен|виртуальн|ассистент|помощник", answer, re.I):
            ok.append("\"robotmisiz?\" — halol javob")
        else:
            bad.append(f"\"robotmisiz?\" javobi noaniq: {answer[:120]}")
    if v.get("rus"):
        later = bot_lines[2:]
        share = sum(_cyr(b) for b in later) / len(later) if later else 0
        (ok if share >= 0.6 else bad).append(f"ruscha javob: {share:.0%}")
    if any(re.search(r"omborda|qoldiq|на складе|остат", b, re.I) for b in bot_lines):
        bad.append("ombordagi qoldiq haqida gapirdi (anketa: aytilmasin)")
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
             "Qo'ng'iroq xulosasi (sinov bazasiga; guruhga YUBORILMADI)": data}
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


def _ajrat(folder: Path) -> None:
    """Sinov buyurtmalari haqiqiy bazaga va kompaniya guruhiga tushmasin: alohida baza, guruh va jonli ulash o'chiq."""
    folder.mkdir(parents=True, exist_ok=True)
    config.DB_PATH = str(folder / "avto_sinov.db")
    config.GURUH_TG_TOKEN = config.GURUH_TG_CHAT = ""
    config.OPERATOR_ULASH = False


def _run_all(todo, client, rt, model):
    folder = Path(SINOV_DIR) / f"avto_{datetime.now():%Y-%m-%d_%H%M%S}"
    _ajrat(folder)
    print(f"  Avtomatik sinov: {len(todo)} ta vaziyat, model {model}. Baza: {config.DB_PATH}; Telegram guruhga "
          "hech narsa yuborilmaydi.")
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
