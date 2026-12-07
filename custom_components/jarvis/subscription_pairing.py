"""Short-lived administrator-created HTTPS pairing for browser-local SIWC.

The one-use capability is not a Home Assistant or OpenAI token. Never place it
in a URL. All persistent token operations use the runtime's operation lock.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import math
import secrets
import time
from dataclasses import dataclass

from . import chatgpt_subscription as sub

TTL = 600
MAX_BODY = 65536
STATE_KEY = "jarvis_subscription_pairing"
VIEW_URL = "/api/jarvis/subscription/pair"


def _snapshot(session):
    """Call with operation and active-file locks held."""
    if not session.path.exists():
        return "absent", None
    record = sub._private_read(session.path)
    digest = hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    previous = {k: record[k] for k in ("host_id", "issuer", "client_id", "subject") if k in record}
    if not all(isinstance(previous.get(k), str) and previous[k] for k in ("host_id", "issuer", "client_id", "subject")):
        raise sub.SubscriptionError("Invalid existing registration; use documented recovery")
    return digest, previous


@dataclass
class Pairing:
    digest: str
    nonce: str
    host: str
    previous: dict | None
    revision: str
    expires: float
    prepared: bool = False
    consumed: bool = False
    cancelled: bool = False

    def check(self, code):
        if (self.cancelled or self.consumed or time.monotonic() >= self.expires or not isinstance(code, str)
                or len(code) > 128 or not hmac.compare_digest(
                    hashlib.sha256(code.encode()).hexdigest(), self.digest)):
            raise sub.SubscriptionError("Pairing code invalid or expired")

    def prepare(self, code):
        self.check(code)
        if self.prepared:
            raise sub.SubscriptionError("Pairing already claimed; generate a new code")
        self.prepared = True
        return {"host": self.host, "previous": self.previous, "nonce": self.nonce}

    def consume(self, code):
        self.check(code)
        if not self.prepared:
            raise sub.SubscriptionError("Pairing not claimed")
        self.consumed = True


def begin(session):
    code = secrets.token_urlsafe(32)
    with sub._locked(session.directory / "operation"):
        host = sub.host_id(session.directory)
        with sub._locked(session.path):
            revision, previous = _snapshot(session)
    return Pairing(hashlib.sha256(code.encode()).hexdigest(), secrets.token_urlsafe(48),
                   host, previous, revision, time.monotonic() + TTL), code


def install(session, pairing, record):
    """Validate candidate before replacing the existing session; never reset usage."""
    if not isinstance(record, dict):
        raise sub.SubscriptionError("Invalid candidate registration")
    for key in ("client_id", "subject", "id_token", "access_token", "refresh_token"):
        if not isinstance(record.get(key), str) or not record[key] or len(record[key]) > 24000:
            raise sub.SubscriptionError("Invalid candidate registration")
    expiry = record.get("expires_at")
    scopes = record.get("scopes")
    if (record.get("host_id") != pairing.host or record.get("issuer") != sub.ISSUER
            or record["client_id"] == sub.DYNAMIC or not isinstance(scopes, list)
            or not all(isinstance(v, str) for v in scopes) or not sub.REQUIRED.issubset(scopes)
            or type(expiry) not in (int, float) or not math.isfinite(expiry)
            or not time.time() + 90 < expiry <= time.time() + 86400 * 365):
        raise sub.SubscriptionError("Candidate permission, host or expiration invalid")
    if pairing.previous and any(record[k] != pairing.previous[k] for k in ("client_id", "subject")):
        raise sub.SubscriptionError("Account registration mismatch")
    with sub._locked(session.directory / "operation"):
        with sub._locked(session.path):
            if pairing.cancelled or time.monotonic() >= pairing.expires:
                raise sub.SubscriptionError("Pairing cancelled or expired")
            revision, _ = _snapshot(session)
            if revision != pairing.revision or sub._private_read(session.directory / "host.json")["id"] != pairing.host:
                raise sub.SubscriptionError("Session changed during sign-in; start a new pairing")
            with sub._client() as client:
                identity = sub._identity(client, record["id_token"], record["client_id"], pairing.nonce)
                if identity["sub"] != record["subject"]:
                    raise sub.SubscriptionError("Account identity mismatch")
                data = sub._request(client, "GET", sub.RESOURCE + "/models",
                                    headers={"Authorization": "Bearer " + record["access_token"]})
            models = [m["slug"] for m in data.get("models", [])
                      if m.get("visibility") == "list" and isinstance(m.get("slug"), str)]
            if not models:
                raise sub.SubscriptionError("No eligible subscription models")
            # A fixed, explicitly disclosed inference test before activation.
            from . import subscription_policy as policy, jarvis_config
            ledger = session.directory / "budget.json"
            model = policy.conversation_default(models)
            policy.reserve(ledger, jarvis_config.get_all(), background=False, recovery_probe=True)
            started = time.monotonic()
            try:
                with sub._client() as client, client.stream(
                    "POST", sub.RESOURCE + "/responses",
                    json=sub.build_request(model, [{"role": "user", "content": "Reply with exactly JARVIS_OK"}]),
                    headers={"Authorization": "Bearer " + record["access_token"], "Accept": "text/event-stream"},
                ) as response:
                    if response.status_code != 200:
                        raise sub.SubscriptionError(f"ChatGPT inference rejected (HTTP {response.status_code})")
                    result = sub.parse_result(sub.completed_response(response.iter_lines()))
                if result["text"].strip() != "JARVIS_OK":
                    raise sub.SubscriptionError("Test response did not match expected text")
            except sub.SubscriptionError as exc:
                policy.pause_on_failure(ledger, exc)
                raise
            candidate = {k: record[k] for k in ("client_id", "subject", "id_token", "access_token",
                         "refresh_token", "expires_at", "scopes", "host_id", "issuer")}
            candidate["email"] = identity.get("email", "")
            if pairing.cancelled or time.monotonic() >= pairing.expires:
                raise sub.SubscriptionError("Pairing cancelled or expired")
            sub._private_write(session.path, candidate)
            policy.clear_pause(ledger)
            return {"connected": True, "models": models, "tested_model": model,
                    "latency_ms": round((time.monotonic() - started) * 1000)}


def account_status(session):
    """Never expose credentials, even to an administrator."""
    with sub._locked(session.directory / "operation"):
        if not session.configured():
            return {"connected": False}
        record = session._record()
        return {"connected": True, "email": record.get("email", ""),
                "expires_at": record["expires_at"], "renewal": True}


def _session(hass):
    from .paths import config_path
    return sub.Session(config_path(".storage", "jarvis_chatgpt", hass=hass))


def cancel(hass):
    previous = hass.data.pop(STATE_KEY, None)
    if isinstance(previous, Pairing):
        previous.cancelled = True


async def async_begin(hass):
    """Called only by HA's admin config flow or require_admin websocket."""
    from homeassistant.helpers.network import get_url
    try:
        url = get_url(hass, prefer_external=True, require_ssl=True)
    except Exception:
        raise sub.SubscriptionError("Configure a trusted HTTPS Home Assistant URL, or use SSH setup") from None
    if not url.startswith("https://"):
        raise sub.SubscriptionError("HTTPS required for pairing")
    register_view(hass)
    cancel(hass)
    pairing, code = await hass.async_add_executor_job(begin, _session(hass))
    cancel(hass)
    hass.data[STATE_KEY] = pairing
    return {"code": code, "url": url, "expires_in": TTL}


def register_view(hass):
    if hass.data.get(STATE_KEY + "_registered"):
        return
    from aiohttp import web
    from homeassistant.components.http import HomeAssistantView

    class PairView(HomeAssistantView):
        url = VIEW_URL
        name = "api:jarvis:subscription_pair"
        # Authentication is the 256-bit single-use admin-issued pairing capability.
        requires_auth = False

        async def post(self, request):
            def reply(body, status=200):
                return web.json_response(body, status=status, headers={"Cache-Control": "no-store"})
            if not request.secure:
                return reply({"error": "HTTPS required"}, 403)
            if request.content_type != "application/json" or (request.content_length or 0) > MAX_BODY:
                return reply({"error": "Invalid pairing request"}, 400)
            try:
                raw = bytearray()
                async for chunk in request.content.iter_chunked(8192):
                    raw.extend(chunk)
                    if len(raw) > MAX_BODY:
                        return reply({"error": "Invalid pairing request"}, 400)
                body = json.loads(raw)
                if not isinstance(body, dict):
                    raise ValueError()
                pairing = hass.data.get(STATE_KEY)
                if not isinstance(pairing, Pairing):
                    raise sub.SubscriptionError("Pairing code invalid or expired")
                if body.get("action") == "prepare":
                    return reply(pairing.prepare(body.get("code")))
                if body.get("action") == "complete":
                    pairing.consume(body.get("code"))
                    # Consume before awaiting any network/disk work; no replay.
                    result = await hass.async_add_executor_job(install, _session(hass), pairing, body.get("record"))
                    return reply(result)
                return reply({"error": "Invalid pairing request"}, 400)
            except sub.SubscriptionError as exc:
                return reply({"error": str(exc)}, 409)
            except Exception:
                return reply({"error": "Pairing failed; generate a new code"}, 400)

    hass.http.register_view(PairView)
    hass.data[STATE_KEY + "_registered"] = True
