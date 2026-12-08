"""BIOLIFE: Excel'dagi kompaniyalardan Linko'dagi mavjud mijozlar chiqariladi (soxta Linko, tarmoqsiz)."""
import io
import json

from sunop.linko_tekshir import LinkoTekshir, linko_filtr


class _Javob(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(mijozlar: set[str], so_rovlar: list):
    def op(req, timeout=20):
        q = req.full_url.split("search=")[1].split("&")[0].replace("%20", " ")
        so_rovlar.append((q, req.headers.get("Authorization")))
        # Linko qidiruvi matn bo'lagi bo'yicha: mos kelmagan raqamli mijozni ham qaytaradi
        res = [{"id": 7, "name": f"Ali {q}"}] if q in mijozlar else [{"id": 8, "name": "Vali 90 111 22 34"}]
        return _Javob(json.dumps({"count": len(res), "results": res}).encode())
    return op


def test_mavjud_mijoz_chiqariladi():
    sorov = []
    t = LinkoTekshir("https://x.linko.uz/", "tok", opener=_opener({"90 123 45 67"}, sorov))
    items = [{"nomi": "A", "telefonlar": ["901234567"]}, {"nomi": "B", "telefonlar": ["712000000", "935554433"]}]
    qoldi, chiq, ok = linko_filtr(items, t)
    assert ok and chiq == 1 and [i["nomi"] for i in qoldi] == ["B"]
    assert sorov[0] == ("90 123 45 67", "Token tok")


def test_tokensiz_tekshiruvsiz():
    items = [{"nomi": "A", "telefonlar": ["901234567"]}]
    assert linko_filtr(items, LinkoTekshir("https://x", "")) == (items, 0, False)


def test_linko_javob_bermasa_toxtaydi():
    def yiqil(req, timeout=20):
        raise OSError("tarmoq yo'q")
    t = LinkoTekshir("https://x", "tok", opener=yiqil)
    items = [{"nomi": str(i), "telefonlar": [f"90123456{i}"]} for i in range(6)]
    qoldi, chiq, ok = linko_filtr(items, t)
    assert chiq == 0 and len(qoldi) == 6 and not ok
