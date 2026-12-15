import io, json, urllib.error, urllib.request
import pytest
from cdlite.llm import ChatClient, LLMError

def canned(text="hello from fake", tool_calls=None):
    message = {"content": text}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"choices": [{"message": message}]}

def test_complete_text_with_fake_transport():
    seen = {}
    def transport(url, headers, body):
        seen.update(url=url, headers=headers, body=body); return canned("hi there")
    result = ChatClient("http://127.0.0.1:8080/v1/", "m1", transport=transport).complete([{"role": "user", "content": "hello"}])
    assert result.text == "hi there" and result.tool_calls == []
    assert seen["url"] == "http://127.0.0.1:8080/v1/chat/completions"
    assert "Authorization" not in seen["headers"] and seen["body"]["model"] == "m1" and "tools" not in seen["body"]

def test_complete_tool_call_arguments_parsed():
    def transport(url, headers, body):
        assert body["tools"]
        return canned("", [{"id": "call_1", "type": "function", "function": {"name": "run_command", "arguments": json.dumps({"command": "echo hi"})}}])
    result = ChatClient("http://x/v1", "m", api_key="secret-test", transport=transport).complete([{"role": "user", "content": "run it"}], tools=[{"type": "function", "function": {"name": "run_command"}}])
    assert result.tool_calls == [{"id": "call_1", "name": "run_command", "arguments": {"command": "echo hi"}}]

def test_authorization_header_only_with_key():
    captured = {}
    def transport(url, headers, body):
        captured.update(headers); return canned("ok")
    ChatClient("http://x/v1", "m", api_key="secret-test", transport=transport).complete([])
    assert captured["Authorization"] == "Bearer secret-test"
    captured.clear(); ChatClient("http://x/v1", "m", transport=transport).complete([])
    assert "Authorization" not in captured

def test_http_error_raises_llm_error_without_key():
    def transport(url, headers, body):
        raise urllib.error.HTTPError(url, 500, "boom", {}, io.BytesIO(b"server exploded"))
    with pytest.raises(LLMError) as excinfo:
        ChatClient("http://x/v1", "m", api_key="secret-test", transport=transport).complete([])
    assert "secret-test" not in str(excinfo.value) and excinfo.value.status == 500

def test_default_transport_uses_urllib(monkeypatch):
    seen = {}
    class FakeResponse:
        def __enter__(self): return self
        def __exit__(self, *exc): return False
        def read(self): return json.dumps(canned("via urllib")).encode()
    def fake_urlopen(request, timeout=None):
        seen.update(url=request.full_url, timeout=timeout, body=json.loads(request.data.decode())); return FakeResponse()
    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    result = ChatClient("http://x/v1", "m", timeout_s=7).complete([{"role": "user", "content": "hi"}])
    assert result.text == "via urllib" and seen["url"].endswith("/chat/completions")
    assert seen["timeout"] == 7 and seen["body"]["temperature"] == 0.7
