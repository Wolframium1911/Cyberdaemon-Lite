"""OpenAI-compatible chat client spoken to with urllib only."""
from __future__ import annotations
import json
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable

class LLMError(RuntimeError):
    """An LLM request failed. Messages never contain the API key."""
    def __init__(self, message: str, status: int | None = None, kind: str | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.kind = kind

@dataclass
class ChatResult:
    """Parsed result of one chat completion."""
    text: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)

Transport = Callable[[str, dict[str, str], dict[str, Any]], dict[str, Any]]

class ChatClient:
    """Minimal client for ``{base_url}/chat/completions``."""
    def __init__(self, base_url: str, model: str, api_key: str | None = None, timeout_s: float = 60, temperature: float = 0.7, transport: Transport | None = None) -> None:
        self.base_url = str(base_url).rstrip("/")
        self.model, self.api_key, self.timeout_s = model, api_key or None, timeout_s
        self.temperature, self.transport = temperature, transport

    def complete(self, messages: list[dict[str, Any]], tools: list[dict[str, Any]] | None = None) -> ChatResult:
        """Post a chat completion and parse text and tool calls."""
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        body: dict[str, Any] = {"model": self.model, "messages": messages, "temperature": self.temperature}
        if tools:
            body["tools"] = tools
        try:
            raw = self.transport(url, headers, body) if self.transport is not None else self._post(url, headers, body)
        except LLMError:
            raise
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                if "model" in _excerpt(exc).lower():
                    raise LLMError(f"The server has no model named '{self.model}'. Check llm.model in your config.", status=404, kind="not_found") from exc
                raise LLMError(f"The server returned 404 for {self.base_url}. Check llm.base_url (it usually ends in /v1).", status=404) from exc
            raise LLMError(f"The model server returned an error (status {exc.code}): {_excerpt(exc)}", status=exc.code, kind="server_error") from exc
        except urllib.error.URLError as exc:
            if _is_timeout(exc.reason):
                raise LLMError(f"The model took longer than timeout_s={_format_secs(self.timeout_s)} seconds.", kind="timeout") from exc
            raise LLMError(f"LLM request failed: {exc.reason}", kind="connection") from exc
        except TimeoutError as exc:
            raise LLMError(f"The model took longer than timeout_s={_format_secs(self.timeout_s)} seconds.", kind="timeout") from exc
        except OSError as exc:
            if _is_timeout(exc):
                raise LLMError(f"The model took longer than timeout_s={_format_secs(self.timeout_s)} seconds.", kind="timeout") from exc
            raise LLMError(f"LLM request failed: {exc}", kind="connection") from exc
        except json.JSONDecodeError as exc:
            raise LLMError("model returned invalid JSON", kind="invalid_json") from exc
        if not isinstance(raw, dict):
            raise LLMError("The model server sent an unexpected reply (not a JSON object).", kind="not_object")
        return _parse_result(raw)

    def _post(self, url: str, headers: dict[str, str], body: dict[str, Any]) -> dict[str, Any]:
        request = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"), headers=headers, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_s) as response:
                parsed = json.loads(response.read().decode("utf-8", errors="replace"))
        except json.JSONDecodeError as exc:
            raise LLMError("model returned invalid JSON", kind="invalid_json") from exc
        if not isinstance(parsed, dict):
            raise LLMError("The model server sent an unexpected reply (not a JSON object).", kind="not_object")
        return parsed

def _format_secs(value: Any) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return str(value)
    return str(int(number)) if number.is_integer() else ("%g" % number)

def _is_timeout(value: Any) -> bool:
    if isinstance(value, TimeoutError):
        return True
    text = str(value or "").lower()
    return "timed out" in text or "timeout" in text or "time out" in text

def _excerpt(exc: urllib.error.HTTPError) -> str:
    try: body = exc.read()
    except Exception: return ""
    return body.decode("utf-8", errors="replace")[:200] if isinstance(body, bytes) else str(body)[:200]

def _parse_arguments(value: Any) -> dict[str, Any]:
    if isinstance(value, dict):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = json.loads(value)
        except json.JSONDecodeError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}

def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(item["text"] if isinstance(item, dict) and isinstance(item.get("text"), str) else item if isinstance(item, str) else "" for item in content)
    return ""

def _parse_result(raw: dict[str, Any]) -> ChatResult:
    choices = raw.get("choices") or []
    if not choices or not isinstance(choices[0], dict) or not isinstance(choices[0].get("message") or {}, dict):
        return ChatResult("", [], raw)
    message = choices[0].get("message") or {}
    tool_calls = []
    for call in message.get("tool_calls") or []:
        if not isinstance(call, dict):
            continue
        function = call.get("function") if isinstance(call.get("function"), dict) else {}
        tool_calls.append({"id": str(call.get("id") or ""), "name": str(function.get("name") or call.get("name") or ""), "arguments": _parse_arguments(function.get("arguments", call.get("arguments", {})))})
    return ChatResult(_content_text(message.get("content")), tool_calls, raw)
