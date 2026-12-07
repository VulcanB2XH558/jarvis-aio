"""Browser-local sign-in and SSH transfer for a single Home Assistant host.

Run on Windows (also works on a browser-local Linux desktop). Tokens travel
only over SSH/stdin/stdout and stay in local process memory; never log them.
Requires Home Assistant to be stopped during reauthorization/transfer.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import tempfile
import time
from pathlib import Path
import re
import subprocess
import uuid

MODULE = Path(__file__).resolve().parents[1] / "custom_components" / "jarvis" / "chatgpt_subscription.py"
spec = importlib.util.spec_from_file_location("jarvis_siwc", MODULE)
sub = importlib.util.module_from_spec(spec)
spec.loader.exec_module(sub)

# Fixed path and commands. No user-controlled path or shell fragments.
PREPARE = """set -eu
umask 077
d=/config/.storage/jarvis_chatgpt
test -d /config/.storage
test ! -L "$d"
mkdir -p "$d"
test "$(stat -c %u "$d")" = "$(id -u)"
chmod 700 "$d"
test ! -L "$d/host.json"
if [ ! -f "$d/host.json" ]; then
  t=$(mktemp "$d/.host.XXXXXX")
  trap 'rm -f "$t"' EXIT
  cat > "$t"
  chmod 600 "$t"
  ln "$t" "$d/host.json" || test -f "$d/host.json"
fi
test -f "$d/host.json"
test "$(stat -c %u "$d/host.json")" = "$(id -u)"
test "$(stat -c %a "$d/host.json")" = 600
cat "$d/host.json"
"""
READ = """set -eu
d=/config/.storage/jarvis_chatgpt
test ! -L "$d"
test "$(stat -c %u "$d")" = "$(id -u)"
test "$(stat -c %a "$d")" = 700
test ! -L "$d/active.json"
if [ -e "$d/active.json" ]; then
  test -f "$d/active.json"
  test "$(stat -c %u "$d/active.json")" = "$(id -u)"
  test "$(stat -c %a "$d/active.json")" = 600
  cat "$d/active.json"
fi
"""
WRITE = """set -eu
umask 077
d=/config/.storage/jarvis_chatgpt
test ! -L "$d"
test "$(stat -c %u "$d")" = "$(id -u)"
test "$(stat -c %a "$d")" = 700
test ! -L "$d/active.json"
test ! -L "$d/host.json"
test "$(sha256sum "$d/host.json" | cut -d ' ' -f 1)" = HOST_HASH
if [ -f "$d/active.json" ]; then
  old=$(sha256sum "$d/active.json" | cut -d ' ' -f 1)
else
  old=absent
fi
test "$old" = OLD_HASH
t=$(mktemp "$d/.session.XXXXXX")
trap 'rm -f "$t"' EXIT
cat > "$t"
chmod 600 "$t"
mv -f "$t" "$d/active.json"
"""


def ssh(target, port, command, payload=b""):
    if not re.fullmatch(r"(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9][A-Za-z0-9_.-]*", target):
        raise sub.SubscriptionError("Use a hostname or IPv4 address, optionally user@host")
    if not 1 <= port <= 65535:
        raise sub.SubscriptionError("Invalid SSH port")
    try:
        result = subprocess.run(
            ["ssh", "-T", "-o", "StrictHostKeyChecking=ask",
             "-o", "ClearAllForwardings=yes", "-p", str(port), "--", target, command],
            input=payload, stdout=subprocess.PIPE, stderr=None, timeout=120, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        raise sub.SubscriptionError("SSH unavailable or timed out") from None
    if result.returncode:
        raise sub.SubscriptionError("SSH operation failed; verify host, permissions and stopped HA runtime")
    return result.stdout


def _json(raw):
    try:
        result = json.loads(raw)
        if not isinstance(result, dict):
            raise ValueError()
        return result
    except (TypeError, ValueError):
        raise sub.SubscriptionError("Invalid protected host or session record") from None


def setup(target, port):
    proposed_host = json.dumps({"id": "urn:uuid:" + str(uuid.uuid4())}).encode()
    host_bytes = ssh(target, port, PREPARE, proposed_host)
    host = _json(host_bytes).get("id")
    if not isinstance(host, str) or not host.startswith("urn:uuid:"):
        raise sub.SubscriptionError("Invalid host registration")
    old_bytes = ssh(target, port, READ)
    previous = _json(old_bytes) if old_bytes else None
    print("Opening your system browser for Continue with ChatGPT.")
    record = sub.authorize(host, previous)
    # Refuse to overwrite a session or host changed during the OAuth attempt.
    command = WRITE.replace("HOST_HASH", hashlib.sha256(host_bytes).hexdigest())
    command = command.replace("OLD_HASH", hashlib.sha256(old_bytes).hexdigest() if old_bytes else "absent")
    ssh(target, port, command, json.dumps(record).encode())
    print("Session transferred. Restart Home Assistant, then use the JARVIS AI Models connection test.")


class MemorySession(sub.Session):
    """Reuse the real transport, but never write OAuth credentials to disk."""

    def __init__(self, record):
        self.record = record

    def models(self):
        return self._models_unlocked()

    def respond(self, body):
        return self._respond_unlocked(body)

    def token(self):
        if not sub.REQUIRED.issubset(self.record["scopes"]):
            raise sub.SubscriptionError("ChatGPT plan permission required")
        if self.record["expires_at"] <= time.time() + 90:
            with sub._client() as client:
                data = sub._request(client, "POST", sub.TOKEN, data={
                    "grant_type": "refresh_token", "client_id": self.record["client_id"],
                    "refresh_token": self.record["refresh_token"], "resource": sub.RESOURCE,
                })
                self.record.update(sub._tokens(data, self.record))
        return self.record["access_token"]

    def invalidate_access(self, rejected_token):
        if self.record.get("access_token") == rejected_token:
            self.record["expires_at"] = 0

    def sign_out(self):
        revoked = False
        try:
            with sub._client() as client:
                discovery = sub._request(client, "GET", sub.ISSUER + "/.well-known/openid-configuration")
                uri = discovery.get("revocation_endpoint", "")
                parsed = sub.urlsplit(uri)
                if parsed.scheme != "https" or parsed.netloc != "auth.openai.com":
                    raise sub.SubscriptionError("Untrusted revocation endpoint")
                response = client.post(uri, data={
                    "token": self.record["refresh_token"], "token_type_hint": "refresh_token",
                    "client_id": self.record["client_id"],
                })
                revoked = response.status_code == 200
        finally:
            self.record.clear()
        if not revoked:
            raise sub.SubscriptionError("Remote revocation unconfirmed")


def _save_registration(path, record):
    # Only non-secret host and account/client identifiers. No tokens or email.
    keys = ("host_id", "issuer", "client_id", "subject")
    safe = {key: record[key] for key in keys if key in record}
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".registration-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(safe, file)
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def standalone(model=None, registration_path=None):
    """Browser-local test: no SSH, HA, API key, or persistent token files."""
    path = registration_path or (
        Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
        / "JARVIS" / "subscription-test" / "registration.json"
    )
    path = Path(path)
    stored = _json(path.read_bytes()) if path.exists() else {}
    host = stored.get("host_id") or "urn:uuid:" + str(uuid.uuid4())
    previous = stored if stored.get("client_id") else None
    _save_registration(path, {"host_id": host, "issuer": sub.ISSUER, **(previous or {})})
    print("[1/3] Opening OpenAI sign-in in your browser.", flush=True)
    record = sub.authorize(host, previous)
    session = MemorySession(record)
    try:
        _save_registration(path, record)
        print("[1/3] PASS: account and plan permission validated.", flush=True)
        print("[2/3] Retrieving account model catalog.", flush=True)
        models = session.models()
        if not models:
            raise sub.SubscriptionError("No eligible models returned")
        print("[2/3] PASS: available models: " + ", ".join(json.dumps(m) for m in models), flush=True)
        chosen = model or models[0]
        if chosen not in models:
            raise sub.SubscriptionError("Requested model not available")
        print("[3/3] Sending one fixed prompt using ChatGPT plan permission.", flush=True)
        result = session.smoke_test(chosen)
        print("[3/3] PASS: JARVIS_OK", flush=True)
        print(json.dumps(result), flush=True)
    finally:
        try:
            session.sign_out()
            print("Temporary session revoked. No OAuth tokens saved locally.", flush=True)
        except Exception:
            print("Local tokens cleared; remote revocation unconfirmed. Disconnect JARVIS in ChatGPT Settings.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", nargs="?", help="SSH destination, e.g. root@homeassistant.local")
    parser.add_argument("--standalone", action="store_true", help="Test locally without Home Assistant or SSH")
    parser.add_argument("--model", help="Optional model slug for standalone test")
    parser.add_argument("--port", type=int, default=22)
    args = parser.parse_args()
    if args.standalone:
        if args.host:
            parser.error("--standalone does not take an SSH destination")
        print("This test uses one real ChatGPT plan request and does not contact Home Assistant.")
        print("Check ChatGPT Settings > Usage and disable app credit spending if you do not want it.")
        if input("Continue with ChatGPT? [y/N] ").strip().lower() != "y":
            return
        try:
            standalone(args.model)
        except sub.SubscriptionError as exc:
            parser.exit(1, "FAIL: " + str(exc) + "\n")
        except Exception as exc:
            parser.exit(1, "FAIL: " + type(exc).__name__ + " (details withheld to protect credentials)\n")
        return
    if not args.host or args.model:
        parser.error("Supply an SSH destination, or use --standalone")
    print("Use a trusted SSH endpoint exposing the HA /config directory.")
    print("Stop the HA Core/runtime first (not the SSH add-on); verify its host key.")
    if input("Continue with ChatGPT and transfer this account session? [y/N] ").strip().lower() != "y":
        return
    try:
        setup(args.host, args.port)
    except sub.SubscriptionError as exc:
        parser.exit(1, str(exc) + "\n")
    except Exception:
        parser.exit(1, "Setup failed; no credentials are shown. Check dependencies and SSH access.\n")


if __name__ == "__main__":
    main()
