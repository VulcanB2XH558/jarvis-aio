"""Desktop pairing client: no network and no real credentials."""
import importlib
from pathlib import Path
import sys
from unittest.mock import patch

import pytest

scripts = str(Path(__file__).resolve().parents[1] / "scripts")
sys.path.insert(0, scripts)
helper = importlib.import_module("chatgpt_pair")
sys.path.remove(scripts)


@pytest.mark.parametrize("url", ["http://ha.local:8123", "https://user:pass@ha.local",
                                "https://ha.local/path", "https://ha.local?token=bad",
                                "https://ha.local#fragment"])
def test_reject_unsafe_url(url):
    with pytest.raises(helper.sub.SubscriptionError):
        helper.endpoint(url)


def test_pair_uses_verified_https_and_nonce_and_keeps_tokens_out_of_output(capsys):
    record = {"access_token": "fake-access", "refresh_token": "fake-refresh"}
    prepare = {"host": "urn:uuid:123", "nonce": "a" * 64, "previous": None}
    with patch.object(helper.httpx, "Client") as client, \
         patch.object(helper, "exchange", side_effect=[prepare, {"connected": True, "models": ["test"]}]) as send, \
         patch.object(helper.sub, "authorize", return_value=record) as authorize:
        helper.pair("https://ha.example.test", "fake-code")
    assert client.call_args.kwargs["verify"] is True
    assert client.call_args.kwargs["follow_redirects"] is False
    authorize.assert_called_once_with("urn:uuid:123", None, pairing_nonce="a" * 64)
    assert send.call_args_list[0].args[1] == "https://ha.example.test/api/jarvis/subscription/pair"
    assert record == {}
    assert "fake-access" not in capsys.readouterr().out
