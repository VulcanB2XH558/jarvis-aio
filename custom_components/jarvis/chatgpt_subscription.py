"""Experimental Sign in with ChatGPT transport for JARVIS (Linux runtime).

Official OSS plan usage only; never use ChatGPT web backend endpoints.
This module can also be run directly as a local OAuth setup helper.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import secrets
import stat
import tempfile
import time
import uuid
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

ISSUER = "https://auth.openai.com"
RESOURCE = "https://api.openai.com/v1"
TOKEN = ISSUER + "/api/accounts/oauth/token"
AUTHORIZE = ISSUER + "/api/accounts/authorize"
SCOPES = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
REQUIRED = {"resource.invoke", "chatgpt.tokens.use.direct"}
DYNAMIC = "dynamic_agent_client"
NAMESPACE = "jarvis"


class SubscriptionError(RuntimeError):
    """Credential-safe error; never include upstream bodies or tokens."""


def _client():
    return httpx.Client(timeout=httpx.Timeout(120, connect=15), follow_redirects=False,
                        trust_env=False)


def _request(client, method, url, **kwargs):
    try:
        response = client.request(method, url, **kwargs)
        if response.status_code != 200:
            raise SubscriptionError(f"ChatGPT request rejected (HTTP {response.status_code})")
        data = response.json()
        if not isinstance(data, dict):
            raise SubscriptionError("Invalid ChatGPT response")
        return data
    except (httpx.HTTPError, ValueError):
        raise SubscriptionError("ChatGPT request failed") from None


def _private_read(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "r", encoding="utf-8") as file:
            st = os.fstat(file.fileno())
            if not stat.S_ISREG(st.st_mode) or st.st_mode & 0o077 or st.st_uid != os.geteuid():
                raise SubscriptionError("Credential file must be owner-only (0600)")
            return json.load(file)
    except (OSError, ValueError):
        raise SubscriptionError("ChatGPT credential file missing or unreadable") from None


def _private_write(path, data):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".siwc-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            os.fchmod(file.fileno(), 0o600)
            json.dump(data, file)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def _locked(path):
    # Serialize refresh and file replacement across provider instances/processes.
    import fcntl
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(str(path) + ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def host_id(directory):
    path = Path(directory) / "host.json"
    with _locked(path):
        if not path.exists():
            _private_write(path, {"id": "urn:uuid:" + str(uuid.uuid4())})
        return _private_read(path)["id"]


def _tokens(data, old=None):
    old = old or {}
    scopes = data.get("scope", " ".join(old.get("scopes", [])))
    if not isinstance(scopes, str) or not REQUIRED.issubset(scopes.split()):
        raise SubscriptionError("ChatGPT plan permission not granted")
    access = data.get("access_token")
    # A successful refresh rotates the credential. Never reuse a missing replacement.
    refresh = data.get("refresh_token")
    expiry = data.get("expires_in")
    if (not isinstance(access, str) or not access or not isinstance(refresh, str)
            or not refresh or not isinstance(expiry, (int, float))
            or isinstance(expiry, bool) or not 0 < expiry <= 86400 * 365
            or str(data.get("token_type", "")).lower() != "bearer"):
        raise SubscriptionError("Invalid token response")
    return dict(access_token=access, refresh_token=refresh, scopes=scopes.split(),
                expires_at=time.time() + expiry)


def _identity(client, token, client_id, nonce):
    import jwt
    discovery = _request(client, "GET", ISSUER + "/.well-known/openid-configuration")
    uri = discovery.get("jwks_uri", "")
    if discovery.get("issuer") != ISSUER or urlsplit(uri).scheme != "https" or urlsplit(uri).netloc != "auth.openai.com":
        raise SubscriptionError("Untrusted OpenID discovery")
    keys = _request(client, "GET", uri)
    try:
        key = jwt.PyJWKSet.from_dict(keys)[jwt.get_unverified_header(token)["kid"]].key
        claims = jwt.decode(token, key, algorithms=["RS256"], audience=client_id,
                            issuer=ISSUER, options={"require": ["iss", "sub", "aud", "exp", "nonce"]})
        if not hmac.compare_digest(claims["nonce"], nonce):
            raise ValueError("nonce")
        if (isinstance(claims["aud"], list) and len(claims["aud"]) > 1
                and claims.get("azp") != client_id):
            raise ValueError("audience")
        return claims
    except (jwt.PyJWTError, TypeError, ValueError, KeyError, AttributeError):
        raise SubscriptionError("ID token validation failed") from None


def _callback(query, state, previous):
    fields = parse_qs(query, keep_blank_values=True)
    if any(len(v) != 1 for v in fields.values()):
        raise SubscriptionError("Duplicate callback field")
    get = lambda k: fields.get(k, [""])[0]
    if not hmac.compare_digest(get("state"), state):
        raise SubscriptionError("Invalid OAuth state")
    if get("error") or not get("code"):
        raise SubscriptionError("Authorization declined or incomplete")
    issued = get("client_id")
    if previous:
        if issued and issued != previous["client_id"]:
            raise SubscriptionError("Client registration changed")
        issued = previous["client_id"]
    if not issued or issued == DYNAMIC:
        raise SubscriptionError("Missing issued client ID")
    return issued, get("code")


def authorize(host, previous=None, *, pairing_nonce=None):
    """Complete browser-local OAuth; return validated credentials in memory."""
    if previous and (previous.get("host_id") != host or previous.get("issuer") != ISSUER):
        raise SubscriptionError("Saved registration does not match this host")
    state, nonce, verifier = (secrets.token_urlsafe(48) for _ in range(3))
    if pairing_nonce is not None:
        nonce = pairing_nonce
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    result = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            parsed = urlsplit(self.path)
            if parsed.path != "/auth/callback":
                self.send_error(404)
                return
            if result:
                self.send_error(409)
                return
            try:
                result.append(_callback(parsed.query, state, previous))
                message = b"Authorization received. Return to JARVIS setup."
            except SubscriptionError as exc:
                result.append(exc)
                message = b"Authorization rejected. Return to JARVIS setup."
            self.send_response(200)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(message)

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.timeout = 1
        redirect = f"http://127.0.0.1:{server.server_port}/auth/callback"
        params = dict(client_id=previous["client_id"] if previous else DYNAMIC,
                      ext_agent_host_id=host, redirect_uri=redirect, response_type="code",
                      scope=SCOPES, resource=RESOURCE, state=state, nonce=nonce,
                      code_challenge=challenge, code_challenge_method="S256")
        if previous:
            # ID-token hints go ONLY to the OpenAI authorize endpoint; never log this URL.
            if previous.get("id_token"):
                params["id_token_hint"] = previous["id_token"]
            if previous.get("email"):
                params["login_hint"] = previous["email"]
        else:
            params["agent_name_hint"] = "JARVIS AI Assistant"
        url = AUTHORIZE + "?" + urlencode(params)
        if not webbrowser.open(url):
            raise SubscriptionError("Could not open system browser; use a browser-local Linux session")
        deadline = time.monotonic() + 300
        while not result and time.monotonic() < deadline:
            server.handle_request()
        if not result:
            raise SubscriptionError("Sign-in timed out")
        if isinstance(result[0], Exception):
            raise result[0]
        issued, code = result[0]
    with _client() as client:
        data = _request(client, "POST", TOKEN, data=dict(
            grant_type="authorization_code", client_id=issued, code=code,
            code_verifier=verifier, redirect_uri=redirect, resource=RESOURCE))
        tokens = _tokens(data)
        identity = _identity(client, data.get("id_token"), issued, nonce)
        if previous and identity["sub"] != previous["subject"]:
            raise SubscriptionError("Account identity changed")
        record = dict(tokens, client_id=issued, subject=identity["sub"],
                      email=identity.get("email", ""), id_token=data["id_token"],
                      issuer=ISSUER, host_id=host)
    return record


def sign_in(directory):
    """Authorize a Linux runtime or protected local staging directory."""
    directory = Path(directory)
    path = directory / "active.json"
    host = host_id(directory)
    with _locked(path):
        previous = _private_read(path) if path.exists() else None
        _private_write(path, authorize(host, previous))


class Session:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.path = self.directory / "active.json"

    def _record(self):
        record = _private_read(self.path)
        host = _private_read(self.directory / "host.json")
        if not isinstance(record, dict) or not isinstance(host, dict):
            raise SubscriptionError("Invalid ChatGPT credential file")
        if record.get("issuer") != ISSUER or not REQUIRED.issubset(record.get("scopes", [])):
            raise SubscriptionError("ChatGPT plan permission required")
        if not host.get("id") or record.get("host_id") != host["id"]:
            raise SubscriptionError("ChatGPT session does not match this host")
        if (not isinstance(record.get("client_id"), str) or not record["client_id"]
                or record["client_id"] == DYNAMIC):
            raise SubscriptionError("Invalid client registration")
        if (record.get("signed_out") or not isinstance(record.get("access_token"), str)
                or not record["access_token"] or not isinstance(record.get("refresh_token"), str)
                or not record["refresh_token"] or not isinstance(record.get("expires_at"), (int, float))):
            raise SubscriptionError("ChatGPT session must be authorized")
        return record

    def configured(self):
        """Offline check; does not refresh or expose credentials."""
        try:
            self._record()
            return True
        except (SubscriptionError, TypeError, KeyError):
            return False

    def token(self):
        with _locked(self.path):
            record = self._record()
            if record.get("expires_at", 0) > time.time() + 90 and record.get("access_token"):
                return record["access_token"]
            with _client() as client:
                data = _request(client, "POST", TOKEN, data=dict(
                    grant_type="refresh_token", client_id=record["client_id"],
                    refresh_token=record["refresh_token"], resource=RESOURCE))
            updated = dict(record, **_tokens(data, record))
            _private_write(self.path, updated)
            return updated["access_token"]

    def models(self):
        with _locked(self.directory / 'operation'):
            return self._models_unlocked()

    def _models_unlocked(self):
        with _client() as client:
            data = _request(client, "GET", RESOURCE + "/models",
                            headers={"Authorization": "Bearer " + self.token()})
        return [m["slug"] for m in data.get("models", [])
                if m.get("visibility") == "list" and isinstance(m.get("slug"), str)]

    def invalidate_access(self, rejected_token):
        """Force a refresh on the NEXT explicit request; do not replay inference."""
        with _locked(self.path):
            record = self._record()
            if hmac.compare_digest(record["access_token"], rejected_token):
                _private_write(self.path, dict(record, expires_at=0))

    def respond(self, body):
        with _locked(self.directory / 'operation'):
            return self._respond_unlocked(body)

    def _respond_unlocked(self, body):
        body = dict(body, store=False, stream=True)
        token = self.token()
        try:
            with _client() as client, client.stream(
                "POST", RESOURCE + "/responses", json=body,
                headers={"Authorization": "Bearer " + token,
                         "Accept": "text/event-stream"}
            ) as response:
                if response.status_code == 401:
                    self.invalidate_access(token)
                    raise SubscriptionError("ChatGPT inference rejected (HTTP 401); run Test Connection or reauthorize")
                if response.status_code != 200:
                    raise SubscriptionError(f"ChatGPT inference rejected (HTTP {response.status_code})")
                return completed_response(response.iter_lines())
        except (httpx.HTTPError, ValueError):
            raise SubscriptionError("ChatGPT inference interrupted") from None

    def smoke_test(self, model=None):
        """One explicitly initiated, tool-free inference; no household context."""
        models = self.models()
        if not models:
            raise SubscriptionError("No subscription models available")
        model = model or models[0]
        if model not in models:
            raise SubscriptionError("Selected model is not available to this account")
        started = time.monotonic()
        response = self.respond(build_request(model, [
            {"role": "user", "content": "Reply with exactly JARVIS_OK"}
        ]))
        result = parse_result(response)
        if result["text"].strip() != "JARVIS_OK":
            raise SubscriptionError("Test response did not match the expected text")
        return {"ok": True, "model": model, "latency_ms": round((time.monotonic() - started) * 1000)}

    def sign_out(self):
        """Stop local use even if remote revocation is unavailable; keep registration."""
        with _locked(self.directory / "operation"):
            return self._sign_out_unlocked()

    def _sign_out_unlocked(self):
        with _locked(self.path):
            record = _private_read(self.path)
            if record.get("signed_out"):
                return
            record = self._record()
            revoked = False
            try:
                with _client() as client:
                    discovery = _request(client, "GET", ISSUER + "/.well-known/openid-configuration")
                    uri = discovery.get("revocation_endpoint", "")
                    if (urlsplit(uri).scheme != "https"
                            or urlsplit(uri).netloc != "auth.openai.com"):
                        raise SubscriptionError("Untrusted revocation endpoint")
                    response = client.post(uri, data=dict(token=record["refresh_token"],
                        token_type_hint="refresh_token", client_id=record["client_id"]))
                    revoked = response.status_code == 200
            except (SubscriptionError, httpx.HTTPError, ValueError):
                pass
            finally:
                # Remove all local tokens, retaining only registration identity.
                identity = {key: record[key] for key in
                            ("client_id", "subject", "email", "issuer", "host_id")
                            if key in record}
                _private_write(self.path, dict(identity, signed_out=True))
            if not revoked:
                raise SubscriptionError(
                    "Signed out locally; remote revocation unconfirmed. Disconnect in ChatGPT Settings.")



def completed_response(lines):
    """Return only a verified terminal completed event; reject partial tool calls."""
    buffer = []
    for line in lines:
        if line.startswith("data:"):
            buffer.append(line[5:].lstrip(" "))
        elif not line and buffer:
            event = json.loads("\n".join(buffer))
            buffer.clear()
            kind = event.get("type")
            if kind == "response.completed":
                result = event.get("response")
                if not isinstance(result, dict) or result.get("status") != "completed":
                    raise SubscriptionError("Invalid completed response")
                return result
            if kind in ("response.failed", "response.incomplete", "error"):
                error = (event.get("response") or {}).get("error") or event
                if error.get("code") in ("subscription_sharing_usage_limit_exceeded",
                                          "subscription_sharing_usage_unavailable"):
                    raise SubscriptionError("ChatGPT plan allowance exhausted or unavailable")
                raise SubscriptionError("ChatGPT inference failed or incomplete")
    raise SubscriptionError("ChatGPT stream ended without completion")


def build_request(model, messages, tools=None):
    inputs = []
    for message in messages:
        role = message["role"]
        content = message.get("content")
        if role == "tool":
            inputs.append({"type": "function_call_output", "call_id": message["tool_call_id"],
                           "output": content if isinstance(content, str) else json.dumps(content)})
            continue
        if role not in ("system", "developer", "user", "assistant"):
            raise SubscriptionError("Unsupported message role")
        role = "developer" if role == "system" else role
        if isinstance(content, str) and content:
            inputs.append({"role": role, "content": content})
        elif isinstance(content, list):
            parts = []
            for part in content:
                if part["type"] == "text":
                    parts.append({"type": "output_text" if role == "assistant" else "input_text",
                                  "text": part["text"]})
                elif part["type"] == "image_url" and role == "user":
                    image = part["image_url"]
                    parts.append({"type": "input_image", "image_url": image["url"],
                                  "detail": image.get("detail", "auto")})
                else:
                    raise SubscriptionError("Unsupported content type")
            if parts:
                inputs.append({"role": role, "content": parts})
        elif content is not None and content != "":
            raise SubscriptionError("Unsupported message content")
        for call in message.get("tool_calls") or []:
            function = call["function"]
            inputs.append(dict(type="function_call", call_id=call["id"], name=function["name"],
                               namespace=NAMESPACE, arguments=function["arguments"]))
    request = dict(model=model, input=inputs, store=False, stream=True)
    if tools:
        definitions = []
        for tool in tools:
            if tool.get("type") != "function":
                raise SubscriptionError("Only local function tools are supported")
            f = tool["function"]
            definitions.append(dict(type="function", name=f["name"],
                                    description=f.get("description", ""),
                                    parameters=f.get("parameters", {"type": "object"}),
                                    strict=False))
        request["tools"] = [dict(type="namespace", name=NAMESPACE,
                                 description="JARVIS local Home Assistant tools", tools=definitions)]
    return request


def parse_result(response, tools=None):
    allowed = {tool["function"]["name"] for tool in tools or []}
    text, calls, ids = [], [], set()
    for item in response.get("output", []):
        if item.get("type") == "message":
            for part in item.get("content", []):
                if part.get("type") in ("output_text", "refusal"):
                    text.append(part.get("text", part.get("refusal", "")))
        elif item.get("type") == "function_call":
            name, call_id = item.get("name"), item.get("call_id")
            if (name not in allowed or item.get("namespace") not in (NAMESPACE, None)
                    or not isinstance(call_id, str) or not call_id or call_id in ids
                    or item.get("status") not in (None, "completed")):
                raise SubscriptionError("Unexpected function call")
            try:
                args = json.loads(item["arguments"])
            except (ValueError, TypeError, KeyError):
                raise SubscriptionError("Invalid tool arguments") from None
            if not isinstance(args, dict):
                raise SubscriptionError("Invalid tool arguments")
            ids.add(call_id)
            calls.append({"id": call_id, "name": name, "args": args})
    return dict(text="".join(text).strip(), tool_calls=calls, raw=None,
                finish_reason="tool_calls" if calls else "stop", reasoning="")


def main():
    parser = argparse.ArgumentParser(description="JARVIS experimental ChatGPT sign-in (Linux)")
    parser.add_argument("command", choices=["init-host", "sign-in", "models", "smoke-test", "sign-out"])
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--model", help="Optional account model slug for smoke-test")
    args = parser.parse_args()
    try:
        if args.command == "init-host":
            host_id(args.directory)
            print("Host initialized")
        elif args.command == "sign-in":
            sign_in(args.directory)
            print("ChatGPT account authorized. Protect active.json.")
        elif args.command == "models":
            print("\n".join(Session(args.directory).models()))
        elif args.command == "smoke-test":
            print(json.dumps(Session(args.directory).smoke_test(args.model)))
        else:
            Session(args.directory).sign_out()
            print("Session revoked")
    except SubscriptionError as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    main()
