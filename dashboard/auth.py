"""
Dashboard xavfsizligi: parol hash'i, server tomonidagi sessiya, CSRF, kirish urinishlari chegarasi, logda raqamni
yashirish.

Bitta foydalanuvchi: DASHBOARD_USER + DASHBOARD_PAROL_HASH (.env). Hash formati (":" bilan, $ yo'q: .env, shell va
systemd EnvironmentFile'da o'zgarmaydi):

    scrypt:<n>:<r>:<p>:<salt_hex>:<hash_hex>          (standart, python dashboard_run.py --parol-hash)
    pbkdf2_sha256:<iteratsiya>:<salt_hex>:<hash_hex>  (zaxira)

Parolning o'zi hech qayerda saqlanmaydi va logga yozilmaydi.
"""

import hashlib
import hmac
import re
import secrets
import threading
import time
from collections import deque
from dataclasses import dataclass, field

SCRYPT_N, SCRYPT_R, SCRYPT_P = 2 ** 15, 8, 3           # OWASP minimumi (~32 MB xotira); eski hash ham tekshiriladi
SCRYPT_MAXMEM = 64 * 1024 * 1024
PBKDF2_ITER = 600_000
MAX_PAROL_UZUNLIGI = 1024                              # juda uzun "parol" bilan CPU'ni band qilmasin
MAX_LOGIN_UZUNLIGI = 128


def parol_hash(parol: str, *, n: int = SCRYPT_N, r: int = SCRYPT_R, p: int = SCRYPT_P) -> str:
    """Yangi tasodifiy salt bilan scrypt hash (DASHBOARD_PAROL_HASH qiymati)."""
    if not parol:
        raise ValueError("parol bo'sh")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(parol.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM, dklen=32)
    return f"scrypt:{n}:{r}:{p}:{salt.hex()}:{dk.hex()}"


def pbkdf2_hash(parol: str, *, iteratsiya: int = PBKDF2_ITER) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", parol.encode("utf-8"), salt, iteratsiya, dklen=32)
    return f"pbkdf2_sha256:{iteratsiya}:{salt.hex()}:{dk.hex()}"


def parol_tekshir(parol: str, saqlangan: str) -> bool:
    """Doimiy vaqtli taqqoslash. Noto'g'ri formatdagi hash — False (xato chiqarmaydi, kirishni ochmaydi)."""
    if not parol or not saqlangan or len(parol) > MAX_PAROL_UZUNLIGI:
        return False
    try:
        qism = saqlangan.strip().split(":")
        if qism[0] == "scrypt" and len(qism) == 6:
            n, r, p = int(qism[1]), int(qism[2]), int(qism[3])
            salt, kutilgan = bytes.fromhex(qism[4]), bytes.fromhex(qism[5])
            if n < 2 or n > 2 ** 20 or r < 1 or r > 32 or p < 1 or p > 16 or not salt or not kutilgan:
                return False
            dk = hashlib.scrypt(parol.encode("utf-8"), salt=salt, n=n, r=r, p=p, maxmem=SCRYPT_MAXMEM,
                                dklen=len(kutilgan))
            return hmac.compare_digest(dk, kutilgan)
        if qism[0] == "pbkdf2_sha256" and len(qism) == 4:
            it = int(qism[1])
            salt, kutilgan = bytes.fromhex(qism[2]), bytes.fromhex(qism[3])
            if it < 1000 or it > 10_000_000 or not salt or not kutilgan:
                return False
            dk = hashlib.pbkdf2_hmac("sha256", parol.encode("utf-8"), salt, it, dklen=len(kutilgan))
            return hmac.compare_digest(dk, kutilgan)
    except (ValueError, MemoryError):
        return False
    return False


def hash_formati_togri(saqlangan: str) -> bool:
    q = (saqlangan or "").strip().split(":")
    return (q[0] == "scrypt" and len(q) == 6) or (q[0] == "pbkdf2_sha256" and len(q) == 4)


def teng(a: str | None, b: str | None) -> bool:
    """CSRF va login taqqoslash: doimiy vaqt, bo'sh qiymat hech qachon teng emas."""
    if not a or not b:
        return False
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))


# ── Sessiyalar (server tomonida, xotirada) ──
@dataclass
class Sessiya:
    token: str
    user: str
    csrf: str
    yaratildi: float = field(default_factory=time.monotonic)
    oxirgi: float = field(default_factory=time.monotonic)


class Sessiyalar:
    """Cookie'da faqat tasodifiy token; foydalanuvchi va CSRF serverda. Jarayon qayta ishga tushsa — qayta kirish
    kerak (bitta uvicorn worker uchun yetarli). Bo'sh turish va umumiy muddat chegaralangan."""

    def __init__(self, bosh_turish_s: float = 8 * 3600, umumiy_s: float = 24 * 3600, max_soni: int = 50):
        self.bosh_turish_s = bosh_turish_s
        self.umumiy_s = umumiy_s
        self.max_soni = max_soni
        self._d: dict[str, Sessiya] = {}
        self._lock = threading.Lock()

    def yarat(self, user: str) -> Sessiya:
        s = Sessiya(token=secrets.token_urlsafe(32), user=user, csrf=secrets.token_urlsafe(32))
        with self._lock:
            self._tozala(time.monotonic())
            while len(self._d) >= self.max_soni:                       # eng eskisi chiqariladi
                del self._d[min(self._d, key=lambda k: self._d[k].oxirgi)]
            self._d[s.token] = s
        return s

    def ol(self, token: str | None) -> Sessiya | None:
        if not token:
            return None
        t = time.monotonic()
        with self._lock:
            s = self._d.get(token)
            if s is None:
                return None
            if t - s.oxirgi > self.bosh_turish_s or t - s.yaratildi > self.umumiy_s:
                del self._d[token]
                return None
            s.oxirgi = t
            return s

    def ochir(self, token: str | None) -> None:
        with self._lock:
            self._d.pop(token or "", None)

    def _tozala(self, t: float) -> None:
        for k in [k for k, s in self._d.items()
                  if t - s.oxirgi > self.bosh_turish_s or t - s.yaratildi > self.umumiy_s]:
            del self._d[k]


# ── Kirish urinishlari chegarasi ──
class KirishCheklov:
    """Oyna ichida (standart 15 daqiqa) bitta IP'dan 5 ta, hammasidan 20 ta xato urinish — keyin oyna tugaguncha
    kirish yopiq (to'g'ri parol bilan ham). Bitta admin bo'lgani uchun umumiy chegara ham bor: tarqoq IP'lardan
    parol terish ham to'xtaydi."""

    def __init__(self, ip_max: int = 5, umumiy_max: int = 20, oyna_s: float = 900):
        self.ip_max, self.umumiy_max, self.oyna_s = ip_max, umumiy_max, oyna_s
        self._ip: dict[str, deque] = {}
        self._hammasi: deque = deque()
        self._lock = threading.Lock()

    def _eskir(self, q: deque, t: float) -> None:
        while q and t - q[0] > self.oyna_s:
            q.popleft()

    def kutish_s(self, ip: str) -> int:
        """0 — urinish mumkin; aks holda necha soniyadan keyin."""
        t = time.monotonic()
        with self._lock:
            self._eskir(self._hammasi, t)
            q = self._ip.get(ip)
            if q is not None:
                self._eskir(q, t)
            kut = 0.0
            if q and len(q) >= self.ip_max:
                kut = max(kut, self.oyna_s - (t - q[0]))
            if len(self._hammasi) >= self.umumiy_max:
                kut = max(kut, self.oyna_s - (t - self._hammasi[0]))
            return int(kut) + 1 if kut > 0 else 0

    def xato(self, ip: str) -> None:
        t = time.monotonic()
        with self._lock:
            self._ip.setdefault(ip, deque()).append(t)
            self._hammasi.append(t)
            if len(self._ip) > 1000:                                   # xotira cheklangan
                for k in [k for k, q in self._ip.items() if not q or t - q[-1] > self.oyna_s]:
                    del self._ip[k]

    def muvaffaqiyat(self, ip: str) -> None:
        with self._lock:
            self._ip.pop(ip, None)


# ── Ochiq API (/api/lid) so'rovlari chegarasi ──
class TezlikCheklov:
    """Oyna ichida (standart 60 s) bitta kalit (IP) dan eng ko'pi bilan `max` ta so'rov. To'g'ri/noto'g'ri token
    farqsiz hisoblanadi: tokenni terib topishga urinish ham to'xtaydi."""

    def __init__(self, max: int = 30, oyna_s: float = 60):
        self.max, self.oyna_s = max, oyna_s
        self._d: dict[str, deque] = {}
        self._lock = threading.Lock()

    def ruxsat(self, kalit: str) -> bool:
        t = time.monotonic()
        with self._lock:
            q = self._d.setdefault(kalit, deque())
            while q and t - q[0] > self.oyna_s:
                q.popleft()
            if len(q) >= self.max:
                return False
            q.append(t)
            if len(self._d) > 2000:                                    # xotira cheklangan
                for k in [k for k, v in self._d.items() if not v or t - v[-1] > self.oyna_s]:
                    del self._d[k]
            return True


# ── Logda telefon raqami yashiriladi ──
# alohida turgan 7+ raqam (so'z yoki uuid ichidagi emas); URL'dagi "%2B998..." ham
_RAQAM_RE = re.compile(r"(?:(?<=%2B)|(?<![\w%]))\+?\d{7,}(?!\w)")


def raqam_yashir(matn: str) -> str:
    """Telefon raqami logda "***4567" bo'ladi: to'liq raqam faqat kirgan foydalanuvchiga sahifada ko'rinadi."""
    return _RAQAM_RE.sub(lambda m: "***" + m.group(0)[-4:], matn or "")
