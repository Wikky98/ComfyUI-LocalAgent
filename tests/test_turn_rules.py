"""Natural-language constraints, including the real tool entry point."""
import asyncio
import importlib
import importlib.util
import pathlib
import sys
import types
import unittest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_block_protection as base
from block_protection import parse_turn_rules, TurnProtection, ProtectionBlocked, format_protection_footer


class RuleTests(unittest.TestCase):
    def guard(self, text, selection=()):
        self.snap = base.graph()
        rules = parse_turn_rules(text, list(selection))
        self.assertIsNotNone(rules)
        return TurnProtection.begin("t", self.snap, rules)

    def test_previous_work(self):
        for text in ("Continuá sin modificar nada de lo anterior", "No toques lo anterior",
                     "Conservá todo lo que hicimos", "Dejá todo lo anterior como está",
                     "Mantené los nodos existentes"):
            with self.subTest(text=text):
                g = self.guard(text)
                self.assertEqual(g.node_ids, frozenset(self.snap["nodes"]))
                g.check(self.snap, "add_node", {})
                self.snap["nodes"]["5"] = base.node(5, [{"name":"image","link":None}])
                g.check(self.snap, "connect", dict(from_node_id=2, from_slot=0, to_node_id=5, to_slot=0))
                with self.assertRaises(ProtectionBlocked):
                    g.check(self.snap, "set_widget", {"node_id":2})

    def test_specific_ids(self):
        g = self.guard("NO CAMBIES el nodo 2. No modifiques los nodos 1, 3 y 4.")
        self.assertEqual(g.node_ids, frozenset("1234"))
        g = self.guard("No toques el nodo ID 2")
        g.check(self.snap, "set_widget", {"node_id":3})
        with self.assertRaises(ProtectionBlocked):
            g.check(self.snap, "delete_node", {"node_ids":[2]})

    def test_selection(self):
        self.assertEqual(self.guard("No modifiques los nodos seleccionados", ["2","3"]).node_ids, {"2","3"})
        with self.assertRaises(ProtectionBlocked):
            parse_turn_rules("No toques la selección", [])

    def test_ambiguous(self):
        for text in ("No toques el bloque anterior", "Respetá RealESRGAN", "No cambies los nodos 1 al 3",
                     "No modifiques esto", "No cambies el nodo KSampler"):
            with self.subTest(text=text), self.assertRaises(ProtectionBlocked):
                parse_turn_rules(text, [])

    def test_links_only(self):
        g = self.guard("Mantené las conexiones actuales")
        g.check(self.snap, "set_widget", {"node_id":2})
        for op, args in (("disconnect",{"link_id":1}), ("delete_node",{"node_ids":[2]}),
                         ("connect",dict(from_node_id=4,from_slot=0,to_node_id=3,to_slot="image")),
                         ("clear_canvas",{}),("load_workflow",{})):
            with self.subTest(op=op), self.assertRaises(ProtectionBlocked):
                g.check(self.snap, op, args)
        self.snap["links"]["5"] = [5,1,0,4,0,"IMAGE"]
        g.check(self.snap,"disconnect",{"link_id":5})

    def test_no_run_allows_edits(self):
        g = self.guard("Agregá un nodo pero no ejecutes todavía")
        for operation in ("add_node","set_widget","connect"):
            g.check(self.snap, operation, {})
        with self.assertRaises(ProtectionBlocked):
            g.check(self.snap,"run_workflow",{})
        self.assertIn("sin ejecución", format_protection_footer(g.status()))

    def test_read_only(self):
        for text in ("Solo inspeccioná", "Solamente revisá el canvas", "No modifiques nada"):
            g = self.guard(text)
            for op in ("add_node","insert_workflow","load_workflow","new_tab","set_widget","run_workflow","remember","forget"):
                with self.assertRaises(ProtectionBlocked):
                    g.check(self.snap, op, {})

    def test_combine_explicit_and_implicit(self):
        g = self.guard("[Use the saved skill /proteger](skill://proteger?description=) [1] No cambies el nodo 2. Sin ejecutar.")
        self.assertEqual(g.node_ids, {"1","2"})
        self.assertTrue(g.rules.no_run)

    def test_ignore_examples_and_double_negative(self):
        for text in ("No dejes de conectar los nodos", "Ejecutá el workflow",
                     "Explicá «no ejecutes nada»", "Agregá un nodo", "`No toques lo anterior`",
                     "> Solo inspeccioná", "No conserves las conexiones"):
            self.assertIsNone(parse_turn_rules(text, []), text)

    def test_empty_canvas(self):
        snap = dict(base.graph(), nodes={}, links={})
        g = TurnProtection.begin("t", snap, parse_turn_rules("No ejecutes", []))
        with self.assertRaises(ProtectionBlocked):
            g.check(snap, "run_workflow", {})

    def test_engine_lifecycle(self):
        engine, records = base.EngineLifecycleTests().make_engine()
        async def run():
            result, _ = engine.start_turn("t", {"workflow_id":"A","content":"No toques el bloque anterior"})
            self.assertEqual(result,400)
            self.assertFalse(records)
            result, _ = engine.start_turn("t", {"workflow_id":"A","content":"No toques lo anterior y no ejecutes"})
            self.assertEqual(result,202)
            status = engine.crdt.protection_status("A")
            self.assertEqual(status["node_ids"], ["1","2","3","4"])
            self.assertTrue(status["execution_blocked"])
            task = engine._active_turns["t"].task
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            await asyncio.sleep(0)
            self.assertIsNone(engine.crdt.protection_status("A"))
        asyncio.run(run())

    @unittest.skipUnless(importlib.util.find_spec("pycrdt"), "pycrdt required")
    def test_real_tools_block_before_queue(self):
        fixture = base.RealCRDTTests()
        fixture.setUp()
        m = fixture.m
        parser = importlib.import_module(fixture.mod.__package__ + ".block_protection").parse_turn_rules
        m.end_protection("A","owner")
        m.begin_protection("A","test",parser("No ejecutes y mantené las conexiones actuales", []))
        before = m.capture_action_snapshot("A")
        async def forbidden(*args, **kwargs):
            self.fail("unexpected approval, queue or broadcast")
        ctx = fixture.tools.ToolContext(thread_id="t", message_id="m", workflow_id="A",
            client_id=None, comfy_base_url="http://127.0.0.1:8188", crdt=m,
            storage=types.SimpleNamespace(), broadcast=forbidden, ask_and_wait=forbidden)
        for name,args in (("run_workflow",{}),("disconnect_nodes",{"link_id":fixture.link}),
                          ("delete_nodes",{"node_ids":[fixture.mid]})):
            result, meta = asyncio.run(fixture.tools.execute_tool(name,args,ctx))
            self.assertTrue(result["protection_blocked"])
            self.assertEqual(meta,{})
        self.assertEqual(before,m.capture_action_snapshot("A"))
