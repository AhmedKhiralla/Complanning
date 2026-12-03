"""Picking stock lots onto production orders.

A *shipment* is one stock lot: told apart by its batch number or by the company's QC (receiving) number, which
packaging materials often carry instead of a batch number. Rules come from the item, else its material type, else
the defaults below:

- mix_suppliers: may one order line take lots from more than one supplier;
- max_shipments: the most lots one order line may take (None = no limit).

Lots are picked first-expiry-first-out from released stock that is still in date on the batch's planned start,
after what other open orders already hold. When the earliest lots would need more shipments than allowed, the
fewest lots that cover the need are taken instead. Anything the rules or the stock cannot meet is flagged.
"""
from __future__ import annotations

import datetime as dt
from decimal import Decimal

LOT_TYPES = ("raw_material", "packaging")
DEFAULT_RULE = {"mix_suppliers": True, "max_shipments": None}
TOL = Decimal("0.0005")


def rules_for(tx, item_ids: list[str]) -> dict[str, dict]:
    """item id -> {"mix_suppliers", "max_shipments", "source": "item" | "type" | "default"}."""
    if not item_ids:
        return {}
    types = {str(r["id"]): r["type"] for r in tx.q("SELECT id, type FROM items WHERE id = ANY(string_to_array(%s, ',')::uuid[])",
                                                    ",".join(item_ids))}
    by_type, by_item = {}, {}
    for r in tx.q("SELECT item_type, item_id, mix_suppliers, max_shipments FROM order_lot_rules"):
        rule = {"mix_suppliers": r["mix_suppliers"], "max_shipments": r["max_shipments"]}
        if r["item_id"]:
            by_item[str(r["item_id"])] = rule
        else:
            by_type[r["item_type"]] = rule
    out = {}
    for iid in item_ids:
        if iid in by_item:
            out[iid] = {**by_item[iid], "source": "item"}
        elif types.get(iid) in by_type:
            out[iid] = {**by_type[types[iid]], "source": "type"}
        else:
            out[iid] = {**DEFAULT_RULE, "source": "default"}
    return out


def lots_of(tx, site_id: str, item_id: str, exclude_order: str | None) -> list[dict]:
    """Every stock lot of the item at the site, with what other open orders already hold of it."""
    return tx.q(
        "SELECT s.id, s.lot_no, s.qc_number, s.supplier, s.supplier_lot, s.status, s.quantity, s.manufactured_on, s.expires_on,"
        "       coalesce((SELECT sum(p.quantity) FROM order_lot_picks p JOIN production_orders o ON o.id = p.order_id"
        "                  WHERE p.stock_lot_id = s.id AND o.status <> 'cancelled'"
        "                    AND (%s::uuid IS NULL OR o.id <> %s::uuid)), 0) AS held"
        "  FROM stock_lots s WHERE s.site_id = %s::uuid AND s.item_id = %s::uuid",
        exclude_order, exclude_order, site_id, item_id)


def _fefo(l: dict):
    far = dt.date(9999, 12, 31)
    return (l["expires_on"] or far, l["manufactured_on"] or far, l["qc_number"] or "", l["lot_no"] or "")


def usable(lot: dict, start: dt.date | None) -> bool:
    return lot["status"] == "released" and not (start and lot["expires_on"] and lot["expires_on"] < start)


def pick(lots: list[dict], need: Decimal, rule: dict, start: dt.date | None) -> list[tuple[dict, Decimal]]:
    """The lots to take and how much of each."""
    cands = [dict(l, free=Decimal(l["quantity"]) - Decimal(l["held"])) for l in lots if usable(l, start)]
    cands = sorted([c for c in cands if c["free"] > TOL], key=_fefo)
    if need <= TOL or not cands:
        return []
    cap = rule.get("max_shipments")

    def take(pool: list[dict]) -> list[tuple[dict, Decimal]]:
        left, got = need, []
        for c in pool:
            if left <= TOL or (cap and len(got) >= cap):
                break
            q = min(left, c["free"])
            got.append((c, q))
            left -= q
        return got

    def best_in(pool: list[dict]) -> list[tuple[dict, Decimal]]:
        first = take(pool)
        if sum(q for _, q in first) >= need - TOL or not cap:
            return first
        # The earliest lots would need too many shipments: take the fewest, largest lots instead, in expiry order.
        fewest = take(sorted(pool, key=lambda c: -c["free"]))
        fewest.sort(key=lambda cq: _fefo(cq[0]))
        return fewest if sum(q for _, q in fewest) > sum(q for _, q in first) else first

    if rule.get("mix_suppliers", True):
        return best_in(cands)
    groups: dict[str, list[dict]] = {}
    for c in cands:
        groups.setdefault((c["supplier"] or "").strip().lower(), []).append(c)
    options = [best_in(g) for g in sorted(groups.values(), key=lambda g: _fefo(g[0]))]
    full = [o for o in options if sum(q for _, q in o) >= need - TOL]
    if full:
        return full[0]
    return max(options, key=lambda o: sum(q for _, q in o))


def flags(need: Decimal, picks: list[dict], rule: dict, start: dt.date | None, uom: str, emptied: bool) -> list[dict]:
    """What is wrong with the lots on one order line. picks: [{quantity, lot fields..., held}]."""
    out = []
    got = sum((Decimal(p["quantity"]) for p in picks), Decimal(0))
    if not picks and not emptied:
        out.append({"kind": "no_lots", "text": "No lots picked."})
    if got < need - TOL:
        out.append({"kind": "short", "text": f"Short by {fmt(need - got)} {uom}.", "qty": float(need - got)})
    if got > need + TOL:
        out.append({"kind": "over", "text": f"{fmt(got - need)} {uom} more than needed."})
    cap = rule.get("max_shipments")
    if cap and len(picks) > cap:
        out.append({"kind": "shipments", "text": f"{len(picks)} shipments; the rule allows {cap}."})
    sup = {(p.get("supplier") or "").strip().lower() for p in picks}
    if not rule.get("mix_suppliers", True) and len(sup) > 1:
        out.append({"kind": "suppliers", "text": "Lots from more than one supplier; the rule allows one."})
    for p in picks:
        name = p.get("qc_number") or p.get("lot_no") or "lot"
        if p.get("status") and p["status"] != "released":
            out.append({"kind": "status", "text": f"{name} is not released ({p['status']})."})
        if start and p.get("expires_on") and p["expires_on"] < start:
            out.append({"kind": "expired", "text": f"{name} expires before the batch starts."})
        if p.get("quantity") is not None and p.get("free") is not None and Decimal(p["quantity"]) > Decimal(p["free"]) + TOL:
            out.append({"kind": "held", "text": f"{name}: only {fmt(p['free'])} {uom} left after other orders."})
    return out


def fmt(v) -> str:
    q = Decimal(str(v)).quantize(Decimal("0.001"))
    s = f"{q:,.3f}"
    return s.rstrip("0").rstrip(".")
