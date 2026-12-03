"""A model retired by the provider gives an error that says so and names AI_MODEL."""
import dataclasses
import http.server
import json
import threading

import pytest

from app.api import ApiError
from app.assistant import client
from app.config import Settings


def test_default_model_is_not_on_the_retirement_list(monkeypatch):
    monkeypatch.delenv("AI_MODEL", raising=False)
    assert Settings().ai_model == "qwen3.7-plus"


def test_retired_model_error_names_the_setting(monkeypatch):
    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers["Content-Length"]))
            raw = json.dumps({"error": {"message": "The model qwen-plus has been decommissioned.", "code": "InvalidParameter"}}).encode()
            self.send_response(400)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    monkeypatch.setattr(client, "settings", dataclasses.replace(
        client.settings, ai_api_key="k", ai_base_url=f"http://127.0.0.1:{srv.server_address[1]}/v1", ai_model="qwen-plus"))
    with pytest.raises(ApiError) as e:
        client.chat([{"role": "user", "content": "hi"}])
    assert e.value.code == "ai_model" and "retired" in e.value.message and "AI_MODEL" in e.value.message
    srv.shutdown()
