"""
Telegram guruh (BIOLIFE): har buyurtma va murojaat kompaniya guruhiga (anketa: "CRM — faqat Telegram guruhga").
QURILISH_REJASI.md §4. Mantiq Kumush `murojaat.b2b_telegram` dan: https majburiy (token URL ichida ketadi),
pauza*2^n bilan qayta urinish, noto'g'ri token/chat (4xx) — qayta urinmaydi, oxirida alert (crit). Token hech qachon
logga va xato matniga tushmaydi. Qo'ng'iroqni kuttirmaydi: `fonda()` — alohida vazifa, `drain()` — to'xtashda kutish.

Xabarda mijoz raqami va manzili to'liq (operator qayta qo'ng'iroq qiladi va kuryer yuboradi) — shuning uchun faqat
guruhga, journal'ga emas.
"""

import asyncio
import re

from . import alert, config
from .text_utils import phone_pretty

_BG: set = set()
_LOCAL_URL = re.compile(r"^http://(?:127\.0\.0\.1|localhost|\[::1\])(?::\d+)?/?$", re.I)
MAX_MATN = 3900                                  # Telegram chegarasi 4096


def _clip(v, n: int = 300) -> str:
    return " ".join(str(v or "").split())[:n]


def _safe(err: str, token: str) -> str:
    return err.replace(token, "***") if token else err


def som(n) -> str:
    """110000 → "110 000 so'm" (guruh xabari uchun, raqam bilan)."""
    try:
        return f"{int(n):,}".replace(",", " ") + " so'm"
    except (TypeError, ValueError):
        return f"{n} so'm"


def _tel(v) -> str:
    d = "".join(ch for ch in str(v or "") if ch.isdigit())
    return phone_pretty(d) if len(d) >= 9 else (_clip(v, 40) or "noma'lum")


def _vaqt(iso: str) -> str:
    return (iso or "")[:16].replace("T", " ")


def buyurtma_matn(b: dict, *, ozgardi: bool = False) -> str:
    """Kuryer va operator uchun to'liq buyurtma xabari."""
    b = b or {}
    bid = b.get("id")
    head = f"✏️ Buyurtma #{bid} o'zgardi" if ozgardi else f"🛒 Yangi buyurtma{f' #{bid}' if bid else ''}"
    lines = [f"{head} (AI operator {config.OPERATOR_ISMI})".replace(" )", ")")]
    if not b.get("ish_vaqtida", True):
        lines.append("🌙 Ish vaqtidan tashqari / dam olish kuni — ertalab mijozga qo'ng'iroq qilib tasdiqlang")
    lines.append(f"Telefon: {_tel(b.get('telefon'))}")
    phone = "".join(ch for ch in str(b.get("phone") or "") if ch.isdigit())
    if phone and phone[-9:] != "".join(ch for ch in str(b.get("telefon") or "") if ch.isdigit())[-9:]:
        lines.append(f"Qo'ng'iroq qilgan raqam: {_tel(phone)}")
    for key, label in (("ism", "Ism"), ("kompaniya", "Kompaniya"), ("manzil", "Manzil"), ("moljal", "Mo'ljal"),
                       ("qavat", "Qavat")):
        if b.get(key):
            lines.append(f"{label}: {_clip(b[key], 400)}")
    lines.append("Mahsulotlar:")
    for it in b.get("mahsulotlar") or []:
        lines.append(f"  • {_clip(it.get('nom'), 80)} × {it.get('soni')} {it.get('birlik') or ''} = "
                     f"{som(it.get('summa'))}".replace("  =", " ="))
    bonus = b.get("bonus") or []
    if bonus:
        parts = [f"{_clip(x.get('nom'), 80)} × {x.get('soni')} {x.get('birlik') or ''}".strip() for x in bonus]
        lines.append(f"🎁 Bonus (aksiya, avtomatik hisob — tasdiqlang): {'; '.join(parts)}")
    lines.append(f"Jami: {som(b.get('jami'))} (yetkazish bepul)")
    for key, label in (("tolov", "To'lov"), ("vaqt", "Qulay vaqt"), ("izoh", "Izoh")):
        if b.get(key):
            lines.append(f"{label}: {_clip(b[key], 600)}")
    lines.append(f"Qo'ng'iroq: {'chiquvchi (lid)' if b.get('yonalish') == 'out' else 'kiruvchi'}"
                 + (f" · {_vaqt(b.get('created_at'))}" if b.get("created_at") else ""))
    return "\n".join(lines)[:MAX_MATN]


MUROJAAT_SARLAVHA = {
    "shikoyat": "⚠️ Shikoyat",
    "savol": "❓ Savol — mijozga javob kerak",
    "qayta_qongiroq": "📞 Qayta qo'ng'iroq so'raldi",
    "qaytarish": "↩️ Qaytarish / almashtirish",
    "operator": "👩‍💼 Bosh operator so'raldi",
}
MAZMUN_NOMI = {"matn": "Mazmun", "sabab": "Sabab", "ism": "Ism", "mahsulot": "Mahsulot", "vaqt": "Vaqt",
               "qachon": "Qachon qo'ng'iroq qilish", "manzil": "Manzil", "kuryer": "Kuryer", "buyurtma": "Buyurtma",
               "mijoz_istagi": "Mijoz istagi", "telefon": "Boshqa raqam", "jonli_ulandi": "Jonli ulandi",
               "oxirgi_gaplar": "Oxirgi gaplar"}


def murojaat_matn(turi: str, mazmun: dict, phone: str, murojaat_id: int | None = None,
                  ish_vaqtida: bool = True, yangilandi: bool = False) -> str:
    m = mazmun or {}
    lines = [f"{MUROJAAT_SARLAVHA.get(turi, turi)}{f' #{murojaat_id}' if murojaat_id else ''} "
             f"({'yangilandi — qo`shimcha ma`lumot' if yangilandi else 'AI operator'})"]
    if not ish_vaqtida:
        lines.append("🌙 Ish vaqtidan tashqari — ertalab bog'laning")
    lines.append(f"Telefon: {_tel(m.get('telefon') or phone)}")
    for k, v in m.items():
        if k == "telefon" or v in (None, "", [], {}):
            continue
        if isinstance(v, bool):
            v = "ha" if v else "yo'q"
        lines.append(f"{MAZMUN_NOMI.get(k, k)}: {_clip(v, 600)}")
    return "\n".join(lines)[:MAX_MATN]


async def yubor(matn: str, *, token: str | None = None, chat: str | None = None, api_url: str | None = None,
                timeout: float | None = None, urinish: int | None = None, pauza: float = 1.0, kalit: str = "",
                log=print) -> bool:
    """Guruh chat(lar)iga xabar. Hech qachon istisno ko'tarmaydi. Sozlanmagan — False + alert (yozuv bazada qoladi)."""
    token = config.GURUH_TG_TOKEN if token is None else token
    chat = config.GURUH_TG_CHAT if chat is None else chat
    api_url = (config.TG_API_URL if api_url is None else api_url).rstrip("/")
    timeout = config.GURUH_TG_TIMEOUT_SECS if timeout is None else timeout
    urinish = config.GURUH_TG_URINISH if urinish is None else max(1, urinish)
    chats = [c.strip() for c in (chat or "").split(",") if c.strip()]
    tag = f" {kalit}" if kalit else ""
    if not token or not chats:
        log(f"  ⚠ [GURUH] GURUH_TG_TOKEN / GURUH_TG_CHAT yo'q — xabar{tag} faqat dashboard'da")
        await asyncio.to_thread(alert.event, "guruh_tg_sozlanmagan", {"kalit": kalit}, "warn", "",
                                "Telegram guruhga xabar yuborilmadi: GURUH_TG_TOKEN / GURUH_TG_CHAT sozlanmagan — "
                                "buyurtmalarni dashboard'dan tekshiring")
        return False
    if not api_url.lower().startswith("https://") and not _LOCAL_URL.match(api_url):
        log(f"  ⛔ [GURUH] TG_API_URL https:// emas — xabar{tag} yuborilmadi")
        await asyncio.to_thread(alert.event, "guruh_tg_xato", {"kalit": kalit, "xato": "TG_API_URL https emas"},
                                "crit", "", "Telegram guruhga yuborilmadi: TG_API_URL https:// bo'lishi shart", 0)
        return False
    try:
        import httpx
    except ImportError:
        httpx = None
    last = ""
    pending = list(chats)
    for attempt in range(urinish):
        if httpx is None:
            last = "httpx o'rnatilmagan"
            break
        failed = []
        try:
            async with httpx.AsyncClient(timeout=timeout) as cli:
                for c in pending:
                    try:
                        r = await cli.post(f"{api_url}/bot{token}/sendMessage",
                                           json={"chat_id": c, "text": matn[:MAX_MATN],
                                                 "disable_web_page_preview": True})
                        ok = r.status_code == 200 and bool((r.json() or {}).get("ok", True))
                        if not ok:
                            last = f"HTTP {r.status_code}"
                            failed.append(c)
                            if r.status_code in (400, 401, 403, 404):    # noto'g'ri token/chat — urinish foydasiz
                                pending = []
                    except Exception as e:  # noqa: BLE001 — tarmoq xatosi: shu chat keyingi urinishda
                        last = _safe(f"{type(e).__name__}: {e}", token)[:120]
                        failed.append(c)
        except Exception as e:  # noqa: BLE001
            last = _safe(f"{type(e).__name__}: {e}", token)[:120]
            failed = pending
        if not failed:
            log(f"  📨 [GURUH] xabar{tag} guruhga yuborildi ({len(chats)} chat)")
            return True
        if not pending:
            break
        pending = failed
        if attempt + 1 < urinish:
            await asyncio.sleep(pauza * 2 ** attempt)
    log(f"  ⛔ [GURUH] xabar{tag} yuborilmadi: {last}")
    await asyncio.to_thread(alert.event, "guruh_tg_xato", {"kalit": kalit, "xato": last[:160]}, "crit", "",
                            f"Telegram guruhga xabar{tag} yuborilmadi ({last[:80]}) — dashboard'dan tekshiring", 0)
    return False


def fonda(matn: str, on_done=None, *, kalit: str = "", **kw):
    """Xabarni fonda yuboradi (qo'ng'iroq kutmaydi). on_done(ok) — natijani bazaga yozish uchun (alohida oqimda).
    Qaytaradi: asyncio.Task (sinovlar kutishi uchun)."""
    async def run():
        ok = await yubor(matn, kalit=kalit, **kw)
        if on_done is not None:
            try:
                await asyncio.to_thread(on_done, ok)
            except Exception as e:  # noqa: BLE001
                print(f"  [GURUH] natija{f' {kalit}' if kalit else ''} yozilmadi: {e!r}", flush=True)
        return ok
    task = asyncio.get_running_loop().create_task(run())
    _BG.add(task)
    task.add_done_callback(_BG.discard)
    task.add_done_callback(lambda t: t.cancelled() or t.exception())       # kuzatilmagan xato logi yo'q
    return task


async def drain(timeout: float = 20) -> None:
    """Jarayon to'xtashida: fondagi xabarlar tugashini kutish."""
    if _BG:
        await asyncio.wait(set(_BG), timeout=timeout)
