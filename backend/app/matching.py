"""Matching text read from documents to master data: items by code or name, units by code, name or common spelling."""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

UNIT_ALIASES = {
    "kg": "KG", "kgs": "KG", "kilo": "KG", "kilos": "KG", "kilogram": "KG", "kilograms": "KG", "كجم": "KG", "كيلو": "KG",
    "g": "G", "gm": "G", "gms": "G", "gr": "G", "grm": "G", "gram": "G", "grams": "G", "جم": "G", "جرام": "G",
    "mg": "MG", "milligram": "MG", "milligrams": "MG", "مجم": "MG",
    "t": "T", "ton": "T", "tons": "T", "tonne": "T", "tonnes": "T", "mt": "T", "طن": "T",
    "l": "L", "lt": "L", "ltr": "L", "liter": "L", "litre": "L", "liters": "L", "litres": "L", "لتر": "L",
    "ml": "ML", "millilitre": "ML", "milliliter": "ML", "مل": "ML", "cc": "ML",
    "ea": "EA", "each": "EA", "pc": "EA", "pcs": "EA", "piece": "EA", "pieces": "EA", "no": "EA", "nos": "EA", "unit": "EA",
    "units": "EA", "u": "EA", "قطعة": "EA", "عدد": "EA",
    "tab": "TAB", "tabs": "TAB", "tablet": "TAB", "tablets": "TAB", "قرص": "TAB",
    "cap": "CAP", "caps": "CAP", "capsule": "CAP", "capsules": "CAP", "كبسولة": "CAP",
    "blister": "BLS", "blisters": "BLS", "bls": "BLS", "شريط": "BLS",
    "bottle": "BTL", "bottles": "BTL", "btl": "BTL", "زجاجة": "BTL",
    "carton": "CTN", "cartons": "CTN", "ctn": "CTN", "box": "CTN", "boxes": "CTN", "علبة": "CTN",
    "shipper": "BOX", "case": "BOX", "cases": "BOX", "كرتونة": "BOX",
    "roll": "ROLL", "rolls": "ROLL", "رول": "ROLL",
    "vial": "VIAL", "vials": "VIAL", "amp": "AMP", "ampoule": "AMP", "ampoules": "AMP",
    "h": "H", "hr": "H", "hrs": "H", "hour": "H", "hours": "H",
}

# Words that describe grade or form rather than the material itself.
NOISE = {"bp", "usp", "ph", "eur", "ep", "jp", "nf", "grade", "powder", "pure", "api", "b.p", "u.s.p", "the", "of", "and", "for", "&"}


def norm(s: str | None) -> str:
    s = unicodedata.normalize("NFKC", s or "").lower()
    s = re.sub(r"[ً-ٟ]", "", s)                       # Arabic diacritics
    s = re.sub(r"[^\w%.؀-ۿ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def code_key(s: str | None) -> str:
    return re.sub(r"[\s_\-./]+", "", (s or "").upper())


def _words(s: str) -> set[str]:
    return {w.strip(".") .replace(".", "") if not re.fullmatch(r"[\d.]+", w) else w for w in norm(s).split()} - NOISE - {"bp", "usp", "eur", "nf", ""}


def similarity(a: str, b: str) -> float:
    na, nb = norm(a), norm(b)
    if not na or not nb:
        return 0.0
    if na == nb:
        return 1.0
    same_numbers = re.findall(r"\d+(?:\.\d+)?", na) == re.findall(r"\d+(?:\.\d+)?", nb)
    if same_numbers and re.sub(r"[\s\-_.]", "", na) == re.sub(r"[\s\-_.]", "", nb):
        return 0.99                                      # only spaces or hyphens differ ("K-30" / "K30")
    wa, wb = _words(a), _words(b)
    jac = len(wa & wb) / len(wa | wb) if wa and wb else 0.0
    if wa and wb and wa == wb:
        jac = 0.98                                       # same words apart from grade or form ("Maize starch BP" / "Maize starch")
    elif wa and wb and (wa <= wb or wb <= wa):
        small, big = sorted((wa, wb), key=len)
        jac = max(jac, 0.6 + 0.35 * len(small) / len(big))
    score = max(SequenceMatcher(None, na, nb).ratio(), jac)
    # Different numbers mean a different strength or grade (2.5 mg / 25 mg, PH101 / PH102): never better than "similar".
    if not same_numbers:
        score = min(score, 0.9)
    return score


class ItemIndex:
    def __init__(self, items: list[dict]):
        self.items = items
        self.by_code = {code_key(i["code"]): i for i in items}
        # The customer's own codes find items too, when exactly one item has the code and it is not someone's internal code.
        cust: dict[str, list[dict]] = {}
        for i in items:
            if i.get("customer_code"):
                cust.setdefault(code_key(i["customer_code"]), []).append(i)
        for k, v in cust.items():
            if len(v) == 1 and k not in self.by_code:
                self.by_code[k] = v[0]

    def match(self, name: str | None, code: str | None, types: tuple[str, ...] | None = None) -> dict:
        """{"item": item | None, "how": "code" | "name" | "fuzzy" | None, "score": float, "candidates": [items]}."""
        pool = [i for i in self.items if not types or i["type"] in types]
        if code:
            hit = self.by_code.get(code_key(code))
            if hit and (not types or hit["type"] in types):
                return {"item": hit, "how": "code", "score": 1.0, "candidates": []}
        scored = []
        if name:
            for i in pool:
                s = max(similarity(name, i["name_en"]), similarity(name, i.get("name_ar") or ""),
                        similarity(name, i["code"]) * 0.95)
                if s >= 0.45:
                    scored.append((s, i))
        scored.sort(key=lambda x: -x[0])
        cands = [dict(i, score=round(s, 2)) for s, i in scored[:5]]
        if scored and scored[0][0] >= 0.97:
            return {"item": scored[0][1], "how": "name", "score": round(scored[0][0], 2), "candidates": cands[1:]}
        if scored and scored[0][0] >= 0.8 and (len(scored) == 1 or scored[0][0] - scored[1][0] >= 0.08):
            return {"item": scored[0][1], "how": "fuzzy", "score": round(scored[0][0], 2), "candidates": cands}
        return {"item": None, "how": None, "score": round(scored[0][0], 2) if scored else 0.0, "candidates": cands}


class UnitIndex:
    def __init__(self, uoms: list[dict]):
        self.uoms = uoms
        self.by_key = {}
        for u in uoms:
            for k in (u["code"], u["name_en"], u.get("name_ar")):
                if k:
                    self.by_key.setdefault(norm(k), u)
        self.by_code = {u["code"].upper(): u for u in uoms}

    def match(self, text: str | None) -> dict | None:
        if not text:
            return None
        k = norm(text).rstrip(".")
        if k in self.by_key:
            return self.by_key[k]
        alias = UNIT_ALIASES.get(k) or UNIT_ALIASES.get(k.replace(" ", ""))
        if alias and alias in self.by_code:
            return self.by_code[alias]
        return self.by_code.get(text.strip().upper())
