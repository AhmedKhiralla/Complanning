"""Internal codes for items and machines, and the customer's own codes kept beside them.

When the company switches internal codes on, Complanning gives every new item and machine the next code of its type
(prefix + separator + zero-padded number, e.g. RM-00012) and keeps the code the customer knows in "customer code".
Customer codes are free text and need not be unique; lookups by customer code only decide when exactly one record
has it. Internal codes never change once given.
"""
from __future__ import annotations

import json
import re

from .api import ApiError

ITEM_PREFIX = {"raw_material": "RM", "packaging": "PM", "wip": "WIP", "semi_finished": "SF", "finished": "FG"}
RES_PREFIX = {"machine": "MC", "qc_lab": "LAB", "room": "ROOM", "operator_group": "TEAM"}
DEFAULTS = {"enabled": False, "separator": "-", "digits": 5, "items": ITEM_PREFIX, "resources": RES_PREFIX}
ENTITY = {"items": "item", "resources": "resource"}


def effective(raw: dict | None) -> dict:
    raw = raw or {}
    out = {"enabled": bool(raw.get("enabled", False)), "separator": raw.get("separator", "-"),
           "digits": int(raw.get("digits") or 5)}
    for group, base in (("items", ITEM_PREFIX), ("resources", RES_PREFIX)):
        out[group] = {k: (raw.get(group) or {}).get(k) or v for k, v in base.items()}
    return out


def settings(tx) -> dict:
    return effective(tx.val("SELECT code_settings FROM tenants WHERE id = current_setting('app.tenant_id')::uuid"))


def validate(s: dict) -> dict:
    """Clean settings from the admin, or raise with field messages."""
    fields = {}
    sep = s.get("separator", "-")
    if sep not in ("-", "", ".", "/", "_"):
        fields["separator"] = "Use a dash, dot, slash, underscore or nothing."
    digits = s.get("digits", 5)
    if not isinstance(digits, int) or not 3 <= digits <= 8:
        fields["digits"] = "Use 3 to 8 digits."
    out = {"enabled": bool(s.get("enabled")), "separator": sep, "digits": digits if isinstance(digits, int) else 5}
    for group, base in (("items", ITEM_PREFIX), ("resources", RES_PREFIX)):
        out[group] = {}
        seen = {}
        for k in base:
            p = str((s.get(group) or {}).get(k) or base[k]).strip().upper()
            if not re.fullmatch(r"[A-Z][A-Z0-9]{0,5}", p):
                fields[f"{group}.{k}"] = "1 to 6 letters or digits, starting with a letter."
            elif p in seen:
                fields[f"{group}.{k}"] = "Each type needs its own prefix."
            seen[p] = k
            out[group][k] = p
    if fields:
        raise ApiError(422, "invalid", "Some fields need attention.", fields=fields)
    return out


def pattern(s: dict, group: str, kind: str) -> re.Pattern:
    return re.compile(re.escape(s[group][kind] + s["separator"]) + r"(\d+)$", re.I)


def _table(group: str) -> str:
    return "items" if group == "items" else "resources"


def _max_used(tx, s: dict, group: str, kind: str) -> int:
    pat = pattern(s, group, kind)
    best = 0
    like = (s[group][kind] + s["separator"]).upper().replace("_", r"\_") + "%"
    for r in tx.q(f"SELECT code FROM {_table(group)} WHERE upper(code) LIKE %s", like):
        m = pat.match(r["code"])
        if m:
            best = max(best, int(m.group(1)))
    return best


def next_numbers(tx, s: dict) -> dict:
    """The number each type will use next (from the sequence, or one past the highest code already used)."""
    rows = {(r["entity"], r["kind"]): r["next_number"] for r in tx.q("SELECT entity, kind, next_number FROM code_sequences")}
    out = {}
    for group in ("items", "resources"):
        out[group] = {}
        for kind in s[group]:
            out[group][kind] = max(rows.get((ENTITY[group], kind), 1), _max_used(tx, s, group, kind) + 1)
    return out


def format_code(s: dict, group: str, kind: str, n: int) -> str:
    return f"{s[group][kind]}{s['separator']}{n:0{s['digits']}d}"


def next_code(tx, group: str, kind: str, s: dict | None = None, taken: set[str] | None = None) -> str:
    """Give out the next code of this kind (locks the sequence row until the transaction ends)."""
    s = s or settings(tx)
    ent = ENTITY[group]
    row = tx.one("SELECT next_number FROM code_sequences WHERE entity = %s AND kind = %s FOR UPDATE", ent, kind)
    n = max(row["next_number"] if row else 1, _max_used(tx, s, group, kind) + 1)
    table = _table(group)
    while True:
        code = format_code(s, group, kind, n)
        if (taken is None or code.upper() not in taken) and not tx.val(f"SELECT 1 FROM {table} WHERE upper(code) = %s", code.upper()):
            break
        n += 1
    tx.x("INSERT INTO code_sequences (tenant_id, entity, kind, next_number) VALUES (current_setting('app.tenant_id')::uuid, %s, %s, %s)"
         " ON CONFLICT (tenant_id, entity, kind) DO UPDATE SET next_number = EXCLUDED.next_number", ent, kind, n + 1)
    if taken is not None:
        taken.add(code.upper())
    return code


def set_next(tx, group: str, kind: str, n: int) -> None:
    tx.x("INSERT INTO code_sequences (tenant_id, entity, kind, next_number) VALUES (current_setting('app.tenant_id')::uuid, %s, %s, %s)"
         " ON CONFLICT (tenant_id, entity, kind) DO UPDATE SET next_number = EXCLUDED.next_number", ENTITY[group], kind, n)


def clean_customer(v) -> str | None:
    if v is None:
        return None
    s = re.sub(r"\s+", " ", str(v)).strip()
    if isinstance(v, float) and v.is_integer():
        s = str(int(v))
    return s[:60] or None


def customer_map(tx, table: str, where: str = "", *params) -> tuple[dict[str, dict], dict[str, list[str]]]:
    """Customer code (upper case) -> the one record that has it; and codes used by more than one record -> their codes."""
    rows = tx.q(f"SELECT id, code, customer_code FROM {table} WHERE customer_code IS NOT NULL" + (f" AND {where}" if where else ""), *params)
    by: dict[str, list[dict]] = {}
    for r in rows:
        by.setdefault(r["customer_code"].strip().upper(), []).append(r)
    single = {k: v[0] for k, v in by.items() if len(v) == 1}
    dup = {k: [r["code"] for r in v] for k, v in by.items() if len(v) > 1}
    return single, dup


def lookup_codes(tx, table: str, where: str = "", *params) -> dict[str, str]:
    """Code -> id for imports by code: internal codes, then customer codes held by exactly one record."""
    out = {r["code"].upper(): str(r["id"]) for r in tx.q(f"SELECT id, code FROM {table}" + (f" WHERE {where}" if where else ""), *params)}
    single, _dup = customer_map(tx, table, where, *params)
    for k, r in single.items():
        out.setdefault(k, str(r["id"]))
    return out


def same_customer_code(tx, table: str, rec_id: str, customer_code: str | None) -> list[str]:
    if not customer_code:
        return []
    return [r["code"] for r in tx.q(f"SELECT code FROM {table} WHERE upper(trim(customer_code)) = %s AND id <> %s::uuid ORDER BY code",
                                     customer_code.strip().upper(), rec_id)]


def save(tx, s: dict) -> None:
    tx.x("UPDATE tenants SET code_settings = %s::jsonb WHERE id = current_setting('app.tenant_id')::uuid", json.dumps(s))
