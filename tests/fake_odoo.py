"""
Sinov uchun soxta Odoo: XML-RPC (/xmlrpc/2/common, /xmlrpc/2/object), JSON-2 (/json/2/<model>/<method>) va
/web/webclient/version_info. Xotiradagi kichik "ORM": search_read, read, create, write, fields_get, name_search,
message_post, context_get. Domain: '|', '&', (maydon, op, qiymat), op: = != in "not in" ilike =ilike >= <= > <,
nuqtali maydon (stage_id.is_won).
"""

import json
import threading
import xmlrpc.client
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

API_KEY = "sinov-kalit"


class Store:
    def __init__(self, version=(17, 0)):
        self.version = version
        self.data = {
            "crm.stage": {1: {"id": 1, "name": "Новый", "sequence": 1, "is_won": False},
                          2: {"id": 2, "name": "Квалификация", "sequence": 2, "is_won": False},
                          3: {"id": 3, "name": "B2B", "sequence": 3, "is_won": False},
                          4: {"id": 4, "name": "Выиграно", "sequence": 9, "is_won": True}},
            "crm.team": {1: {"id": 1, "name": "Продажи"}, 2: {"id": 2, "name": "Корпоратив"}},
            "res.users": {2: {"id": 2, "name": "Menejer B2B", "login": "b2b@sun.uz"}},
            "crm.tag": {1: {"id": 1, "name": "Сайт"}},
            "ir.model": {50: {"id": 50, "model": "crm.lead", "name": "Lead"}},
            "mail.activity.type": {1: {"id": 1, "name": "Звонок", "category": "phonecall"},
                                   2: {"id": 2, "name": "Встреча", "category": "meeting"}},
            "mail.activity": {},
            "mail.message": {},
            "utm.source": {1: {"id": 1, "name": "Instagram"}},
            "crm.lead": {},
        }
        self.messages: list[dict] = []
        self.next_id = 1000
        self.lead_fields = {
            "name": {"string": "Opportunity", "type": "char"},
            "type": {"string": "Type", "type": "selection", "selection": [["lead", "Lead"], ["opportunity", "Opp"]]},
            "contact_name": {"string": "Contact Name", "type": "char"},
            "partner_name": {"string": "Company Name", "type": "char"},
            "function": {"string": "Job Position", "type": "char"},
            "phone": {"string": "Phone", "type": "char"},
            "phone_sanitized": {"string": "Sanitized", "type": "char", "readonly": True},
            "city": {"string": "City", "type": "char"},
            "priority": {"string": "Priority", "type": "selection",
                         "selection": [["0", "Low"], ["1", "Medium"], ["2", "High"], ["3", "Very High"]]},
            "stage_id": {"string": "Stage", "type": "many2one", "relation": "crm.stage"},
            "team_id": {"string": "Sales Team", "type": "many2one", "relation": "crm.team"},
            "user_id": {"string": "Salesperson", "type": "many2one", "relation": "res.users"},
            "tag_ids": {"string": "Tags", "type": "many2many", "relation": "crm.tag"},
            "description": {"string": "Notes", "type": "html"},
            "source_id": {"string": "Source", "type": "many2one", "relation": "utm.source"},
            "create_date": {"string": "Created on", "type": "datetime", "readonly": True},
            "active": {"string": "Active", "type": "boolean"},
            # Sun-Hightech'ning maxsus maydonlari (Odoo Studio)
            "x_studio_oylik_sarf": {"string": "Ойлик сарф (кВт·соат)", "type": "float"},
            "x_studio_kerakli_quvvat": {"string": "Керакли қувват", "type": "float"},
            "x_studio_tavsiya_quvvat": {"string": "Тавсия қувват", "type": "float"},
            "x_studio_foyda": {"string": "Кутилаётган қўшимча фойда", "type": "monetary"},
            "x_studio_segment": {"string": "Сегмент", "type": "selection",
                                 "selection": [["b2c", "B2C"], ["b2b", "B2B"], ["b2g", "B2G"]]},
            "x_studio_hisob": {"string": "Ойлик сарф (ҳисобланган)", "type": "float", "readonly": True},
            "x_studio_holat": {"string": "Pipeline status bar", "type": "selection",
                               "selection": [["status1", "Янги лид"], ["status3", "Жараёнда"], ["status4", "1-6 ой"],
                                             ["Кп", "Кп"], ["status5", "Шартнома"], ["status6", "Сервис"],
                                             ["Перезвон", "Перезвон"]]},
        }

    # ── ORM ──
    def _value(self, model, rec, path):
        head, _, rest = path.partition(".")
        v = rec.get(head)
        if rest:
            meta = self.lead_fields.get(head, {}) if model == "crm.lead" else {}
            rel = meta.get("relation")
            if rel and v:
                return self.data[rel].get(v if isinstance(v, int) else v[0], {}).get(rest)
            return None
        return v

    def _match(self, model, rec, cond):
        field, op, val = cond
        v = self._value(model, rec, field)
        if field == "tag_ids":
            tags = set(v or [])
            vals = set(val if isinstance(val, list) else [val])
            return bool(tags & vals) if op == "in" else not (tags & vals) if op == "not in" else False
        if isinstance(v, list) and v and isinstance(v[0], int) and len(v) == 2:
            v = v[0]
        if op == "=":
            return v == val or (val is False and not v)
        if op == "!=":
            return v != val and not (val is False and not v)
        if op == "in":
            return v in val
        if op == "not in":
            return v not in val
        if op in ("ilike", "=ilike"):
            if not v:
                return False
            s, q = str(v).lower(), str(val).lower()
            return s == q if op == "=ilike" else q in s
        if op in (">=", "<=", ">", "<"):
            if v is None:
                return False
            return {">=": v >= val, "<=": v <= val, ">": v > val, "<": v < val}[op]
        raise ValueError(f"op {op}")

    def _eval(self, model, rec, domain):
        stack = []
        for item in reversed(domain):
            if item == "|":
                a, b = stack.pop(), stack.pop()
                stack.append(a or b)
            elif item == "&":
                a, b = stack.pop(), stack.pop()
                stack.append(a and b)
            elif item == "!":
                stack.append(not stack.pop())
            else:
                stack.append(self._match(model, rec, tuple(item)))
        return all(stack)

    def search_read(self, model, domain, fields=None, limit=0, order="", **_):
        rows = [r for r in self.data[model].values()
                if (model != "crm.lead" or r.get("active", True) or any(c[0] == "active" for c in domain
                                                                       if isinstance(c, (list, tuple))))
                and self._eval(model, r, domain)]
        if order and order.startswith("create_date desc"):
            rows.sort(key=lambda r: r.get("create_date", ""), reverse=True)
        if limit:
            rows = rows[:limit]
        return [self._project(model, r, fields) for r in rows]

    def _project(self, model, r, fields):
        out = {"id": r["id"]}
        for f in fields or r.keys():
            v = r.get(f, False)
            meta = self.lead_fields.get(f, {}) if model == "crm.lead" else {}
            if meta.get("type") == "many2one" and v:
                rel = self.data[meta["relation"]][v]
                v = [v, rel.get("name") or rel.get("x_name")]
            out[f] = v
        return out

    def read(self, model, ids, fields=None, **_):
        return [self._project(model, self.data[model][i], fields) for i in ids if i in self.data[model]]

    def _apply(self, model, rec, vals):
        for k, v in vals.items():
            if k == "tag_ids":
                tags = list(rec.get("tag_ids", []))
                for cmd in v:
                    if cmd[0] == 4 and cmd[1] not in tags:
                        tags.append(cmd[1])
                rec["tag_ids"] = tags
            else:
                if model == "crm.lead" and self.lead_fields.get(k, {}).get("readonly"):
                    raise ValueError(f"readonly {k}")
                rec[k] = v

    def create(self, model, vals_list, **_):
        ids = []
        for vals in (vals_list if isinstance(vals_list, list) else [vals_list]):
            self.next_id += 1
            rec = {"id": self.next_id, "create_date": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
                   "active": True}
            self._apply(model, rec, vals)
            if model == "mail.activity" and rec.get("res_model_id") == 50:
                rec["res_model"] = "crm.lead"
            if model == "crm.lead" and rec.get("phone"):
                digits = "".join(ch for ch in rec["phone"] if ch.isdigit())
                rec["phone_sanitized"] = "+" + digits
            self.data.setdefault(model, {})[rec["id"]] = rec
            ids.append(rec["id"])
        return ids

    def write(self, model, ids, vals, **_):
        for i in ids:
            self._apply(model, self.data[model][i], vals)
        return True

    def fields_get(self, model, attributes=None, **_):
        return self.lead_fields if model == "crm.lead" else {}

    def name_search(self, model, name="", limit=5, **_):
        return [[r["id"], r["name"]] for r in self.data[model].values() if name.lower() in r["name"].lower()][:limit]

    def message_post(self, model, ids, body="", body_is_html=None, **kw):
        if self.version[0] < 17 and body_is_html is not None:
            raise TypeError("message_post() got an unexpected keyword argument 'body_is_html'")
        self.next_id += 1
        msg = {"id": self.next_id, "model": model, "res_id": ids[0], "body": body, **kw}
        self.messages.append(msg)
        self.data["mail.message"][self.next_id] = msg
        return self.next_id

    def call(self, model, method, args, kw):
        self.last_context = (kw or {}).get("context") or {}
        kw = {k: v for k, v in (kw or {}).items() if k != "context"}
        if method == "search_read":
            return self.search_read(model, args[0] if args else kw.pop("domain"), **kw)
        if method == "read":
            return self.read(model, args[0] if args else kw.pop("ids"), **kw)
        if method == "convert_opportunity" and model == "crm.lead":
            for i in (args[0] if args else kw.pop("ids")):
                self.data["crm.lead"][i]["type"] = "opportunity"
                self.conversions = getattr(self, "conversions", []) + [i]
            return True
        if method == "create" and model == "crm.lead2opportunity.partner" and getattr(self, "wizard_broken", False):
            raise TypeError("wizard ishlamaydi (sinov)")
        if method == "create" and model == "crm.lead2opportunity.partner" and not args:
            # getgreen (Odoo 19 + BaseExtend moduli): JSON-2 orqali bu wizard yaratilmaydi (haqiqiy xato matnlari)
            if "vals" not in kw:
                raise TypeError("missing a required argument: 'vals'")
            raise TypeError("BaseExtend.create() got an unexpected keyword argument 'vals'")
        if method == "create":
            vals = args[0] if args else kw.pop("vals_list")
            res = self.create(model, vals)
            return res if isinstance(vals, list) else res[0]
        if method == "write":
            return self.write(model, *(args or [kw.pop("ids"), kw.pop("vals")]))
        if method == "fields_get":
            return self.fields_get(model, **kw)
        if method == "name_search":
            return self.name_search(model, **kw)
        if method == "message_post":
            return self.message_post(model, args[0] if args else kw.pop("ids"), **kw)
        if method == "context_get":
            return {"lang": "ru_RU"}
        if method == "action_apply" and model == "crm.lead2opportunity.partner":
            # Учрашув: lid -> сделка (haqiqiy Odoo'da active_ids context'dan olinadi)
            assert self.last_context.get("active_ids"), "active_ids yo'q"
            for wid in (args[0] if args else kw.pop("ids")):
                w = self.data[model][wid]
                assert w.get("name") == "convert"
                lead = self.data["crm.lead"][w["lead_id"]]
                lead["type"] = "opportunity"
                self.conversions = getattr(self, "conversions", []) + [lead["id"]]
            return {"type": "ir.actions.act_window"}
        if method == "search_count":
            return len(self.search_read(model, args[0] if args else kw.pop("domain")))
        raise ValueError(f"method {method}")


def serve(store: Store):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body: bytes, ctype):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            path = self.path
            if path == "/web/webclient/version_info":
                v = list(store.version) + [0, "final", 0, ""]
                body = {"jsonrpc": "2.0", "id": 1, "result": {"server_version": f"{v[0]}.{v[1]}",
                                                               "server_version_info": v}}
                return self._send(200, json.dumps(body).encode(), "application/json")
            if path.startswith("/json/2/"):
                if self.headers.get("Authorization") != f"bearer {API_KEY}":
                    return self._send(401, json.dumps({"message": "Invalid apikey"}).encode(), "application/json")
                _, _, _, model, method = path.split("/", 4)
                body = json.loads(raw or b"{}")
                try:
                    res = store.call(model, method, [], body)
                except Exception as e:
                    return self._send(422, json.dumps({"message": str(e)}).encode(), "application/json")
                return self._send(200, json.dumps(res).encode(), "application/json")
            params, method = xmlrpc.client.loads(raw)
            try:
                if path == "/xmlrpc/2/common" and method == "authenticate":
                    db, login, key, _ = params
                    res = 7 if key == API_KEY else False
                elif path == "/xmlrpc/2/object" and method == "execute_kw":
                    db, uid, key, model, meth, args, kw = (list(params) + [{}])[:7]
                    if key != API_KEY:
                        raise PermissionError("Access Denied")
                    res = store.call(model, meth, args, kw)
                else:
                    raise ValueError(path)
                out = xmlrpc.client.dumps((res,), methodresponse=True, allow_none=True)
            except Exception as e:
                out = xmlrpc.client.dumps(xmlrpc.client.Fault(1, f"Traceback...\n{type(e).__name__}: {e}"),
                                          methodresponse=True)
            self._send(200, out.encode(), "text/xml")

    srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"
