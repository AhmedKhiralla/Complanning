"""Minimal client for an OpenAI-compatible chat-completions API (Qwen on Model Studio by default)."""
from __future__ import annotations

import json
import re
import urllib.error
import urllib.request

from ..api import ApiError
from ..config import settings


def chat(messages: list[dict], tools: list[dict] | None = None, max_tokens: int = 1200, model: str | None = None,
         timeout: int | None = None) -> dict:
    """One completion. Returns {"message": {...}, "usage": {...}}. Raises ApiError with a readable message."""
    if not settings.ai_api_key:
        raise ApiError(503, "ai_not_configured", "The assistant is not set up on this server yet (AI_API_KEY is missing).")
    body = {"model": model or settings.ai_model, "messages": messages, "temperature": 0.1 if model else 0.2, "max_tokens": max_tokens}
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    req = urllib.request.Request(settings.ai_base_url + "/chat/completions", data=json.dumps(body).encode(), method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", f"Bearer {settings.ai_api_key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout or settings.ai_timeout_s) as resp:
            data = json.loads(resp.read())
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            err = json.loads(e.read() or b"{}")
            detail = (err.get("error") or {}).get("message") or err.get("message") or ""
        except Exception:
            pass
        if e.code in (401, 403):
            raise ApiError(502, "ai_auth", "The AI service refused the key. Check AI_API_KEY, and that AI_BASE_URL is the "
                                           "address of the region or workspace where the key was created." + (f" ({detail})" if detail else ""))
        low = detail.lower()
        if "model" in low and any(w in low for w in ("decommission", "deprecat", "retired", "no longer", "discontinued")):
            raise ApiError(502, "ai_model", f"The AI service has retired the model {model or settings.ai_model}. Set AI_MODEL to a "
                                            f"current model (for example qwen3.7-plus) and redeploy. ({detail[:200]})")
        if e.code == 404:
            raise ApiError(502, "ai_model", f"The AI service does not know the model or address. Check AI_MODEL / AI_VISION_MODEL "
                                            f"({model or settings.ai_model}) and AI_BASE_URL ({settings.ai_base_url}). An administrator can "
                                            f"use Company settings → Features → Test connection to see the models this key can use."
                                            + (f" ({detail})" if detail else ""))
        if e.code == 429:
            raise ApiError(429, "ai_busy", "The AI service is busy or the account's quota is used up. Try again shortly.")
        raise ApiError(502, "ai_error", "The AI service returned an error." + (f" ({detail[:200]})" if detail else ""))
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ApiError(504, "ai_unreachable", "The AI service could not be reached. Try again; if it repeats, check AI_BASE_URL.")
    try:
        msg = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise ApiError(502, "ai_error", "The AI service returned an answer in an unexpected format.")
    return {"message": msg, "usage": data.get("usage") or {}}


def list_models() -> list[str]:
    """Model IDs the service offers to this key (OpenAI-compatible GET /models), or [] when it cannot say."""
    if not settings.ai_api_key:
        return []
    req = urllib.request.Request(settings.ai_base_url + "/models", method="GET")
    req.add_header("Authorization", f"Bearer {settings.ai_api_key}")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            data = json.loads(resp.read())
        return sorted({m.get("id") for m in data.get("data") or [] if isinstance(m, dict) and m.get("id")})
    except Exception:
        return []


def extract_json(instructions: str, text: str | None, images: list[str], max_tokens: int = 6000) -> tuple[dict, dict]:
    """Ask the model for one JSON object read from a document (text, or page images as data URLs).
    Returns (object, usage). Scanned pages and photos go to the vision model."""
    marker = "COMPLANNING_EXTRACT"
    if images:
        content = [{"type": "text", "text": f"{marker}\n{instructions}"}] + \
                  [{"type": "image_url", "image_url": {"url": u}} for u in images]
        messages = [{"role": "user", "content": content}]
        model = settings.ai_vision_model
    else:
        messages = [{"role": "system", "content": f"{marker}\n{instructions}"},
                    {"role": "user", "content": "DOCUMENT:\n" + (text or "")}]
        model = settings.ai_model
    res = chat(messages, max_tokens=max_tokens, model=model, timeout=max(settings.ai_timeout_s, 120))
    raw = (res["message"].get("content") or "")
    if isinstance(raw, list):
        raw = "".join(p.get("text", "") for p in raw if isinstance(p, dict))
    raw = raw.strip()
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        obj = json.loads(m.group(0) if m else raw)
    except Exception:
        raise ApiError(502, "ai_unreadable", "The AI could not turn this document into a list. Try a clearer file, or a "
                                             "spreadsheet of the same data.")
    if not isinstance(obj, dict):
        raise ApiError(502, "ai_unreadable", "The AI answer was not in the expected form. Try again.")
    return obj, {**res["usage"], "model": model}
