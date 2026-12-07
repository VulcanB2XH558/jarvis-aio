"""Pair JARVIS to ChatGPT from a browser-local desktop, without SSH."""
from __future__ import annotations

import getpass
from urllib.parse import urlsplit
import httpx

from chatgpt_windows_setup import sub

PATH = "/api/jarvis/subscription/pair"


def endpoint(url):
    parsed = urlsplit(url.strip())
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise sub.SubscriptionError("Enter the trusted HTTPS Home Assistant base URL (no path)")
    return url.strip().rstrip("/") + PATH


def exchange(client, url, payload):
    try:
        response = client.post(url, json=payload)
        if response.status_code != 200:
            raise sub.SubscriptionError("Pairing rejected; check HTTPS, code and JARVIS setup")
        data = response.json()
        if not isinstance(data, dict):
            raise ValueError()
        return data
    except (httpx.HTTPError, ValueError):
        raise sub.SubscriptionError("Cannot reach trusted HTTPS pairing endpoint") from None


def pair(url, code):
    url = endpoint(url)
    # Certificate verification ON, no redirects or environment proxy overrides.
    with httpx.Client(timeout=httpx.Timeout(120, connect=15), follow_redirects=False,
                      trust_env=False, verify=True) as client:
        info = exchange(client, url, {"action": "prepare", "code": code})
        host, nonce = info.get("host"), info.get("nonce")
        if not isinstance(host, str) or not host.startswith("urn:uuid:") or not isinstance(nonce, str) or len(nonce) < 32:
            raise sub.SubscriptionError("Invalid pairing response")
        print("Opening official OpenAI sign-in in your local browser.", flush=True)
        record = sub.authorize(host, info.get("previous"), pairing_nonce=nonce)
        try:
            result = exchange(client, url, {"action": "complete", "code": code, "record": record})
            if result.get("connected") is not True or not result.get("models"):
                raise sub.SubscriptionError("Connection not confirmed")
            print("Connected. Return to JARVIS setup and submit, or refresh the dashboard.", flush=True)
        finally:
            record.clear()


def main():
    print("Use the trusted HTTPS URL shown by your JARVIS setup or dashboard.")
    print("Pairing transfers a ChatGPT session to that Home Assistant instance. Never paste OAuth tokens.")
    url = input("Home Assistant HTTPS URL: ").strip()
    code = getpass.getpass("One-time pairing code: ").strip()
    try:
        pair(url, code)
    except sub.SubscriptionError as exc:
        print("FAIL: " + str(exc))
        raise SystemExit(1) from None
    except Exception:
        print("FAIL: Pairing failed (details withheld to protect credentials)")
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
