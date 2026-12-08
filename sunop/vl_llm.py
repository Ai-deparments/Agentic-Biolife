"""
VoiceLab LLM — Sun-Hightech operatorining "miyasi" (Adamari llm_aisha.py asosida, Sun skripti va tool'lari bilan).

  VoiceLabLLM  — bitta qo'ng'iroq: tarix (OpenAI uslubi), prompt, tool'lar (hisobla, lid_saqla, end_call), qo'ng'iroq
                 xotirasi (lid va hisob har gapga qisqa qator bo'lib qo'shiladi), uzilishdan tiklanish:
                   * javob o'rtasida oqim uzilsa — yangi so'rov bilan AYTILGAN JOYIDAN davom etadi;
                   * birinchi so'z VL_LLM_HOLD_SECS da kelmasa — "Bir soniya." (keshdan), javob kutilaveradi;
                   * 64 KiB / 101 xabarga sig'magan eski qism tashlanmaydi — xulosa bo'lib system prompt oxirida;
                   * tiklangan qo'ng'iroq (xotira.py): restore() — tarix, xulosa, ko'rsatma.
  VoiceLabText — qo'ng'iroqdan keyingi tahlil va jonli CRM uchun JSON so'rov (tahlil.analyze shuni ishlatadi).
"""

import asyncio
import json
import re
import time
import uuid
from dataclasses import dataclass, field
from typing import AsyncIterator

from .config import (
    VL_ANALYSIS_MODEL, VL_LLM_HOLD_SECS, VL_LLM_HTTP_READ_SECS, VL_LLM_MAX_INPUT_BYTES, VL_LLM_MAX_TOKENS,
    VL_LLM_RESUME, VL_LLM_RESUME_MAX_SECS, VL_LLM_TEMPERATURE,
)
from . import tools as _tools
from .guards import wants_tool
from .tools import TOOLS, ToolContext, handle_tool_call
from .voicelab import REASONING_VARIANTS, AishaError, VoiceLabChat, _error_from_body, openai_tools, redact
from .xotira import known_line

MAX_MESSAGES = 101
TERMINAL_TOOLS = {"end_call"}
ENDED_TEXT = "(qo'ng'iroq yakunlandi)"
CUT_TEXT = "(javob bo'lindi)"
HOLD_FILLER = "Bir soniya. "
MID_FAIL_TEXT = "Kechirasiz, aloqada biroz uzilish bo'ldi. Savolingizni yana bir bor aytib yuborasizmi?"
# Suhbat tili bo'yicha (uz / ru / en) — telefonda keshdan
HOLD_FILLERS = {"uz": HOLD_FILLER, "ru": "Секунду. ", "en": "One moment. "}
MID_FAIL_TEXTS = {"uz": MID_FAIL_TEXT,
                  "ru": "Извините, связь на секунду прервалась. Повторите, пожалуйста, ваш вопрос.",
                  "en": "Sorry, the line dropped for a moment. Could you repeat your question, please?"}
RESUME_NOTE = ("[SYSTEM: the connection dropped while you were answering; the customer heard your reply exactly up to "
               "this point. Continue from EXACTLY where it stopped, in the same language: do not repeat anything "
               "already said, do not apologise, do not greet. If the reply was already complete, add only one short "
               "closing question.]")
# Tool chaqirmasdan "hisoblab beraman / yozib qo'yaman / bir soniya" deb tugagan javob — bitta qo'shimcha raund
# (POYDEVOR 4.8.7 nudge, 11.1 #8). Tarixga yozilmaydi.
NUDGE_NOTE = ("[SYSTEM: You said you would check, calculate or save something but called no tool. Call the tool NOW "
              "(hisobla / lid_saqla) and then say its how_to_say — or, if nothing needs a tool, continue the script "
              "without announcing anything.]")
NUDGE_NOTE = getattr(_tools, "NUDGE_NOTE", NUDGE_NOTE)   # KUMUSH: eslatmada kompaniya tool'larining nomlari
NUDGE_LIMIT = 1
# KUMUSH: o'tkazish tool'lari {nom: {til: ibora}} (rop_ulash) — natijasida "handoff" bo'lsa LLM'ning keyingi raundi
# yo'q: ibora shu turnning oxiri bo'lib aytiladi (keshdan), persona almashishini vl_call bajaradi. Sun'da — bo'sh
HANDOFF_TOOLS = getattr(_tools, "HANDOFF_TOOLS", {})
# BIOLIFE: argumentida shaxsiy ma'lumot (manzil, telefon, shikoyat matni) bor tool'lar — journal'ga faqat kalit nomlari
# yoziladi (to'liq qiymat biolife.db da). Sun/Kumush'da — bo'sh (avvalgidek 160 belgi)
LOG_YASHIRIN = frozenset(getattr(_tools, "LOG_YASHIRIN", ()))


def _args_log(name: str, args: dict) -> str:
    if name in LOG_YASHIRIN and isinstance(args, dict):
        return "{" + ", ".join(sorted(str(k) for k in args)) + "}"
    return json.dumps(args, ensure_ascii=False)[:160]


def _handoff_text(calls: list[dict], results: list[dict], lang: str) -> str:
    """KUMUSH: o'tkazish tool'i muvaffaqiyatli bajarildimi — aytiladigan ibora, aks holda ""."""
    for c, r in zip(calls, results):
        texts = HANDOFF_TOOLS.get(c.get("name"))
        if not texts or c.get("args") is None:
            continue
        try:
            res = json.loads(r.get("content") or "{}")
        except ValueError:
            continue
        if isinstance(res, dict) and res.get("handoff"):
            return texts.get(lang) or texts.get("uz", "")
    return ""
# Dvigatel "Bir soniya" aytib bo'lgandan keyin model ham shunday boshlasa — takrori kesiladi (uch tilda)
_HOLD_ECHO_RE = {
    "uz": re.compile(r"^\s*(bir\s+(soniya|daqiqa|lahza)|hozir\s+(qarab|hisoblab|ko'rib))\b[^.!?]*[.!?,]\s*", re.I),
    "ru": re.compile(r"^\s*(секунд[уа]?|минут[ку]?|одну\s+(секунду|минуту)|сейчас\s+(посчитаю|посмотрю|проверю))"
                     r"\b[^.!?]*[.!?,]\s*", re.I),
    "en": re.compile(r"^\s*(one\s+(moment|second)|just\s+a\s+(moment|second)|let\s+me\s+(check|see|calculate))"
                     r"\b[^.!?]*[.!?,]\s*", re.I),
}
_HOLD_HEADS = {"uz": ("bir soniya", "bir daqiqa", "bir lahza", "hozir qarab", "hozir hisoblab"),
               "ru": ("секунду", "секунда", "минуту", "минутку", "одну секунду", "одну минуту", "сейчас посчитаю"),
               "en": ("one moment", "one second", "just a moment", "just a second", "let me check", "let me see")}
DIGEST_MAX_CHARS = 3000
DIGEST_LINE_CHARS = 180
HISTORY_RESERVE = 8000                       # doimiy qisqartirishda joriy turn uchun qoldiriladigan joy (bayt)
_BACKGROUND: set = set()                     # oxirigacha o'qilayotgan tahlil so'rovlari
_NOT_SPEECH = re.compile(r"^[\W_]*$")


def _echo_cut(echo: str, lang: str) -> tuple[str, bool]:
    """(qolgan matn, hali kutish kerakmi). Model javobi "Bir soniya..." bilan boshlansa — o'sha gap tashlanadi."""
    rx = _HOLD_ECHO_RE.get(lang, _HOLD_ECHO_RE["uz"])
    m = rx.match(echo)
    if m:
        return echo[m.end():], False
    head = echo.lstrip().lower()
    if len(head) < 60 and any(h.startswith(head) or head.startswith(h) for h in _HOLD_HEADS.get(lang, ())):
        return "", True                                  # hali to'liq kelmagan — kutamiz
    return echo, False


@dataclass
class Turn:
    """Bitta javob: mijoz gapi (user_text; tizim eslatmasi bo'lsa system=True) va bot javobi."""
    user_text: str = ""
    system: bool = False                     # "[SYSTEM: ...]" — mijoz gapi emas ("Bir soniya" aytilmaydi)
    contents: list = field(default_factory=list)
    text: str = ""                           # bot aytgan (aytayotgan) matn
    t_request: float | None = None
    t_first_token: float | None = None
    tool_calls: list = field(default_factory=list)
    failed: bool = False
    held: bool = False                       # dvigatel "Bir soniya" aytdi (STT kechikdi) — LLM hold'i takrorlanmaydi
    nudged: int = 0


def _size(messages: list[dict], tools: list) -> int:
    return len(json.dumps({"m": messages, "t": tools}, ensure_ascii=False, separators=(",", ":")).encode())


def sanitize(messages: list[dict]) -> list[dict]:
    """Tool zanjiri buzilmasin: javobsiz tool_calls, egasiz tool xabarlari, bo'sh assistant xabari olib tashlanadi."""
    out: list[dict] = []
    i = 0
    while i < len(messages):
        m = messages[i]
        if m.get("role") == "assistant" and m.get("tool_calls"):
            ids = [c.get("id") for c in m["tool_calls"]]
            j = i + 1
            replies = []
            while j < len(messages) and messages[j].get("role") == "tool":
                replies.append(messages[j])
                j += 1
            got = {r.get("tool_call_id") for r in replies}
            if all(x in got for x in ids):
                out.append(m)
                out.extend(r for r in replies if r.get("tool_call_id") in ids)
            elif m.get("content"):
                out.append({"role": "assistant", "content": m["content"]})
            i = j
            continue
        if m.get("role") == "tool":
            i += 1
            continue
        if m.get("role") == "assistant" and not (m.get("content") or "").strip():
            i += 1
            continue
        out.append(m)
        i += 1
    return out


class VoiceLabLLM:
    def __init__(self, chat: VoiceLabChat, system_prompt: str, ctx: ToolContext, hold_secs: float = VL_LLM_HOLD_SECS,
                 max_tokens: int = VL_LLM_MAX_TOKENS, temperature: float | None = VL_LLM_TEMPERATURE, on_tool=None,
                 on_language=None, log=print):
        self.chat = chat
        self.system = system_prompt
        self.ctx = ctx
        self.hold_secs = hold_secs
        self.max_tokens = max_tokens
        self.temperature = temperature
        self.tools = openai_tools(TOOLS)
        self.on_tool = on_tool                       # (name, args, result) — lid_saqla: CRM va jurnal
        self.on_language = on_language
        self.on_commit = None                        # har turn tarixga yozilgach (xotira keshi)
        self.log = log
        self.history: list[dict] = []
        self.digest: list[str] = []
        self.note = ""
        self.trimmed = self.resumed = self.holds = self.nudges = 0
        self.lang = "uz"                             # suhbat tili (vl_call._set_language) — tayyor gaplar shu tilda

    # ── tarix ──
    def restore(self, history: list[dict], digest: list[str] | None = None, note: str = ""):
        self.history = sanitize([m for m in history or [] if isinstance(m, dict) and m.get("role")])
        self.digest = [str(x) for x in (digest or [])][-200:]
        self.note = note or ""

    def add_model_text(self, text: str):
        if text:
            self.history.append({"role": "assistant", "content": text})

    def add_user_text(self, text: str):
        if text:
            self.history.append({"role": "user", "content": text})

    def _memory_line(self) -> str:
        return known_line(self.ctx.lead, self.ctx.calc)

    def _with_memory(self, text: str) -> str:
        mem = self._memory_line()
        return f"{text}\n[CALL MEMORY: {mem}]" if mem else text

    def _head(self, digest: list[str] | None = None) -> list[dict]:
        digest = self.digest if digest is None else digest
        extra = [self.note] if self.note else []
        if digest:
            extra.append("EARLIER IN THIS CONVERSATION (older messages shortened to fit; these facts are still true, "
                         "do not ask for them again):\n" + "\n".join(digest))
        return [{"role": "system", "content": self.system + ("\n\n" + "\n\n".join(extra) if extra else "")}]

    def _digest_add(self, dropped: list[dict], digest: list[str] | None = None):
        digest = self.digest if digest is None else digest
        for m in dropped:
            text = " ".join(str(m.get("content") or "").split()).split("[CALL MEMORY:")[0].strip()
            who = {"user": "- Customer", "assistant": "- You", "tool": "- (tool result)"}.get(m.get("role"))
            if not text or who is None or text in (ENDED_TEXT, CUT_TEXT):
                continue
            line = f"{who}: {text}"
            digest.append(line if len(line) <= DIGEST_LINE_CHARS else line[:DIGEST_LINE_CHARS - 1] + "…")
        while digest and sum(len(x) + 1 for x in digest) > DIGEST_MAX_CHARS:
            digest.pop(0)

    def messages(self, turn_contents: list[dict]) -> list[dict]:
        """system + tarix + joriy turn, VoiceLab chegaralariga sig'diriladi. Tarixning o'zi sig'masa — eski bo'lak
        doimiy xulosaga o'tadi; faqat joriy turn katta bo'lgani uchun sig'masa — shu so'rov uchungina qisqaradi."""
        history = sanitize(list(self.history))
        current = sanitize(list(turn_contents)) if turn_contents else []

        def cut(hist):
            nxt = next((i for i, m in enumerate(hist) if i > 0 and m.get("role") == "user"), len(hist))
            return hist[:nxt], hist[nxt:]

        trimmed = False
        while history and not (len(self._head()) + len(history) + 1 <= MAX_MESSAGES
                               and _size(self._head() + history, self.tools) + HISTORY_RESERVE
                               <= VL_LLM_MAX_INPUT_BYTES):
            dropped, history = cut(history)
            self._digest_add(dropped)
            self.trimmed += 1
            trimmed = True
        if trimmed:
            self.history = history
        digest = None
        while history and not (len(self._head(digest)) + len(history) + len(current) <= MAX_MESSAGES
                               and _size(self._head(digest) + history + current, self.tools)
                               <= VL_LLM_MAX_INPUT_BYTES):
            if digest is None:
                digest = list(self.digest)
            dropped, history = cut(history)
            self._digest_add(dropped, digest)
        return self._head(digest) + history + current

    # ── javob ──
    def _can_resume(self, e: Exception, turn: Turn, resumes: int) -> bool:
        """Faqat oqim boshlangandan keyingi uzilish (javob boshlanmasdan oldingi 502/429 ni VoiceLabChat o'zi qayta
        yuboradi; "timeout" — kutilayotgan so'rov joyni band qilib turadi, qayta urinish mijozni yana kutdirardi)."""
        if not VL_LLM_RESUME or resumes >= 1 or not isinstance(e, AishaError) or e.code != "llm_request_incomplete":
            return False
        if self.ctx.end_requested or getattr(self.chat, "closing", False):
            return False
        return time.perf_counter() - (turn.t_request or time.perf_counter()) <= VL_LLM_RESUME_MAX_SECS

    async def stream(self, turn: Turn, commit_event: asyncio.Event | None = None) -> AsyncIterator[str]:
        """Javob matni bo'laklab. commit_event — oldindan boshlangan javob tasdiqlanmaguncha tool'lar bajarilmaydi
        (lid_saqla, end_call) va LLM navbatida tasdiqlangan javob ustun. Bo'sh mijoz gapi — hech narsa qaytmaydi."""
        text = " ".join((turn.user_text or "").split())
        if not turn.system and _NOT_SPEECH.match(text):
            return
        turn.contents = [{"role": "user", "content": text if turn.system else self._with_memory(text)}]
        if turn.t_request is None:
            turn.t_request = time.perf_counter()
        resumes = 0
        for _ in range(4):                                   # tool → javob → tool zanjiri chegarasi
            parts: list[str] = []
            calls: list[dict] = []
            finish = None
            extra: list[dict] = []
            held = False
            while True:
                echo = "" if held else None
                try:
                    events = self.chat.stream(self.messages(turn.contents + extra), tools=self.tools,
                                              max_tokens=self.max_tokens, temperature=self.temperature,
                                              commit_event=commit_event)
                    async for ev in self._with_hold(events, turn, commit_event, enabled=not turn.system):
                        if ev["type"] == "hold":
                            self.holds += 1
                            filler = HOLD_FILLERS.get(self.lang, HOLD_FILLER)
                            held, echo = True, ""
                            self.log(f"[LLM] birinchi so'z {self.hold_secs:.1f} s da kelmadi — \"Bir soniya\"")
                            if turn.t_first_token is None:
                                turn.t_first_token = time.perf_counter()
                            parts.append(filler)
                            turn.text += filler
                            yield filler
                        elif ev["type"] == "text":
                            piece = ev["text"]
                            if echo is not None:              # model ham "Bir soniya..." bilan boshlasa — takrorlanmaydi
                                echo += piece
                                piece, wait = _echo_cut(echo, self.lang)
                                if wait:
                                    continue
                                echo = None
                                if not piece:
                                    continue
                            if turn.t_first_token is None:
                                turn.t_first_token = time.perf_counter()
                            parts.append(piece)
                            turn.text += piece
                            yield piece
                        elif ev["type"] == "tool_calls":
                            calls, finish = ev["calls"], ev.get("finish_reason")
                    break
                except AishaError as e:
                    if self._can_resume(e, turn, resumes):
                        resumes += 1
                        self.resumed += 1
                        said = "".join(parts)
                        calls, finish = [], None
                        extra = ([{"role": "assistant", "content": said}, {"role": "user", "content": RESUME_NOTE}]
                                 if said.strip() else [])
                        self.log(f"🔁 [LLM] javob {'o‘rtasida' if said.strip() else 'boshida'} uzildi "
                                 f"({redact(str(e))[:100]}) — qayta ulanib, aytilgan joyidan davom ettirilmoqda")
                        continue
                    if e.code == "empty_reply" and self.ctx.end_requested:
                        turn.contents.append({"role": "assistant", "content": ENDED_TEXT})
                        return
                    if turn.text.strip() and not self.ctx.end_requested:
                        # Mijoz allaqachon nimadir eshitdi ("Bir soniya...") — jim qolmasin
                        turn.failed = True
                        said = "".join(parts)
                        self.log(f"[LLM] javob o'rtasida uzildi ({redact(str(e))[:120]}) — uzr aytiladi")
                        sorry = MID_FAIL_TEXTS.get(self.lang, MID_FAIL_TEXT)
                        turn.contents.append({"role": "assistant", "content": (said + " " + sorry).strip()})
                        sep = " " if said and not said.endswith(" ") else ""
                        turn.text += sep + sorry
                        yield sep + sorry
                        return
                    raise
            if echo:
                parts.append(echo)
                turn.text += echo
                yield echo
            for c in calls:                                  # kesilgan yoki buzuq argumentlar — bajarilmaydi
                try:
                    args = json.loads(c["arguments"] or "{}")
                    c["args"] = args if isinstance(args, dict) and finish != "length" else None
                except ValueError:
                    c["args"] = None
                if c["args"] is None:
                    c["arguments"] = "{}"
            msg = {"role": "assistant", "content": "".join(parts)}
            if calls:
                msg["tool_calls"] = [{"id": c["id"], "type": "function",
                                      "function": {"name": c["name"], "arguments": c["arguments"] or "{}"}}
                                     for c in calls]
            if parts or calls:
                turn.contents.append(msg)
            if not calls:
                # Model "hisoblab beraman / yozib qo'yaman" dedi-yu tool chaqirmadi — bir marta eslatma raundi
                if (parts and not turn.system and turn.nudged < NUDGE_LIMIT and not turn.tool_calls
                        and wants_tool("".join(parts)) and not self.ctx.end_requested):
                    turn.nudged += 1
                    self.nudges += 1
                    self.log("[LLM] tool'siz va'da — eslatma raundi (nudge)")
                    extra = [{"role": "user", "content": NUDGE_NOTE}]
                    continue
                return
            if commit_event is not None:
                await commit_event.wait()                    # oldindan javob tasdiqlanmaguncha tool bajarilmaydi
            results = await asyncio.gather(*(self._run_tool(c, turn) for c in calls))
            turn.contents.extend(results)
            extra = []
            if all(c["name"] in TERMINAL_TOOLS and c["args"] is not None for c in calls):
                turn.contents.append({"role": "assistant", "content": ENDED_TEXT})
                return
            handoff = _handoff_text(calls, results, self.lang) if HANDOFF_TOOLS else ""   # KUMUSH: rop_ulash
            if handoff:
                sep = " " if turn.text and not turn.text.endswith(" ") else ""
                turn.contents.append({"role": "assistant", "content": handoff})
                if turn.t_first_token is None:
                    turn.t_first_token = time.perf_counter()
                turn.text += sep + handoff
                yield sep + handoff
                return
        raise AishaError("LLM", "tool zanjiri 4 aylanishdan oshdi")

    async def _run_tool(self, c: dict, turn: Turn) -> dict:
        t0 = time.perf_counter()
        if c["args"] is None:
            self.log(f"🔧 {c['name']}: argumentlar to'liq kelmadi — bajarilmadi")
            return {"role": "tool", "tool_call_id": c["id"], "content": json.dumps(
                {"error": "arguments_truncated", "hint": "call again with shorter arguments"})}
        self.log(f"🔧 {c['name']}({_args_log(c['name'], c['args'])})")
        try:
            self.ctx.lang = self.lang            # KUMUSH: tool natijasi (narx so'z bilan) suhbat tilida
            result = await handle_tool_call(c["name"], c["args"], self.ctx)
        except Exception as e:  # noqa: BLE001 — tool xatosi suhbatni to'xtatmasin, model bilsin
            self.log(f"tool xatosi {c['name']}: {e!r}")
            result = json.dumps({"ok": False, "error": "internal error", "hint": (
                "Could not process this. If it was a number, repeat it back to the customer and try again; "
                "otherwise continue the script.")})
        turn.tool_calls.append((c["name"], (time.perf_counter() - t0) * 1000))
        if self.lang != "uz" and isinstance(result, str) and "how_to_say" in result:
            name = {"ru": "Russian", "en": "English"}.get(self.lang, self.lang)
            result = result.rstrip()
            if result.endswith("}"):
                result = result[:-1] + f', "language_note": "Say how_to_say in {name}, numbers in {name} words."}}'
        if callable(self.on_tool):
            try:
                self.on_tool(c["name"], c["args"], result)
            except Exception as e:  # noqa: BLE001
                self.log(f"tool ilgagi xatosi: {e!r}")
        return {"role": "tool", "tool_call_id": c["id"], "content": str(result)}

    async def _with_hold(self, events, turn: Turn, commit_event, enabled: bool = True):
        """Tasdiqlangan javobda birinchi so'z hold_secs ichida kelmasa — bir marta {"type": "hold"}."""
        it = events.__aiter__()
        hold = self.hold_secs if enabled and self.hold_secs > 0 else 0.0
        while True:
            if not hold or turn.text.strip() or turn.held:
                try:
                    ev = await it.__anext__()
                except StopAsyncIteration:
                    return
                yield ev
                continue
            nxt = asyncio.ensure_future(it.__anext__())
            try:
                while not nxt.done():
                    left = hold - (time.perf_counter() - (turn.t_request or time.perf_counter()))
                    if left <= 0 and (commit_event is None or commit_event.is_set()):
                        hold = 0.0
                        yield {"type": "hold"}
                        break
                    await asyncio.wait({nxt}, timeout=min(max(left, 0.05), 0.25))
                ev = await nxt
            except StopAsyncIteration:
                return
            except BaseException:
                if not nxt.done():
                    nxt.cancel()
                    await asyncio.gather(nxt, return_exceptions=True)
                raise
            yield ev

    async def prime(self, greeting: str) -> float | None:
        """Salom paytida prefiks keshini isitish: shu qo'ng'iroqning aniq system prompti va tool'lari bilan 1 tokenli
        oqimsiz so'rov ([assistant: salom, user: "Alo"]). Faqat navbat bo'sh bo'lsa (joy kutilmaydi). ms yoki None."""
        chat = self.chat
        if chat.slots.used or not chat.vl.healthy or chat.closing:
            return None
        msgs = self._head() + [{"role": "assistant", "content": greeting}, {"role": "user", "content": "Alo."}]
        body = chat.body(msgs, self.tools, 1, None)
        body["stream"] = False
        body.pop("stream_options", None)
        state = {"abandoned": False}
        never = asyncio.Event()
        if not await chat.slots.acquire(never, state):
            return None
        t0 = time.perf_counter()
        try:
            await chat.vl.start()
            r = await chat.vl.http.post(chat.vl.base_url + "/v1/chat/completions", json=body,
                                        headers=chat.vl.headers({"Idempotency-Key": uuid.uuid4().hex}), timeout=20)
            chat.vl.touch()
            if r.status_code != 200:
                return None
            usage = (r.json() or {}).get("usage") or {}
            chat.stats.prompt_tok += int(usage.get("prompt_tokens") or 0)
            chat.stats.cached_tok += int(((usage.get("prompt_tokens_details") or {}).get("cached_tokens")) or 0)
            return (time.perf_counter() - t0) * 1000
        except Exception as e:  # noqa: BLE001 — isitish xatosi qo'ng'iroqqa ta'sir qilmaydi
            self.log(f"[LLM] prime xatosi: {redact(str(e))[:80]}")
            return None
        finally:
            chat.slots.release()

    def amend_last_reply(self, spoken: str):
        """Javob to'liq yozilgan, lekin ovozi chalinayotganda mijoz bo'ldi: tarixda faqat eshitilgan qismi qolsin."""
        for m in reversed(self.history):
            if m.get("role") == "user":
                return
            if m.get("role") == "assistant" and (m.get("content") or "").strip():
                m["content"] = spoken.strip() or ("" if m.get("tool_calls") else CUT_TEXT)
                break
        if callable(self.on_commit):
            try:
                self.on_commit()
            except Exception as e:  # noqa: BLE001
                self.log(f"[XOTIRA] saqlanmadi: {e!r}")

    def commit(self, turn: Turn, spoken_text: str | None = None):
        """Turnni tarixga yozadi. Bo'lingan javobda faqat aytilgan qismi qoladi; mijoz gapi — xotira qatorisiz."""
        contents = [dict(m) for m in turn.contents]
        if not contents:
            return
        if contents[0].get("role") == "user":
            contents[0]["content"] = turn.user_text if not turn.system else contents[0]["content"]
        if spoken_text is not None:
            last = contents[-1]
            if last.get("role") == "assistant":
                if spoken_text:
                    last["content"] = spoken_text
                elif last.get("tool_calls"):
                    last["content"] = ""
                else:
                    contents.pop()
            elif last.get("role") == "tool":
                contents.append({"role": "assistant", "content": spoken_text or CUT_TEXT})
            elif last.get("role") == "user" and spoken_text:
                # javobning birinchi oqimi tugamasdan bo'lindi — aytilgani baribir tarixda (model takrorlamasin)
                contents.append({"role": "assistant", "content": spoken_text})
        self.history.extend(sanitize(contents))
        if callable(self.on_commit):
            try:
                self.on_commit()
            except Exception as e:  # noqa: BLE001
                self.log(f"[XOTIRA] saqlanmadi: {e!r}")


class VoiceLabText:
    """JSON so'rov (tahlil, jonli CRM). Jonli javoblar navbatini to'smaydi: oxirgi bo'sh joy ularga qoladi."""

    is_voicelab = True

    def __init__(self, chat: VoiceLabChat, model: str = VL_ANALYSIS_MODEL):
        self.chat, self.model = chat, model

    async def json(self, prompt: str, schema: dict | None = None, max_tokens: int = 1500) -> dict:
        """Chaqiruvchi kutishni to'xtatsa ham (crm_live: wait_for 40 s) so'rov oxirigacha o'qiladi — uzilgan so'rov
        VoiceLab'da "usage_pending" bo'lib qoladi (8 tasi modelni bloklaydi)."""
        task = asyncio.ensure_future(self._json(prompt, schema, max_tokens))
        _BACKGROUND.add(task)
        task.add_done_callback(_BACKGROUND.discard)
        task.add_done_callback(lambda t: t.cancelled() or t.exception())       # kuzatilmagan xato logi yo'q
        return await asyncio.shield(task)

    async def _json(self, prompt: str, schema: dict | None, max_tokens: int) -> dict:
        note = ""
        if schema:
            note = ("\n\nJavob: FAQAT bitta JSON obyekt (izohsiz, ``` belgisisiz). Maydonlar (JSON Schema):\n"
                    + json.dumps(schema, ensure_ascii=False))
        body = {"model": self.model, "messages": [{"role": "user", "content": prompt + note}],
                "max_tokens": max_tokens, "stream": False, "temperature": 0.2,
                **REASONING_VARIANTS["thinking:false" if "comet" in self.model else "effort:low"]}
        vl = self.chat.vl
        key = uuid.uuid4().hex             # o'sha body — o'sha kalit (502/504 da ikkinchi generatsiya va to'lov yo'q)
        for attempt in range(4):
            state = {"abandoned": False}
            never = asyncio.Event()
            await self.chat.slots.acquire(never, state)
            try:
                await vl.start()
                r = await vl.http.post(vl.base_url + "/v1/chat/completions", json=body,
                                       headers=vl.headers({"Idempotency-Key": key}),
                                       timeout=VL_LLM_HTTP_READ_SECS)
            finally:
                self.chat.slots.release()
            if r.status_code == 200:
                msg = ((r.json().get("choices") or [{}])[0].get("message") or {})
                return json_from(msg.get("content") or "")
            err = _error_from_body("Tahlil", r.status_code, r.content, r.headers)
            if r.status_code == 409:                           # oldingi urinish yetgan, javobi yo'q — yangi kalit
                key = uuid.uuid4().hex
                continue
            if r.status_code == 429 and attempt < 3:
                await asyncio.sleep(max(err.retry_after or 0, 10 * 2 ** attempt))
                continue
            if r.status_code == 422 and "temperature" in body and "temperature" in err.message.lower():
                body.pop("temperature")
                key = uuid.uuid4().hex                         # body o'zgardi — yangi kalit
                continue
            if r.status_code in (502, 503, 504) and attempt < 3 and err.code not in (
                    "llm_usage_pending", "llm_model_temporarily_unavailable"):
                await asyncio.sleep(2 * (attempt + 1))
                continue
            raise err
        raise AishaError("Tahlil", "javob olinmadi")


def json_from(text: str) -> dict:
    """Model javobidagi JSON obyekt (``` bilan o'ralgan yoki oldida gap bo'lsa ham)."""
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", (text or "").strip())
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        raise ValueError(f"JSON topilmadi: {text[:80]!r}")
    obj = json.loads(text[start:end + 1])
    if not isinstance(obj, dict):
        raise ValueError("JSON obyekt emas")
    return obj
