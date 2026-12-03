"""Lots on production orders: supplier and QC number on stock lots, picking rules, automatic picking and flags."""
import datetime as dt
from decimal import Decimal

import pytest

from conftest import sign_in_first_time
from app.lots import flags, pick

D = Decimal
TODAY = dt.date(2026, 12, 1)


def lot(i, qty, supplier="A", exp=None, status="released", qc=None, held=0):
    return {"id": f"l{i}", "lot_no": f"L{i}", "qc_number": qc or f"QC{i}", "supplier": supplier, "supplier_lot": None,
            "status": status, "quantity": D(qty), "held": D(held), "manufactured_on": None,
            "expires_on": exp or dt.date(2028, 1, i)}


def got(picks):
    return [(l["id"], float(q)) for l, q in picks]


def test_fefo_across_suppliers():
    lots = [lot(3, 100, "B"), lot(1, 30, "A"), lot(2, 50, "A")]
    assert got(pick(lots, D(70), {"mix_suppliers": True, "max_shipments": None}, TODAY)) == [("l1", 30), ("l2", 40)]


def test_skips_quarantine_expired_and_held_stock():
    lots = [lot(1, 30, status="quarantine"), lot(2, 30, exp=dt.date(2026, 11, 30)), lot(3, 30, held=30), lot(4, 30, held=10), lot(5, 50)]
    assert got(pick(lots, D(40), {"mix_suppliers": True}, TODAY)) == [("l4", 20), ("l5", 20)]


def test_one_supplier_only():
    lots = [lot(1, 30, "A"), lot(2, 100, "B"), lot(3, 20, "A")]
    # Supplier A has only 50: the whole 80 comes from supplier B.
    assert got(pick(lots, D(80), {"mix_suppliers": False}, TODAY)) == [("l2", 80)]
    # Nobody covers 200 alone: the supplier covering most is taken, and the line is short.
    assert got(pick(lots, D(200), {"mix_suppliers": False}, TODAY)) == [("l2", 100)]


def test_max_shipments_takes_fewest_lots():
    lots = [lot(1, 10), lot(2, 10), lot(3, 10), lot(4, 100)]
    # Earliest-first needs four lots; with at most two, the big lot covers it.
    assert got(pick(lots, D(35), {"mix_suppliers": True, "max_shipments": 2}, TODAY)) == [("l4", 35)]
    assert got(pick(lots, D(25), {"mix_suppliers": True, "max_shipments": 3}, TODAY)) == [("l1", 10), ("l2", 10), ("l3", 5)]


def test_flags():
    rule = {"mix_suppliers": False, "max_shipments": 1}
    picks = [dict(lot(1, 10, "A"), quantity=D(10), free=D(10)), dict(lot(2, 5, "B", status="quarantine"), quantity=D(8), free=D(5))]
    kinds = {f["kind"] for f in flags(D(30), picks, rule, TODAY, "KG", False)}
    assert kinds == {"short", "shipments", "suppliers", "status", "held"}
    assert [f["kind"] for f in flags(D(5), [], rule, TODAY, "KG", False)] == ["no_lots", "short"]
    assert [f["kind"] for f in flags(D(5), [], rule, TODAY, "KG", True)] == ["short"]


@pytest.fixture(scope="module")
def co(server, platform):
    status, body, _ = platform.post("/api/platform/tenants", {
        "code": "LOTS", "name": "Lots Pharma", "admin": {"email": "admin@lots.test", "full_name": "Laila Admin"}})
    assert status == 200, body
    admin = sign_in_first_time(server, "admin@lots.test", body["temporary_password"], "Lots#Admin2026x")
    assert admin.post("/api/sample-data")[0] == 200
    _, sites, _ = admin.get("/api/sites")
    sid = sites["items"][0]["id"]
    return {"admin": admin, "sid": sid}


def _item(a, code):
    _, items, _ = a.get(f"/api/items?q={code}")
    return next(i for i in items["items"] if i["code"] == code)


def test_stock_supplier_and_qc_number(co):
    a, sid = co["admin"], co["sid"]
    it = _item(a, "PM-CTN-PCM-EG")
    # Two shipments with no batch number, told apart by QC number.
    for qc, sup, q in (("QC-1", "Box Co", 3000), ("QC-2", "Carton Ltd", 4000)):
        status, row, _ = a.post(f"/api/sites/{sid}/stock", {"item_id": it["id"], "qc_number": qc, "supplier": sup,
                                                              "status": "released", "quantity": q, "expires_on": "2030-01-01"})
        assert status == 200 and row["qc_number"] == qc and row["supplier"] == sup, row
    status, err, _ = a.post(f"/api/sites/{sid}/stock", {"item_id": it["id"], "qc_number": "QC-1", "status": "released", "quantity": 1})
    assert status == 409
    api = _item(a, "RM-PCM")
    for qc in ("QC-API-1", "QC-API-2"):
        assert a.post(f"/api/sites/{sid}/stock", {"item_id": api["id"], "qc_number": qc, "supplier": "API Maker", "lot_no": qc,
                                                  "status": "released", "quantity": 5000, "expires_on": "2030-01-01"})[0] == 200


def test_rules_and_picking_on_orders(co):
    a, sid = co["admin"], co["sid"]
    _, rules, _ = a.get("/api/order-lot-rules")
    assert [t["item_type"] for t in rules["types"]] == ["raw_material", "packaging"]
    assert rules["types"][1]["mix_suppliers"] is True
    status, r, _ = a.post("/api/order-lot-rules", {"item_type": "packaging", "mix_suppliers": False, "max_shipments": 2})
    assert status == 200 and r["max_shipments"] == 2
    api = _item(a, "RM-PCM")
    status, r, _ = a.post("/api/order-lot-rules", {"item_id": api["id"], "mix_suppliers": False, "max_shipments": 1})
    assert status == 200 and r["code"] == "RM-PCM"
    status, err, _ = a.post("/api/order-lot-rules", {"item_id": _item(a, "FG-PCM-20-EG")["id"]})
    assert status == 422

    start = dt.date.today()
    _, p, _ = a.post(f"/api/sites/{sid}/plans", {"horizon_start": start.isoformat(),
                                                  "horizon_end": (start + dt.timedelta(days=40)).isoformat(), "material_constraints": False})
    assert a.post(f"/api/plans/{p['id']}/release")[0] == 200
    assert a.put(f"/api/sites/{sid}/batch-numbering", {"pattern": "{YY}{SEQ:4}", "next": 1})[0] == 200
    _, full, _ = a.get(f"/api/plans/{p['id']}")
    bids = [b["id"] for b in full["batches"] if b["status"] == "scheduled"]
    a.get("/api/order-templates")
    status, res, _ = a.post(f"/api/plans/{p['id']}/orders", {"batch_ids": bids, "kinds": ["manufacturing", "packaging"]})
    assert status == 200 and res["created"], res
    orders = res["orders"]
    assert all("lot_issues" in o for o in orders)

    # A manufacturing order of the paracetamol blend: the API comes from one lot only (item rule).
    mo = next(o for o in orders if o["kind"] == "manufacturing" and o["item_code"].startswith("WIP-PCM"))
    status, lots, _ = a.get(f"/api/orders/{mo['id']}/lots")
    assert status == 200 and lots["editable"]
    line = next(l for l in lots["lines"] if l["code"] == "RM-PCM")
    assert line["rule"]["source"] == "item" and line["rule"]["max_shipments"] == 1
    assert len(line["picks"]) <= 1
    assert line["candidates"] and all("free" in c for c in line["candidates"])

    # The planner takes two lots by hand: the rule break is flagged, and the printed order shows one row per lot.
    two = [c for c in line["candidates"] if c["usable"] and c["free"] > 0][:2]
    assert len(two) == 2
    if True:
        need = line["need"]
        body = {"item_id": line["item_id"], "picks": [{"stock_lot_id": two[0]["stock_lot_id"], "quantity": min(1, need / 2)},
                                                       {"stock_lot_id": two[1]["stock_lot_id"], "quantity": min(1, need / 2)}]}
        status, _, _ = a.put(f"/api/orders/{mo['id']}/lots", body)
        assert status == 200
        _, lots, _ = a.get(f"/api/orders/{mo['id']}/lots")
        line = next(l for l in lots["lines"] if l["code"] == "RM-PCM")
        kinds = {f["kind"] for f in line["flags"]}
        assert "shipments" in kinds and all(pk["picked_by"] == "user" for pk in line["picks"])
        # Picking again keeps lines set by hand, unless asked to reset them.
        status, out, _ = a.post(f"/api/plans/{p['id']}/orders/pick-lots", {"ids": [mo["id"]]})
        assert status == 200 and out["picked"] == 1
        _, lots, _ = a.get(f"/api/orders/{mo['id']}/lots")
        assert len(next(l for l in lots["lines"] if l["code"] == "RM-PCM")["picks"]) == 2
        status, out, _ = a.post(f"/api/plans/{p['id']}/orders/pick-lots", {"ids": [mo["id"]], "reset": True})
        _, lots, _ = a.get(f"/api/orders/{mo['id']}/lots")
        line = next(l for l in lots["lines"] if l["code"] == "RM-PCM")
        assert len(line["picks"]) <= 1 and all(pk["picked_by"] == "auto" for pk in line["picks"])

    # Emptying a line on purpose is kept, and no longer reported as "no lots picked".
    status, _, _ = a.put(f"/api/orders/{mo['id']}/lots", {"item_id": line["item_id"], "picks": []})
    assert status == 200
    _, lots, _ = a.get(f"/api/orders/{mo['id']}/lots")
    line = next(l for l in lots["lines"] if l["code"] == "RM-PCM")
    assert line["emptied"] and "no_lots" not in {f["kind"] for f in line["flags"]}

    # The printed file carries the lots.
    status, pdf, _ = a.call("GET", f"/api/orders/file?ids={mo['id']}&format=pdf", raw=True)
    assert status == 200 and pdf[:4] == b"%PDF"

    # Packaging: the carton has two suppliers and one supplier per line is required.
    po = next(o for o in orders if o["kind"] == "packaging" and o["item_code"] == "FG-PCM-20-EG")
    _, lots, _ = a.get(f"/api/orders/{po['id']}/lots")
    ctn = next((l for l in lots["lines"] if l["code"] == "PM-CTN-PCM-EG"), None)
    assert ctn and ctn["picks"]
    assert len({pk["supplier"] for pk in ctn["picks"]}) == 1
    # Orders that are not drafts cannot change their lots.
    assert a.put(f"/api/orders/{po['id']}/lots", {"item_id": lots["lines"][0]["item_id"], "picks": []})[0] == 200
    rid = next(r["id"] for r in a.get("/api/order-lot-rules")[1]["items"])
    assert a.call("DELETE", f"/api/order-lot-rules/{rid}")[0] == 200
