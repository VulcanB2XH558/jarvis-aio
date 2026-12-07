"""Offline tests of the shared subscription guard and model policy."""
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import pytest

from jc import subscription_policy as policy, chatgpt_subscription as sub, jarvis_config
from jc.llm_provider import ChatGPTSubscriptionProvider


def test_background_default_denied(tmp_path):
    ledger = tmp_path / "budget.json"
    with pytest.raises(sub.SubscriptionError, match="background requests disabled"):
        policy.reserve(ledger, {}, background=True, now=100000)
    assert policy.status(ledger, {}, now=100000)["used"] == 0


def test_persistent_rolling_limits(tmp_path):
    ledger = tmp_path / "budget.json"
    cfg = {"subscription_daily_limit": 3, "subscription_background_limit": 1,
           "subscription_background_enabled": True}
    policy.reserve(ledger, cfg, background=True, now=100000)
    with pytest.raises(sub.SubscriptionError, match="background request budget"):
        policy.reserve(ledger, cfg, background=True, now=100001)
    policy.reserve(ledger, cfg, background=False, now=100002)
    policy.reserve(ledger, cfg, background=False, now=100003)
    with pytest.raises(sub.SubscriptionError, match="24-hour request budget"):
        policy.reserve(ledger, cfg, background=False, now=100004)
    assert policy.status(ledger, cfg, now=100004)["used"] == 3
    assert policy.status(ledger, cfg, now=186404)["used"] == 0


def test_concurrent_reservations_share_budget(tmp_path):
    ledger = tmp_path / "budget.json"
    cfg = {"subscription_daily_limit": 5}
    def attempt(_):
        try:
            policy.reserve(ledger, cfg, background=False, now=100000)
            return True
        except sub.SubscriptionError:
            return False
    with ThreadPoolExecutor(max_workers=10) as pool:
        assert sum(pool.map(attempt, range(20))) == 5
    assert policy.status(ledger, cfg, now=100000)["used"] == 5


def test_cooldown_and_recovery_never_reset_counter(tmp_path):
    ledger = tmp_path / "budget.json"
    cfg = {"subscription_daily_limit": 2}
    policy.reserve(ledger, cfg, background=False)
    policy.pause_on_failure(ledger, sub.SubscriptionError("HTTP 429"))
    with pytest.raises(sub.SubscriptionError, match="paused"):
        policy.reserve(ledger, cfg, background=False)
    policy.reserve(ledger, cfg, background=False, recovery_probe=True)
    policy.clear_pause(ledger)
    assert policy.status(ledger, cfg)["blocked_until"] == 0
    with pytest.raises(sub.SubscriptionError, match="24-hour request budget"):
        policy.reserve(ledger, cfg, background=False)


def test_corrupt_ledger_fails_closed(tmp_path):
    ledger = tmp_path / "budget.json"
    sub._private_write(ledger, {"requests": ["broken"]})
    with pytest.raises(sub.SubscriptionError):
        policy.reserve(ledger, {}, background=False)


def test_interactive_scope_resets():
    assert not policy.is_interactive()
    with policy.interactive():
        assert policy.is_interactive()
    assert not policy.is_interactive()


@pytest.mark.parametrize("model", sorted(policy.VALIDATED_VISION))
def test_vision_support_validated(model):
    assert ChatGPTSubscriptionProvider("", model).supports_vision()


def test_unvalidated_image_never_sent(tmp_path):
    p = ChatGPTSubscriptionProvider("", "unvalidated")
    p._session = sub.Session(tmp_path)
    messages = [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}}]}]
    with patch.object(p._session, "respond") as respond, policy.interactive():
        with pytest.raises(sub.SubscriptionError, match="vision test"):
            p.chat(messages)
    respond.assert_not_called()


def test_background_rejection_never_sends_request(tmp_path):
    p = ChatGPTSubscriptionProvider("", "gpt-6-luna")
    p._session = sub.Session(tmp_path)
    with patch.object(jarvis_config, "get_all", return_value={}), patch.object(p._session, "respond") as respond:
        with pytest.raises(sub.SubscriptionError, match="background requests disabled"):
            p.chat([{"role": "user", "content": "test"}])
    respond.assert_not_called()


def test_preset_models_are_benchmark_choices():
    assert policy.PRESET["model"] == "gpt-6.1-terra"
    assert policy.PRESET["vision_model"] == "gpt-6-luna"
    assert policy.PRESET["fast_model"] == policy.PRESET["classifier_model"]
    assert policy.PRESET["review_enabled"] is False


def test_fastest_conversation_default_and_catalog_order():
    models = ["gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna", "new-model"]
    assert policy.conversation_models(models) == ["gpt-6-luna", "gpt-6.1-terra", "gpt-6.2-sol", "new-model"]
    assert policy.conversation_default(models) == "gpt-6-luna"
    assert policy.conversation_default(models, "gpt-6.1-terra") == "gpt-6.1-terra"
    assert policy.conversation_default(["gpt-6.2-sol", "gpt-6.1-terra"]) == "gpt-6.1-terra"
    assert policy.conversation_default([]) is None


def test_ha_executor_preserves_interactive_scope_without_leaking(tmp_path):
    import asyncio

    class FakeHass:
        def async_add_executor_job(self, target, *args):
            # Same executor behavior as HA, which does not copy ContextVars.
            return asyncio.get_running_loop().run_in_executor(None, target, *args)

    async def scenario():
        hass = FakeHass()
        ledger = tmp_path / "budget.json"
        def request():
            policy.reserve(ledger, {}, background=not policy.is_interactive())
        with policy.interactive():
            assert not await hass.async_add_executor_job(policy.is_interactive)
            assert await policy.async_inference_job(hass, policy.is_interactive)
            await policy.async_inference_job(hass, request)
        assert not await policy.async_inference_job(hass, policy.is_interactive)
        with pytest.raises(sub.SubscriptionError, match="background requests disabled"):
            await policy.async_inference_job(hass, request)
        assert policy.status(ledger, {})["used"] == 1
        assert policy.status(ledger, {})["background_used"] == 0

    asyncio.run(scenario())


def test_camera_executor_preserves_manual_request_and_blocks_background(tmp_path, monkeypatch):
    import asyncio
    from jc import camera

    class FakeHass:
        def async_add_executor_job(self, target, *args):
            return asyncio.get_running_loop().run_in_executor(None, target, *args)

    class FakeCameraProvider:
        def chat(self, **kwargs):
            policy.reserve(tmp_path / "budget.json", {}, background=not policy.is_interactive())
            return {"text": "synthetic camera observation"}

    async def scenario():
        monkeypatch.setattr(camera, "_VISION_SEMAPHORE", asyncio.Semaphore(2))
        hass, provider = FakeHass(), FakeCameraProvider()
        with policy.interactive():
            result = await camera._capped_camera_chat(hass, provider, messages=[])
            assert result["text"] == "synthetic camera observation"
        with pytest.raises(sub.SubscriptionError, match="background requests disabled"):
            await camera._capped_camera_chat(hass, provider, messages=[])
        assert policy.status(tmp_path / "budget.json", {})["used"] == 1
        assert policy.status(tmp_path / "budget.json", {})["background_used"] == 0

    asyncio.run(scenario())
