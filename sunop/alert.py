"""
Ogohlantirish va strukturali hodisalar (POYDEVOR 0.4/3, 6.1, 11.1 #1): har provayder xatosi, qutqaruv va holat
o'zgarishi — JSON hodisa (data/events.jsonl); muhimlari (warn/crit/ok) Telegram'ga (ALERT_TG_TOKEN, ALERT_TG_CHAT).

  event(kind, data, level, call_id)   — hodisa yoziladi; level warn/crit/ok bo'lsa send() ham chaqiriladi
  send(key, text, level, interval)    — Telegram (5 s timeout, alohida oqimda) + har doim jsonl; interval ichida
                                        bitta kalit takrorlanmaydi (data/alert_state.json, jarayonlar uchun umumiy)
  heartbeat()                         — data/heartbeat: event loop tirikligi (sun_health.py 15 s dan eski bo'lsa crit)

Hech qachon istisno ko'tarmaydi — qo'ng'iroq yo'lidan chaqirish xavfsiz. Telegram sozlanmagan bo'lsa faqat jsonl.
"""

import json
import os
import threading
import time
import urllib.parse
import urllib.request

from .config import ALERT_MIN_INTERVAL_SECS, ALERT_TAG, ALERT_TG_CHAT, ALERT_TG_TOKEN, DATA_DIR

EVENTS_PATH = os.path.join(DATA_DIR, "events.jsonl")
STATE_PATH = os.path.join(DATA_DIR, "alert_state.json")
HEARTBEAT_PATH = os.path.join(DATA_DIR, "heartbeat")
MAX_BYTES = 2 * 1024 * 1024                  # shundan oshsa .1 ga aylanadi
LEVELS = ("info", "warn", "crit", "ok")
_lock = threading.Lock()
_last_sent: dict[str, float] = {}
_last_tg_error = 0.0


def tg_configured() -> bool:
    return bool(ALERT_TG_TOKEN and ALERT_TG_CHAT)


def _append(path: str, obj: dict) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    try:
        if os.path.getsize(path) > MAX_BYTES:
            os.replace(path, path + ".1")
    except OSError:
        pass
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False, default=str) + "\n")
    try:
        os.chmod(path, 0o640)
    except OSError:
        pass


def _load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_state(state: dict) -> None:
    try:
        os.makedirs(os.path.dirname(STATE_PATH) or ".", exist_ok=True)
        tmp = f"{STATE_PATH}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.replace(tmp, STATE_PATH)
    except OSError:
        pass


def _throttled(key: str, interval: float) -> bool:
    """True — shu kalit interval ichida yuborilgan (takrorlanmaydi). interval 0 — har doim yuboriladi."""
    if interval <= 0:
        return False
    now = time.time()
    with _lock:
        last = _last_sent.get(key)
        if last is None:
            last = float(_load_state().get(key) or 0)
        if now - last < interval:
            return True
        _last_sent[key] = now
        state = _load_state()
        state[key] = now
        _save_state(state)
    return False


def _tg_post(text: str) -> bool:
    global _last_tg_error
    ok = True
    for chat in [c.strip() for c in ALERT_TG_CHAT.split(",") if c.strip()]:
        data = urllib.parse.urlencode({"chat_id": chat, "text": text[:3900], "disable_web_page_preview": "1"}).encode()
        req = urllib.request.Request(f"https://api.telegram.org/bot{ALERT_TG_TOKEN}/sendMessage", data=data)
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                ok = ok and r.status == 200
        except Exception as e:  # noqa: BLE001
            ok = False
            if time.time() - _last_tg_error > 60:
                _last_tg_error = time.time()
                print(f"  [ALERT] Telegram yuborilmadi: {type(e).__name__}", flush=True)
    return ok


def send(key: str, text: str, level: str = "warn", interval: float | None = None, data: dict | None = None) -> bool:
    """Ogohlantirish. Qaytaradi: Telegram'ga ketdimi (jsonl'ga har doim yoziladi, throttle'dan tashqari)."""
    try:
        level = level if level in LEVELS else "warn"
        interval = ALERT_MIN_INTERVAL_SECS if interval is None else interval
        if _throttled(f"{level}:{key}", interval):
            return False
        icon = {"info": "ℹ️", "warn": "⚠️", "crit": "🛑", "ok": "✅"}[level]
        msg = f"{icon} [{ALERT_TAG}] {text}"
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": "alert", "key": key, "level": level,
               "text": text, "telegram": False, **(data or {})}
        if tg_configured():
            threading.Thread(target=_tg_post, args=(msg,), daemon=True).start()
            rec["telegram"] = True
        _append(EVENTS_PATH, rec)
        print(f"  {icon} [ALERT] {text}", flush=True)
        return rec["telegram"]
    except Exception as e:  # noqa: BLE001 — ogohlantirish hech qachon qo'ng'iroqni buzmaydi
        print(f"  [ALERT] yozilmadi: {type(e).__name__}: {str(e)[:80]}", flush=True)
        return False


def event(kind: str, data: dict | None = None, level: str = "info", call_id: str = "", text: str = "",
          interval: float | None = None) -> None:
    """Strukturali hodisa (health shuni o'qiydi). warn/crit/ok — Telegram ham (text bo'lmasa kind va data)."""
    try:
        rec = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "kind": kind, "level": level, "call_id": call_id[:8],
               **(data or {})}
        if level in ("warn", "crit", "ok"):
            send(kind, text or f"{kind}: {json.dumps(data or {}, ensure_ascii=False)[:300]}", level, interval,
                 data={"call_id": call_id[:8]})
        else:
            _append(EVENTS_PATH, rec)
    except Exception as e:  # noqa: BLE001
        print(f"  [EVENT] yozilmadi: {type(e).__name__}", flush=True)


def heartbeat(path: str = HEARTBEAT_PATH) -> None:
    try:
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w") as f:
            f.write(f"{time.time():.0f}\n")
        os.replace(tmp, path)
    except OSError:
        pass


def heartbeat_age(path: str = HEARTBEAT_PATH) -> float | None:
    """Necha soniya oldin yozilgan; fayl yo'q — None."""
    try:
        with open(path) as f:
            return time.time() - float(f.read().strip() or 0)
    except (OSError, ValueError):
        return None


def recent_events(seconds: float = 300, path: str = EVENTS_PATH) -> list[dict]:
    """Oxirgi N soniyadagi hodisalar (health uchun)."""
    out = []
    cutoff = time.time() - seconds
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.readlines()[-2000:]
    except OSError:
        return out
    for line in lines:
        try:
            rec = json.loads(line)
            ts = time.mktime(time.strptime(rec["ts"][:19], "%Y-%m-%dT%H:%M:%S"))
            if ts >= cutoff:
                out.append(rec)
        except (ValueError, KeyError, TypeError):
            continue
    return out
