"""Offline pairing tests: no live credentials, device access, or network."""
import asyncio
import hashlib
import json
import time
from unittest.mock import MagicMock, patch

import pytest

from jc import chatgpt_subscription as sub, subscription_pairing as pair


def candidate(p):
    return {"host_id": p.host, "issuer": sub.ISSUER, "subject": "subject",
            "client_id": "issued-client", "access_token": "fake-access",
            "refresh_token": "fake-refresh", "id_token": "fake-id",
            "scopes": list(sub.REQUIRED), "expires_at": time.time() + 3600}


def test_pairing_claim_expiry_and_replay(tmp_path):
    session = sub.Session(tmp_path)
    p, code = pair.begin(session)
    assert p.digest == hashlib.sha256(code.encode()).hexdigest()
    assert code not in repr(p)
    with pytest.raises(sub.SubscriptionError):
        p.prepare("bad")
    with pytest.raises(sub.SubscriptionError):
        p.consume(code)
    details = p.prepare(code)
    assert details["host"] == p.host and details["nonce"] == p.nonce
    with pytest.raises(sub.SubscriptionError):
        p.prepare(code)
    p.consume(code)
    with pytest.raises(sub.SubscriptionError):
        p.consume(code)
    p2, code2 = pair.begin(session)
    p2.expires = time.monotonic() - 1
    with pytest.raises(sub.SubscriptionError):
        p2.prepare(code2)


def test_pairing_never_returns_old_tokens_and_rejects_concurrent_change(tmp_path):
    session = sub.Session(tmp_path)
    first, _ = pair.begin(session)
    old = candidate(first)
    sub._private_write(session.path, old)
    p, code = pair.begin(session)
    details = p.prepare(code)
    assert set(details["previous"]) == {"host_id", "issuer", "client_id", "subject"}
    assert "fake-access" not in json.dumps(details)
    p.consume(code)
    rotated = dict(old, refresh_token="rotated-by-runtime")
    sub._private_write(session.path, rotated)
    with patch.object(sub, "_client") as client, pytest.raises(sub.SubscriptionError, match="Session changed"):
        pair.install(session, p, candidate(p))
    client.assert_not_called()
    assert sub._private_read(session.path) == rotated


def test_wrong_host_or_account_cannot_replace(tmp_path):
    session = sub.Session(tmp_path)
    initial, _ = pair.begin(session)
    sub._private_write(session.path, candidate(initial))
    p, code = pair.begin(session)
    p.prepare(code)
    p.consume(code)
    for change in ({"host_id": "wrong"}, {"subject": "different"}, {"scopes": []}):
        with patch.object(sub, "_client") as client, pytest.raises(sub.SubscriptionError):
            pair.install(session, p, dict(candidate(p), **change))
        client.assert_not_called()


def test_successful_pairing_verifies_identity_and_fixed_prompt(tmp_path):
    from jc import jarvis_config
    session = sub.Session(tmp_path)
    p, code = pair.begin(session)
    p.prepare(code)
    p.consume(code)
    client = MagicMock()
    client.__enter__.return_value = client
    response = client.stream.return_value.__enter__.return_value
    response.status_code = 200
    response.iter_lines.return_value = [
        'data: {"type":"response.completed","response":{"status":"completed","output":[{"type":"message","content":[{"type":"output_text","text":"JARVIS_OK"}]}]}}', ""]
    record = candidate(p)
    with patch.object(sub, "_client", return_value=client), \
         patch.object(sub, "_identity", return_value={"sub":"subject", "email":"fake@example.test"}) as identity, \
         patch.object(sub, "_request", return_value={"models":[{"slug":"gpt-6-luna","visibility":"list"}]}), \
         patch.object(jarvis_config, "get_all", return_value={}):
        result = pair.install(session, p, record)
    assert result["connected"] and result["tested_model"] == "gpt-6-luna"
    assert identity.call_args.args[-1] == p.nonce
    request = client.stream.call_args.kwargs['json']
    assert request['input'] == [{'role': 'user', 'content': 'Reply with exactly JARVIS_OK'}]
    assert request['store'] is False and 'tools' not in request
    assert session.configured()
    assert sub._private_read(session.path)["refresh_token"] == "fake-refresh"
    assert "fake-refresh" not in json.dumps(pair.account_status(session))
    from jc import subscription_policy as policy
    assert policy.status(tmp_path / "budget.json", {})["used"] == 1


def test_cancelled_pairing_never_writes(tmp_path):
    session = sub.Session(tmp_path)
    p, code = pair.begin(session)
    p.prepare(code)
    p.consume(code)
    p.cancelled = True
    with patch.object(sub, "_client") as client, pytest.raises(sub.SubscriptionError, match="cancelled"):
        pair.install(session, p, candidate(p))
    client.assert_not_called()
    assert not session.path.exists()
