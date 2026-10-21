"""
Matnli suhbat (telefonsiz sinov): telefondagi prompt, skript va tool'lar (hisobla, lid_saqla, end_call) bilan.
sun_chat.py (mijoz — siz) va sun_avto_sinov.py (mijoz — AI) ishlatadi. Har suhbat SINOV_DIR (sinov_natijalari/)
papkasiga .md bo'lib yoziladi: Claude o'qib, skript va promptni tuzatishi uchun (kalit va parol yozilmaydi).

Tarix qo'lda yuritiladi (SDK chats.Chat emas): model bo'sh javob qaytarsa, Chat o'sha navbatni function_response
bilan birga tarixdan tashlaydi va keyingi so'rov 400 bilan yiqiladi. Javob kontenti o'zgarishsiz qaytariladi —
Gemini 3 "thought signature"lari saqlanadi.
"""

import asyncio
import json
import re
import time
import uuid
from datetime import datetime
from pathlib import Path

from google.genai import types

from . import business, tahlil
from .config import AI_OSHKOR, ANALYSIS_MODEL, CHAT_MODEL, SINOV_DIR
from .personas import ALL, Persona
from .prompts import build_prompt
from .tools import TOOLS, ToolContext, handle_tool_call

TEXT_MODE = ("\n\nTEXT TEST MODE: the customer types instead of speaking; answer exactly as you would say it on "
             "the phone (same length, words not digits).")
IN_TRIGGER = "[SYSTEM: Mijoz qo'ng'iroq qildi.]"
OUT_TRIGGER = "[SYSTEM: Mijoz go'shakni oldi: \"Alo?\" Hozir OPENER jumlasini ayt.]"
NUDGE = "[SYSTEM: no reply was produced — say your next sentence to the customer now.]"
TOOL_ROUNDS = 8


class KvotaTugadi(RuntimeError):
    """Gemini kunlik (bepul) limiti tugagan — qayta urinish foyda bermaydi."""


def _retry_after(msg: str) -> float | None:
    m = (re.search(r"retryDelay['\"]?\s*:\s*['\"]?(\d+(?:\.\d+)?)s", msg)
         or re.search(r"retry in (\d+(?:\.\d+)?)\s*s", msg, re.I))
    return float(m.group(1)) if m else None


def _transient(e: Exception) -> bool:
    code = getattr(e, "code", None)
    if isinstance(code, int):
        return code == 429 or code >= 500
    return bool(re.search(r"Timeout|Connect|RemoteProtocol|ReadError|WriteError", type(e).__name__))


def with_retry(fn, *, tries: int = 5, log=print, sleep=time.sleep):
    """429 / 5xx / tarmoq uzilishi — kutib qayta; kunlik limit — KvotaTugadi; boshqa xato — darhol."""
    for attempt in range(tries):
        try:
            return fn()
        except Exception as e:
            msg = str(e)
            if getattr(e, "code", None) == 429 and re.search(r"PerDay|per.day|limit: 0\b", msg, re.I):
                raise KvotaTugadi(msg) from e
            if attempt == tries - 1 or not _transient(e):
                raise
            wait = min(90.0, _retry_after(msg) or 8.0 * 2 ** attempt) + 1
            log(f"    ⏳ Gemini band ({getattr(e, 'code', None) or type(e).__name__}) — {wait:.0f} s kutib qayta "
                f"urinaman...")
            sleep(wait)


def text_of(content) -> str:
    parts = (content.parts or []) if content is not None else []
    return " ".join(p.text.strip() for p in parts if p.text and p.text.strip() and not p.thought).strip()


def add_usage(total: dict, resp) -> None:
    u = getattr(resp, "usage_metadata", None)
    for key, attr in (("kirish", "prompt_token_count"), ("keshdan", "cached_content_token_count"),
                      ("chiqish", "candidates_token_count"), ("fikrlash", "thoughts_token_count")):
        total[key] = total.get(key, 0) + (getattr(u, attr, None) or 0)


def _user(text: str) -> types.Content:
    return types.Content(role="user", parts=[types.Part(text=text)])


class MatnSuhbat:
    """Bitta suhbat: start() -> birinchi jumla; reply(mijoz) -> bot javobi; ended — bot end_call qildi."""

    def __init__(self, client, direction: str = "in", phone: str = "998900000000", lead_ctx: dict | None = None,
                 model: str = "", persona: Persona | None = None, log=print):
        self.client = client
        self.model = model or CHAT_MODEL
        self.persona = persona or ALL[0]
        self.direction = "out" if direction == "out" else "in"
        self.phone = phone
        self.log = log
        prompt = build_prompt(self.persona, self.direction, phone, lead_ctx if self.direction == "out" else None)
        self.config = types.GenerateContentConfig(
            system_instruction=prompt + TEXT_MODE, tools=TOOLS,     # harorat — standart (Live'dagidek)
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
        self.ctx = ToolContext(call_id="matn-" + uuid.uuid4().hex[:8], direction=self.direction, phone=phone)
        self.history: list[types.Content] = []
        self.turns: list[dict] = []          # {"user_text", "bot_text", "events": [("say"|"tool", str)]}
        self.errors: list[str] = []
        self.tokens: dict = {}
        self.started = time.time()

    @property
    def ended(self) -> bool:
        return self.ctx.end_requested

    def start(self) -> str:
        if self.direction == "out":
            return self._turn("Alo?", OUT_TRIGGER)
        text = business.greeting_in(self.persona.name, AI_OSHKOR)   # telefonda keshdan chalinadi
        self.history = [_user(IN_TRIGGER), types.Content(role="model", parts=[types.Part(text=text)])]
        self.turns.append({"user_text": "", "bot_text": text, "events": [("say", text)]})
        return text

    def reply(self, user_text: str) -> str:
        return self._turn(user_text, user_text)

    def hangup(self, user_text: str = "") -> None:
        """Mijoz go'shakni qo'ydi: oxirgi so'zi yoziladi, bot javob bermaydi."""
        self.turns.append({"user_text": user_text, "bot_text": "", "events": [], "hangup": True})

    def _generate(self):
        resp = with_retry(lambda: self.client.models.generate_content(
            model=self.model, contents=self.history, config=self.config), log=self.log)
        add_usage(self.tokens, resp)
        return resp

    def _turn(self, shown: str, sent: str) -> str:
        turn = {"user_text": shown, "bot_text": "", "events": []}
        self.turns.append(turn)
        self.history.append(_user(sent))
        nudged = False
        for _ in range(TOOL_ROUNDS):
            resp = self._generate()
            content = resp.candidates[0].content if resp.candidates else None
            parts = (content.parts or []) if content is not None else []
            if parts:
                self.history.append(content)
            said = text_of(content)
            if said:
                turn["events"].append(("say", said))
            calls = [p.function_call for p in parts if p.function_call]
            if calls:
                results = []
                for fc in calls:
                    args = dict(fc.args or {})
                    result = asyncio.run(handle_tool_call(fc.name, args, self.ctx))
                    turn["events"].append(("tool", f"{fc.name}({json.dumps(args, ensure_ascii=False)}) → {result}"))
                    results.append(types.Part.from_function_response(name=fc.name, response={"result": result}))
                self.history.append(types.Content(role="user", parts=results))
                if self.ctx.end_requested:       # go'shak qo'yildi — telefonda ham bundan keyin gap yo'q
                    break
                continue
            if said or nudged:
                break
            nudged = True                        # bo'sh javob (Gemini'da ba'zan bo'ladi) — bir marta turtamiz
            self.history.append(_user(NUDGE))
        turn["bot_text"] = " ".join(t for kind, t in turn["events"] if kind == "say").strip()
        return turn["bot_text"]

    # ── natija ──
    def record(self) -> dict:
        """tahlil.analyze / odoo_sync.push kutadigan yozuv (telefondagi qo'ng'iroq yozuvi kabi)."""
        return {"id": self.ctx.call_id, "direction": self.direction,
                "started_at": datetime.fromtimestamp(self.started).strftime("%Y-%m-%dT%H:%M:%S"),
                "duration_s": round(time.time() - self.started), "phone": self.phone,
                "turns": [{"user_text": t["user_text"], "bot_text": t["bot_text"]} for t in self.turns],
                "lead_data": self.ctx.lead, "calc": self.ctx.calc}

    def tool_names(self) -> list[str]:
        return [t.split("(", 1)[0] for turn in self.turns for kind, t in turn["events"] if kind == "tool"]

    def markdown(self, title: str, extra: dict | None = None) -> str:
        yon = "chiquvchi" if self.direction == "out" else "kiruvchi"
        head = (f"{yon} | model {self.model} | operator {self.persona.name} | "
                f"{datetime.fromtimestamp(self.started):%Y-%m-%d %H:%M} | {len(self.turns)} navbat")
        lines = [f"# {title}", "", head, ""]
        for t in self.turns:
            if t["user_text"]:
                lines += [f"**Mijoz:** {t['user_text']}", ""]
            for kind, text in t["events"]:
                if kind == "say":
                    lines += [f"**{self.persona.name}:** {text}", ""]
                else:
                    lines += [f"> 🔧 {text[:700]}", ""]
            if t.get("hangup"):
                lines += ["*(mijoz go'shakni qo'ydi)*", ""]
            elif not t["events"] and t["user_text"]:
                lines += ["*(bot jim qoldi)*", ""]
        if self.ended:
            lines += ["*(bot go'shakni qo'ydi — end_call)*", ""]
        if self.errors:
            lines += ["## Xatolar", *[f"- {e}" for e in self.errors], ""]
        blocks = {"lid_saqla (bot yozgan)": self.ctx.lead, "hisobla (oxirgi)": self.ctx.calc, **(extra or {})}
        for name, value in blocks.items():
            if value:
                lines += [f"## {name}", "```json", json.dumps(value, ensure_ascii=False, indent=1, default=str), "```",
                          ""]
        if any(self.tokens.values()):
            lines += [f"Tokenlar: {json.dumps(self.tokens, ensure_ascii=False)}", ""]
        return "\n".join(lines)

    def save(self, path: Path, title: str, extra: dict | None = None) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.markdown(title, extra), encoding="utf-8")
        return path


def new_path(kind: str) -> Path:
    return Path(SINOV_DIR) / f"{datetime.now():%Y-%m-%d_%H%M%S}_{kind}.md"


def tahlil_qil(client, rec: dict, log=print) -> dict | None:
    """Qo'ng'iroqdan keyingi AI tahlil — sinxron (tahlil.analyze async: har asyncio.run yangi event loop, Gemini
    aio mijozi esa birinchi loop'ga bog'lanib qoladi — ketma-ket suhbatlarda xato beradi)."""
    req = tahlil.analysis_request(rec)
    if req is None:
        return None
    prompt, config = req
    resp = with_retry(lambda: client.models.generate_content(model=ANALYSIS_MODEL, contents=prompt, config=config),
                      tries=4, log=log)
    return tahlil.parse_analysis(resp.text)
