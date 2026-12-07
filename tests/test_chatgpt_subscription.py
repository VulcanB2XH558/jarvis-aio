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


def test_provider_chat_uses_subscription_transport(tmp_path):
    provider = ChatGPTSubscriptionProvider("", "test")
    result = {"status": "completed", "output": [{"type": "message", "content":
               [{"type": "output_text", "text": "Hello"}]}]}
    from jc import subscription_policy as policy, jarvis_config
    provider._session = sub.Session(tmp_path)
    with policy.interactive(), patch.object(jarvis_config, "get_all", return_value={}), patch.object(provider._session, "respond", return_value=result) as respond:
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



def _saved_session(tmp_path, *, expires_in=900):
    session = sub.Session(tmp_path)
    host = sub.host_id(tmp_path)
    record = {"issuer": sub.ISSUER, "host_id": host, "client_id": "client",
              "subject": "account", "email": "example@example.invalid",
              "scopes": list(sub.REQUIRED), "access_token": "fake-token",
              "refresh_token": "fake-refresh", "id_token": "fake-identity",
              "expires_at": time.time() + expires_in}
    sub._private_write(session.path, record)
    return session


def test_refresh_rotates_both_credentials_and_reuses_registration(tmp_path):
    session = _saved_session(tmp_path, expires_in=-60)
    replacement = {"token_type": "Bearer", "access_token": "new-token",
                   "refresh_token": "new-refresh", "expires_in": 3600,
                   "scope": " ".join(sub.REQUIRED)}
    with patch.object(sub, "_client"), patch.object(sub, "_request", return_value=replacement) as request:
        assert session.token() == "new-token"
        assert session.token() == "new-token"
        request.assert_called_once()
        assert request.call_args.args[1:3] == ("POST", sub.TOKEN)
        assert request.call_args.kwargs["data"] == {
            "grant_type": "refresh_token", "client_id": "client",
            "refresh_token": "fake-refresh", "resource": sub.RESOURCE}
    record = sub._private_read(session.path)
    assert record["refresh_token"] == "new-refresh"
    assert record["subject"] == "account"


def test_missing_replacement_refresh_token_fails_closed(tmp_path):
    session = _saved_session(tmp_path, expires_in=-60)
    replacement = {"token_type": "Bearer", "access_token": "new-token",
                   "expires_in": 3600, "scope": " ".join(sub.REQUIRED)}
    with patch.object(sub, "_client"), patch.object(sub, "_request", return_value=replacement):
        with pytest.raises(sub.SubscriptionError):
            session.token()
    assert sub._private_read(session.path)["access_token"] == "fake-token"


def test_models_preserves_visible_account_catalog_order(tmp_path):
    session = _saved_session(tmp_path)
    payload = {"models": [{"slug": "model-z", "visibility": "list"},
                          {"slug": "hidden", "visibility": "hidden"},
                          {"slug": "model-a", "visibility": "list"}]}
    with patch.object(sub, "_client"), patch.object(sub, "_request", return_value=payload) as request:
        assert session.models() == ["model-z", "model-a"]
        assert request.call_args.args[1:3] == ("GET", sub.RESOURCE + "/models")
        assert request.call_args.kwargs["headers"] == {"Authorization": "Bearer fake-token"}


@pytest.mark.parametrize("remote_ok", [True, False])
def test_signout_clears_all_tokens_and_retains_registration(tmp_path, remote_ok):
    session = _saved_session(tmp_path)
    with patch.object(sub, "_client") as client, patch.object(
            sub, "_request", return_value={"revocation_endpoint": sub.ISSUER + "/revoke"}):
        client.return_value.__enter__.return_value.post.return_value.status_code = 200 if remote_ok else 503
        if remote_ok:
            session.sign_out()
        else:
            with pytest.raises(sub.SubscriptionError, match="Signed out locally"):
                session.sign_out()
    record = sub._private_read(session.path)
    assert record["signed_out"] is True
    assert record["client_id"] == "client" and record["subject"] == "account"
    assert not {"access_token", "refresh_token", "id_token"}.intersection(record)
    assert not session.configured()
    with pytest.raises(sub.SubscriptionError):
        session.token()



def test_live_smoke_uses_fixed_prompt_and_no_tools(tmp_path):
    session = _saved_session(tmp_path)
    completed = {"status": "completed", "output": [{"type": "message", "content":
                 [{"type": "output_text", "text": "JARVIS_OK"}]}]}
    with patch.object(session, "models", return_value=["eligible"]), patch.object(
            session, "respond", return_value=completed) as respond:
        result = session.smoke_test()
        assert result["ok"] and result["model"] == "eligible"
        assert result["latency_ms"] >= 0
        assert respond.call_args.args[0] == {
            "model": "eligible", "input": [{"role": "user", "content": "Reply with exactly JARVIS_OK"}],
            "store": False, "stream": True}
        with pytest.raises(sub.SubscriptionError):
            session.smoke_test("unavailable")
        respond.assert_called_once()


def test_live_smoke_requires_expected_output(tmp_path):
    session = _saved_session(tmp_path)
    completed = {"status": "completed", "output": [{"type": "message", "content":
                 [{"type": "output_text", "text": "Not the expected answer"}]}]}
    with patch.object(session, "models", return_value=["eligible"]), patch.object(
            session, "respond", return_value=completed):
        with pytest.raises(sub.SubscriptionError, match="expected text"):
            session.smoke_test()



def test_rejected_access_invalidates_only_matching_token(tmp_path):
    session = _saved_session(tmp_path)
    session.invalidate_access("different-token")
    assert sub._private_read(session.path)["expires_at"] > time.time()
    session.invalidate_access("fake-token")
    assert sub._private_read(session.path)["expires_at"] == 0
