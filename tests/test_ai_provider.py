"""The real provider path, without a real provider.

Production talks to an OpenAI-compatible Chat Completions API (Gemini, Groq,
OpenAI) through the SDK's OpenAIChatCompletionsModel. The other AI tests use a
scripted model and skip that layer; this one runs a tiny local HTTP server that
answers like such an API, so the settings -> client -> HTTP -> tool call ->
answer path is tested exactly as it will run, minus the network.
"""

import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from pydantic import SecretStr

from app.core.config import get_settings
from app.modules.ai import provider
from tests.conftest import TEST_PASSWORD


class FakeChatAPI(BaseHTTPRequestHandler):
    requests: list[dict] = []

    def do_POST(self):  # noqa: N802 (http.server's naming)
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeChatAPI.requests.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body})
        if len(FakeChatAPI.requests) == 1:  # first turn: call a tool
            message = {
                "role": "assistant",
                "content": None,
                "tool_calls": [
                    {
                        "id": "call_1",
                        "type": "function",
                        "function": {"name": "list_my_recent_orders", "arguments": "{}"},
                    }
                ],
            }
            finish = "tool_calls"
        else:  # second turn: answer
            message, finish = {"role": "assistant", "content": "You have no orders yet."}, "stop"
        reply = {
            "id": "chatcmpl-1",
            "object": "chat.completion",
            "created": 0,
            "model": body["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": finish}],
            "usage": {"prompt_tokens": 50, "completion_tokens": 10, "total_tokens": 60},
        }
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def fake_api(monkeypatch):
    FakeChatAPI.requests = []
    server = HTTPServer(("127.0.0.1", 0), FakeChatAPI)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    s = get_settings()
    monkeypatch.setattr(s, "ai_api_key", SecretStr("test-key-not-real"))
    monkeypatch.setattr(s, "ai_base_url", f"http://127.0.0.1:{server.server_port}/v1beta/openai/")
    monkeypatch.setattr(s, "ai_model", "fake-flash")
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    provider._model.cache_clear()
    yield server
    server.shutdown()
    provider._model.cache_clear()


def test_an_openai_compatible_provider_end_to_end(client, customer, fake_api):
    h = {
        "Authorization": "Bearer "
        + client.post("/api/v1/auth/login", data={"username": customer.email, "password": TEST_PASSWORD}).json()[
            "access_token"
        ]
    }
    status = client.get("/api/v1/ai/status", headers=h).json()
    assert status == {**status, "configured": True, "provider": "127.0.0.1", "model": "fake-flash"}

    r = client.post("/api/v1/ai/chat", json={"message": "where is my order?"}, headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["answer"] == "You have no orders yet."
    assert [a["tool"] for a in r.json()["actions"]] == ["list_my_recent_orders"]

    first, second = FakeChatAPI.requests
    # The base URL's path is kept (Gemini's lives under /v1beta/openai/) and the key is sent as a bearer token.
    assert first["path"] == "/v1beta/openai/chat/completions"
    assert first["auth"] == "Bearer test-key-not-real"
    assert first["body"]["model"] == "fake-flash"
    assert {t["function"]["name"] for t in first["body"]["tools"]} == {
        "list_my_recent_orders",
        "get_order_details",
        "diagnose_order",
        "create_support_ticket",
        "request_cancellation",
        "request_refund",
    }
    assert first["body"]["temperature"] == 0.2
    # The tool's real output went back to the provider on the next turn.
    tool_msg = next(m for m in second["body"]["messages"] if m["role"] == "tool")
    assert json.loads(tool_msg["content"]) == {"data": []}


def test_the_sdk_is_loaded_only_when_an_ai_request_needs_it():
    """The Agents SDK and the OpenAI client add ~60 MB to a process. The worker
    and notifier never need them, and the API only once someone uses the
    assistant. On Render's 512 MB instance, three processes share the memory:
    this keeps a new import from silently pushing the site over the limit."""
    import subprocess
    import sys

    for module in ("app.worker", "app.notifier", "app.main"):
        code = f"import sys, {module}; print(any(m in sys.modules for m in ('agents', 'openai')))"
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
        assert out.stdout.strip() == "False", f"{module} imports the Agents SDK at startup"
