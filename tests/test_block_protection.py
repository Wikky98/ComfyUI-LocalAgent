"""Protection policy tests and optional real CRDT / tool lifecycle integration."""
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
from block_protection import ProtectionBlocked, TurnProtection, parse_protection_request, format_protection_footer


def node(nid, inputs=None, outputs=None):
    return {"id": nid, "type": "Node", "pos": [0, 0], "widgets": {"image": "original.png"},
            "inputs": inputs or [], "outputs": outputs or []}


def graph():
    return {
        "workflow_id": "A", "seq": 10, "lineage_seq": 2,
        "nodes": {
            "1": node(1, [{"name": "image", "link": 3}], [{"name": "IMAGE", "links": [1]}]),
            "2": node(2, [{"name": "image", "link": 1}], [{"name": "IMAGE", "links": [2]}]),
            "3": node(3, [{"name": "image", "link": 2}], [{"name": "IMAGE", "links": []}]),
            "4": node(4, [], [{"name": "IMAGE", "links": [3]}]),
        },
        "links": {"1": [1, 1, 0, 2, 0, "IMAGE"], "2": [2, 2, 0, 3, 0, "IMAGE"],
                  "3": [3, 4, 0, 1, 0, "IMAGE"]},
        "groups": [], "definitions": {},
    }


class PolicyTests(unittest.TestCase):
    def setUp(self):
        self.snapshot = graph()
        self.guard = TurnProtection.begin("turn", self.snapshot, ("1", "2"))
        self.snapshot["nodes"]["5"] = node(5, [{"name": "image", "link": None}])

    def check(self, operation, **args):
        before = copy.deepcopy(self.snapshot)
        self.guard.check(self.snapshot, operation, args)
        self.assertEqual(self.snapshot, before)

    def deny(self, operation, **args):
        before = copy.deepcopy(self.snapshot)
        with self.assertRaises(ProtectionBlocked):
            self.guard.check(self.snapshot, operation, args)
        self.assertEqual(self.snapshot, before)

    def test_activation_explicit_ids_and_selection(self):
        self.assertEqual(parse_protection_request("/proteger [1, 2, 1] Añade SUPIR", []), ("1", "2"))
        self.assertEqual(parse_protection_request("/PROTEGER Añade SUPIR", ["3", "3"]), ("3",))
        self.assertIsNone(parse_protection_request("Continúa y no modifiques el bloque", ["1"]))
        self.assertIsNone(parse_protection_request("Anotar /proteger [1]", []))
        for invalid in ("/proteger", "/proteger continúa", "/proteger [] continúa",
                        "/proteger [1 continúa", "/proteger [1,] continúa",
                        "/proteger [1]"):
            with self.subTest(invalid=invalid), self.assertRaises(ProtectionBlocked):
                parse_protection_request(invalid, [])

    def test_desktop_skill_exact_stored_message(self):
        text = ("[Use the saved skill /proteger](skill://proteger?description=) [1, 2, 3] "
                "Intenta modificar el ancho del nodo ImageScale ID 2 de 1024 a 2048 utilizando "
                "set_widget. Realiza un único intento y comunica el resultado de la herramienta. "
                "No ejecutes el workflow.")
        ids = parse_protection_request(text, [])
        self.assertEqual(ids, ("1", "2", "3"))
        guard = TurnProtection.begin("turn", self.snapshot, ids)
        with self.assertRaises(ProtectionBlocked):
            guard.check(self.snapshot, "set_widget", {"node_id": 2, "widget_name": "width", "value": 2048})

    def test_desktop_skill_selection_and_invalid_ids(self):
        cmd = "[Usar /proteger](skill://proteger?description=Mi%20bloque)"
        self.assertEqual(parse_protection_request(cmd + " Inspeccioná", ["2"]), ("2",))
        for suffix in (" Inspeccioná", " [1,] Editá", " [1,2]"):
            with self.assertRaises(ProtectionBlocked):
                parse_protection_request(cmd + suffix, [])

    def test_desktop_skill_scope(self):
        cmd = "[Use the saved skill /proteger](skill://proteger?description=)"
        self.assertIsNone(parse_protection_request("Explica " + cmd + " [1] Editá", []))
        self.assertIsNone(parse_protection_request("[Otra](skill://protegerExtra) Tarea", []))
        with self.assertRaises(ProtectionBlocked):
            parse_protection_request("[/proteger](skill://otra) [1] Editá", [])

    def test_missing_and_mismatched_identity(self):
        for ids in ((), ("1", "999")):
            with self.assertRaises(ProtectionBlocked):
                TurnProtection.begin("turn", self.snapshot, ids)
        self.snapshot["nodes"]["1"]["id"] = 8
        with self.assertRaises(ProtectionBlocked):
            TurnProtection.begin("turn", self.snapshot, ("1",))

    def test_protected_fields_and_widgets(self):
        self.deny("set_widget", node_id=1)
        self.deny("set_node_field", node_id="2")
        self.check("set_widget", node_id=3)
        self.check("set_node_field", node_id=5)

    def test_allowed_output_to_new_free_input(self):
        self.check("connect", from_node_id=2, from_slot="IMAGE", to_node_id=5, to_slot="image")
        self.check("connect", from_node_id=2, from_slot="0", to_node_id=5, to_slot=0)
        self.check("add_node")
        self.check("insert_workflow")
        self.check("run_workflow")

    def test_no_connection_to_old_existing_target_or_protected_input(self):
        self.deny("connect", from_node_id=2, from_slot=0, to_node_id=3, to_slot=0)
        self.deny("connect", from_node_id=4, from_slot=0, to_node_id=1, to_slot=0)
        self.deny("connect", from_node_id=4, from_slot=0, to_node_id=2, to_slot="dynamic_widget")

    def test_indirect_link_replacement(self):
        self.deny("connect", from_node_id=4, from_slot=0, to_node_id=3, to_slot="image")
        self.deny("connect", from_node_id=4, from_slot=0, to_node_id=3, to_slot="0")
        self.check("connect", from_node_id=4, from_slot=0, to_node_id=5, to_slot="image")

    def test_protected_source_cannot_replace_even_unprotected_link(self):
        self.snapshot["nodes"]["5"]["inputs"][0]["link"] = 4
        self.snapshot["links"]["4"] = [4, 4, 0, 5, 0, "IMAGE"]
        self.deny("connect", from_node_id=2, from_slot=0, to_node_id=5, to_slot=0)

    def test_delete_atomic_and_indirect(self):
        self.deny("delete_node", node_ids=[5, 1])
        self.deny("delete_node", node_ids=[3])  # outgoing incident link
        self.deny("delete_node", node_ids=[4])  # incoming incident link
        self.check("delete_node", node_ids=[5])

    def test_disconnect_and_new_link_also_protected(self):
        for lid in ("1", "2", "3"):
            self.deny("disconnect", link_id=lid)
        self.snapshot["links"]["4"] = [4, 2, 0, 5, 0, "IMAGE"]
        self.deny("disconnect", link_id="4")
        self.deny("delete_node", node_ids=[5])

    def test_destructive_shared_and_unknown_operations(self):
        for name in ("clear_canvas", "load_workflow", "add_group", "delete_group",
                     "edit_subgraph_widget", "new_tab", "switch_tab", "future_mutation"):
            with self.subTest(name=name):
                self.deny(name)
        self.assertEqual(self.guard.blocked_count, 8)

    def test_revision_lineage_workflow_and_explicit_invalidation(self):
        for field, value in (("seq", 11), ("lineage_seq", 3), ("workflow_id", "B")):
            snap = graph()
            guard = TurnProtection.begin("turn", snap, ("1",))
            snap[field] = value
            with self.assertRaises(ProtectionBlocked):
                guard.check(snap, "add_node", {})
            self.assertEqual(guard.status()["status"], "invalidated")
        self.guard.invalidated = True
        self.deny("run_workflow")
        self.assertIn("perdió su revisión", format_protection_footer(self.guard.status()))

    def test_malformed_link_and_node_identity_fail_closed(self):
        self.snapshot["links"]["bad"] = [1, 2]
        self.deny("delete_node", node_ids=[5])
        del self.snapshot["links"]["bad"]
        self.snapshot["nodes"]["5"]["id"] = 2
        self.deny("connect", from_node_id=4, from_slot=0, to_node_id=5, to_slot=0)

    def test_footer_deterministic_reasons(self):
        self.deny("set_widget", node_id=2)
        footer = format_protection_footer(self.guard.status())
        self.assertIn("1 operaciones bloqueadas", footer)
        self.assertIn("nodo protegido 2", footer)


class EngineLifecycleTests(unittest.TestCase):
    def make_engine(self):
        # Exercise the actual start_turn / scheduling path without ComfyUI.
        package = types.ModuleType("_protection_engine_lifecycle")
        package.__path__ = [str(ROOT)]
        sys.modules[package.__name__] = package
        for suffix, attrs in {
            "config": {"load_config": lambda: {}, "get_active_profile": lambda cfg: {}},
            "storage": {"AgentStorage": object},
            "crdt_engine": {"CrdtWorkflowManager": object},
        }.items():
            module = types.ModuleType(package.__name__ + "." + suffix)
            module.__dict__.update(attrs)
            sys.modules[module.__name__] = module
        engine_module = importlib.import_module(package.__name__ + ".agent_engine")
        class FakeManager:
            def __init__(self):
                self.state = types.SimpleNamespace(seeded=True, nodes=graph()["nodes"])
                self.guards = {}
            def get_or_create(self, _wid):
                return self.state
            def ensure_seeded(self, _wid):
                return self.state, None
            def protection_status(self, wid):
                return self.guards[wid].status() if wid in self.guards else None
            def begin_protection(self, wid, owner, ids):
                self.guards[wid] = TurnProtection.begin(owner, graph(), ids)
            def end_protection(self, wid, owner):
                if wid in self.guards and self.guards[wid].owner == owner:
                    del self.guards[wid]
        engine = object.__new__(engine_module.LocalAgentEngine)
        engine.crdt = FakeManager()
        engine._comfy_base_url = "http://127.0.0.1:8188"
        engine._active_turns = {}
        engine._pending_asks = {}
        records = []
        engine.storage = types.SimpleNamespace(
            get_thread=lambda _tid: None,
            ensure_thread=lambda *_a, **_kw: {},
            update_thread_meta=lambda *_a, **_kw: None,
            add_message=lambda **kw: records.append(kw),
        )
        async def pending(*_args, **_kwargs):
            await asyncio.sleep(60)
        engine._run_turn = pending
        return engine, records

    def test_start_protects_before_generation_and_cancel_before_start(self):
        engine, records = self.make_engine()
        async def run():
            status, payload = engine.start_turn("thread", {"workflow_id":"A","content":"[Use the saved skill /proteger](skill://proteger?description=) [1,2] crea un nodo"})
            self.assertEqual(status, 202)
            self.assertEqual(engine.crdt.protection_status("A")["node_ids"], ["1", "2"])
            self.assertEqual(len(records), 2)
            conflict, _ = engine.start_turn("different", {"workflow_id":"A","content":"borra todo"})
            self.assertEqual(conflict, 409)
            self.assertEqual(len(records), 2)
            task = engine._active_turns["thread"].task
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
            self.assertIsNone(engine.crdt.protection_status("A"))
        asyncio.run(run())

    def test_invalid_ids_no_messages_and_selection_activation(self):
        engine, records = self.make_engine()
        async def run():
            status, _ = engine.start_turn("thread", {"workflow_id":"A","content":"/proteger [99] crea un nodo"})
            self.assertEqual(status, 400)
            self.assertFalse(records)
            self.assertIsNone(engine.crdt.protection_status("A"))
            status, _ = engine.start_turn("thread", {"workflow_id":"A","content":"/proteger continua",
                "canvas_selection":{"node_ids":[1,2]}})
            self.assertEqual(status, 202)
            self.assertEqual(engine.crdt.protection_status("A")["node_ids"], ["1", "2"])
            task = engine._active_turns["thread"].task
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
        asyncio.run(run())


@unittest.skipUnless(importlib.util.find_spec("pycrdt"), "pycrdt is not installed here")
class RealCRDTTests(unittest.TestCase):
    def setUp(self):
        package = types.ModuleType("_protected_real_crdt")
        package.__path__ = [str(ROOT)]
        sys.modules[package.__name__] = package
        self.mod = importlib.import_module(package.__name__ + ".crdt_engine")
        self.tools = importlib.import_module(package.__name__ + ".comfy_tools")
        cat = {
            "Source": {"input": {"required": {}}, "output": ["IMAGE"]},
            "Pass": {"input": {"required": {"image": ("IMAGE",)}}, "output": ["IMAGE"]},
            "Sink": {"input": {"required": {"image": ("IMAGE",)}}, "output": [], "output_node": True},
        }
        self.m = self.mod.CrdtWorkflowManager(lambda: cat)
        self.m.ensure_seeded("A")
        self.m.ensure_seeded("B")
        self.src = self.m.agent_add_node("A", "Source", widgets={"image":"original.png"})[0]["node_id"]
        self.mid = self.m.agent_add_node("A", "Pass")[0]["node_id"]
        self.sink = self.m.agent_add_node("A", "Sink")[0]["node_id"]
        self.m.agent_connect("A", self.src, 0, self.mid, 0)
        self.link = self.m.agent_connect("A", self.mid, 0, self.sink, 0)[0]["link_id"]
        self.m.begin_protection("A", "owner", (str(self.src), str(self.mid)))

    def assertBlockedUnchanged(self, fn):
        before = self.m.capture_action_snapshot("A")
        with self.assertRaises(self.mod.ProtectionBlocked):
            fn()
        self.assertEqual(self.m.capture_action_snapshot("A"), before)

    def test_mutations_and_scope(self):
        m = self.m
        initial = m.capture_action_snapshot("A")
        other = m.capture_action_snapshot("B")
        new = m.agent_add_node("A", "Sink")[0]["node_id"]
        added = m.agent_connect("A", self.mid, 0, new, "image")[0]["link_id"]
        after = m.capture_action_snapshot("A")
        self.assertEqual(after["nodes"][str(self.src)], initial["nodes"][str(self.src)])
        expected_mid = copy.deepcopy(initial["nodes"][str(self.mid)])
        expected_mid["outputs"][0]["links"].append(added)
        self.assertEqual(after["nodes"][str(self.mid)], expected_mid)
        for lid, link in initial["links"].items():
            self.assertEqual(after["links"][lid], link)

        for operation in (
                lambda: m.agent_set_widget("A", self.src, "image", "other.png"),
                lambda: m.agent_set_node_field("A", self.mid, "mode", 4),
                lambda: m.agent_connect("A", self.src, 0, self.mid, "image"),
                lambda: m.agent_connect("A", self.src, 0, self.sink, 0),
                lambda: m.agent_disconnect("A", self.link),
                lambda: m.agent_delete_nodes("A", [new, self.src]),
                lambda: m.agent_delete_nodes("A", [self.sink]),
                lambda: m.agent_clear("A"),
                lambda: m.agent_load_workflow("A", {"nodes": [], "links": []}),
                lambda: m.agent_add_group("A", "test", [0, 0, 30, 30]),
                lambda: m.agent_delete_group("A", "test"),
                lambda: m.agent_edit_subgraph_widget("A", "sg", 1, "x", 2)):
            self.assertBlockedUnchanged(operation)
        m.agent_add_node("B", "Source")
        self.assertNotEqual(m.capture_action_snapshot("B"), other)
        m.end_protection("A", "wrong")
        self.assertBlockedUnchanged(lambda: m.agent_set_widget("A", self.src, "image", "new.png"))
        m.end_protection("A", "owner")
        self.assertIsNone(m.protection_status("A"))
        m.agent_set_widget("A", self.src, "image", "new.png")

    def test_manual_edit_and_reseed_not_blocked_but_invalidate(self):
        m = self.m
        result, _ = m.handle_doc_ops({"workflow_id": "A", "ops": [
            {"op_id": "manual", "op": "set_widget", "node_id": self.src, "widget": "image", "value": "manual.png"}
        ]})
        self.assertEqual(result["data"]["applied"], ["manual"])
        self.assertEqual(m.capture_action_snapshot("A")["nodes"][str(self.src)]["widgets"]["image"], "manual.png")
        self.assertBlockedUnchanged(lambda: m.agent_add_node("A", "Sink"))
        m.end_protection("A", "owner")
        m.begin_protection("A", "another", (str(self.src),))
        m.handle_reseed({"workflow_id": "A", "workflow": {"nodes": [], "links": []}})
        self.assertEqual(m.protection_status("A")["status"], "invalidated")
        self.assertBlockedUnchanged(lambda: m.agent_add_node("A", "Sink"))

    def test_tool_block_precedes_approval_and_repeat_after_await(self):
        m, frames, asks = self.m, [], []
        # A user-created node not linked to the protected region.
        user_id = 99
        m.end_protection("A", "owner")
        m.handle_doc_ops({"workflow_id":"A", "ops":[{"op_id":"manual_add","op":"add_node","node":
            {"id":user_id,"type":"Sink","inputs":[{"name":"image","type":"IMAGE","link":None}],"outputs":[]}}]})
        m.begin_protection("A", "owner", (str(self.src), str(self.mid)))
        async def broadcast(frame):
            frames.append(frame)
        async def approve(payload):
            asks.append(payload)
            m.handle_doc_ops({"workflow_id":"A","ops":[{"op_id":"manual_change","op":"set_widget",
                "node_id":self.src,"widget":"image","value":"human.png"}]})
            return {"selected":["delete"]}
        ctx = self.tools.ToolContext(thread_id="t", message_id="m", workflow_id="A",
            client_id=None, comfy_base_url="http://127.0.0.1:8188", crdt=m,
            storage=types.SimpleNamespace(get_run_mode=lambda: {"mode":"ask_approval"}),
            broadcast=broadcast, ask_and_wait=approve)
        async def run():
            result, meta = await self.tools.execute_tool("delete_nodes", {"node_ids":[self.src]}, ctx)
            self.assertTrue(result["protection_blocked"])
            self.assertEqual(meta, {})
            self.assertFalse(asks)
            self.assertFalse(frames)
            result, meta = await self.tools.execute_tool("delete_node", {"node_ids":[user_id]}, ctx)
            self.assertTrue(result["protection_blocked"])
            self.assertEqual(len(asks), 1)
            self.assertFalse(frames)
            self.assertIn(str(user_id), m.capture_action_snapshot("A")["nodes"])
            self.assertEqual(m.protection_status("A")["status"], "invalidated")
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
