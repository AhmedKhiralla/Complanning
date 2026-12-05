"""AI imports: read a document, map it to master data, show every discrepancy, and create only what the user confirms.

Bills of materials: a customer formula, master formula or batch record (Excel, CSV, Word, PDF, scan or photo) is read
by the AI into product, batch size and component lines; Complanning then matches products, materials and units to
master data itself, checks quantities and units, compares with the active version, and lists what needs attention.
The user corrects the mapping and confirms; the result is a draft version, never an active one.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from decimal import Decimal, InvalidOperation

import anyio
from pydantic import BaseModel, Field

from .. import doc_read
from ..api import ApiError, Call, endpoint
from ..assistant import client
from ..config import settings
from ..matching import ItemIndex, UnitIndex
from ..perms import require_company_edit
from ..units import UnitBook
from .assistant import _enabled, _used_today

PRODUCIBLE = ("wip", "semi_finished", "finished")

BOM_INSTRUCTIONS = """You read a pharmaceutical, cosmetic or chemical formula / bill of materials document and return ONE JSON object,
nothing else. Copy values exactly as written: do not convert units, do not round, do not translate names, do not invent anything.
Schema:
{"product": {"name": string|null, "code": string|null},
 "batch_size": number|null, "batch_unit": string|null, "yield_pct": number|null,
 "lines": [{"name": string, "code": string|null, "quantity": number|null, "unit": string|null,
            "percent": number|null, "function": string|null, "notes": string|null}],
 "notes": [string]}
Rules:
- "lines" are the materials (raw materials, excipients, packaging) used for ONE batch, in document order. Skip totals,
  headings and process steps.
- If only percentages are given (e.g. % w/w), put them in "percent" and leave "quantity" null. If both, give both.
- If quantities are per unit dose (per tablet, per 5 mL), still copy them as written and say so in "notes".
- "code" is the material or product code if the document shows one.
- Numbers use a dot for decimals; remove thousands separators.
- Put anything unclear, illegible, or more than one product or version found, in "notes" (short sentences)."""


def _dec(v) -> Decimal | None:
    if v is None or v == "":
        return None
    try:
        d = Decimal(str(v).replace(",", "").strip())
        return d if d.is_finite() else None
    except (InvalidOperation, ValueError):
        return None


def _f(d: Decimal | None) -> float | None:
    return float(d) if d is not None else None


def _items(call: Call) -> list[dict]:
    return [dict(r, id=str(r["id"]), stock_uom_id=str(r["stock_uom_id"])) for r in call.tx.q(
        "SELECT i.id, i.code, i.customer_code, i.name_en, i.name_ar, i.type, i.active, i.stock_uom_id, u.code AS uom, u.dimension"
        "  FROM items i JOIN uoms u ON u.id = i.stock_uom_id ORDER BY i.code")]


def _uoms(call: Call) -> list[dict]:
    return [dict(r, id=str(r["id"])) for r in call.tx.q("SELECT id, code, name_en, name_ar, dimension, factor_to_base FROM uoms WHERE active")]


def _cand(i: dict) -> dict:
    return {"id": i["id"], "code": i["code"], "customer_code": i.get("customer_code"), "name_en": i["name_en"], "name_ar": i.get("name_ar"), "type": i["type"],
            "uom": i["uom"], "score": i.get("score")}


def _ai_guard(call: Call) -> None:
    if not settings.ai_api_key:
        raise ApiError(503, "ai_not_configured", "AI reading is not set up on this server yet (AI_API_KEY is missing).")
    if not _enabled(call):
        raise ApiError(403, "ai_off", "The AI assistant is switched off in Company settings, so documents cannot be read by AI.")
    if _used_today(call) >= settings.ai_daily_limit:
        raise ApiError(429, "ai_limit", f"You have used today's {settings.ai_daily_limit} AI requests. The limit resets tomorrow.")


def _count_usage(call: Call, usage: dict) -> None:
    call.tx.x("INSERT INTO ai_usage (tenant_id, user_id, day, questions, prompt_tokens, completion_tokens)"
              " VALUES (%s, %s, current_date, 1, %s, %s) ON CONFLICT (user_id, day) DO UPDATE SET"
              " questions = ai_usage.questions + 1, prompt_tokens = ai_usage.prompt_tokens + EXCLUDED.prompt_tokens,"
              " completion_tokens = ai_usage.completion_tokens + EXCLUDED.completion_tokens",
              call.tenant_id, call.user["id"], int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0))


def read_upload(call: Call) -> tuple[str, bytes]:
    name = (call.query.get("filename") or "").strip()
    if not name:
        raise ApiError(422, "no_file", "Choose a file to read.")
    raw = anyio.from_thread.run(call.request.body)
    return name, raw


def ai_read(call: Call, instructions: str) -> tuple[dict, dict]:
    """Read the uploaded file and ask the AI for the JSON object. Returns (object, source)."""
    _ai_guard(call)
    name, raw = read_upload(call)
    doc = doc_read.read(name, raw)
    if doc["text"] is not None and not doc["text"].strip():
        raise ApiError(422, "empty", "No text was found in this file.")
    obj, usage = client.extract_json(instructions, doc["text"], [doc_read.data_url(p) for p in doc["images"]])
    _count_usage(call, usage)
    source = {"filename": name[:200], "kind": doc["kind"], "pages": doc["pages"], "model": usage.get("model"),
              "read_at": dt.datetime.now(dt.timezone.utc).isoformat()}
    return obj, source


# ------------------------------------------------------------------ bill of materials
def _state_from_ai(obj: dict, source: dict) -> dict:
    prod = obj.get("product") or {}
    lines = []
    for ln in (obj.get("lines") or [])[:200]:
        if not isinstance(ln, dict) or not (ln.get("name") or ln.get("code")):
            continue
        lines.append({"text_name": str(ln.get("name") or "")[:200], "text_code": (str(ln["code"])[:60] if ln.get("code") else None),
                      "text_qty": _f(_dec(ln.get("quantity"))), "text_unit": (str(ln["unit"])[:30] if ln.get("unit") else None),
                      "percent": _f(_dec(ln.get("percent"))), "function": (str(ln["function"])[:80] if ln.get("function") else None),
                      "text_notes": (str(ln["notes"])[:200] if ln.get("notes") else None)})
    return {"source": source, "notes": [str(n)[:300] for n in (obj.get("notes") or [])[:10]],
            "product": {"text_name": (str(prod.get("name"))[:200] if prod.get("name") else None),
                        "text_code": (str(prod.get("code"))[:60] if prod.get("code") else None)},
            "batch": {"text_size": _f(_dec(obj.get("batch_size"))), "text_unit": (str(obj["batch_unit"])[:30] if obj.get("batch_unit") else None),
                      "yield_pct": _f(_dec(obj.get("yield_pct")))},
            "lines": lines}


def bom_review(call: Call, st: dict) -> dict:
    """Match, check and compare. Choices the user made (keys present in the state) are kept; the rest is matched."""
    items = _items(call)
    by_id = {i["id"]: i for i in items}
    idx, units = ItemIndex(items), UnitIndex(_uoms(call))
    uom_by_id = {u["id"]: u for u in units.uoms}
    book = UnitBook(call.tx)
    issues: list[dict] = []

    def issue(level, kind, text, where=None):
        (where if where is not None else issues).append({"level": level, "kind": kind, "text": text})

    # Product
    p = dict(st.get("product") or {})
    m = idx.match(p.get("text_name"), p.get("text_code"), PRODUCIBLE)
    if "item_id" not in p:
        p["item_id"] = m["item"]["id"] if m["item"] else None
        p["how"], p["score"] = m["how"], m["score"]
    p["candidates"] = [_cand(c) for c in m["candidates"]]
    prod = by_id.get(p["item_id"] or "")
    if not prod:
        issue("error", "product", "Choose the product this bill of materials is for" +
              (f" (the document says “{p.get('text_name') or p.get('text_code')}”)." if (p.get("text_name") or p.get("text_code")) else "."))
    elif prod["type"] not in PRODUCIBLE:
        issue("error", "product", f"{prod['code']} is a {prod['type'].replace('_', ' ')}; only bulk, semi-finished and finished items have bills of materials.")
    elif p.get("how") == "fuzzy":
        issue("warn", "product_fuzzy", f"Product matched by a similar name ({int(round((p.get('score') or 0) * 100))}%). Check it is {prod['code']}.")
    p["item"] = _cand(prod) if prod else None

    # Batch
    b = dict(st.get("batch") or {})
    if "size" not in b:
        b["size"] = b.get("text_size")
    if "uom_id" not in b:
        u = units.match(b.get("text_unit"))
        b["uom_id"] = u["id"] if u else (prod["stock_uom_id"] if prod and not b.get("text_unit") else None)
    size = _dec(b.get("size"))
    if not size or size <= 0:
        issue("error", "batch_size", "Enter the batch size.")
    if not b.get("uom_id"):
        issue("error", "batch_unit", f"Choose the batch unit" + (f" (the document says “{b.get('text_unit')}”)." if b.get("text_unit") else "."))
    batch_stock = None
    if prod and size and b.get("uom_id"):
        try:
            batch_stock = book.to_stock(prod["id"], size, b["uom_id"])
        except ApiError as e:
            issue("error", "batch_unit", f"Batch unit: {e.message}")
    yld = _dec(b.get("yield_pct"))
    if yld is not None and not (0 < yld <= 100):
        issue("error", "yield", "Yield must be more than 0 and at most 100%.")
    batch_u = uom_by_id.get(b.get("uom_id") or "")

    # Active and draft versions of the product
    active, draft, active_lines = None, None, {}
    if prod:
        active = call.tx.one("SELECT id, version, batch_size, batch_uom_id FROM boms WHERE item_id = %s::uuid AND status = 'active'", prod["id"])
        draft = call.tx.one("SELECT id, version FROM boms WHERE item_id = %s::uuid AND status = 'draft'", prod["id"])
        if active:
            for r in call.tx.q("SELECT l.component_item_id, l.quantity, l.uom_id, u.code AS uom FROM bom_lines l JOIN uoms u ON u.id = l.uom_id"
                               " WHERE l.bom_id = %s", active["id"]):
                active_lines[str(r["component_item_id"])] = r
        if draft:
            issue("warn", "draft", f"Version {draft['version']} is already a draft: confirming replaces its batch details and lines.")
    # Scale of the active version to this batch, so quantities compare like for like.
    scale = None
    if active and batch_stock:
        try:
            scale = batch_stock / book.to_stock(prod["id"], Decimal(active["batch_size"]), str(active["batch_uom_id"]))
        except ApiError:
            scale = None

    # Lines
    out, seen = [], {}
    pct_all = bool(st.get("lines")) and all(ln.get("percent") is not None for ln in st["lines"])
    total_kg, kg_ok = Decimal(0), True
    for n, ln0 in enumerate(st.get("lines") or [], start=1):
        ln = dict(ln0)
        li: list[dict] = []
        m = idx.match(ln.get("text_name"), ln.get("text_code"))
        if "item_id" not in ln:
            ln["item_id"] = m["item"]["id"] if m["item"] else None
            ln["how"], ln["score"] = m["how"], m["score"]
        ln["candidates"] = [_cand(c) for c in (m["candidates"] or ([m["item"]] if m["item"] else []))]
        it = by_id.get(ln["item_id"] or "")
        ln["item"] = _cand(it) if it else None
        if not it:
            issue("error", "unmatched", "Not in master data. Choose the item, or add it on Items and materials first.", li)
        else:
            if ln.get("how") == "fuzzy":
                issue("warn", "fuzzy", f"Matched by a similar name ({int(round((ln.get('score') or 0) * 100))}%). Check it is the right material.", li)
            if not it["active"]:
                issue("warn", "inactive", f"{it['code']} is inactive.", li)
            if prod and it["id"] == prod["id"]:
                issue("error", "self", "A product cannot be a component of itself.", li)
            if it["id"] in seen:
                issue("error", "duplicate", f"{it['code']} is already on line {seen[it['id']]}. Combine the quantities on one line.", li)
            seen.setdefault(it["id"], n)
        # Quantity and unit
        if "quantity" not in ln:
            q = _dec(ln.get("text_qty"))
            if q is None and ln.get("percent") is not None and size and batch_u and batch_u["dimension"] in ("mass", "volume"):
                q = (Decimal(str(ln["percent"])) * size / Decimal(100)).quantize(Decimal("0.0001"))
                ln["uom_id"] = ln.get("uom_id") or batch_u["id"]
                issue("info", "from_percent", f"Quantity worked out from {ln['percent']}% of the batch.", li)
            ln["quantity"] = _f(q)
        if "uom_id" not in ln:
            u = units.match(ln.get("text_unit"))
            ln["uom_id"] = u["id"] if u else (it["stock_uom_id"] if it and not ln.get("text_unit") else None)
            if not u and it and not ln.get("text_unit"):
                issue("warn", "unit_assumed", f"No unit in the document; the stock unit {it['uom']} is assumed.", li)
        q = _dec(ln.get("quantity"))
        if q is None or q <= 0:
            issue("error", "no_qty", "Enter the quantity for one batch.", li)
        if not ln.get("uom_id"):
            issue("error", "unit", "Choose the unit" + (f" (the document says “{ln.get('text_unit')}”)." if ln.get("text_unit") else "."), li)
        stock_q = None
        if it and q and q > 0 and ln.get("uom_id"):
            try:
                stock_q = book.to_stock(it["id"], q, ln["uom_id"])
            except ApiError as e:
                issue("error", "unit", e.message, li)
        u = uom_by_id.get(ln.get("uom_id") or "")
        if q and u and u["dimension"] == "mass":
            total_kg += q * Decimal(u["factor_to_base"])
        elif it and it["type"] in ("raw_material",) and not (u and u["dimension"] == "mass"):
            kg_ok = False
        # Compare with the active version
        if it and active:
            a = active_lines.get(it["id"])
            if not a:
                issue("info", "new", f"Not in active version {active['version']}.", li)
            elif stock_q is not None and scale:
                try:
                    a_q = book.to_stock(it["id"], Decimal(a["quantity"]), str(a["uom_id"])) * scale
                    if a_q and abs(stock_q - a_q) / a_q > Decimal("0.005"):
                        issue("warn", "changed", f"Active version {active['version']} has {_fmt(Decimal(a['quantity']) * scale)} {a['uom']} for this batch size.", li)
                except ApiError:
                    pass
        ln["n"] = n
        ln["issues"] = li
        out.append(ln)
    # Whole formula checks
    if pct_all:
        tot = sum(Decimal(str(ln["percent"])) for ln in st["lines"])
        if abs(tot - 100) > Decimal("0.5"):
            issue("warn", "percent", f"The percentages add up to {_fmt(tot)}%, not 100%.")
    if batch_u and batch_u["dimension"] == "mass" and size and kg_ok and total_kg > 0:
        batch_kg = size * Decimal(batch_u["factor_to_base"])
        if abs(total_kg - batch_kg) / batch_kg > Decimal("0.03"):
            issue("warn", "balance", f"The materials weigh {_fmt(total_kg)} kg against a batch of {_fmt(batch_kg)} kg "
                                     f"({_fmt((total_kg - batch_kg) / batch_kg * 100)}%). Check quantities and units.")
    removed = []
    if active:
        doc_ids = {ln["item_id"] for ln in out if ln.get("item_id")}
        for iid, a in active_lines.items():
            if iid not in doc_ids and iid in by_id:
                removed.append({"item": _cand(by_id[iid]), "quantity": float(a["quantity"]), "uom": a["uom"]})
        if removed:
            issue("info", "removed", f"{len(removed)} material(s) of active version {active['version']} are not in the document.")
    if not out:
        issue("error", "no_lines", "No materials were found in the document.")
    errors = sum(1 for x in issues if x["level"] == "error") + sum(1 for ln in out for x in ln["issues"] if x["level"] == "error")
    warns = sum(1 for x in issues if x["level"] == "warn") + sum(1 for ln in out for x in ln["issues"] if x["level"] == "warn")
    return {"source": st.get("source"), "notes": st.get("notes") or [], "product": p, "batch": b, "lines": out,
            "issues": issues, "removed": removed, "errors": errors, "warnings": warns,
            "active_version": active["version"] if active else None, "draft_version": draft["version"] if draft else None,
            "uoms": [{"id": u["id"], "code": u["code"], "dimension": u["dimension"]} for u in units.uoms]}


def _fmt(d: Decimal) -> str:
    s = f"{d.quantize(Decimal('0.001')):,.3f}"
    return s.rstrip("0").rstrip(".")


@endpoint(auth="tenant_user")
def bom_read(call: Call):
    require_company_edit(call)
    obj, source = ai_read(call, BOM_INSTRUCTIONS)
    return bom_review(call, _state_from_ai(obj, source))


class BomState(BaseModel):
    source: dict | None = None
    notes: list[str] = Field(default_factory=list, max_length=20)
    product: dict
    batch: dict
    lines: list[dict] = Field(max_length=300)


def _clean(s: BomState) -> dict:
    keep_p = ("text_name", "text_code", "item_id", "how", "score")
    keep_b = ("text_size", "text_unit", "size", "uom_id", "yield_pct")
    keep_l = ("text_name", "text_code", "text_qty", "text_unit", "percent", "function", "text_notes", "item_id", "how", "score",
              "quantity", "uom_id")
    return {"source": s.source, "notes": s.notes, "product": {k: v for k, v in s.product.items() if k in keep_p},
            "batch": {k: v for k, v in s.batch.items() if k in keep_b},
            "lines": [{k: v for k, v in ln.items() if k in keep_l} for ln in s.lines]}


@endpoint(auth="tenant_user", body=BomState)
def bom_check(call: Call):
    require_company_edit(call)
    return bom_review(call, _clean(call.body))


@endpoint(auth="tenant_user", body=BomState)
def bom_create(call: Call):
    """Create (or replace) the product's draft version from the confirmed mapping. Errors block; warnings do not."""
    require_company_edit(call)
    r = bom_review(call, _clean(call.body))
    if r["errors"]:
        raise ApiError(422, "has_errors", f"{r['errors']} thing(s) still need fixing before the bill of materials can be created.")
    return create_from_review(call, r)


def create_from_review(call: Call, r: dict, audit: bool = True) -> dict:
    pid = r["product"]["item_id"]
    size, uom_id = Decimal(str(r["batch"]["size"])), r["batch"]["uom_id"]
    yld = _dec(r["batch"].get("yield_pct"))
    from .boms import _reaches
    for ln in r["lines"]:
        if _reaches(call, ln["item_id"], pid):
            raise ApiError(422, "loop", f"{ln['item']['code']} already uses this product: it would create a loop.")
    active = call.tx.one("SELECT id FROM boms WHERE item_id = %s::uuid AND status = 'active'", pid)
    flags = {}
    if active:
        for a in call.tx.q("SELECT component_item_id, assay_compensated, overage_pct, is_compensating, notes FROM bom_lines WHERE bom_id = %s", active["id"]):
            flags[str(a["component_item_id"])] = a
    src = r["source"] or {}
    note = f"From {src.get('filename', 'a document')} (read by AI {dt.date.today().isoformat()}, checked by the user)."
    draft = call.tx.one("SELECT id, version FROM boms WHERE item_id = %s::uuid AND status = 'draft'", pid)
    if draft:
        bid, version = draft["id"], draft["version"]
        call.tx.x("UPDATE boms SET batch_size = %s, batch_uom_id = %s::uuid, yield_pct = coalesce(%s, yield_pct), notes = %s WHERE id = %s",
                  size, uom_id, yld, note, bid)
        call.tx.x("DELETE FROM bom_lines WHERE bom_id = %s", bid)
    else:
        version = (call.tx.val("SELECT max(version) FROM boms WHERE item_id = %s::uuid", pid) or 0) + 1
        bid = call.tx.val("INSERT INTO boms (tenant_id, item_id, version, batch_size, batch_uom_id, yield_pct, batch_mode, notes)"
                          " VALUES (%s, %s::uuid, %s, %s, %s::uuid, %s, 'fixed', %s) RETURNING id",
                          call.tenant_id, pid, version, size, uom_id, yld or Decimal(100), note)
    comp_seen = False
    for n, ln in enumerate(r["lines"], start=1):
        f = flags.get(ln["item_id"]) or {}
        is_comp = bool(f.get("is_compensating")) and not comp_seen
        comp_seen = comp_seen or is_comp
        notes = "; ".join(x for x in (ln.get("function"), ln.get("text_notes"), (f.get("notes") if f else None)) if x) or None
        call.tx.x("INSERT INTO bom_lines (tenant_id, bom_id, line_no, component_item_id, quantity, uom_id, assay_compensated,"
                  " overage_pct, is_compensating, notes) VALUES (%s, %s, %s, %s::uuid, %s, %s::uuid, %s, %s, %s, %s)",
                  call.tenant_id, bid, n, ln["item_id"], Decimal(str(ln["quantity"])), ln["uom_id"], bool(f.get("assay_compensated")),
                  f.get("overage_pct") or Decimal(0), is_comp, (notes or "")[:300] or None)
    if audit:
        call.tx.event("IMPORT", "boms", str(bid), "bill of materials from document",
                      {"file": src.get("filename"), "model": src.get("model"), "lines": len(r["lines"]), "version": version,
                       "warnings": r["warnings"]})
    return {"bom_id": str(bid), "item_id": pid, "version": version, "replaced_draft": bool(draft)}
