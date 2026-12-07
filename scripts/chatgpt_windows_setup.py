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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", help="SSH destination, e.g. root@homeassistant.local")
    parser.add_argument("--port", type=int, default=22)
    args = parser.parse_args()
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
