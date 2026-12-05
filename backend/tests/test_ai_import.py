"""AI import of bills of materials: reading documents, matching to master data, discrepancies, confirmation."""
import io
import json
import urllib.request

import pytest

from conftest import sign_in_first_time


@pytest.fixture(scope="module")
def co(server, platform):
    status, body, _ = platform.post("/api/platform/tenants", {
        "code": "AIIMP", "name": "AI Import Pharma", "admin": {"email": "admin@aiimp.test", "full_name": "Amal Admin"}})
    assert status == 200, body
    admin = sign_in_first_time(server, "admin@aiimp.test", body["temporary_password"], "AiImport#2026x")
    assert admin.post("/api/sample-data")[0] == 200
    return {"admin": admin}


def _send(client, path, data: bytes):
    req = urllib.request.Request(client.base + path, data=data, method="POST")
    req.add_header("X-Requested-With", "complanning")
    req.add_header("Content-Type", "application/octet-stream")
    try:
        with client.opener.open(req) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


FORMULA = {
    "product": {"name": "Paracetamol 500mg final blend", "code": None},
    "batch_size": 300, "batch_unit": "kg", "yield_pct": None,
    "lines": [
        {"name": "Paracetamol BP", "code": None, "quantity": 250, "unit": "kg", "percent": None, "function": "API", "notes": None},
        {"name": "Maize Starch B.P.", "code": None, "quantity": 30000, "unit": "g", "percent": None, "function": "Disintegrant", "notes": None},
        {"name": "Mystery polymer X", "code": None, "quantity": 5, "unit": "kg", "percent": None, "function": None, "notes": None},
        {"name": "Povidone K-30", "code": "RM-PVP", "quantity": 7.5, "unit": "kgs", "percent": None, "function": "Binder", "notes": None},
        {"name": "Magnesium stearate", "code": None, "quantity": 3, "unit": "bags", "percent": None, "function": None, "notes": None},
    ],
    "notes": ["Page 2 is hard to read."],
}


def _xlsx() -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["Material", "Qty", "Unit"])
    ws.append(["Paracetamol BP", 250, "kg"])
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_read_match_check_and_create(co, fake_ai):
    a = co["admin"]
    fake_ai.extract_reply = FORMULA
    fake_ai.requests.clear()
    status, r = _send(a, "/api/ai-import/bom/read?filename=formula.xlsx", _xlsx())
    assert status == 200, r
    sent = fake_ai.requests[-1]["body"]
    assert sent["model"] == "qwen3.7-plus" and "Paracetamol BP | 250 | kg" in sent["messages"][1]["content"]
    assert r["source"]["filename"] == "formula.xlsx" and r["notes"] == ["Page 2 is hard to read."]
    assert r["product"]["item"]["code"] == "WIP-PCM-BLEND"
    by = {ln["text_name"]: ln for ln in r["lines"]}
    assert by["Paracetamol BP"]["item"]["code"] == "RM-PCM"
    assert by["Maize Starch B.P."]["item"]["code"] == "RM-MAIZE"
    assert by["Povidone K-30"]["item"]["code"] == "RM-PVP" and by["Povidone K-30"]["how"] == "code"
    assert by["Mystery polymer X"]["item"] is None and {i["kind"] for i in by["Mystery polymer X"]["issues"]} == {"unmatched"}
    assert "unit" in {i["kind"] for i in by["Magnesium stearate"]["issues"]}      # "bags" is not a unit
    assert r["errors"] >= 2 and r["active_version"] == 1
    # Creating is refused while errors remain.
    status, err, _ = a.post("/api/ai-import/bom/create", r)
    assert status == 422 and err["error"]["code"] == "has_errors"

    # The user fixes the mapping: the polymer is really SSG, the stearate unit is KG.
    items = {i["code"]: i for i in a.get("/api/items")[1]["items"]}
    kg = next(u["id"] for u in r["uoms"] if u["code"] == "KG")
    for ln in r["lines"]:
        if ln["text_name"] == "Mystery polymer X":
            ln["item_id"] = items["RM-SSG"]["id"]
        if ln["text_name"] == "Magnesium stearate":
            ln["uom_id"] = kg
    status, r2, _ = a.post("/api/ai-import/bom/check", r)
    assert status == 200 and r2["errors"] == 0, [x for ln in r2["lines"] for x in ln["issues"] if x["level"] == "error"] + r2["issues"]
    # Differences against the active version are shown.
    kinds = {i["kind"] for ln in r2["lines"] for i in ln["issues"]} | {i["kind"] for i in r2["issues"]}
    assert "changed" in kinds or "new" in kinds or "removed" in kinds
    status, made, _ = a.post("/api/ai-import/bom/create", r2)
    assert status == 200, made
    status, bom, _ = a.get(f"/api/boms/{made['bom_id']}")
    assert status == 200 and bom["status"] == "draft" and len(bom["lines"]) == 5
    pcm = next(l for l in bom["lines"] if l["component_code"] == "RM-PCM")
    assert pcm["assay_compensated"] is True                                   # kept from the active version
    starch = next(l for l in bom["lines"] if l["component_code"] == "RM-MAIZE")
    assert float(starch["quantity"]) == 30000 and starch["uom"] == "G"
    # A second confirmation replaces the draft rather than making another version.
    status, again, _ = a.post("/api/ai-import/bom/create", r2)
    assert status == 200 and again["replaced_draft"] and again["version"] == made["version"]


def test_percentages_and_scans(co, fake_ai):
    a = co["admin"]
    fake_ai.extract_reply = {"product": {"name": "Paracetamol 500 mg final blend"}, "batch_size": 200, "batch_unit": "KG",
                             "lines": [{"name": "Paracetamol BP (API)", "percent": 80}, {"name": "Maize starch BP", "percent": 15}],
                             "notes": []}
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (60, 40), "white").save(buf, "PNG")
    fake_ai.requests.clear()
    status, r = _send(a, "/api/ai-import/bom/read?filename=photo.png", buf.getvalue())
    assert status == 200, r
    body = fake_ai.requests[-1]["body"]
    assert body["model"] == "qwen3.8-flash"
    assert any(p.get("type") == "image_url" for p in body["messages"][0]["content"])
    q = {ln["item"]["code"]: ln["quantity"] for ln in r["lines"]}
    assert q == {"RM-PCM": 160.0, "RM-MAIZE": 30.0}
    kinds = {i["kind"] for i in r["issues"]}
    assert "percent" in kinds                                                 # 80 + 15 is not 100


def test_bad_files_and_permissions(co, fake_ai, server):
    a = co["admin"]
    status, err = _send(a, "/api/ai-import/bom/read?filename=virus.exe", b"MZ")
    assert status == 422 and err["error"]["code"] == "bad_file"
    status, err = _send(a, "/api/ai-import/bom/read?filename=broken.pdf", b"%PDF-1.4 nothing")
    assert status == 422
    fake_ai.extract_reply = "not json"  # the model answers prose
    status, err = _send(a, "/api/ai-import/bom/read?filename=f.csv", b"Material,Qty\nStarch,3\n")
    assert status == 502 and err["error"]["code"] == "ai_unreadable"
    fake_ai.extract_reply = None


def test_name_similarity_rules():
    from app.matching import similarity as s
    assert s("Paracetamol BP", "Paracetamol BP (API)") >= 0.97          # grade words do not matter
    assert s("Maize Starch B.P.", "Maize starch BP") >= 0.97
    assert s("Povidone K-30", "Povidone K30") >= 0.97                   # only a hyphen differs
    assert s("Paracetamol 2.5 mg", "Paracetamol 25 mg") < 0.97          # a different strength is never a name match
    assert s("Microcrystalline cellulose PH101", "Microcrystalline cellulose PH102") < 0.97
    assert s("Croscarmellose sodium", "Sodium starch glycolate") < 0.8


# ------------------------------------------------------------------ bulk upload of master data
def _book(rows, title="Sheet1", extra=None) -> bytes:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = title
    for r in rows:
        ws.append(r)
    if extra:
        ws2 = wb.create_sheet(extra[0])
        for r in extra[1]:
            ws2.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def _site(a):
    return a.get("/api/sites")[1]["items"][0]["id"]


def test_bulk_items_any_layout(co, fake_ai):
    a = co["admin"]
    data = _book([["Material master export 2026"], [],
                  ["Mat. No", "Description", "Cat.", "UoM", "Lead time", "Status"],
                  ["RM-NEW-01", "Talc purified", "Raw Mat.", "Kgs", "30 days", "Active"],
                  ["PM-NEW-02", "Carton 20 tabs", "Packing", "pcs", 14, "Active"],
                  ["RM-NEW-03", "Silica colloidal", "Raw Mat.", "furlongs", 20, "Inactive"]], title="Export")
    fake_ai.extract_reply = {"sheet": "Export", "header_row": 3,
                             "columns": {"Code": "A", "Name (English)": "B", "Type": "C", "Stock unit": "D", "Lead time (days)": "E", "Active (yes/no)": "F"},
                             "values": {"Type": {"Raw Mat.": "Raw material"}}, "constants": {}, "notes": []}
    status, r = _send(a, "/api/ai-import/table/read?entity=items&filename=export.xlsx", data)
    assert status == 200, r
    sent = fake_ai.requests[-1]["body"]["messages"][1]["content"]
    assert "row 3: A=Mat. No" in sent
    s = r["summary"]
    assert s["rows"] == 3 and s["error_count"] == 1
    assert s["errors"][0]["row"] == 6 and "furlongs" in " ".join(s["errors"][0]["problems"]).lower()   # the user's own row number
    hows = {(c["column"], c["from"], c["how"]) for c in r["changes"]}
    assert ("Type", "Raw Mat.", "ai") in hows and ("Type", "Packing", "rule") in hows and ("Stock unit", "Kgs", "unit") in hows
    assert ("Lead time (days)", "30 days", "number") in hows
    # The user drops the bad row's unit by mapping it to KG as a constant? No: fixes the mapping by adding a value translation.
    m = r["mapping"]
    m["values"]["Stock unit"] = {"furlongs": "KG"}
    state = {"entity": "items", "sheets": r["sheets"], "mapping": m}
    status, r2, _ = a.post("/api/ai-import/table/check", state)
    assert status == 200 and r2["summary"]["error_count"] == 0 and r2["summary"]["create"] == 3
    status, done, _ = a.post("/api/ai-import/table/commit", state)
    assert status == 200 and done["committed"]
    items = {i["code"]: i for i in a.get("/api/items")[1]["items"]}
    assert items["PM-NEW-02"]["type"] == "packaging" and items["RM-NEW-03"]["active"] is False


def test_bulk_stock_by_name_and_unit(co, fake_ai):
    a = co["admin"]
    sid = _site(a)
    data = _book([["Material", "Batch", "QC status", "Qty", "UOM", "Expiry"],
                  ["Paracetamol BP", "P-1", "Approved", 1500, "g", "09/2028"],
                  ["Maize starch", "M-1", "Quarantine", 20, "kg", "31/12/2027"],
                  ["Unobtainium", "U-1", "Released", 1, "kg", None]])
    fake_ai.extract_reply = {"sheet": "Sheet1", "header_row": 1,
                             "columns": {"Item name": "A", "Lot number": "B", "Status": "C", "Quantity": "D", "Unit": "E", "Expires on": "F"},
                             "values": {}, "constants": {}, "date_order": "DMY", "notes": []}
    status, r = _send(a, f"/api/ai-import/table/read?entity=stock&site_id={sid}&filename=stock.xlsx", data)
    assert status == 200, r
    pv = {p["row"]: p["values"] for p in r["preview"]}
    heads = [t["header"] for t in r["targets"]]
    row2 = dict(zip(heads, pv[2]))
    assert row2["Item code"] == "RM-PCM" and row2["Quantity"] == 1.5 and row2["Status"] == "Released" and row2["Expires on"] == "2028-09-30"
    assert dict(zip(heads, pv[3]))["Expires on"] == "2027-12-31"
    assert r["summary"]["error_count"] == 1 and r["summary"]["errors"][0]["row"] == 4
    # The user says which item “Unobtainium” is.
    m = r["mapping"]
    m["values"]["Item code"] = {"Unobtainium": "RM-MAIZE"}
    status, r2, _ = a.post("/api/ai-import/table/check", {"entity": "stock", "site_id": sid, "sheets": r["sheets"], "mapping": m})
    assert status == 200 and r2["summary"]["error_count"] == 0, r2["summary"]


def test_bulk_demand_months_across(co, fake_ai):
    a = co["admin"]
    sid = _site(a)
    items = a.get("/api/items")[1]["items"]
    fg = next(i for i in items if i["type"] == "finished")
    mk = a.get(f"/api/items/{fg['id']}")[1]
    mid = mk["markets"][0]["market_id"]
    market = next(m["code"] for m in a.get("/api/markets")[1]["items"] if m["id"] == mid)
    data = _book([["Product", "Market", "Jan-27", "Feb-27"], [fg["name_en"], market, 1000, "2,500"]])
    fake_ai.extract_reply = {"sheet": "Sheet1", "header_row": 1, "columns": {"Product name": "A", "Market": "B"},
                             "months_across": {"C": "2027-01", "D": "2027-02"}, "values": {}, "constants": {}, "notes": []}
    status, r = _send(a, f"/api/ai-import/table/read?entity=demand&site_id={sid}&filename=forecast.xlsx", data)
    assert status == 200, r
    assert len(r["preview"]) == 2 and r["summary"]["rows"] == 2, r["summary"]
    q = [p["values"][[t["header"] for t in r["targets"]].index("Quantity")] for p in r["preview"]]
    assert q == [1000, 2500]


def test_bulk_boms_flat_export(co, fake_ai):
    a = co["admin"]
    data = _book([["Parent", "Batch", "BUoM", "Component", "Comp. description", "Qty", "UoM"],
                  ["WIP-PCM-BLEND", 300, "KG", "RM-PCM", "Paracetamol", 250, "KG"],
                  [None, None, None, "RM-MAIZE", "Maize starch", 25, "KG"],
                  [None, None, None, None, "Magnesium stearate", 3000, "g"]])
    fake_ai.extract_reply = {"sheet": "Sheet1", "header_row": 1,
                             "columns": {"Product code": "A", "Batch size": "B", "Batch unit": "C", "Component code": "D",
                                         "Component name": "E", "Quantity": "F", "Unit": "G"}, "values": {}, "constants": {}, "notes": []}
    status, r = _send(a, "/api/ai-import/table/read?entity=boms&filename=bom-export.xlsx", data)
    assert status == 200, r
    s = r["summary"]
    assert s["products"] == 1 and s["rows"] == 3 and s["error_count"] == 0, s
    status, done, _ = a.post("/api/ai-import/table/commit", {"entity": "boms", "sheets": r["sheets"], "mapping": r["mapping"]})
    assert status == 200 and done["committed"]


def test_bulk_from_pdf_rows(co, fake_ai):
    a = co["admin"]
    from pypdf import PdfWriter
    fake_ai.extract_reply = {"rows": [{"Code": "TP-77", "Name (English)": "Tablet press 77", "Type": "Machine"}], "notes": []}
    w = PdfWriter()
    w.add_blank_page(200, 200)
    buf = io.BytesIO()
    w.write(buf)
    status, r = _send(a, f"/api/ai-import/table/read?entity=machines&site_id={_site(a)}&filename=list.pdf", buf.getvalue())
    assert status == 200, r
    assert r["summary"]["create"] == 1 and r["summary"]["error_count"] == 0 and not r["source"]["table"]
