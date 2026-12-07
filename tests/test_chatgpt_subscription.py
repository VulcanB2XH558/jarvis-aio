"""Offline regression tests. No network calls or real ChatGPT credentials."""
import json
import time
from unittest.mock import patch

import pytest

from jc import chatgpt_subscription as sub
from jc.llm_provider import ChatGPTSubscriptionProvider, create_provider


def event(kind, **payload):
    return ["data: " + json.dumps(dict(type=kind, **payload)), ""]


def test_provider_factory():
    assert isinstance(create_provider("chatgpt_subscription", "", "test"), ChatGPTSubscriptionProvider)


@pytest.mark.parametrize("key,url", [("api-key", None), ("", "https://example.org")])
def test_no_api_key_or_custom_url_fallback(key, url):
    with pytest.raises(sub.SubscriptionError):
        create_provider("chatgpt_subscription", key, "test", url)


def test_text_and_tool_roundtrip():
    tools = [{"type": "function", "function": {"name": "get_state",
              "parameters": {"type": "object", "properties": {"entity": {"type": "string"}}}}}]
    history = [
        {"role": "system", "content": "Use read-only tools."},
        {"role": "user", "content": "Is the lamp on?"},
        {"role": "assistant", "content": None, "tool_calls": [{"id": "call_1",
         "type": "function", "function": {"name": "get_state", "arguments": '{"entity":"light.lamp"}'}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "on"},
    ]
    request = sub.build_request("test", history, tools)
    assert request["input"][0]["role"] == "developer"
    assert request["input"][-1] == {"type": "function_call_output", "call_id": "call_1", "output": "on"}
    assert request["tools"][0]["type"] == "namespace"
    assert request["store"] is False and request["stream"] is True
    assert "temperature" not in request and "max_output_tokens" not in request
    output = {"output": [{"type": "function_call", "name": "get_state", "call_id": "call_2",
                          "namespace": sub.NAMESPACE, "arguments": '{"entity":"light.lamp"}'}]}
    assert sub.parse_result(output, tools)["tool_calls"] == [
        {"id": "call_2", "name": "get_state", "args": {"entity": "light.lamp"}}]


def test_stream_requires_terminal_completed():
    with pytest.raises(sub.SubscriptionError):
        sub.completed_response(event("response.output_text.delta", delta="partial"))
    completed = {"status": "completed", "output": []}
    assert sub.completed_response(event("response.completed", response=completed)) == completed


def test_stream_quota_failure():
    with pytest.raises(sub.SubscriptionError, match="allowance"):
        sub.completed_response(event("response.failed",
            response={"error": {"code": "subscription_sharing_usage_limit_exceeded"}}))


def test_reject_unknown_tool():
    with pytest.raises(sub.SubscriptionError):
        sub.parse_result({"output": [{"type": "function_call", "name": "not_allowed",
                                       "call_id": "call_3", "arguments": "{}"}]}, [])


def test_provider_chat_uses_subscription_transport():
    provider = ChatGPTSubscriptionProvider("", "test")
    result = {"status": "completed", "output": [{"type": "message", "content":
               [{"type": "output_text", "text": "Hello"}]}]}
    with patch.object(provider._session, "respond", return_value=result) as respond:
        answer = provider.chat([{"role": "user", "content": "hello"}], max_tokens=16, temperature=0.2)
    assert answer["text"] == "Hello"
    assert respond.call_args.args[0] == {
        "model": "test", "input": [{"role": "user", "content": "hello"}],
        "store": False, "stream": True}


def test_callback_state_and_client():
    with pytest.raises(sub.SubscriptionError):
        sub._callback("state=bad&code=test&client_id=client", "good", None)
    assert sub._callback("state=good&code=test&client_id=client", "good", None) == ("client", "test")
    with pytest.raises(sub.SubscriptionError):
        sub._callback("state=good&code=test&client_id=other", "good", {"client_id": "client"})


def test_session_host_binding_permissions_and_token(tmp_path):
    session = sub.Session(tmp_path)
    assert not session.configured()
    host = sub.host_id(tmp_path)
    record = {"issuer": sub.ISSUER, "host_id": host, "client_id": "client",
              "scopes": list(sub.REQUIRED), "access_token": "fake-token",
              "refresh_token": "fake-refresh", "expires_at": time.time() + 900}
    sub._private_write(session.path, record)
    assert session.configured()
    assert session.token() == "fake-token"
    session.path.chmod(0o644)
    assert not session.configured()
    sub._private_write(session.path, dict(record, host_id="different-host"))
    assert not session.configured()
    with pytest.raises(sub.SubscriptionError):
        session.token()
