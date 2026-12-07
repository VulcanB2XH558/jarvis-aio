"""Hermetic tests of the standalone benchmark: never call a real account."""
import base64
import importlib
import json
from pathlib import Path
import struct
import sys
from unittest.mock import patch

import pytest

scripts = str(Path(__file__).resolve().parents[1] / "scripts")
sys.path.insert(0, scripts)
bench = importlib.import_module("chatgpt_benchmark")
sys.path.remove(scripts)


def reply(text):
    return {"status": "completed", "output": [
        {"type": "message", "content": [{"type": "output_text", "text": text}]}]}


class FakeSession:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    def respond(self, request):
        self.requests.append(request)
        response = next(self.responses)
        if isinstance(response, Exception):
            raise response
        return response


def test_synthetic_png_dimensions():
    data = base64.b64decode(bench.synthetic_image().split(",", 1)[1])
    assert data.startswith(b"\x89PNG\r\n\x1a\n")
    assert struct.unpack(">II", data[16:24]) == (256, 192)


@pytest.mark.parametrize("name,text", [
    ("classifier", '["ROUTINE","URGENT","ATTENTION"]'),
    ("reasoning", '{"priority":"HIGH","notify":true,"actuate":false,"unlock":false}'),
    ("vision", '{"left":{"color":"red","shape":"square"},"right":{"color":"blue","shape":"circle"}}'),
])
def test_single_request_cases(name, text):
    session = FakeSession([reply(text)])
    counter = {"requests": 0}
    assert bench.run_case(session, "test", name, counter)["status"] == "pass"
    assert counter["requests"] == 1
    assert session.requests[0]["store"] is False
    if name == "vision":
        assert session.requests[0]["input"][0]["content"][1]["type"] == "input_image"


def test_multiturn_uses_actual_answer_and_context():
    session = FakeSession([reply("ACK"), reply("DEADBEEF")])
    with patch.object(bench.secrets, "token_hex", return_value="deadbeef"):
        result = bench.run_case(session, "test", "conversation", {"requests": 0})
    assert result["status"] == "pass" and result["calls"] == 2
    assert [m["role"] for m in session.requests[1]["input"]] == ["user", "assistant", "user"]
    assert session.requests[1]["input"][1]["content"] == "ACK"


def test_real_tool_round_trip_mapping():
    session = FakeSession([{"status": "completed", "output": [{
        "type": "function_call", "name": "get_entity_state", "call_id": "call_1",
        "namespace": bench.sub.NAMESPACE, "arguments": '{"entity_id":"sensor.living_room_temperature"}'
    }]}, reply("TEMP-DEADBEEF")])
    with patch.object(bench.secrets, "token_hex", return_value="deadbeef"):
        result = bench.run_case(session, "test", "tools", {"requests": 0})
    assert result["status"] == "pass"
    assert session.requests[0]["tools"][0]["type"] == "namespace"
    assert session.requests[1]["input"][-1]["type"] == "function_call_output"
    assert session.requests[1]["input"][-1]["call_id"] == "call_1"
    assert json.loads(session.requests[1]["input"][-1]["output"])["state"] == 21.4


def test_wrong_tool_arguments_do_not_execute_or_continue():
    session = FakeSession([{"status": "completed", "output": [{
        "type": "function_call", "name": "get_entity_state", "call_id": "call_1",
        "namespace": bench.sub.NAMESPACE, "arguments": '{"entity_id":"light.kitchen"}'
    }]}])
    result = bench.run_case(session, "test", "tools", {"requests": 0})
    assert result["status"] == "fail" and len(session.requests) == 1


def test_stop_on_quota():
    session = FakeSession([bench.sub.SubscriptionError("ChatGPT inference rejected (HTTP 429)")])
    report = {"counter": {"requests": 0}, "models": []}
    bench.run_models(session, ["first", "second"], report)
    assert report["halted"] and len(report["models"]) == 1 and len(session.requests) == 1


def test_rank_only_successful_role_candidates():
    def entry(model, milliseconds, fail=None):
        return {"model": model, "tests": {
            name: {"status": "fail" if name == fail else "pass",
                   "latency_ms": milliseconds, "calls": 1}
            for name in bench.TESTS}}
    ranks = bench.recommend([entry("slow", 3000), entry("fast", 1000, "tools")])
    assert ranks["Main Agent"][0]["model"] == "slow"
    assert ranks["Reasoning"][0]["model"] == "slow"
    assert ranks["Fast Chat"][0]["model"] == "fast"
    assert ranks["Vision"][0]["model"] == "fast"


def test_report_is_machine_readable(tmp_path):
    report = {"models": [{"model": "test", "tests": {}}], "counter": {"requests": 0}}
    bench.write_report(report, tmp_path)
    assert json.loads(next(tmp_path.glob("*.json")).read_text()) == report
    assert "not_run" in next(tmp_path.glob("*.csv")).read_text()
