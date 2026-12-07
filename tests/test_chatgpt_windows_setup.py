"""Cross-platform offline tests for the Windows sign-in transfer helper."""
import hashlib
import importlib.util
import json
from pathlib import Path
from unittest.mock import patch

import pytest

path = Path(__file__).resolve().parents[1] / "scripts" / "chatgpt_windows_setup.py"
spec = importlib.util.spec_from_file_location("win_setup", path)
win = importlib.util.module_from_spec(spec)
spec.loader.exec_module(win)


def test_windows_setup_transfers_only_over_ssh(capsys):
    host = {"id": "urn:uuid:123"}
    old = {"host_id": host["id"], "refresh_token": "old-secret"}
    record = {"host_id": host["id"], "refresh_token": "new-secret", "access_token": "access-secret"}
    host_bytes, old_bytes = json.dumps(host).encode(), json.dumps(old).encode()
    with patch.object(win, "ssh", side_effect=[host_bytes, old_bytes, b""]) as ssh, \
         patch.object(win.sub, "authorize", return_value=record) as auth:
        win.setup("root@homeassistant.local", 22)
    auth.assert_called_once_with(host["id"], old)
    transfer = ssh.call_args_list[-1].args
    assert hashlib.sha256(host_bytes).hexdigest() in transfer[2]
    assert hashlib.sha256(old_bytes).hexdigest() in transfer[2]
    assert "new-secret" not in transfer[2]
    assert json.loads(transfer[3]) == record
    assert "secret" not in capsys.readouterr().out


def test_ssh_uses_argument_list_and_stdin():
    with patch.object(win.subprocess, "run") as run:
        run.return_value.returncode = 0
        run.return_value.stdout = b"ok"
        assert win.ssh("root@homeassistant.local", 2222, "fixed", b"private") == b"ok"
    args, kwargs = run.call_args
    assert isinstance(args[0], list)
    assert "private" not in args[0]
    assert kwargs["input"] == b"private"
    assert not kwargs.get("shell", False)


@pytest.mark.parametrize("target", ["-oProxyCommand=evil", "host;command", "user@host path"])
def test_reject_unsafe_ssh_targets(target):
    with patch.object(win.subprocess, "run") as run:
        with pytest.raises(win.sub.SubscriptionError):
            win.ssh(target, 22, "fixed")
        run.assert_not_called()



def test_standalone_no_ssh_no_token_files(tmp_path, capsys):
    registration = tmp_path / "registration.json"
    record = {"host_id": "urn:uuid:123", "issuer": win.sub.ISSUER, "client_id": "client",
              "subject": "subject", "access_token": "access-secret", "refresh_token": "refresh-secret",
              "id_token": "id-secret", "scopes": list(win.sub.REQUIRED)}
    with patch.object(win.sub, "authorize", return_value=record), \
         patch.object(win.MemorySession, "models", return_value=["test-model"]), \
         patch.object(win.MemorySession, "smoke_test", return_value={"ok": True, "model": "test-model", "latency_ms": 100}) as test, \
         patch.object(win.MemorySession, "sign_out") as revoke, patch.object(win, "ssh") as ssh:
        win.standalone(registration_path=registration)
    ssh.assert_not_called()
    revoke.assert_called_once()
    test.assert_called_once_with("test-model")
    assert "JARVIS_OK" in capsys.readouterr().out
    assert set(json.loads(registration.read_text())) == {"host_id", "issuer", "client_id", "subject"}
    assert "secret" not in registration.read_text()


def test_standalone_revokes_on_inference_failure(tmp_path):
    record = {"host_id": "urn:uuid:123", "issuer": win.sub.ISSUER, "client_id": "client",
              "subject": "subject", "refresh_token": "secret"}
    with patch.object(win.sub, "authorize", return_value=record), \
         patch.object(win.MemorySession, "models", return_value=["test-model"]), \
         patch.object(win.MemorySession, "smoke_test", side_effect=win.sub.SubscriptionError("failed")), \
         patch.object(win.MemorySession, "sign_out") as revoke:
        with pytest.raises(win.sub.SubscriptionError, match="failed"):
            win.standalone(registration_path=tmp_path / "registration.json")
    revoke.assert_called_once()


def test_memory_signout_clears_even_if_revocation_fails():
    record = {"refresh_token": "secret", "client_id": "client", "access_token": "secret"}
    session = win.MemorySession(record)
    with patch.object(win.sub, "_client"), patch.object(win.sub, "_request", side_effect=win.sub.SubscriptionError("unavailable")):
        with pytest.raises(win.sub.SubscriptionError):
            session.sign_out()
    assert record == {}
