"""
Suhbat xotirasi keshi (VoiceLab operatori): aloqa uzilsa, mijoz qayta qo'ng'iroq qilganda suhbat O'SHA JOYIDAN davom
etadi. Adamari Aisha operatoridagi xotira.py (2026-10-13) asosida.

  - Har javobdan keyin (VoiceLabLLM.commit) qo'ng'iroq holati diskka yoziladi: LLM tarixi, qisqartirilgan qismlar
    xulosasi, lid_saqla va hisobla natijalari, til. Holat "davom" — qo'ng'iroq hali ketyapti. Servis qo'ng'iroq
    o'rtasida to'xtab qolsa ham oxirgi javobgacha saqlangan bo'ladi.
  - Qo'ng'iroq tugaganda: "tugadi" (bot xayrlashdi), "uzildi" (xayrlashuvsiz), "qutqaruv" (texnik nosozlik uzri).
  - Shu raqamdan VL_XOTIRA_DAQIQA (30) ichida yangi KIRUVCHI qo'ng'iroq: tarix va lid tiklanadi. Oldingisi
    xayrlashuvsiz tugagan bo'lsa — salom o'rniga "aloqa uzilib qolgan edi, davom ettiramiz", model qayta salomlashmaydi
    va aytilganlarni qayta so'ramaydi. Xayrlashib tugagan bo'lsa — odatdagi salom, lekin oldingi suhbat yodda.

Fayllar: DATA_DIR/xotira/<tuzlangan xesh>.json — qo'ng'iroq qilgan raqam fayl nomida va kalit maydonida ochiq turmaydi,
lekin suhbat matni (ism, mijoz aytgan boshqa raqam, manzil) ichida bor — papka faqat servis foydalanuvchisiniki (sunop),
VL_XOTIRA_SAQLASH_KUN (2) dan eskilari o'chiriladi. O'sha raqamdan 30 daqiqa ichida boshqa odam qo'ng'iroq qilsa ham
oldingi suhbat tiklanadi (raqam — yagona belgi). Faqat standart kutubxona. Hamma usullar xatoni yutadi.
"""

import hashlib
import json
import os
import re
import tempfile
import time

from .business import COMPANY
from .config import DATA_DIR, VL_XOTIRA, VL_XOTIRA_DAQIQA, VL_XOTIRA_SAQLASH_KUN
from .nutq import APOSTROPHES

XOTIRA_DIR = os.path.join(DATA_DIR, "xotira")
VERSION = 1
MAX_MESSAGES = 40                     # diskka yoziladigan tarix chegarasi (tiklangan birinchi so'rov ham tez bo'lsin)
MAX_BYTES = 12_000
DROPPED = ("davom", "uzildi", "qutqaruv")      # xayrlashuvsiz tugagan — "aloqa uzilib qolgan edi" bilan davom
# Tarixdan olib tashlanadigan gaplar (POYDEVOR 5.2 navbatlarni tozalash): filler, uzr, qutqaruv — tiklangan modelga
# "Bir soniya" / "Raqamingizni yozib oldim" ko'rsatilmaydi
_NOISE_RE = re.compile(r"^\s*(bir\s+soniya|bir\s+daqiqa|секунду|one\s+moment|kechirasiz,\s+(yaxshi\s+eshitmadim|"
                       r"aloqada|tizimimizda|texnik)|uzr,\s+ovoz|извините,\s+(я\s+не|связь|у\s+нас|произош)|"
                       r"sorry,\s+(i\s+didn|the\s+line|we\s+are|there\s+was|the\s+audio))", re.I)
_DIGITS_RE = re.compile(r"(?<!\w)\+?\d[\d\s\-()]{5,}\d(?!\w)")
# Mijozning o'zi yakunlagan gap: go'shakni o'zi qo'ygan bo'lsa ham "uzildi" emas — "tugadi" (qayta qo'ng'iroqda
# "aloqa uzilib qolgan edi" deyilmaydi)
_CLOSING_RE = re.compile(r"\b(xayr|rahmat|raxmat|bo'ldi|mayli|xo'p|o'ylab ko'raman|kerak emas|до свидания|спасибо|"
                         r"ладно|хорошо|подумаю|не надо|bye|goodbye|thank|no thanks)\b", re.I)


def clean_history(history: list[dict]) -> list[dict]:
    """Filler/uzr gaplari olib tashlanadi, ≥7 xonali raqamlar [raqam] bo'ladi (PII prompt'ga qaytmaydi)."""
    out = []
    for m in history or []:
        if not isinstance(m, dict):
            continue
        content = m.get("content")
        if isinstance(content, str):
            if m.get("role") == "assistant" and _NOISE_RE.match(content) and not m.get("tool_calls"):
                end = re.search(r"[.!?]\s*", content)              # birinchi gap (filler/uzr) butunlay tashlanadi
                content = content[end.end():].strip() if end else ""
                if not content:
                    continue
            content = _DIGITS_RE.sub("[raqam]", content)
        mm = dict(m)
        mm["content"] = content
        out.append(mm)
    return out


def closing_status(ended_by: str, turns: list[dict]) -> str:
    """Xayrlashuvsiz tugagan qo'ng'iroq holati: mijoz o'zi qo'ygan va oxirgi gapi yakunlovchi — "tugadi", aks holda
    "uzildi" (POYDEVOR 5.2 uzilishni aniqlash)."""
    if ended_by == "mijoz":
        last = next((t.get("user_text", "") for t in reversed(turns or []) if t.get("user_text")), "")
        if last and _CLOSING_RE.search(last.translate(APOSTROPHES)):
            return "tugadi"
    return "uzildi"

RESUME_GREETING = (f"Assalomu alaykum! {COMPANY}, kechirasiz, aloqa uzilib qolgan edi. Suhbatimizni davom ettiramiz, "
                   "eshitaman.")
RESUME_GREETING_RU = f"Здравствуйте! {COMPANY}, извините, связь прервалась. Продолжим наш разговор, слушаю вас."
RESUME_GREETING_EN = f"Hello again, this is {COMPANY}. Sorry, the line dropped. Let's continue — I'm listening."
RESUME_GREETINGS = {"uz": RESUME_GREETING, "ru": RESUME_GREETING_RU, "en": RESUME_GREETING_EN}


def resume_phrases() -> list[str]:
    return [RESUME_GREETING, RESUME_GREETING_RU, RESUME_GREETING_EN]


def phone_key(phone: str) -> str:
    """Oxirgi 9 raqam ('998901234567' va '901234567' — bitta mijoz). Yashirin/qisqa raqam — ''."""
    digits = re.sub(r"\D", "", phone or "")
    return digits[-9:] if len(digits) >= 9 else ""


_SALTS: dict[str, bytes] = {}


def _salt(base: str) -> bytes:
    """Papkaga xos tasodifiy tuz (.tuz): raqam xeshini 10^9 raqamni sanab tez ochib bo'lmasin."""
    if base in _SALTS:
        return _SALTS[base]
    p = os.path.join(base, ".tuz")
    try:
        with open(p, "rb") as f:
            salt = f.read()
    except OSError:
        salt = b""
    if len(salt) < 16:
        salt = os.urandom(32)
        try:
            os.makedirs(base, exist_ok=True)
            with open(p, "wb") as f:
                f.write(salt)
        except OSError:
            pass
    _SALTS[base] = salt
    return salt


def _hash(key: str, base: str) -> str:
    return hashlib.sha256(_salt(base) + key.encode()).hexdigest()[:32]


def _path(key: str, base: str) -> str:
    return os.path.join(base, f"{_hash(key, base)}.json")


def _fit(history: list[dict]) -> list[dict]:
    """Oxirgi xabarlar (MAX_MESSAGES, MAX_BYTES). Kesish "user" xabaridan — tool zanjiri buzilmaydi."""
    out = list(history[-MAX_MESSAGES:])

    def size(x):
        return len(json.dumps(x, ensure_ascii=False).encode())

    while out and (out[0].get("role") != "user" or size(out) > MAX_BYTES):
        nxt = next((i for i, m in enumerate(out) if i > 0 and m.get("role") == "user"), len(out))
        out = out[nxt:]
    return out


class CallMemoryStore:
    def __init__(self, base_dir: str | None = None, window_min: float = VL_XOTIRA_DAQIQA,
                 keep_days: float = VL_XOTIRA_SAQLASH_KUN, enabled: bool = VL_XOTIRA):
        self.dir = base_dir or XOTIRA_DIR
        self.window = max(0.0, window_min) * 60
        self.keep = max(0.1, keep_days) * 86400
        self.enabled = enabled
        self.last_error = ""
        self._cleaned_at = 0.0

    def save(self, phone: str, snap: dict) -> bool:
        key = phone_key(phone)
        if not self.enabled or not key:
            return False
        try:
            if time.time() - self._cleaned_at > 3600:
                self.cleanup()
            data = dict(snap)
            data.update(v=VERSION, kh=_hash(key, self.dir), updated_at=time.time(),
                        history=_fit(clean_history(snap.get("history") or [])))
            path = _path(key, self.dir)
            if self._newer_owner(path, data):
                return False                                    # bu raqamda yangiroq qo'ng'iroq bor — uni bosmaymiz
            os.makedirs(self.dir, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".x_", suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, default=str)
                os.replace(tmp, path)                           # yarim yozilgan fayl hech qachon o'qilmaydi
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
            return True
        except Exception as e:  # noqa: BLE001
            self.last_error = f"{type(e).__name__}: {str(e)[:120]}"
            print(f"  [XOTIRA] yozilmadi: {self.last_error}", flush=True)
            return False

    @staticmethod
    def _newer_owner(path: str, data: dict) -> bool:
        """Mijoz tez qayta qo'ng'iroq qildi: eski qo'ng'iroqning kechikkan yakuniy yozuvi yangisini bosmasin."""
        mine = data.get("call_id")
        if not mine:
            return False
        try:
            with open(path, encoding="utf-8") as f:
                cur = json.load(f)
        except Exception:  # noqa: BLE001
            return False
        return (isinstance(cur, dict) and cur.get("call_id") not in (None, mine)
                and float(cur.get("started_ts") or 0) > float(data.get("started_ts") or 0))

    def load(self, phone: str) -> dict | None:
        """Tiklash mumkin bo'lgan oxirgi holat (VL_XOTIRA_DAQIQA ichida) yoki None. age_s — necha soniya oldin."""
        key = phone_key(phone)
        if not self.enabled or not key or not self.window:
            return None
        try:
            with open(_path(key, self.dir), encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            return None
        except Exception as e:  # noqa: BLE001
            print(f"  [XOTIRA] o'qilmadi ({type(e).__name__}) — yangi suhbat", flush=True)
            return None
        try:
            if not isinstance(data, dict) or data.get("v") != VERSION or data.get("kh") != _hash(key, self.dir):
                return None
            age = time.time() - float(data.get("updated_at") or 0)
            if age < 0 or age > self.window:
                return None
            history = data.get("history")
            if not isinstance(history, list):
                return None
            data["history"] = [m for m in history if isinstance(m, dict) and isinstance(m.get("role"), str)]
            if not any(m["role"] == "user" for m in data["history"]):
                return None
            for k, t in (("digest", list), ("lead", dict), ("calc", dict)):
                if not isinstance(data.get(k), t):
                    data[k] = t()
            data["age_s"] = age
            return data
        except Exception as e:  # noqa: BLE001
            print(f"  [XOTIRA] yaroqsiz ({type(e).__name__}) — yangi suhbat", flush=True)
            return None

    def cleanup(self) -> int:
        self._cleaned_at = time.time()
        n = 0
        try:
            names = os.listdir(self.dir)
        except OSError:
            return 0
        cutoff = time.time() - self.keep
        for name in names:
            p = os.path.join(self.dir, name)
            try:
                if (name.endswith(".json") or name.startswith(".x_")) and os.path.getmtime(p) < cutoff:
                    os.unlink(p)
                    n += 1
            except OSError:
                pass
        return n


def known_line(lead: dict, calc: dict) -> str:
    """lid_saqla va hisobla natijalaridan qisqa qator (model ko'rsatmasi uchun)."""
    keys = ("ism", "segment", "viloyat", "tuman", "maqsad", "tizim", "oylik_kvtsoat", "oylik_tolov_som", "tarif",
            "joy", "keyingi_qadam", "keyingi_qadam_vaqti")
    parts = [f"{k} {lead[k]}" for k in keys if lead.get(k) not in (None, "")]
    if calc.get("kerakli_quvvat_kvt"):
        parts.append(f"kerakli quvvat {calc['kerakli_quvvat_kvt']} kVt")
    if calc.get("paket_kvt"):
        parts.append(f"taklif paket {calc['paket_kvt']} kVt")
    return "; ".join(parts)


def restore_note(prev: dict, dropped: bool) -> str:
    """Tiklangan qo'ng'iroq uchun model ko'rsatmasi (system prompt oxiriga)."""
    mins = max(1, round(float(prev.get("age_s") or 0) / 60))
    known = known_line(prev.get("lead") or {}, prev.get("calc") or {})
    if dropped:
        head = (f"RESTORED CALL: the line dropped about {mins} min ago in the middle of this conversation and the "
                "customer has called back. You have ALREADY greeted them again and apologised for the drop — do NOT "
                "greet, introduce yourself or apologise again. The earlier messages of this chat ARE that "
                "conversation: continue the SCRIPT from where it stopped. Never ask again for anything the customer "
                "already told you. If your last answer was cut off or their last question is still unanswered, "
                "answer it now, briefly.")
    else:
        head = (f"SAME CUSTOMER AGAIN: this customer finished a call with you about {mins} min ago (the earlier "
                "messages of this chat). They called back — you greeted them normally; now help with what they need, "
                "using what you already know. Do not ask again for facts they already gave.")
    return head + (f"\nKnown from that call: {known}." if known else "")
