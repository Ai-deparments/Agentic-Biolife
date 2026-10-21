"""
Odoo tashqi API klienti — faqat standart kutubxona (urllib, xmlrpc).

Ikki yo'l, avtomatik tanlanadi (ODOO_API=auto):
  - JSON-2 (Odoo 19+):  POST /json/2/<model>/<method>, "Authorization: bearer <API kalit>"
  - XML-RPC (Odoo ≤ 18, 19 da ham ishlaydi): /xmlrpc/2/common authenticate + /xmlrpc/2/object execute_kw
Versiya /web/webclient/version_info dan olinadi. API kalit: Odoo -> Sozlamalar -> Foydalanuvchilar ->
(o'zingiz) -> Hisob xavfsizligi -> "Yangi API kalit". Kalit parol o'rnida ishlaydi (XML-RPC uchun login ham kerak).
"""

import json
import re
import ssl
import urllib.error
import urllib.request
import xmlrpc.client

from .config import ODOO_API, ODOO_API_KEY, ODOO_DB, ODOO_LANG, ODOO_TIMEOUT, ODOO_URL, ODOO_USER


class OdooError(Exception):
    pass


def _transport(url: str, timeout: float):
    base = xmlrpc.client.SafeTransport if url.startswith("https") else xmlrpc.client.Transport

    class _T(base):
        def make_connection(self, host):
            conn = super().make_connection(host)
            conn.timeout = timeout
            return conn

    return _T()


class Odoo:
    def __init__(self, url: str = ODOO_URL, db: str = ODOO_DB, user: str = ODOO_USER, key: str = ODOO_API_KEY,
                 api: str = ODOO_API, lang: str = ODOO_LANG, timeout: float = ODOO_TIMEOUT):
        self.url, self.db, self.user, self.key = (url or "").rstrip("/"), db, user, key
        self.api, self.lang, self.timeout = (api or "auto").lower(), lang, timeout
        self.mode = ""                 # json2 | xmlrpc
        self.version: tuple = ()
        self.uid: int | None = None
        self._ssl = ssl.create_default_context()

    # ── Past daraja ──
    def _post_json(self, path: str, payload: dict, headers: dict | None = None) -> tuple[int, object]:
        req = urllib.request.Request(self.url + path, data=json.dumps(payload).encode(), method="POST",
                                     headers={"Content-Type": "application/json; charset=utf-8",
                                              "User-Agent": "sun-hightech-ai-operator", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self._ssl) as r:
                return r.status, json.loads(r.read().decode() or "null")
        except urllib.error.HTTPError as e:
            body = e.read().decode(errors="replace")
            try:
                return e.code, json.loads(body)
            except ValueError:
                return e.code, body[:500]
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            raise OdooError(f"Odoo'ga ulanib bo'lmadi ({self.url}): {e}") from e

    def version_info(self) -> dict:
        status, data = self._post_json("/web/webclient/version_info",
                                       {"jsonrpc": "2.0", "method": "call", "params": {}, "id": 1})
        if status == 200 and isinstance(data, dict) and isinstance(data.get("result"), dict):
            return data["result"]
        return {}

    def _json2(self, model: str, method: str, body: dict):
        headers = {"Authorization": f"bearer {self.key}"}
        if self.db:
            headers["X-Odoo-Database"] = self.db
        status, data = self._post_json(f"/json/2/{model}/{method}", body, headers)
        if status == 200:
            return data
        msg = data.get("message") if isinstance(data, dict) else str(data)
        raise OdooError(f"{model}.{method}: HTTP {status}: {msg}")

    def _xmlrpc(self, model: str, method: str, args: list, kw: dict):
        proxy = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/object", allow_none=True,
                                          transport=_transport(self.url, self.timeout))
        try:
            return proxy.execute_kw(self.db, self.uid, self.key, model, method, args, kw)
        except xmlrpc.client.Fault as e:
            text = str(e.faultString).strip().splitlines()
            raise OdooError(f"{model}.{method}: {text[-1] if text else e}") from e
        except (OSError, xmlrpc.client.ProtocolError) as e:
            raise OdooError(f"Odoo'ga ulanib bo'lmadi ({self.url}): {e}") from e

    def _xmlrpc_auth(self, model: str, method: str, args: list, kw: dict):
        """JSON-2 rejimida ham kerak bo'lsa XML-RPC (uid bir marta olinadi)."""
        if not self.uid:
            if not self.user:
                raise OdooError("XML-RPC uchun ODOO_USER (login) kerak")
            if not self.db:
                self.db = self._guess_db()
            common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common", allow_none=True,
                                               transport=_transport(self.url, self.timeout))
            try:
                self.uid = common.authenticate(self.db, self.user, self.key, {})
            except (xmlrpc.client.Fault, OSError, xmlrpc.client.ProtocolError) as e:
                raise OdooError(f"authenticate: {e}") from e
            if not self.uid:
                raise OdooError(f"XML-RPC: login yoki kalit noto'g'ri (baza: {self.db}, login: {self.user})")
        return self._xmlrpc(model, method, args, kw)

    # ── Ulanish ──
    def _guess_db(self) -> str:
        status, data = self._post_json("/web/database/list", {"jsonrpc": "2.0", "method": "call", "params": {}})
        dbs = data.get("result") if status == 200 and isinstance(data, dict) else None
        if isinstance(dbs, list) and len(dbs) == 1:
            return dbs[0]
        # Ko'p hostinglarda baza nomi = subdomen (getgreen.biznesim.uz -> getgreen)
        host = re.sub(r"^https?://", "", self.url).split("/")[0].split(":")[0]
        return host.split(".")[0]

    def connect(self) -> "Odoo":
        if not self.url or not self.key:
            raise OdooError("ODOO_URL va ODOO_API_KEY .env da yo'q")
        info = self.version_info()
        vi = info.get("server_version_info") or []
        self.version = tuple(vi[:2]) if vi else ()
        major = int(vi[0]) if vi and str(vi[0]).isdigit() else 0
        use_json2 = self.api == "json2" or (self.api == "auto" and major >= 19)
        if use_json2:
            self.mode = "json2"
            self._json2("crm.lead", "search_count", {"domain": []})   # kalit va CRM huquqini tekshirish
            return self
        self.mode = "xmlrpc"
        if not self.user:
            raise OdooError("XML-RPC uchun ODOO_USER (login) kerak")
        if not self.db:
            self.db = self._guess_db()
        common = xmlrpc.client.ServerProxy(f"{self.url}/xmlrpc/2/common", allow_none=True,
                                           transport=_transport(self.url, self.timeout))
        try:
            self.uid = common.authenticate(self.db, self.user, self.key, {})
        except xmlrpc.client.Fault as e:
            raise OdooError(f"authenticate: {str(e.faultString).strip().splitlines()[-1]}") from e
        except (OSError, xmlrpc.client.ProtocolError) as e:
            raise OdooError(f"Odoo'ga ulanib bo'lmadi ({self.url}): {e}") from e
        if not self.uid:
            raise OdooError(f"Login yoki API kalit noto'g'ri (baza: {self.db}, login: {self.user})")
        return self

    def _ctx(self, extra: dict | None = None) -> dict:
        ctx = {"lang": self.lang} if self.lang else {}
        ctx.update(extra or {})
        return ctx

    # ── ORM metodlari ──
    def search_read(self, model: str, domain: list, fields: list, limit: int = 0, order: str = "",
                    context: dict | None = None) -> list[dict]:
        kw = {"fields": fields, "context": self._ctx(context)}
        if limit:
            kw["limit"] = limit
        if order:
            kw["order"] = order
        if self.mode == "json2":
            return self._json2(model, "search_read", {"domain": domain, **kw})
        return self._xmlrpc(model, "search_read", [domain], kw)

    def search_count(self, model: str, domain: list) -> int:
        if self.mode == "json2":
            return self._json2(model, "search_count", {"domain": domain, "context": self._ctx()})
        return self._xmlrpc(model, "search_count", [domain], {"context": self._ctx()})

    def read(self, model: str, ids: list[int], fields: list) -> list[dict]:
        if self.mode == "json2":
            return self._json2(model, "read", {"ids": ids, "fields": fields, "context": self._ctx()})
        return self._xmlrpc(model, "read", [ids], {"fields": fields, "context": self._ctx()})

    def create(self, model: str, vals: dict, context: dict | None = None) -> int:
        if self.mode == "json2":
            try:
                res = self._json2(model, "create", {"vals_list": [vals], "context": self._ctx(context)})
            except OdooError as e:
                # Ba'zi modellarda (crm.lead2opportunity.partner wizard'i + qo'shimcha modul create'ni boshqa nom
                # bilan qayta yozgan) JSON-2 argument nomini topolmaydi — XML-RPC pozitsion argument bilan
                if "'vals'" not in str(e) and "vals_list" not in str(e):
                    raise
                res = self._xmlrpc_auth(model, "create", [vals], {"context": self._ctx(context)})
            return int(res[0] if isinstance(res, list) else res)
        res = self._xmlrpc(model, "create", [vals], {"context": self._ctx(context)})
        return int(res[0] if isinstance(res, list) else res)

    def call(self, model: str, method: str, ids: list[int], context: dict | None = None, **kw):
        """Istalgan ommaviy metod (masalan wizard'ning action_apply)."""
        if self.mode == "json2":
            return self._json2(model, method, {"ids": ids, **kw, "context": self._ctx(context)})
        return self._xmlrpc(model, method, [ids], {**kw, "context": self._ctx(context)})

    def write(self, model: str, ids: list[int], vals: dict) -> bool:
        if self.mode == "json2":
            return bool(self._json2(model, "write", {"ids": ids, "vals": vals, "context": self._ctx()}))
        return bool(self._xmlrpc(model, "write", [ids, vals], {"context": self._ctx()}))

    def fields_get(self, model: str, attributes: list) -> dict:
        if self.mode == "json2":
            return self._json2(model, "fields_get", {"attributes": attributes, "context": self._ctx()})
        return self._xmlrpc(model, "fields_get", [], {"attributes": attributes, "context": self._ctx()})

    def name_search(self, model: str, name: str, limit: int = 5) -> list:
        if self.mode == "json2":
            return self._json2(model, "name_search", {"name": name, "limit": limit, "context": self._ctx()})
        return self._xmlrpc(model, "name_search", [], {"name": name, "limit": limit, "context": self._ctx()})

    def message_post(self, model: str, rec_id: int, body: str, html: bool = True) -> int | None:
        """Chatter'ga ichki eslatma (note). Odoo 17+ da HTML matn body_is_html bilan; eski versiyada usiz."""
        kw = {"body": body, "message_type": "comment", "subtype_xmlid": "mail.mt_note"}
        try:
            major = int(str(self.version[0]).split("~")[-1]) if self.version else 0
        except ValueError:
            major = 0
        with_flag = html and (self.mode == "json2" or major >= 17)
        attempts = [dict(kw, body_is_html=True), kw] if with_flag else [kw]
        last = None
        for k in attempts:
            try:
                if self.mode == "json2":
                    res = self._json2(model, "message_post", {"ids": [rec_id], **k, "context": self._ctx()})
                else:
                    res = self._xmlrpc(model, "message_post", [[rec_id]], {**k, "context": self._ctx()})
                return res[0] if isinstance(res, list) and res else res
            except OdooError as e:
                last = e
        raise last
