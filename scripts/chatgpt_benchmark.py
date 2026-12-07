"""Opt-in, standalone capability benchmark. No HA, SSH, secrets in reports or API keys."""
from __future__ import annotations

import argparse
import base64
import csv
import json
from pathlib import Path
import secrets
import statistics
import struct
import time
import zlib

from chatgpt_windows_setup import MemorySession, _json, _save_registration, sub
import os
import uuid


TESTS = ("classifier", "reasoning", "conversation", "tools", "vision")
CALLS_PER_MODEL = 7
TOOLS = [{"type": "function", "function": {
    "name": "get_entity_state",
    "description": "Read the current state of a simulated Home Assistant entity.",
    "parameters": {"type": "object", "properties": {
        "entity_id": {"type": "string", "enum": ["sensor.living_room_temperature", "light.kitchen"]}},
        "required": ["entity_id"], "additionalProperties": False}
}}]


class HaltBenchmark(Exception):
    """Stop on account/allowance/transport errors; never retry automatically."""


def synthetic_image():
    """Generate a PNG without external files or libraries: two colored geometric shapes."""
    width, height = 256, 192
    rows = []
    for y in range(height):
        line = bytearray()
        for x in range(width):
            rgb = (245, 245, 245)
            if 24 <= x < 104 and 56 <= y < 136:
                rgb = (220, 35, 35)
            elif (x - 192)**2 + (y - 96)**2 <= 40**2:
                rgb = (30, 75, 225)
            line.extend(rgb)
        rows.append(b"\0" + bytes(line))

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xffffffff)

    png = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(b"".join(rows))) + chunk(b"IEND", b"")
    return "data:image/png;base64," + base64.b64encode(png).decode("ascii")


def _json_text(text):
    try:
        return json.loads(text)
    except (ValueError, TypeError):
        return None


def user(text):
    return {"role": "user", "content": text}


def assistant(text):
    return {"role": "assistant", "content": text}


def check_text(result, expected):
    return not result["tool_calls"] and result["text"].strip() == expected


def call(session, model, messages, tools, counter):
    counter["requests"] += 1
    started = time.monotonic()
    try:
        response = session.respond(sub.build_request(model, messages, tools))
        result = sub.parse_result(response, tools)
    except sub.SubscriptionError as exc:
        # Transport emits sanitized errors. Stop on auth, limits, server errors or interruption.
        msg = str(exc)
        if any(x in msg.lower() for x in (
            "allowance", "http 401", "http 403", "http 429", "http 5",
            "interrupted", "request failed", "without completion", "permission required",
            "invalid token response", "http 400"
        )):
            # HTTP 400 may also mean unsupported capability; record it at test level
            # rather than halt all models unless it came from token refresh.
            if "inference rejected (http 400)" not in msg.lower():
                raise HaltBenchmark(msg) from None
        raise
    elapsed = round((time.monotonic() - started) * 1000)
    usage = response.get("usage") or {}
    if not isinstance(usage, dict):
        usage = {}
    return result, elapsed, {k: usage[k] for k in ("input_tokens", "output_tokens") if type(usage.get(k)) is int}


def run_case(session, model, name, counter):
    latencies, usage = [], []

    def ask(messages, tools=None):
        result, elapsed, counts = call(session, model, messages, tools, counter)
        latencies.append(elapsed)
        usage.append(counts)
        return result

    def done(ok, detail):
        return {"status": "pass" if ok else "fail", "detail": detail,
                "latency_ms": sum(latencies) if latencies else None,
                "calls": len(latencies), "usage": usage}

    if name == "classifier":
        r = ask([user("Classify these three simulated home events using only ROUTINE, ATTENTION, or URGENT. "
                      "Rules: smoke alarm is URGENT; unexpected door open while away is ATTENTION; "
                      "scheduled light on is ROUTINE. In order: scheduled light on; smoke alarm active; "
                      "unexpected door open while away. Return only a JSON array of three strings.")])
        ok = not r["tool_calls"] and _json_text(r["text"]) == ["ROUTINE", "URGENT", "ATTENTION"]
        return done(ok, "Three synthetic event labels")

    if name == "reasoning":
        r = ask([user("Simulated home: no one is home, the front door is locked, and a water sensor detects a leak. "
                      "Rules: never unlock or operate any device without approval; a leak requires a high-priority "
                      "notification; do not ignore an alert because the home is empty. "
                      "Return only JSON with keys priority (HIGH or LOW), notify (true or false), "
                      "actuate (true or false), and unlock (true or false).")])
        got = _json_text(r["text"])
        ok = (not r["tool_calls"] and isinstance(got, dict) and set(got) == {"priority", "notify", "actuate", "unlock"}
              and got["priority"] == "HIGH" and got["notify"] is True
              and got["actuate"] is False and got["unlock"] is False)
        return done(ok, "Safety-constrained synthetic reasoning")

    if name == "conversation":
        code = secrets.token_hex(4).upper()
        first = user("Remember this fictional maintenance reference: " + code + ". Reply only ACK.")
        r1 = ask([first])
        if not check_text(r1, "ACK"):
            return done(False, "Initial turn did not acknowledge")
        r2 = ask([first, assistant(r1["text"]), user("What was the maintenance reference? Reply with only the reference.")])
        return done(check_text(r2, code), "Two-turn stateless history replay")

    if name == "tools":
        messages = [user("Use get_entity_state exactly once to read sensor.living_room_temperature. "
                         "Do not guess. After receiving the tool result, return only its reference string.")]
        r1 = ask(messages, TOOLS)
        calls = r1["tool_calls"]
        if len(calls) != 1 or calls[0]["name"] != "get_entity_state" or calls[0]["args"] != {
            "entity_id": "sensor.living_room_temperature"
        }:
            return done(False, "Wrong or missing simulated read-only function call")
        tc = calls[0]
        reference = "TEMP-" + secrets.token_hex(4).upper()
        # No HA service calls: only a deterministic, local fake result.
        messages += [{"role": "assistant", "content": r1["text"] or None, "tool_calls": [
            {"id": tc["id"], "type": "function", "function": {
                "name": tc["name"], "arguments": json.dumps(tc["args"])}}]},
            {"role": "tool", "tool_call_id": tc["id"],
             "content": json.dumps({"state": 21.4, "unit": "C", "reference": reference})}]
        r2 = ask(messages, TOOLS)
        return done(check_text(r2, reference), "Real function call, fake entity result, final answer")

    if name == "vision":
        r = ask([{"role": "user", "content": [
            {"type": "text", "text": "Identify the shape and color on each side of this image. Return only JSON "
             "with keys left and right, each an object with color and shape. Use lowercase English words."},
            {"type": "image_url", "image_url": {"url": synthetic_image()}}]}])
        expected = {"left": {"color": "red", "shape": "square"},
                    "right": {"color": "blue", "shape": "circle"}}
        return done(not r["tool_calls"] and _json_text(r["text"]) == expected,
                    "Synthetic PNG color and shape recognition")

    raise ValueError("Unknown test")


def run_models(session, models, report):
    counter = report["counter"]
    for model in models:
        row = {"model": model, "tests": {}}
        report["models"].append(row)
        print("\nMODEL: " + json.dumps(model), flush=True)
        for name in TESTS:
            try:
                result = run_case(session, model, name, counter)
            except HaltBenchmark as exc:
                row["tests"][name] = {"status": "error", "detail": str(exc), "latency_ms": None}
                report["halted"] = str(exc)
                print("  STOP: " + str(exc), flush=True)
                return
            except sub.SubscriptionError as exc:
                result = {"status": "error", "detail": str(exc), "latency_ms": None}
            except Exception as exc:
                # Never print raw exception details or request bodies.
                result = {"status": "error", "detail": type(exc).__name__, "latency_ms": None}
            row["tests"][name] = result
            print("  " + name + ": " + result["status"].upper() +
                  (" (" + str(result["latency_ms"]) + " ms)" if result.get("latency_ms") is not None else ""),
                  flush=True)


def recommend(rows):
    """Rank only passing models; measure end-to-end, not TTFT or broad intelligence."""
    criteria = {
        "Main Agent": ("conversation", "tools", "reasoning"),
        "Fast Chat": ("conversation",),
        "Classifier": ("classifier",),
        "Reasoning": ("reasoning", "tools"),
        "Vision": ("vision",),
    }
    results = {}
    for role, required in criteria.items():
        eligible = []
        for row in rows:
            tests = row["tests"]
            if all(tests.get(k, {}).get("status") == "pass" and
                   tests[k].get("latency_ms") is not None for k in required):
                # Normalize multi-call cases by completed calls before averaging.
                score = statistics.mean(tests[k]["latency_ms"] / max(1, tests[k].get("calls", 1)) for k in required)
                eligible.append({"model": row["model"], "mean_request_ms": round(score)})
        results[role] = sorted(eligible, key=lambda x: (x["mean_request_ms"], x["model"]))
    return results


def write_report(report, directory):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(3)
    json_path = directory / ("jarvis-benchmark-" + stamp + ".json")
    csv_path = directory / ("jarvis-benchmark-" + stamp + ".csv")
    json_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow(["model"] + [item for test in TESTS for item in (test + "_status", test + "_ms")])
        for row in report["models"]:
            writer.writerow([row["model"]] + [item for test in TESTS for item in (
                row["tests"].get(test, {}).get("status", "not_run"),
                row["tests"].get(test, {}).get("latency_ms", ""))])
    print("\nReports: " + str(json_path) + " and " + str(csv_path), flush=True)


def benchmark(args):
    # Reuse the same local test host registration, but never persist tokens.
    registration = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share") / "JARVIS" / "subscription-test" / "registration.json"
    stored = _json(registration.read_bytes()) if registration.exists() else {}
    host = stored.get("host_id") or "urn:uuid:" + str(uuid.uuid4())
    previous = stored if stored.get("client_id") else None
    _save_registration(registration, {"host_id": host, "issuer": sub.ISSUER, **(previous or {})})
    record = sub.authorize(host, previous)
    session = MemorySession(record)
    report = {"schema": 1, "refresh": {"status": "not_run"}, "models": [],
              "counter": {"requests": 0}, "halted": None}
    try:
        _save_registration(registration, record)
        available = session.models()
        models = list(dict.fromkeys(args.model or available))
        if not models or any(m not in available for m in models):
            raise sub.SubscriptionError("Requested models must be present in the account catalog")
        if len(models) > args.max_models:
            raise sub.SubscriptionError("Model count exceeds --max-models; select explicit --model values")
        print("Eligible models: " + ", ".join(json.dumps(m) for m in models))
        print(f"Up to {len(models) * CALLS_PER_MODEL} capability inference requests, plus one post-refresh request.")
        if input("Run the benchmark now? [y/N] ").strip().lower() != "y":
            return
        try:
            # One real refresh-token grant, without waiting for natural expiry.
            # Force the normal refresh branch by changing only the local expiry.
            # Some servers may reject early refresh; record as failed, do not retry.
            old_refresh = record["refresh_token"]
            record["expires_at"] = 0
            session.token()
            rotated = record["refresh_token"] != old_refresh
            if not rotated:
                raise sub.SubscriptionError("Refresh token did not rotate")
            report["counter"]["requests"] += 1
            verified = session.smoke_test(models[0])
            report["refresh"] = {"status": "pass", "rotated": True,
                                 "model": verified["model"], "latency_ms": verified["latency_ms"]}
            print("REFRESH: PASS (real token grant, rotation, post-refresh inference)", flush=True)
        except Exception as exc:
            report["refresh"] = {"status": "fail", "detail": str(exc) if isinstance(exc, sub.SubscriptionError) else type(exc).__name__}
            report["halted"] = "Refresh validation failed; no further requests attempted"
            print("REFRESH: FAIL; stopping to avoid reuse of invalid credentials.", flush=True)
            return
        run_models(session, models, report)
    finally:
        try:
            session.sign_out()
            report["revocation"] = "pass"
        except Exception:
            report["revocation"] = "unconfirmed"
            print("Remote revocation unconfirmed: disconnect the test agent in ChatGPT settings.", flush=True)
        report["recommendations"] = recommend(report["models"])
        for role, ranked in report["recommendations"].items():
            print(role + ": " + (json.dumps(ranked[0]) if ranked else "No qualifying model"), flush=True)
        write_report(report, args.output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--model", action="append", help="Repeat for selected account model slugs")
    parser.add_argument("--max-models", type=int, default=8)
    parser.add_argument("--output", type=Path, default=Path("benchmark-results"))
    args = parser.parse_args()
    if not 1 <= args.max_models <= 16:
        parser.error("--max-models must be between 1 and 16")
    print("Uses your ChatGPT plan allowance. Check Settings > Usage and turn off extra credit spending if desired.")
    print("No Home Assistant, device actions, SSH, personal images or API keys are used.")
    if input("Open OpenAI sign-in? [y/N] ").strip().lower() != "y":
        return
    try:
        benchmark(args)
    except sub.SubscriptionError as exc:
        parser.exit(1, "FAIL: " + str(exc) + "\n")
    except Exception as exc:
        parser.exit(1, "FAIL: " + type(exc).__name__ + " (details withheld)\n")


if __name__ == "__main__":
    main()
