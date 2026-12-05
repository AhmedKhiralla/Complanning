"""AI bulk upload: any spreadsheet layout (or a document with a table) into Complanning's own import.

The AI only proposes how the user's columns map to Complanning's columns, plus value translations (their "Raw Mat."
is our "Raw material"); it sees the first rows, not the whole file. Complanning then applies the mapping to every row
itself, looks up items by name when there is no code, converts units, and runs the normal import checks (dry run).
The user sees the mapping, every value that was translated or matched by a similar name, and each row's problems,
can change the mapping, and imports only when nothing blocks. Documents without a table structure (PDF, Word, scans)
are read row by row by the AI instead.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
from decimal import Decimal, InvalidOperation

from pydantic import BaseModel, Field

from .. import doc_read
from ..api import ApiError, Call, endpoint
from .. import codes
from ..assistant import client
from ..matching import ItemIndex, UnitIndex, norm
from ..perms import require_company_edit
from ..units import UnitBook
from . import excel
from .ai_import import _ai_guard, _count_usage, _items, _uoms, bom_review, create_from_review, read_upload
from .demand import DEMAND_COLUMNS, STATUS_NAMES, STOCK_COLUMNS

MAX_ROWS = 5000
MAX_COLS = 60
ENTITIES = ("items", "machines", "demand", "stock", "boms")
TITLES = {"items": "items and materials", "machines": "machines and other resources", "demand": "sales plan (demand per product, market and month)",
          "stock": "stock on hand (lots)", "boms": "bills of materials (one row per component)"}

KIND_HINT = {
    "code": "Unique code", "text": "Text", "bool": "yes or no", "int": "Whole number", "num": "Number, 0 or more",
    "pos": "Number greater than 0", "pct": "Number from 1 to 100", "assay_basis": "as is or dried",
    "uom": "Unit of measure", "item_type": "Item type", "res_type": "Resource type",
}


def targets(call: Call, entity: str) -> list[dict]:
    """Complanning's columns for an entity: header, required, kind, hint, allowed values. "virtual" columns help the
    mapping (a name instead of a code, the unit of a quantity) but are not columns of the import file."""
    uoms = [u["code"] for u in _uoms(call)]
    out = []
    if entity in ("items", "machines"):
        internal = codes.settings(call.tx)["enabled"]
        for h, f, kind, req in excel.ENTITIES[entity]:
            allowed = {"item_type": list(excel.TYPE_NAMES.values()), "res_type": list(excel.RES_TYPES.values()),
                       "uom": uoms, "bool": ["yes", "no"], "assay_basis": ["as is", "dried"]}.get(kind)
            hint = KIND_HINT.get(kind, "")
            if f == "code" and internal:
                req, hint = False, ("Complanning's own internal code (like RM-00012). Map it only if the file already has these "
                                    "codes; the company's own codes go to Customer code.")
            elif f == "customer_code":
                hint = ("The company's own code (ERP, SAP, warehouse)." if internal else
                        "A second code the company uses (ERP, SAP), if the file has one besides the main code.")
            out.append({"header": h, "required": req, "kind": kind, "hint": hint, "allowed": allowed})
    elif entity == "demand":
        markets = [r["code"] for r in call.tx.q("SELECT code FROM markets ORDER BY code")]
        kinds = {"Product code": "item_ref", "Market": "market", "Month (YYYY-MM)": "month", "Quantity": "number",
                 "Due date (YYYY-MM-DD)": "date", "Notes": "text"}
        for h, req in DEMAND_COLUMNS:
            out.append({"header": h, "required": req, "kind": kinds[h], "hint": "", "allowed": markets if h == "Market" else None})
        out.insert(1, {"header": "Product name", "required": False, "kind": "item_name", "hint": "Used when there is no product code", "virtual": True})
        out.append({"header": "Unit", "required": False, "kind": "uom", "hint": "Unit of the quantity, when it is not the product's stock unit",
                    "allowed": uoms, "virtual": True})
    elif entity == "stock":
        kinds = {"Item code": "item_ref", "Status": "status", "Quantity": "number", "Manufactured on": "date", "Expires on": "date",
                 "Assay (%)": "number", "LOD (%)": "number"}
        for h, req in STOCK_COLUMNS:
            out.append({"header": h, "required": req, "kind": kinds.get(h, "text"), "hint": "",
                        "allowed": list(STATUS_NAMES.values()) if h == "Status" else None})
        out.insert(1, {"header": "Item name", "required": False, "kind": "item_name", "hint": "Used when there is no item code", "virtual": True})
        out.append({"header": "Unit", "required": False, "kind": "uom", "hint": "Unit of the quantity, when it is not the item's stock unit",
                    "allowed": uoms, "virtual": True})
    elif entity == "boms":
        for h, req, kind, hint in (
                ("Product code", False, "text", "Produced item (finished, semi-finished or bulk). Often only on the first row of each product."),
                ("Product name", False, "text", "Used when there is no product code"),
                ("Batch size", False, "number", "Batch size of the product"), ("Batch unit", False, "uom", "Unit of the batch size"),
                ("Yield (%)", False, "number", ""), ("Component code", False, "text", "Material code"),
                ("Component name", False, "text", "Material name, used when there is no code"),
                ("Quantity", True, "number", "Quantity of the component for one batch"), ("Unit", False, "uom", "Unit of the quantity")):
            out.append({"header": h, "required": req, "kind": kind, "hint": hint, "allowed": uoms if kind == "uom" else None, "virtual": True})
    return out


# ------------------------------------------------------------------ reading the source
def _val(v):
    if v is None:
        return None
    if isinstance(v, dt.datetime):
        return v.date().isoformat() if not (v.hour or v.minute) else v.isoformat(sep=" ", timespec="minutes")
    if isinstance(v, dt.date):
        return v.isoformat()
    if isinstance(v, float) and v.is_integer() and abs(v) < 1e15:
        return int(v)
    if isinstance(v, (int, float)):
        return v
    s = str(v).strip()
    return s or None


def read_table(name: str, raw: bytes) -> list[dict] | None:
    """Sheets of a spreadsheet as [{name, rows}], or None if the file is not a table."""
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if ext in ("xlsx", "xlsm"):
        from openpyxl import load_workbook
        try:
            wb = load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
        except Exception:
            raise ApiError(422, "bad_file", "This Excel file could not be read. Open it in Excel, save it again as .xlsx and retry.")
        sheets = []
        for ws in wb.worksheets[:10]:
            rows = []
            for row in ws.iter_rows(values_only=True):
                rows.append([_val(v) for v in row[:MAX_COLS]])
                if len(rows) > MAX_ROWS:
                    raise ApiError(413, "too_many_rows", f"Sheet “{ws.title}” has more than {MAX_ROWS} rows. Split the file.")
            while rows and all(v is None for v in rows[-1]):
                rows.pop()
            width = max((max((i + 1 for i, v in enumerate(r) if v is not None), default=0) for r in rows), default=0)
            if width:
                sheets.append({"name": ws.title, "rows": [r[:width] + [None] * (width - len(r[:width])) for r in rows]})
        if not sheets:
            raise ApiError(422, "empty", "The workbook is empty.")
        return sheets
    if ext in ("csv", "txt", "tsv"):
        for enc in ("utf-8-sig", "cp1256", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        try:
            dialect = csv.Sniffer().sniff(text[:4000], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        rows = [[_val(c) for c in r[:MAX_COLS]] for r in csv.reader(io.StringIO(text), dialect)]
        if len(rows) > MAX_ROWS:
            raise ApiError(413, "too_many_rows", f"The file has more than {MAX_ROWS} rows. Split it.")
        rows = [r for r in rows if any(v is not None for v in r)]
        if not rows:
            raise ApiError(422, "empty", "The file is empty.")
        width = max(len(r) for r in rows)
        return [{"name": name.rsplit(".", 1)[0][:40] or "CSV", "rows": [r + [None] * (width - len(r)) for r in rows]}]
    return None


def letter(i: int) -> str:
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s


def index_of(col: str | None) -> int | None:
    if not col or not re.fullmatch(r"[A-Z]{1,3}", str(col).strip().upper()):
        return None
    n = 0
    for ch in str(col).strip().upper():
        n = n * 26 + ord(ch) - 64
    return n - 1


def _preview(sheets: list[dict]) -> str:
    out = []
    for sh in sheets[:6]:
        out.append(f"SHEET “{sh['name']}” ({len(sh['rows'])} rows)")
        for n, row in enumerate(sh["rows"][:25], start=1):
            cells = [f"{letter(i)}={str(v)[:40]}" for i, v in enumerate(row) if v is not None]
            if cells:
                out.append(f"row {n}: " + " | ".join(cells))
    return "\n".join(out)


def _target_text(tg: list[dict]) -> str:
    lines = []
    for t in tg:
        a = t.get("allowed")
        lines.append(f"- “{t['header']}”{' (required)' if t['required'] else ''}: {t.get('hint') or t['kind']}"
                     + (f". Allowed values: {', '.join(map(str, a[:60]))}" if a else ""))
    return "\n".join(lines)


def map_instructions(entity: str, tg: list[dict]) -> str:
    wide = ('\n- If months run across columns (one quantity column per month), set "months_across" to {"<column letter>": "YYYY-MM"} '
            'and leave "Quantity" and "Month (YYYY-MM)" null.') if entity == "demand" else ""
    return f"""You map a user's spreadsheet of {TITLES[entity]} onto Complanning's import columns. Return ONE JSON object, nothing else.
Complanning's columns:
{_target_text(tg)}
Schema:
{{"sheet": string, "header_row": integer (1-based row holding the column titles),
 "columns": {{"<Complanning column>": "<column letter>" | null}},
 "constants": {{"<Complanning column>": value}},
 "values": {{"<Complanning column>": {{"<value as in the file>": "<allowed value>"}}}},
 "months_across": object | null, "date_order": "DMY" | "MDY" | "YMD" | null, "notes": [string]}}
Rules:
- Choose the sheet that holds the data. Map a column only when its title or content clearly means the same thing; otherwise null.
- "constants": only when the whole sheet clearly has one value that is not in a column (for example a title "Raw materials" means Type = Raw material). Otherwise leave it empty.
- "values": for columns with allowed values, translate each distinct value you see in the file to one allowed value. Leave out values you are unsure of.{wide}
- "date_order": how dates written as text are ordered (Egypt and the Gulf usually write day/month/year).
- Never invent data. Put anything unclear in "notes" (short sentences)."""


def extract_instructions(entity: str, tg: list[dict]) -> str:
    return f"""You read a document listing {TITLES[entity]} and return ONE JSON object, nothing else:
{{"rows": [{{"<column>": value}}], "notes": [string]}}
Columns (use exactly these names; leave out the ones the document does not give):
{_target_text(tg)}
Copy values exactly as written; do not convert units or invent anything. At most 300 rows. Put anything unclear in "notes"."""


# ------------------------------------------------------------------ applying the mapping
def _num(v) -> Decimal | None:
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return Decimal(str(v))
    s = str(v).replace("٫", ".").replace("٬", ",").strip()
    s = s.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))
    m = re.search(r"-?\d[\d,]*(?:\.\d+)?|-?\.\d+", s)
    if not m:
        return None
    try:
        return Decimal(m.group(0).replace(",", ""))
    except InvalidOperation:
        return None


MONTHS = {m: i for i, m in enumerate(["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], start=1)}


def _date(v, order: str | None, month_only: bool = False, end: bool = False) -> str | None:
    """ISO date from the many ways people write dates. Month-only values give the first (or, for expiry, last) day."""
    if v is None:
        return None
    if isinstance(v, (int, float)) and 20000 < v < 80000:                  # an Excel serial number
        return (dt.date(1899, 12, 30) + dt.timedelta(days=int(v))).isoformat()
    s = str(v).strip().lower()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})(?:-(\d{1,2}))?(?:[ t].*)?", s)
    if m:
        y, mo, d = int(m[1]), int(m[2]), m[3]
    else:
        m = re.fullmatch(r"([a-z]{3})[a-z]*[\s\-/.,]+(\d{2,4})", s) or None
        if m and m[1] in MONTHS:
            y, mo, d = int(m[2]) + (2000 if len(m[2]) == 2 else 0), MONTHS[m[1]], None
        else:
            parts = re.split(r"[\s/.\-]+", s)
            if len(parts) == 2 and all(p.isdigit() for p in parts):          # 09/2028
                mo, y, d = int(parts[0]), int(parts[1]), None
                y += 2000 if y < 100 else 0
            elif len(parts) == 3 and all(p.isdigit() for p in parts):
                a, b, c = (int(p) for p in parts)
                if len(parts[0]) == 4 or order == "YMD":
                    y, mo, d = a, b, c
                elif order == "MDY" or (b > 12 and a <= 12):
                    mo, d, y = a, b, c
                else:
                    d, mo, y = a, b, c
                y += 2000 if y < 100 else 0
            elif len(parts) == 3 and parts[1][:3] in MONTHS:                  # 30-Sep-2028
                d, mo, y = int(parts[0]), MONTHS[parts[1][:3]], int(parts[2])
                y += 2000 if y < 100 else 0
            else:
                return None
    try:
        if month_only:
            return f"{y:04d}-{mo:02d}"
        if d is None:
            first = dt.date(y, mo, 1)
            if end:
                nxt = (first.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
                return (nxt - dt.timedelta(days=1)).isoformat()
            return first.isoformat()
        return dt.date(y, mo, int(d)).isoformat()
    except ValueError:
        return None


class Mapper:
    """Applies one mapping to a sheet and remembers every value it changed, and how."""

    def __init__(self, call: Call, entity: str, tg: list[dict], m: dict):
        self.call, self.entity, self.tg, self.m = call, entity, tg, m
        self.items = _items(call)
        self.by_id = {i["id"]: i for i in self.items}
        self.idx = ItemIndex(self.items)
        self.units = UnitIndex(_uoms(call))
        self.markets = {r["code"].upper(): r for r in call.tx.q("SELECT code, name_en, name_ar FROM markets")}
        self.changes: dict[tuple, dict] = {}
        self.cache: dict[tuple, tuple] = {}
        self.values = {h: {norm(str(k)): v for k, v in (vm or {}).items()} for h, vm in (m.get("values") or {}).items()}
        self.book = UnitBook(call.tx)

    def note(self, header, src, dst, how):
        if src is None or str(src) == str(dst):
            return
        k = (header, str(src), str(dst), how)
        c = self.changes.setdefault(k, {"column": header, "from": str(src)[:80], "to": str(dst)[:120], "how": how, "rows": 0})
        c["rows"] += 1

    def item(self, header, code, name, types=None) -> tuple[dict | None, str | None]:
        key = (str(code or ""), str(name or ""), types)
        if key not in self.cache:
            r = self.idx.match(str(name) if name is not None else (str(code) if code is not None else None),
                               str(code) if code is not None else None, types)
            self.cache[key] = (r["item"], r["how"])
        it, how = self.cache[key]
        if it and how != "code":
            self.note(header, name or code, f"{it['code']} · {it['name_en']}", how)
        return it, how

    def value(self, t: dict, v):
        """Translate one cell for column t. Returns the value for the import file."""
        h, kind = t["header"], t["kind"]
        if v is not None and h in self.values:
            hit = self.values[h].get(norm(str(v)))
            if hit is not None:
                self.note(h, v, hit, "ai")
                v = hit
        if v is None:
            return None
        if kind == "uom":
            u = self.units.match(str(v))
            if u:
                self.note(h, v, u["code"], "unit")
                return u["code"]
            return v
        if kind in ("item_type", "res_type", "status", "bool", "assay_basis") and t.get("allowed"):
            s = norm(str(v))
            for a in t["allowed"]:
                if s == norm(a) or (kind == "item_type" and s.rstrip("s") == norm(a).rstrip("s")):
                    return a
            syn = {"item_type": {"rm": "Raw material", "raw": "Raw material", "pm": "Packaging material", "packing": "Packaging material",
                                 "packaging": "Packaging material", "fg": "Finished product", "finished": "Finished product",
                                 "sfg": "Semi-finished product", "semi finished": "Semi-finished product", "bulk": "Work in process",
                                 "wip": "Work in process"},
                   "status": {"approved": "Released", "release": "Released", "passed": "Released", "unrestricted": "Released",
                              "quarantined": "Quarantine", "hold": "Quarantine", "on hold": "Quarantine", "qc": "Quarantine",
                              "under test": "Quarantine", "blocked": "Rejected", "reject": "Rejected", "rejected": "Rejected"},
                   "bool": {"active": "yes", "inactive": "no", "y": "yes", "n": "no", "true": "yes", "false": "no", "1": "yes", "0": "no"},
                   }.get(kind, {})
            if s in syn:
                self.note(h, v, syn[s], "rule")
                return syn[s]
            return v
        if kind == "market":
            s = str(v).strip().upper()
            if s in self.markets:
                return s
            for code, mk in self.markets.items():
                if norm(str(v)) in (norm(mk["name_en"]), norm(mk.get("name_ar") or "")):
                    self.note(h, v, code, "name")
                    return code
            return v
        if kind == "month":
            out = _date(v, self.m.get("date_order"), month_only=True)
            if out and str(out) != str(v):
                self.note(h, v, out, "date")
            return out or v
        if kind == "date":
            out = _date(v, self.m.get("date_order"), end=(h == "Expires on"))
            if out and str(out) != str(v):
                self.note(h, v, out, "date")
            return out or v
        if kind in ("number", "num", "pos", "int", "pct"):
            d = _num(v)
            if d is None:
                return v
            if not isinstance(v, (int, float)) and str(d) != str(v).strip():
                self.note(h, v, d, "number")
            return float(d) if d != d.to_integral_value() else int(d)
        if kind == "code":
            return str(v).strip().upper()
        return v


def _cell(row, col):
    i = index_of(col)
    return row[i] if i is not None and i < len(row) else None


def mapped_rows(call: Call, entity: str, tg: list[dict], sheets: list[dict], m: dict) -> dict:
    """Every data row in Complanning's columns, with its source row number, problems found while mapping, and changes."""
    sheet = next((s for s in sheets if s["name"] == m.get("sheet")), sheets[0])
    hr = max(1, min(int(m.get("header_row") or 1), len(sheet["rows"])))
    cols = {h: c for h, c in (m.get("columns") or {}).items() if c}
    consts = {h: v for h, v in (m.get("constants") or {}).items() if v not in (None, "")}
    wide = {c: mo for c, mo in (m.get("months_across") or {}).items() if index_of(c) is not None} if entity == "demand" else {}
    mp = Mapper(call, entity, tg, m)
    by_h = {t["header"]: t for t in tg}
    out, missing = [], [t["header"] for t in tg if t["required"] and t["header"] not in cols and t["header"] not in consts
                         and not (wide and t["header"] in ("Quantity", "Month (YYYY-MM)"))]
    if entity in ("demand", "stock"):
        ref, name_h = ("Product code", "Product name") if entity == "demand" else ("Item code", "Item name")
        if ref in missing and name_h in cols:
            missing.remove(ref)
    for n, row in enumerate(sheet["rows"][hr:], start=hr + 1):
        if not any(v is not None for v in row):
            continue
        rec = {}
        for h, t in by_h.items():
            v = _cell(row, cols[h]) if h in cols else consts.get(h)
            rec[h] = mp.value(t, v)
        problems: list[str] = []
        if entity in ("demand", "stock"):
            ref, name_h = ("Product code", "Product name") if entity == "demand" else ("Item code", "Item name")
            types = ("finished",) if entity == "demand" else None
            code, name = rec.get(ref), rec.get(name_h)
            override = mp.values.get(ref, {}).get(norm(str(code if code is not None else name))) if (code or name) else None
            if override:                                   # the user said which item this name means
                mp.note(ref, code if code is not None else name, override, "user")
                code, name = override, None
            it = None
            if code is not None or name is not None:
                it, _how = mp.item(ref, code, name, types)
                if it:
                    rec[ref] = it["code"]
                else:
                    mp.note(ref, name if code is None else code, "", "none")
                if not it and name is not None and code is None:
                    problems.append(f"No {'finished product' if entity == 'demand' else 'item'} matches “{name}”.")
            # The quantity in another unit is converted to the stock unit.
            unit = rec.get("Unit")
            qtys = [(mo, _num(_cell(row, c))) for c, mo in wide.items()] if wide else [(None, _num(rec.get("Quantity")))]
            if unit and it:
                u = mp.units.match(str(unit))
                conv = []
                for mo, q in qtys:
                    if q is None or not u or u["code"] == it["uom"]:
                        conv.append((mo, q))
                        continue
                    try:
                        s = mp.book.to_stock(it["id"], q, u["id"])
                        mp.note("Quantity", f"{q} {u['code']}", f"{s.normalize():f} {it['uom']}", "unit")
                        conv.append((mo, s))
                    except ApiError as e:
                        problems.append(f"Quantity: {e.message}")
                        conv.append((mo, q))
                qtys = conv
            if wide:
                for mo, q in qtys:
                    if q is None:
                        continue
                    r2 = dict(rec, **{"Month (YYYY-MM)": mo, "Quantity": float(q)})
                    out.append({"row": n, "values": r2, "problems": list(problems)})
                continue
            if qtys[0][1] is not None:
                rec["Quantity"] = float(qtys[0][1])
        out.append({"row": n, "values": rec, "problems": problems})
    return {"sheet": sheet["name"], "header_row": hr, "rows": out, "missing": missing, "mapper": mp,
            "headers": [str(v) if v is not None else "" for v in sheet["rows"][hr - 1]] if sheet["rows"] else []}


def _workbook(tg: list[dict], rows: list[dict]) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    heads = [t["header"] for t in tg if not t.get("virtual")]
    ws.append(heads)
    for r in rows:
        ws.append([r["values"].get(h) for h in heads])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _bom_summary(call: Call, mr: dict, commit: bool) -> dict:
    """Group component rows by product (blank product cells continue the product above) and check each as a draft."""
    groups: list[dict] = []
    cur = None
    for r in mr["rows"]:
        v = r["values"]
        key = (v.get("Product code") or "", v.get("Product name") or "")
        if any(key) and (cur is None or key != cur["key"]):
            cur = {"key": key, "rows": [], "first": r["row"], "head": v}
            groups.append(cur)
        if cur is None:
            r["problems"].append("No product above this row.")
            continue
        if v.get("Component code") or v.get("Component name"):
            cur["rows"].append(r)
    errors, made, warn = [], [], 0
    reviews = []
    by_code = mr["mapper"].idx.by_code

    def as_code(code, name):
        # A name the user translated into a code (in "values") is used as the code.
        from ..matching import code_key
        if not code and name and code_key(str(name)) in by_code:
            return str(name), None
        return code, name

    for g in groups:
        h = dict(g["head"])
        h["Product code"], h["Product name"] = as_code(h.get("Product code"), h.get("Product name"))
        for r in g["rows"]:
            v = r["values"]
            v["Component code"], v["Component name"] = as_code(v.get("Component code"), v.get("Component name"))
        st = {"source": {"filename": "bulk upload"}, "notes": [],
              "product": {"text_name": h.get("Product name"), "text_code": h.get("Product code")},
              "batch": {"text_size": h.get("Batch size"), "text_unit": h.get("Batch unit"), "yield_pct": h.get("Yield (%)")},
              "lines": [{"text_name": r["values"].get("Component name") or "", "text_code": r["values"].get("Component code"),
                         "text_qty": r["values"].get("Quantity"), "text_unit": r["values"].get("Unit"), "percent": None,
                         "function": None, "text_notes": None} for r in g["rows"]]}
        rv = bom_review(call, st)
        reviews.append((g, rv))
        code = rv["product"]["item"]["code"] if rv["product"].get("item") else (h.get("Product code") or h.get("Product name"))
        head_problems = [x["text"] for x in rv["issues"] if x["level"] == "error"]
        if rv["product"].get("how") == "fuzzy":
            mr["mapper"].note("Product name", h.get("Product name") or h.get("Product code"), f"{rv['product']['item']['code']}", "fuzzy")
        if head_problems:
            errors.append({"row": g["first"], "code": code, "problems": head_problems})
        for ln, r in zip(rv["lines"], g["rows"]):
            p = [x["text"] for x in ln["issues"] if x["level"] == "error"] + r["problems"]
            if not ln.get("item"):
                mr["mapper"].note("Component name" if ln["text_name"] else "Component code", ln["text_name"] or ln.get("text_code"), "", "none")
            elif ln.get("how") in ("name", "fuzzy"):
                mr["mapper"].note("Component name", ln["text_name"] or ln.get("text_code"), f"{ln['item']['code']} · {ln['item']['name_en']}", ln["how"])
            if p:
                errors.append({"row": r["row"], "code": code, "problems": p})
        warn += rv["warnings"]
    for r in mr["rows"]:
        if r["problems"] and not any(e["row"] == r["row"] for e in errors):
            errors.append({"row": r["row"], "code": None, "problems": r["problems"]})
    summary = {"rows": sum(len(g["rows"]) for g in groups), "products": len(groups),
               "create": sum(1 for _g, rv in reviews if rv["draft_version"] is None),
               "update": sum(1 for _g, rv in reviews if rv["draft_version"] is not None),
               "errors": sorted(errors, key=lambda e: e["row"])[:200], "error_count": len(errors), "warnings": warn, "committed": False}
    if commit and not errors:
        for _g, rv in reviews:
            made.append(create_from_review(call, rv, audit=False))
        call.tx.event("IMPORT", "boms", None, "bills of materials bulk upload", {"products": len(made), "lines": summary["rows"]})
        summary["committed"] = True
    return summary


def run(call: Call, entity: str, site_id: str | None, sheets: list[dict], m: dict, commit: bool) -> dict:
    if entity not in ENTITIES:
        raise ApiError(422, "invalid", "Unknown upload type.")
    if entity in ("items", "boms"):
        require_company_edit(call)
    tg = targets(call, entity)
    mr = mapped_rows(call, entity, tg, sheets, m)
    if mr["missing"]:
        summary = {"rows": len(mr["rows"]), "create": 0, "update": 0, "errors": [], "error_count": 0, "committed": False,
                   "missing": mr["missing"]}
    elif not mr["rows"]:
        summary = {"rows": 0, "create": 0, "update": 0, "errors": [], "error_count": 0, "committed": False, "missing": []}
    elif entity == "boms":
        summary = _bom_summary(call, mr, commit)
        summary["missing"] = []
    else:
        pre = [{"row": r["row"], "code": None, "problems": r["problems"]} for r in mr["rows"] if r["problems"]]
        call.upload_override = _workbook(tg, mr["rows"])
        summary = excel.run_import(call, entity, site_id, commit and not pre)
        # The import numbers rows of the built file (2, 3 …); show the user's own row numbers.
        src = [r["row"] for r in mr["rows"]]
        for e in summary["errors"]:
            e["row"] = src[e["row"] - 2] if 0 <= e["row"] - 2 < len(src) else e["row"]
        if pre:
            seen = {e["row"]: e for e in summary["errors"]}
            for p in pre:
                if p["row"] in seen:
                    rest = [x for x in seen[p["row"]]["problems"] if not x.startswith(("Unknown item", "Unknown finished product"))]
                    seen[p["row"]]["problems"] = p["problems"] + rest
                else:
                    summary["errors"].append(p)
            summary["errors"].sort(key=lambda e: e["row"])
            summary["error_count"] = len({e["row"] for e in summary["errors"]})
            summary["committed"] = False
        summary["missing"] = []
    changes = sorted(mr["mapper"].changes.values(), key=lambda c: ({"none": 0, "fuzzy": 1, "ai": 2}.get(c["how"], 3), c["column"], -c["rows"]))
    heads = [t["header"] for t in tg]
    return {"entity": entity, "site_id": site_id, "mapping": dict(m, sheet=mr["sheet"], header_row=mr["header_row"]),
            "targets": tg, "source_headers": mr["headers"], "summary": summary, "changes": changes[:300],
            "fuzzy": sum(1 for c in changes if c["how"] == "fuzzy"), "unmatched": sum(1 for c in changes if c["how"] == "none"),
            "preview": [{"row": r["row"], "values": [r["values"].get(h) for h in heads]} for r in mr["rows"][:30]],
            "sheets_meta": [{"name": s["name"], "rows": len(s["rows"]), "cols": len(s["rows"][0]) if s["rows"] else 0} for s in sheets]}


def _clean_map(m: dict, tg: list[dict]) -> dict:
    heads = {t["header"] for t in tg}
    return {"sheet": str(m.get("sheet") or "")[:100], "header_row": int(m.get("header_row") or 1) if str(m.get("header_row") or "1").isdigit() else 1,
            "columns": {h: (str(c).strip().upper() if c else None) for h, c in (m.get("columns") or {}).items() if h in heads},
            "constants": {h: v for h, v in (m.get("constants") or {}).items() if h in heads and isinstance(v, (str, int, float))},
            "values": {h: {str(k)[:120]: str(v)[:120] for k, v in (vm or {}).items()} for h, vm in (m.get("values") or {}).items()
                       if h in heads and isinstance(vm, dict)},
            "months_across": {str(c).upper(): str(v)[:7] for c, v in (m.get("months_across") or {}).items()} if isinstance(m.get("months_across"), dict) else None,
            "date_order": m.get("date_order") if m.get("date_order") in ("DMY", "MDY", "YMD") else None,
            "notes": [str(n)[:300] for n in (m.get("notes") or [])[:10]] if isinstance(m.get("notes"), list) else []}


@endpoint(auth="tenant_user")
def table_read(call: Call):
    entity = call.query.get("entity") or ""
    if entity not in ENTITIES:
        raise ApiError(422, "invalid", "Unknown upload type.")
    site_id = call.query.get("site_id") or None
    if entity in ("items", "boms"):
        require_company_edit(call)
    elif not site_id:
        raise ApiError(422, "invalid", "Choose the site to upload into.")
    _ai_guard(call)
    tg = targets(call, entity)
    name, raw = read_upload(call)
    sheets = read_table(name, raw)
    if sheets is not None:
        obj, usage = client.extract_json(map_instructions(entity, tg), _preview(sheets), [])
        m = _clean_map(obj, tg)
    else:
        doc = doc_read.read(name, raw)
        obj, usage = client.extract_json(extract_instructions(entity, tg), doc["text"], [doc_read.data_url(p) for p in doc["images"]],
                                         max_tokens=12000)
        heads = [t["header"] for t in tg]
        rows = [r for r in (obj.get("rows") or [])[:300] if isinstance(r, dict)]
        sheets = [{"name": "Document", "rows": [heads] + [[_val(r.get(h)) if not isinstance(r.get(h), (dict, list)) else None for h in heads] for r in rows]}]
        m = {"sheet": "Document", "header_row": 1, "columns": {h: letter(i) for i, h in enumerate(heads)}, "constants": {}, "values": {},
             "months_across": None, "date_order": None, "notes": [str(n)[:300] for n in (obj.get("notes") or [])[:10]]}
    _count_usage(call, usage)
    out = run(call, entity, site_id, sheets, m, False)
    out["sheets"] = sheets
    out["source"] = {"filename": name[:200], "model": usage.get("model"), "table": bool(sheets and sheets[0]["name"] != "Document")}
    return out


class TableState(BaseModel):
    entity: str
    site_id: str | None = None
    sheets: list[dict] = Field(max_length=10)
    mapping: dict


@endpoint(auth="tenant_user", body=TableState)
def table_check(call: Call):
    b = call.body
    return run(call, b.entity, b.site_id, b.sheets, _clean_map(b.mapping, targets(call, b.entity)), False)


@endpoint(auth="tenant_user", body=TableState)
def table_commit(call: Call):
    b = call.body
    out = run(call, b.entity, b.site_id, b.sheets, _clean_map(b.mapping, targets(call, b.entity)), True)
    if not out["summary"]["committed"]:
        raise ApiError(422, "has_errors", "The upload still has problems. Check again and fix them first.")
    return out["summary"]
