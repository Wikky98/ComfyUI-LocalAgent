"""One-round completion, using the real verifier and simulated provider events."""
import asyncio
import importlib
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_action_verification as av
import test_response_integrity as integrity
from action_verification import verify_graph_action
from verified_reply import inspected_reply, verified_reply

PROMPT = ("Modificá exclusivamente el ancho del nodo ImageScale ID 5 de 1600 a 1536.\n\n"
          "Conservá todas las conexiones existentes.\nNo ejecutes el workflow.\n\n"
          "Informame únicamente el resultado de la modificación.")


class ReplyTests(unittest.TestCase):
    def setUp(self):
        self.args = dict(node_id=5, widget_name="width", value=1536)
        self.before = av.snap({"5": av.node("ImageScale", widgets={"width": 1600.0})})
        self.after = av.snap({"5": av.node("ImageScale", widgets={"width": 1536.0})}, seq=8)
        self.report = verify_graph_action("set_widget", self.args, {}, av.meta(),
                                          self.before, self.after, "A")

    def reply(self, text=PROMPT, **extras):
        return verified_reply(dict(content=text, **extras), self.args, self.report,
                              self.before, self.after)

    def test_actual_request(self):
        self.assertIn("1600 a 1536", self.reply())

    def test_height(self):
        self.args.update(node_id="5", widget_name="height")
        for snap in (self.before, self.after):
            w = snap["nodes"]["5"]["widgets"]
            w["height"] = w.pop("width")
        self.report = verify_graph_action("set_widget", self.args, {}, av.meta(),
                                          self.before, self.after, "A")
        self.assertIn("alto", self.reply("Cambiá el alto del nodo ImageScale ID 5 a 1536."))

    def test_extra_work(self):
        for extra in (" Ejecutá el workflow.", " Explicame el resultado.", " y el alto a 720",
                      " Después agregá un PreviewImage."):
            self.assertIsNone(self.reply(PROMPT + extra))
        self.assertIsNone(self.reply("Si hay 8 enlaces, " + PROMPT))

    def test_attachments(self):
        self.assertIsNone(self.reply(attachments=["a"]))
        self.assertIsNone(self.reply(workflow_references=["a"]))

    def test_mismatched_request(self):
        for old, new in (("1600", "1280"), ("1536", "1920"), ("ID 5", "ID 6"),
                         ("ancho", "alto"), ("ImageScale", "KSampler")):
            self.assertIsNone(self.reply(PROMPT.replace(old, new)))

    def test_wrong_type(self):
        self.after["nodes"]["5"]["type"] = "Other"
        self.assertIsNone(self.reply())

    def test_stale_snapshot(self):
        for key, value in (("seq", 9), ("lineage_seq", 3), ("workflow_id", "B"),
                           ("links", {"1": []})):
            with patch.dict(self.after, {key: value}):
                self.assertIsNone(self.reply())

    def test_status(self):
        for status in ("failed", "cancelled", "no_change", "unverified", "unexpected_changes"):
            self.report["status"] = status
            self.assertIsNone(self.reply())

    def test_argument_types(self):
        for value in (True, "1536", 1600):
            self.args["value"] = value
            self.assertIsNone(self.reply())

    def replay(self, text=PROMPT, blocked=False, race=False, reads=0, inspection=None,
               read_tool="get_canvas"):
        mod, engine = integrity.IntegrityTests().engine()
        llm = importlib.import_module(mod.__package__ + ".llm_client")
        calls, events, saved = [], [], {}
        async def stream(**kwargs):
            calls.append(1)
            if len(calls) <= reads:
                yield llm.StreamEvent(kind="tool_call", tool_call=llm.ToolCallChunk(
                    f"read{len(calls)}", read_tool, {"node_ids": [5]}))
            elif len(calls) == reads + 1:
                yield llm.StreamEvent(kind="tool_call", tool_call=llm.ToolCallChunk(
                    "a", "set_widget", self.args))
            else:
                yield llm.StreamEvent(kind="text_delta", text="Respuesta del modelo.")
            yield llm.StreamEvent(kind="usage", usage={"input_tokens": 9, "output_tokens": 1,
                                                       "total_tokens": 10})
            yield llm.StreamEvent(kind="done", finish_reason="tool_calls" if len(calls) <= reads + 1 else "stop")

        async def execute(*args):
            if args[0] == read_tool:
                result = {"workflow_id": "A", "seq": 7, "nodes": []}
                result.update(inspection or {})
                return result, {}
            if blocked:
                return {"error": "blocked", "protection_blocked": True}, {}
            return {"ok": True}, av.meta()

        async def broadcast(event):
            events.append(event)

        snaps = iter([self.before, self.before if blocked else self.after,
                      dict(self.after, seq=9) if race else self.after])
        engine.crdt = SimpleNamespace(capture_action_snapshot=lambda _: next(snaps),
            protection_status=lambda _: dict(node_ids=[], preserve_existing_links=True,
                execution_blocked=True, status="active", blocked_count=int(blocked)))
        engine.broadcast = broadcast
        engine._active_turns = {}
        engine._comfy_base_url = "http://127.0.0.1"
        engine.storage = SimpleNamespace(get_messages=lambda _: [dict(role="user",
            status="complete", content={"text": text})],
            update_message=lambda mid, **kw: saved.update(kw), update_thread_meta=lambda *a, **kw: None)
        engine._build_system_prompt = lambda *a: ""
        with patch.object(mod, "stream_llm", stream), patch.object(mod, "execute_tool", execute), \
                patch.object(mod, "validate_canvas", return_value={"status": "incomplete"}), \
                self.assertLogs(mod.logger, "INFO") as logs:
            asyncio.run(engine._run_turn(mod.ActiveTurn("t", "turn", "m"), "A", {"content": text}))
        self.assertEqual(saved["status"], "complete")
        self.assertEqual(events[-1]["data"]["usage"]["total_tokens"], len(calls)*10)
        return len(calls), saved["content"]["text"], str(logs.output)

    def test_engine_local_reply(self):
        count, text, logs = self.replay()
        self.assertEqual(count, 1)
        self.assertIn('"local_reply":true', logs)
        for item in ("1600 a 1536", "Grafo incompleto", "Acciones registradas", "Protección temporal"):
            self.assertEqual(text.count(item), 1)

    def test_engine_compound(self):
        self.assertEqual(self.replay(PROMPT + " También explicá el cambio.")[0], 2)

    def test_engine_race(self):
        self.assertEqual(self.replay(race=True)[0], 2)

    def test_engine_blocked(self):
        count, text, logs = self.replay(blocked=True)
        self.assertEqual(count, 2)
        self.assertNotIn("local_reply", logs)
        self.assertNotIn("1600 a 1536", text)

    def test_canvas_then_edit(self):
        count, text, logs = self.replay(reads=1)
        self.assertEqual(count, 2)
        self.assertEqual(logs.count('"local_reply":true'), 1)
        self.assertIn("llamadas_LLM=2", logs)
        self.assertIn("ediciones_verificadas=1", logs)
        for item in ("1600 a 1536", "Grafo incompleto", "Acciones registradas", "Protección temporal"):
            self.assertEqual(text.count(item), 1)

    def test_read_failure(self):
        for key in ("error", "cancelled", "protection_blocked"):
            with self.subTest(key=key):
                self.assertEqual(self.replay(reads=1, inspection={key: True})[0], 3)

    def test_read_identity(self):
        for item in ({"workflow_id": "B"}, {"seq": None}, {"seq": 6}):
            self.assertEqual(self.replay(reads=1, inspection=item)[0], 3)

    def test_read_compound(self):
        self.assertEqual(self.replay(PROMPT + " Explicá el cambio.", reads=1)[0], 3)

    def test_read_then_blocked(self):
        self.assertEqual(self.replay(reads=1, blocked=True)[0], 3)

    def test_read_then_race(self):
        self.assertEqual(self.replay(reads=1, race=True)[0], 3)

    def test_other_tool_or_extra_read(self):
        self.assertEqual(self.replay(reads=1, read_tool="search_nodes")[0], 3)
        self.assertEqual(self.replay(reads=2)[0], 4)

    def already_set(self):
        self.before["nodes"]["5"]["widgets"]["width"] = 1536.0
        self.report = verify_graph_action("set_widget", self.args, {}, av.meta(),
                                          self.before, self.after, "A")
        self.assertEqual(self.report["reason"], "requested_state_already_present")

    def test_no_change_direct(self):
        self.already_set()
        count, text, logs = self.replay(PROMPT.replace(" de 1600", ""))
        self.assertEqual(count, 1)
        self.assertIn('"local_outcome":"no_change"', logs)
        self.assertIn('"local_reply":true', logs)
        self.assertIn("ediciones_verificadas=0", logs)
        self.assertNotIn("actualizado", text)
        for item in ("ya era 1536", "Grafo incompleto", "Acciones registradas", "Protección temporal"):
            self.assertEqual(text.count(item), 1)

    def test_no_change_stale_source(self):
        self.already_set()
        count, text, logs = self.replay()
        self.assertEqual(count, 1)
        self.assertIn("ya era 1536", text)
        self.assertIn("(1600) no coincidía", text)
        self.assertNotIn("de 1600 a 1536", text)

    def test_no_change_after_read(self):
        self.already_set()
        count, text, logs = self.replay(reads=1)
        self.assertEqual(count, 2)
        self.assertIn("ya era 1536", text)
        self.assertIn('"local_outcome":"no_change"', logs)

    def test_no_change_without_evidence(self):
        self.after["nodes"]["5"]["widgets"]["width"] = 1600
        count, text, logs = self.replay()
        self.assertEqual(count, 2)
        self.assertNotIn("local_reply", logs)
        self.assertNotIn("ya era", text)

    def test_no_change_bad_report(self):
        self.already_set()
        for change in ({"reason": "no_graph_change_observed"}, {"graph_changed": True},
                       {"graph_changed": None}, {"protection_blocked": True}, {"status": "verified"}):
            with patch.dict(self.report, change):
                self.assertIsNone(self.reply())

    def test_no_change_race(self):
        self.already_set()
        self.assertEqual(self.replay(race=True)[0], 2)
        self.assertEqual(self.replay(reads=1, inspection={"seq": 6})[0], 3)

    def test_no_change_conflicting_value(self):
        self.already_set()
        self.after["nodes"]["5"]["widgets"]["width"] = 1280
        self.assertIsNone(self.reply())

    def test_no_change_compound(self):
        self.already_set()
        self.assertEqual(self.replay(PROMPT + " Agregá otro nodo.")[0], 2)

    def test_no_change_blocked(self):
        self.already_set()
        count, text, logs = self.replay(blocked=True)
        self.assertEqual(count, 2)
        self.assertNotIn("local_reply", logs)

    def test_verified_outcome(self):
        self.assertIn('"local_outcome":"verified"', self.replay()[2])

    def inspection(self, **changes):
        return dict({"workflow_id": "A", "seq": 7, "nodes": [
            {"type": "ImageScale", "id": 5, "widgets": {"width": 1536.0}}]}, **changes)

    def test_local_read_only(self):
        self.already_set()
        text = PROMPT.replace(" de 1600", "")
        count, answer, logs = self.replay(text, reads=1, inspection=self.inspection())
        self.assertEqual(count, 1)
        self.assertIn('"local_outcome":"already_present"', logs)
        self.assertIn("ediciones_verificadas=0", logs)
        self.assertNotIn('"name":"set_widget"', logs)
        for marker in ("ya era 1536", "Grafo incompleto", "Acciones registradas",
                       "ninguna edición ni ejecución", "Protección temporal"):
            self.assertEqual(answer.count(marker), 1)

    def test_read_stale_start_value(self):
        self.already_set()
        count, answer, _ = self.replay(reads=1, inspection=self.inspection())
        self.assertEqual(count, 1)
        self.assertIn("(1600) no coincidía", answer)

    def test_read_different_value_continues_edit(self):
        data = self.inspection()
        data["nodes"][0]["widgets"]["width"] = 1600
        count, answer, logs = self.replay(reads=1, inspection=data)
        self.assertEqual(count, 2)
        self.assertIn('"local_outcome":"verified"', logs)
        self.assertIn("1600 a 1536", answer)

    def test_read_summary_not_enough(self):
        body = {"content": PROMPT}
        for snap in (None, self.before, dict(self.after, seq=9),
                     dict(self.after, seq=7, workflow_id="B")):
            self.assertIsNone(inspected_reply(body, self.inspection(), lambda: snap))

    def test_read_missing_or_ambiguous_target(self):
        row = self.inspection()["nodes"][0]
        for rows in (None, [], [row, row], [dict(row, id=6)], [dict(row, type="Other")],
                     [dict(row, widgets={"width": "1536"})], [dict(row, widgets=None)]):
            self.assertIsNone(inspected_reply({"content": PROMPT}, self.inspection(nodes=rows),
                                              lambda: self.fail("Unexpected snapshot")))

    def test_read_extra_task(self):
        self.already_set()
        for body in ({"content": PROMPT + " Explicá el cambio."},
                     {"content": PROMPT, "attachments": ["a"]},
                     {"content": PROMPT, "workflow_references": ["A"]}):
            self.assertIsNone(inspected_reply(body, self.inspection(), lambda: self.before))

    def test_read_height(self):
        self.before["nodes"]["5"]["widgets"] = {"height": 1536}
        data = self.inspection()
        data["nodes"][0]["widgets"] = {"height": 1536}
        body = {"content": PROMPT.replace("ancho", "alto")}
        self.assertIn("alto ya era 1536", inspected_reply(body, data, lambda: self.before))

    def test_read_error_never_confirms(self):
        self.already_set()
        for key in ("error", "protection_blocked", "cancelled"):
            count, answer, logs = self.replay(reads=1, inspection=self.inspection(**{key: True}))
            self.assertEqual(count, 3)
            self.assertNotIn("local_reply", logs)
