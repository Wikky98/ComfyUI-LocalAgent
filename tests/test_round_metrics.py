"""Offline stream, engine and local retention checks."""
import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_turn_metrics as base
import round_metrics as rm
from turn_metrics import TurnMetrics


class RoundTests(unittest.TestCase):
    def setUp(self):
        self.trace = rm.RoundTrace("turn_123456abcdef", [{"name": "get_canvas"}])
        self.trace.begin("secret", [{"role": "user", "text": "secret"}], False)

    def test_openai_tool_before_text(self):
        ev = base.MetricsTests().provider([
            {"choices": [{"delta": {"role": "assistant"}}]},
            {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "a",
                "function": {"name": "get_canvas", "arguments": "{}"}}]}}]},
            {"choices": [{"delta": {"content": "later"}}]}])
        self.assertEqual(ev.first_delta[1], "tool")

    def test_anthropic_tool_only(self):
        ev = base.MetricsTests().provider([
            {"type": "content_block_start", "index": 0,
             "content_block": {"type": "tool_use", "name": "get_canvas", "id": "a"}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_stop"}], "anthropic")
        self.assertEqual(ev.first_delta[1], "tool")

    def test_provider_empty(self):
        self.assertIsNone(base.MetricsTests().provider([{"usage": {}}]).first_delta)

    def test_clocks(self):
        t = self.trace
        t.start = 10
        with patch.object(rm.time, "monotonic", side_effect=[10.2, 11, 12, 12.5, 13]):
            t.observe(SimpleNamespace(kind="thinking_delta", text="abc"))
            t.observe(SimpleNamespace(kind="text_delta", text="xy"))
            t.observe(SimpleNamespace(kind="usage", first_delta=(10.1, "tool")))
            t.end_stream("stop", {})
            t.start_tool("get_canvas")
            t.stop_tool()
            t.result({}, 7, "ok")
            t.close()
        r = t.row
        self.assertEqual((r["thinking_chars"], r["text_chars"]), (3, 2))
        self.assertEqual((r["first_kind"], r["first_delta_ms"]), ("tool", 100))
        self.assertEqual((r["llm_ms"], r["tools"][0]["tool_ms"], r["round_ms"]), (1000, 500, 3000))

    def test_missing_and_zero(self):
        t = self.trace
        t.end_stream("stop", {"input_tokens": False, "output_tokens": 0})
        self.assertIsNone(t.row["total_tokens"])
        self.assertEqual(t.row["output_tokens"], 0)
        t.begin("", [], True)
        t.end_stream("stop", {"input_tokens": 2, "output_tokens": 0})
        self.assertEqual(t.row["total_tokens"], 2)

    def test_context(self):
        t = self.trace
        t.start_tool("get_canvas")
        t.result({}, 75000, "ok")
        self.assertEqual(t.row["tools"][0]["context_chars"], 64000)
        self.assertGreater(t.row["catalog_chars"], 0)
        t.begin("", [{"role": "tool", "text": "abc"}, {"role": "user", "text": "xy"}], True)
        self.assertEqual((t.row["catalog_chars"], t.row["message_text_chars"],
                          t.row["prior_tool_chars"]), (0, 5, 3))

    def test_private_fields(self):
        t = rm.RoundTrace("secret", [{"name": "get_canvas", "description": "secret"}])
        t.begin("secret", [{"text": "secret"}], False)
        t.observe(SimpleNamespace(kind="text_delta", text="secret"))
        t.end_stream("secret", {})
        t.start_tool("secret")
        t.result({"error": "secret"}, 42, "secret")
        logger = Mock()
        with patch.object(rm, "_append") as write:
            t.emit(logger, TurnMetrics(), "secret")
        self.assertNotIn("secret", str(logger.mock_calls) + json.dumps(write.call_args.args[1]))

    def test_interrupted_tool(self):
        t = self.trace
        t.end_stream("tool_calls", {})
        t.start_tool("get_canvas")
        t.close("interrupted")
        self.assertEqual(t.row["tools"][0]["outcome"], "cancelled")
        self.assertEqual(t.row["finish"], "tool_calls")

    def test_opt_in_and_rotation(self):
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            record = {"turn": self.trace.turn}
            rm._append(folder, record)
            self.assertFalse(list(folder.iterdir()))
            (folder / "telemetry.enabled").touch()
            with patch.object(rm, "_CAP", 45):
                for i in range(3):
                    rm._append(folder, dict(record, index=i))
            self.assertEqual(json.loads((folder / "rounds.jsonl").read_text())["index"], 2)
            self.assertEqual(json.loads((folder / "rounds.jsonl.1").read_text())["index"], 1)

    def replay(self, cancel=False, error=None):
        mod, _ = base.integrity.IntegrityTests().engine()
        module = importlib.import_module(mod.__package__ + ".round_metrics")
        with patch.object(module, "_append", side_effect=error) as write:
            log, usage = base.MetricsTests().replay(cancel)
        return log, usage, write.call_args.args[1]

    def test_engine_two_rounds(self):
        log, usage, record = self.replay()
        first, last = record["rounds"]
        self.assertEqual(first["tools"][0]["outcome"], "blocked")
        self.assertEqual(first["requested"], 1)
        self.assertEqual(first["tools"][0]["context_chars"], last["prior_tool_chars"])
        self.assertEqual(first["total_tokens"] + last["total_tokens"], usage["total_tokens"])
        self.assertNotIn("private prompt", json.dumps(record))
        self.assertIn("llamadas_LLM=2", log)

    def test_cancel_stream(self):
        _, _, record = self.replay(True)
        self.assertEqual(record["rounds"][0]["finish"], "cancelled")
        self.assertIsNone(record["rounds"][0]["total_tokens"])

    def test_file_error_preserves_usage(self):
        log, usage, _ = self.replay(error=OSError("disk"))
        self.assertIn("Estado=complete", log)
        self.assertEqual(usage["total_tokens"], 24)
