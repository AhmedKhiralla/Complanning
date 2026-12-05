"""Internal codes for items and machines, with the customer's own codes kept beside them."""
import io

import pytest

from conftest import sign_in_first_time
from test_master_data import _upload


def _tenant(server, platform, code, email):
    status, body, _ = platform.post("/api/platform/tenants", {
        "code": code, "name": f"{code} Pharma", "admin": {"email": email, "full_name": "Nadia Admin"}})
    assert status == 200, body
    return sign_in_first_time(server, email, body["temporary_password"], "Codes#Admin2026x")


@pytest.fixture(scope="module")
def fresh(server, platform):
    return _tenant(server, platform, "CODES", "admin@codes.test")


@pytest.fixture(scope="module")
def sample(server, platform):
    a = _tenant(server, platform, "CODESMP", "admin@codesmp.test")
    assert a.post("/api/sample-data")[0] == 200
    return a


def _kg(a):
    return next(u["id"] for u in a.get("/api/uoms")[1]["items"] if u["code"] == "KG")


def _settings(a, **kw):
    cur = a.get("/api/settings")[1]["codes"]["settings"]
    body = dict(cur, **kw)
    return a.put("/api/settings/codes", body)


def test_switching_on_numbers_new_items_and_machines(fresh):
    a = fresh
    s = a.get("/api/settings")[1]["codes"]
    assert s["settings"]["enabled"] is False and s["examples"]["items"]["raw_material"] == "RM-00001"
    # Off: a code is still required.
    status, err, _ = a.post("/api/items", {"name_en": "Talc", "type": "raw_material", "stock_uom_id": _kg(a)})
    assert status == 422 and "code" in err["error"]["fields"]
    status, s2, _ = _settings(a, enabled=True)
    assert status == 200 and s2["codes"]["settings"]["enabled"]
    assert a.get("/api/auth/me")[1]["tenant"]["internal_codes"] is True
    status, it, _ = a.post("/api/items", {"code": "IGNORED", "name_en": "Talc", "type": "raw_material", "stock_uom_id": _kg(a),
                                          "customer_code": "  SAP   100234 "})
    assert status == 200 and it["code"] == "RM-00001" and it["customer_code"] == "SAP 100234"
    status, it2, _ = a.post("/api/items", {"name_en": "Talc fine", "type": "raw_material", "stock_uom_id": _kg(a), "customer_code": "sap 100234"})
    assert it2["code"] == "RM-00002" and it2["same_customer_code"] == ["RM-00001"]           # messy codes are flagged, not refused
    status, fg, _ = a.post("/api/items", {"name_en": "Tablets", "type": "finished", "stock_uom_id": _kg(a)})
    assert fg["code"] == "FG-00001"
    # Search finds customer codes.
    found = a.get("/api/items?q=100234")[1]["items"]
    assert {i["code"] for i in found} == {"RM-00001", "RM-00002"}
    status, site, _ = a.post("/api/sites", {"code": "S1", "name": "Plant 1", "country": "EG", "timezone": "Africa/Cairo"})
    assert status == 200, site
    site = site["id"]
    status, m, _ = a.post(f"/api/sites/{site}/resources", {"name_en": "Press", "type": "machine", "customer_code": "EQ-PR-3"})
    assert status == 200 and m["code"] == "MC-00001" and m["customer_code"] == "EQ-PR-3"
    status, lab, _ = a.post(f"/api/sites/{site}/resources", {"name_en": "QC lab", "type": "qc_lab"})
    assert lab["code"] == "LAB-00001"


def test_settings_are_checked(fresh):
    a = fresh
    status, err, _ = _settings(a, items={"raw_material": "PM"})                            # same prefix as packaging
    assert status == 422 and "Each type needs its own prefix." in err["error"]["fields"].values()
    status, err, _ = _settings(a, digits=12)
    assert status == 422 and "digits" in err["error"]["fields"]
    status, err, _ = _settings(a, next={"items": {"raw_material": 2}})                     # RM-00002 is already used
    assert status == 422 and "next.items.raw_material" in err["error"]["fields"]
    status, s, _ = _settings(a, next={"items": {"raw_material": 500}}, digits=4)
    assert status == 200 and s["codes"]["examples"]["items"]["raw_material"] == "RM-0500"
    it = a.post("/api/items", {"name_en": "Silica", "type": "raw_material", "stock_uom_id": _kg(a)})[1]
    assert it["code"] == "RM-0500"
    status, s, _ = _settings(a, digits=5)
    assert s["codes"]["examples"]["items"]["raw_material"] == "RM-00501"


def test_excel_import_by_customer_code(fresh):
    from openpyxl import Workbook, load_workbook
    a = fresh
    status, data, _ = a.get("/api/master/template?entity=items", raw=True)
    head = [c.value for c in load_workbook(io.BytesIO(data)).active[1]]
    assert head[0] == "Code" and head[1] == "Customer code"                               # no * on Code when internal
    def book(rows):
        wb = Workbook(); ws = wb.active; ws.append(head)
        for r in rows:
            ws.append(r + [None] * (len(head) - len(r)))
        buf = io.BytesIO(); wb.save(buf); return buf.getvalue()
    # New rows with only the customer's code get internal codes; a unique customer code updates its item.
    status, s = _upload(a, "/api/master/import?entity=items&commit=1", book([
        [None, "ERP-77", "Raw material", "Lactose", None, "KG"],
        [None, "ERP-78", "Packaging material", "Carton", None, "KG"],
        [None, "EQ-PR-3", "Raw material", "Coincidence", None, "KG"],
    ]))
    assert status == 200 and s["committed"] and s["create"] == 3, s
    codes = {i["customer_code"]: i["code"] for i in a.get("/api/items")[1]["items"] if i["customer_code"]}
    assert codes["ERP-77"].startswith("RM-") and codes["ERP-78"] == "PM-00001"
    status, s = _upload(a, "/api/master/import?entity=items&commit=1", book([[None, "ERP-77", "Raw material", "Lactose monohydrate", None, "KG"]]))
    assert s["committed"] and s["update"] == 1 and s["create"] == 0
    # Problems: an unknown internal code, a customer code two items share, the same customer code twice in the file.
    status, s = _upload(a, "/api/master/import?entity=items&commit=0", book([
        ["RM-99999", None, "Raw material", "Ghost", None, "KG"],
        [None, "SAP 100234", "Raw material", "Talc", None, "KG"],
        [None, "ERP-90", "Raw material", "A", None, "KG"],
        [None, "ERP-90", "Raw material", "B", None, "KG"],
    ]))
    text = {e["row"]: " ".join(e["problems"]) for e in s["errors"]}
    assert "no record with the internal code" in text[2]
    assert "RM-00001, RM-00002" in text[3]
    assert "more than once" in text[5]


def test_converting_existing_codes(sample):
    a = sample
    assert _settings(a, enabled=True)[0] == 200
    status, prev, _ = a.post("/api/settings/codes/convert")
    assert status == 200 and not prev["committed"] and prev["count"] == 36 + 20
    pcm = next(r for r in prev["rows"] if r["code"] == "RM-PCM")
    assert pcm["new_code"].startswith("RM-0") and pcm["new_customer_code"] == "RM-PCM"
    assert a.get("/api/items?q=RM-PCM")[1]["items"][0]["code"] == "RM-PCM"               # preview changed nothing
    status, done, _ = a.post("/api/settings/codes/convert?commit=1")
    assert status == 200 and done["committed"] and done["count"] == 56
    it = a.get("/api/items?q=RM-PCM")[1]["items"][0]
    assert it["code"] == pcm["new_code"] and it["customer_code"] == "RM-PCM"
    assert a.get("/api/settings")[1]["codes"]["counts"]["to_convert"] == 0
    # Bills of materials, plans and stock still point at the same items; imports by the old code still find them.
    sid = a.get("/api/sites")[1]["items"][0]["id"]
    from openpyxl import Workbook
    wb = Workbook(); ws = wb.active
    ws.append(["Item code", "Lot number", "Status", "Quantity"])
    ws.append(["RM-PCM", "L-1", "Released", 10])
    buf = io.BytesIO(); wb.save(buf)
    status, s = _upload(a, f"/api/master/import?entity=stock&site_id={sid}&commit=0", buf.getvalue())
    assert status == 200 and s["error_count"] == 0, s
    status, log, _ = a.get("/api/audit?action=CODES_CONVERTED")
    assert status == 200 and log["items"], log
