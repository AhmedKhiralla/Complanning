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
    assert body["model"] == "qwen3-vl-plus"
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
