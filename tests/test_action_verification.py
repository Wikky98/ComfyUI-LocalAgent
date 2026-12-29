"""Offline postcondition tests; the optional real CRDT test requires pycrdt."""
import asyncio
import copy
import importlib
import importlib.util
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from action_verification import capture, verify_graph_action, verify_run, format_action_footer


def node(typ="KSampler", **fields):
    return {"type": typ, "widgets": {}, "inputs": [], "outputs": [], **fields}


def snap(nodes=None, links=None, seq=7, workflow_id="A", lineage=2, groups=None, definitions=None):
    return {"workflow_id": workflow_id, "seq": seq, "lineage_seq": lineage,
            "nodes": copy.deepcopy(nodes or {}), "links": copy.deepcopy(links or {}),
            "groups": copy.deepcopy(groups or []), "definitions": copy.deepcopy(definitions or {})}


def meta(seq=8, lineage=2, wid="A"):
    return {"workflow_id": wid, "doc_seq": seq, "doc_lineage_seq": lineage, "op_ids": ["op1"]}


class VerificationTests(unittest.TestCase):
    def check(self, name, args, before, after, result=None, correlation=None):
        return verify_graph_action(name, args, result or {}, correlation if correlation is not None else meta(), before, after, "A")

    def test_add_exactly_one(self):
        b = snap({"1": node()})
        a = snap({"1": node(), "2": node("PreviewImage")}, seq=8)
        r = self.check("add_node", {"node_type": "PreviewImage"}, b, a, {"node_id": 2})
        self.assertEqual(r["status"], "verified")
        self.assertEqual(r["changes"]["added_nodes"], ["2"])
        self.assertFalse(r["frontend_acknowledged"])

    def test_add_does_not_hide_extra_change(self):
        b = snap({"1": node(widgets={"seed": 7})})
        a = snap({"1": node(widgets={"seed": 8}), "2": node("PreviewImage")}, seq=8)
        r = self.check("add_node", {"node_type": "PreviewImage"}, b, a, {"node_id": 2})
        self.assertEqual(r["status"], "unexpected_changes")
        self.assertEqual(r["changes"]["node_fields"][0]["widgets"], ["seed"])
        self.assertNotIn("value", str(r["changes"]))

    def test_add_wrong_type(self):
        r = self.check("add_node", {"node_type": "PreviewImage"}, snap(), snap({"1": node("SaveImage")}, seq=8), {"node_id": 1})
        self.assertEqual(r["status"], "not_confirmed")

    def test_add_claim_without_change(self):
        r = self.check("add_node", {"node_type": "PreviewImage"}, snap(), snap(seq=8), {"node_id": 1})
        self.assertEqual(r["status"], "no_change")
        self.assertFalse(r["graph_changed"])

    def test_revision_race_and_missing_meta(self):
        b = snap()
        a = snap({"1": node("PreviewImage")}, seq=9)
        r = self.check("add_node", {"node_type": "PreviewImage"}, b, a, {"node_id": 1}, meta(seq=9))
        self.assertEqual(r["status"], "unverified")
        self.assertEqual(self.check("add_node", {"node_type": "PreviewImage"}, b, a, {"node_id": 1}, {})["status"], "unverified")

    def test_wrong_workflow_and_unavailable(self):
        args = {"node_type": "PreviewImage"}
        self.assertEqual(self.check("add_node", args, snap(), snap(workflow_id="B", seq=8), {"node_id": 1})["status"], "unverified")
        self.assertEqual(self.check("add_node", args, None, snap(seq=8), {"node_id": 1})["status"], "unverified")

    def test_widget_modified_and_idempotent(self):
        b = snap({"1": node(widgets={"seed": 7})})
        a = snap({"1": node(widgets={"seed": 8})}, seq=8)
        args = {"node_id": 1, "widget_name": "seed", "value": 8}
        self.assertEqual(self.check("set_widget", args, b, a)["status"], "verified")
        r = self.check("set_widget", {**args, "value": 7}, b, snap(b["nodes"], seq=8))
        self.assertEqual(r["status"], "no_change")
        self.assertEqual(r["reason"], "requested_state_already_present")

    def test_widget_wrong_value_or_other_widget(self):
        b = snap({"1": node(widgets={"seed": 7, "cfg": 3})})
        a = snap({"1": node(widgets={"seed": 8, "cfg": 4})}, seq=8)
        args = {"node_id": 1, "widget_name": "seed", "value": 8}
        self.assertEqual(self.check("set_widget", args, b, a)["status"], "unexpected_changes")
        self.assertEqual(self.check("set_widget", {**args, "value": 9}, b, a)["status"], "not_confirmed")

    def test_widget_nested_boolean_diff(self):
        b = snap({"1": node(widgets={"options": {"enabled": True}})})
        a = snap({"1": node(widgets={"options": {"enabled": 1}})}, seq=8)
        r = self.check("set_widget", {"node_id": 1, "widget_name": "options", "value": {"enabled": 1}}, b, a)
        self.assertEqual(r["status"], "verified")

    def test_node_field_and_flags(self):
        b = snap({"1": node(flags={"collapsed": False, "pinned": True})})
        a = snap({"1": node(flags={"collapsed": True, "pinned": True})}, seq=8)
        args = {"node_id": "1", "field": "flags.collapsed", "value": True}
        self.assertEqual(self.check("set_node_field", args, b, a)["status"], "verified")
        a["nodes"]["1"]["flags"]["pinned"] = False
        self.assertEqual(self.check("set_node_field", args, b, a)["status"], "unexpected_changes")

    def link_pair(self):
        b = snap({"1": node("Source", outputs=[{"name": "IMAGE", "links": []}]),
                  "2": node("PreviewImage", inputs=[{"name": "images", "link": None}])})
        a = copy.deepcopy(b)
        a["seq"] = 8
        a["links"]["1"] = [1, 1, 0, 2, 0, "IMAGE"]
        a["nodes"]["1"]["outputs"][0]["links"] = [1]
        a["nodes"]["2"]["inputs"][0]["link"] = 1
        return b, a

    def test_connect_checks_both_slot_references(self):
        b, a = self.link_pair()
        args = {"from_node_id": 1, "from_slot": "IMAGE", "to_node_id": 2, "to_slot": "images"}
        self.assertEqual(self.check("connect", args, b, a, {"link_id": 1})["status"], "verified")
        a["nodes"]["2"]["inputs"][0]["link"] = None
        self.assertEqual(self.check("connect", args, b, a, {"link_id": 1})["status"], "not_confirmed")

    def test_connect_replaces_an_existing_link_and_reports_it(self):
        _, b = self.link_pair()
        b["seq"] = 7
        b["nodes"]["3"] = node("Other", outputs=[{"name": "IMAGE", "links": []}])
        a = copy.deepcopy(b); a["seq"] = 8
        del a["links"]["1"]
        a["links"]["2"] = [2, 3, 0, 2, 0, "IMAGE"]
        a["nodes"]["1"]["outputs"][0]["links"] = []
        a["nodes"]["3"]["outputs"][0]["links"] = [2]
        a["nodes"]["2"]["inputs"][0]["link"] = 2
        args = {"from_node_id": 3, "from_slot": 0, "to_node_id": 2, "to_slot": 0}
        r = self.check("connect", args, b, a, {"link_id": 2})
        self.assertEqual(r["status"], "verified")
        self.assertEqual(r["changes"]["removed_links"], ["1"])

    def test_disconnect(self):
        a, b = self.link_pair()
        b["seq"], a["seq"] = 7, 8
        self.assertEqual(self.check("disconnect", {"link_id": 1}, b, a)["status"], "verified")

    def test_delete_node_and_incident_link(self):
        a, b = self.link_pair()
        b["seq"], a["seq"] = 7, 8
        del a["nodes"]["1"]
        self.assertEqual(self.check("delete_node", {"node_ids": [1]}, b, a)["status"], "verified")
        self.assertEqual(self.check("delete_node", {"node_ids": [1, 99]}, b, a)["status"], "not_confirmed")

    def test_clear(self):
        b = snap({"1": node()}, groups=[{"id": 1}])
        self.assertEqual(self.check("clear_canvas", {}, b, snap(seq=8))["status"], "verified")

    def test_complex_only_observed(self):
        b = snap(groups=[])
        a = snap(groups=[{"id": 1}], seq=8)
        r = self.check("add_group", {"title": "Block"}, b, a)
        self.assertEqual(r["status"], "observed")
        self.assertTrue(r["changes"]["groups_changed"])

    def test_reset_does_not_preserve_id_claims(self):
        b = snap({"1": node()})
        a = snap({"1": node("PreviewImage")}, seq=1, lineage=3)
        r = self.check("load_workflow", {"workflow_id": "saved.json"}, b, a, {"loaded": "saved.json"}, {})
        self.assertEqual(r["status"], "observed")
        self.assertNotIn("changes", r)

    def test_cancel_and_failure_even_with_changes(self):
        b, a = snap(), snap({"1": node()}, seq=8)
        self.assertEqual(self.check("add_node", {}, b, a, {"cancelled": True})["status"], "cancelled")
        r = self.check("add_node", {}, b, a, {"error": "tool failed"})
        self.assertEqual(r["status"], "failed")
        self.assertTrue(r["graph_changed"])

    def test_run_completion_is_not_queue(self):
        base = {"ok": True, "prompt_id": "id"}
        self.assertEqual(verify_run({**base, "queued": True}, "A")["status"], "queued")
        self.assertEqual(verify_run({**base, "status": "still_running"}, "A")["status"], "still_running")
        self.assertEqual(verify_run({**base, "status": {"status_str": "success"}}, "A")["status"], "unverified")
        self.assertEqual(verify_run({**base, "status": {"status_str": "success", "completed": True}}, "A")["status"], "execution_succeeded")
        self.assertEqual(verify_run({**base, "status": {"status_str": "error"}}, "A")["status"], "failed")
        self.assertEqual(verify_run({"cancelled": True}, "A")["status"], "cancelled")

    def test_snapshot_isolation_and_footer(self):
        reads = []
        class Fake:
            def capture_action_snapshot(self, wid):
                reads.append(wid)
                return snap(workflow_id=wid)
        b = capture(Fake(), "A")
        self.assertEqual(reads, ["A"])
        a = snap({"1": node("PreviewImage")}, seq=8)
        r = self.check("add_node", {"node_type": "PreviewImage"}, b, a, {"node_id": 1})
        text = format_action_footer([r])
        self.assertIn("cambio comprobado", text)
        self.assertIn("nodos añadidos: 1 (ID: 1)", text)
        self.assertIn("ninguna edición ni ejecución", format_action_footer([]))

    def test_disconnect_stale_pointer_is_not_verified(self):
        a, b = self.link_pair()
        b["seq"], a["seq"] = 7, 8
        a["nodes"]["2"]["inputs"][0]["link"] = 1
        self.assertEqual(self.check("disconnect", {"link_id": 1}, b, a)["status"], "unexpected_changes")

    def test_connect_unrelated_slot_edit_is_not_verified(self):
        b, a = self.link_pair()
        b["nodes"]["2"]["inputs"].append({"name": "extra", "link": None})
        a["nodes"]["2"]["inputs"].append({"name": "extra", "link": 99})
        args = {"from_node_id": 1, "from_slot": 0, "to_node_id": 2, "to_slot": 0}
        self.assertEqual(self.check("connect", args, b, a, {"link_id": 1})["status"], "unexpected_changes")

    def test_turn_loop_add_and_no_tool(self):
        # Run the actual LocalAgentEngine loop with simulated provider/CRDT/storage.
        from test_workflow_validation import FakeCRDT, CAT, partial, complete
        package = types.ModuleType("_audit_engine_sim")
        package.__path__ = [str(ROOT)]
        sys.modules[package.__name__] = package
        for suffix, attrs in {
            "config": {"load_config": lambda: {"max_tool_rounds": 3},
                       "get_active_profile": lambda cfg: {"base_url": "http://127.0.0.1:1234"}},
            "storage": {"AgentStorage": object},
            "crdt_engine": {"CrdtWorkflowManager": object},
        }.items():
            module = types.ModuleType(package.__name__ + "." + suffix)
            module.__dict__.update(attrs)
            sys.modules[module.__name__] = module
        engine_module = importlib.import_module(package.__name__ + ".agent_engine")
        llm = importlib.import_module(package.__name__ + ".llm_client")
        engine_module.get_local_object_info = lambda: CAT

        class AuditFake(FakeCRDT):
            def capture_action_snapshot(self, wid):
                self.reads.append(wid)
                nodes = {nid: node(value["class_type"]) for nid, value in self.graphs[wid].items()}
                return snap(nodes, seq=self.states[wid].seq, workflow_id=wid, lineage=self.states[wid].lineage_seq)

        engine = object.__new__(engine_module.LocalAgentEngine)
        engine.crdt = AuditFake({"A": partial(), "B": complete()})
        engine._comfy_base_url = "http://127.0.0.1:8188"
        engine._active_turns = {}
        engine._pending_asks = {}
        engine._build_system_prompt = lambda *_: ""
        engine._build_llm_history = lambda *_: [{"role": "user", "text": "Añade un nodo"}]
        saved, events, requests = {}, [], []
        engine.storage = types.SimpleNamespace(
            update_message=lambda _mid, **kw: saved.update(kw),
            update_thread_meta=lambda *_a, **_kw: None,
        )
        async def broadcast(event):
            events.append(event)
        engine.broadcast = broadcast
        async def simulated_tool(name, args, ctx):
            self.assertEqual(ctx.workflow_id, "A")
            ctx.crdt.graphs["A"]["6"] = {"class_type": "PreviewImage", "inputs": {}}
            ctx.crdt.states["A"].seq += 1
            return {"node_id": 6}, meta(seq=ctx.crdt.states["A"].seq, lineage=1)
        engine_module.execute_tool = simulated_tool
        async def simulated_llm(**kwargs):
            requests.append(copy.deepcopy(kwargs["messages"]))
            if len(requests) == 1:
                yield llm.StreamEvent(kind="tool_call", tool_call=llm.ToolCallChunk(id="call1", name="add_node", arguments={"node_type": "PreviewImage"}))
                yield llm.StreamEvent(kind="done", finish_reason="tool_calls")
            else:
                yield llm.StreamEvent(kind="text_delta", text="Hecho.")
                yield llm.StreamEvent(kind="done", finish_reason="stop")
        engine_module.stream_llm = simulated_llm
        async def run():
            active = engine_module.ActiveTurn(thread_id="thread", turn_id="turn", message_id="msg")
            engine._active_turns["thread"] = active
            await engine._run_turn(active, "A", {})
        previous_b = copy.deepcopy(engine.crdt.graphs["B"])
        asyncio.run(run())
        self.assertEqual(saved["status"], "complete")
        self.assertIn("cambio comprobado", saved["content"]["text"])
        self.assertIn("nodos añadidos: 1 (ID: 6)", saved["content"]["text"])
        self.assertTrue(any('"action_verification"' in m.get("text", "") and '"verified"' in m.get("text", "") for m in requests[1]))
        self.assertEqual(engine.crdt.graphs["B"], previous_b)
        self.assertEqual(events[-1]["type"], "agent_message_done")
        self.assertEqual(set(engine.crdt.reads), {"A"})
        # Another final-only answer cannot silently imply it executed a tool.
        asyncio.run(run())
        self.assertIn("ninguna edición ni ejecución", saved["content"]["text"])
        self.assertEqual(len(engine.crdt.graphs["A"]), 6)

    @unittest.skipUnless(importlib.util.find_spec("pycrdt"), "pycrdt is not installed here")
    def test_real_crdt_tools(self):
        package = types.ModuleType("_audit_real_crdt")
        package.__path__ = [str(ROOT)]
        sys.modules[package.__name__] = package
        mod = importlib.import_module(package.__name__ + ".crdt_engine")
        info = {
            "Source": {"input": {"required": {}}, "output": ["IMAGE"]},
            "PreviewImage": {"input": {"required": {"images": ("IMAGE",)}}, "output": []},
        }
        crdt = mod.CrdtWorkflowManager(lambda: info)
        crdt.ensure_seeded("A")
        crdt.ensure_seeded("B")
        other = capture(crdt, "B")
        def perform(name, args, call):
            before = capture(crdt, "A")
            self.assertIsNotNone(before)
            result, frame, op_id = call()
            data = frame["data"]
            corr = {"workflow_id": "A", "op_ids": [op_id], "doc_seq": data["seq"], "doc_lineage_seq": data["lineage_seq"]}
            report = verify_graph_action(name, args, result, corr, before, capture(crdt, "A"), "A")
            self.assertEqual(report["status"], "verified", report)
            return result
        src = perform("add_node", {"node_type": "Source"}, lambda: crdt.agent_add_node("A", "Source"))["node_id"]
        dst = perform("add_node", {"node_type": "PreviewImage"}, lambda: crdt.agent_add_node("A", "PreviewImage"))["node_id"]
        conn = {"from_node_id": src, "from_slot": 0, "to_node_id": dst, "to_slot": 0}
        link = perform("connect", conn, lambda: crdt.agent_connect("A", src, 0, dst, 0))["link_id"]
        perform("set_widget", {"node_id": dst, "widget_name": "label", "value": "hello"}, lambda: crdt.agent_set_widget("A", dst, "label", "hello"))
        perform("disconnect", {"link_id": link}, lambda: crdt.agent_disconnect("A", link))
        perform("delete_node", {"node_ids": [dst]}, lambda: crdt.agent_delete_nodes("A", [dst]))
        self.assertEqual(capture(crdt, "B"), other)


if __name__ == "__main__":
    unittest.main()
