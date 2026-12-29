"""Offline tests: python -m unittest discover -s tests -p test_workflow_validation.py"""
import asyncio
import copy
import importlib
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from workflow_validation import inspect_structure, validate_canvas, format_validation_footer


def spec(required=(), output=(), output_node=False):
    return {"input": {"required": {n: (typ,) for n, typ in required}}, "output": list(output), "output_node": output_node}


CAT = {
    "CheckpointLoaderSimple": spec([("ckpt_name", "STRING")], ["MODEL", "CLIP", "VAE"]),
    "EmptyLatentImage": spec([("width", "INT")], ["LATENT"]),
    "KSampler": spec([("model", "MODEL"), ("positive", "CONDITIONING"), ("negative", "CONDITIONING"), ("latent_image", "LATENT")], ["LATENT"]),
    "VAEDecode": spec([("samples", "LATENT"), ("vae", "VAE")], ["IMAGE"]),
    "VAELoader": spec([("vae_name", "STRING")], ["VAE"]),
    "CLIPTextEncode": spec([("clip", "CLIP"), ("text", "STRING")], ["CONDITIONING"]),
    "PreviewImage": spec([("images", "IMAGE")], [], True),
}


def node(type_, **inputs):
    return {"class_type": type_, "inputs": inputs}


def partial():
    return {
        "1": node("EmptyLatentImage", width=1024),
        "2": node("KSampler", model=["4", 0], latent_image=["1", 0]),
        "3": node("VAEDecode", vae=["5", 0]),
        "4": node("CheckpointLoaderSimple", ckpt_name="demo.safetensors"),
        "5": node("VAELoader", vae_name="demo.vae"),
    }


def complete():
    p = partial()
    p["2"]["inputs"].update(positive=["7", 0], negative=["8", 0])
    p["3"]["inputs"]["samples"] = ["2", 0]
    p["6"] = node("PreviewImage", images=["3", 0])
    p["7"] = node("CLIPTextEncode", clip=["4", 1], text="positive")
    p["8"] = node("CLIPTextEncode", clip=["4", 1], text="")
    return p


def summary(p, wid="A"):
    return {"workflow_id": wid, "seq": 10, "total_nodes": len(p),
            "nodes": [{"id": nid, "type": data["class_type"]} for nid, data in p.items()],
            "links": [value for data in p.values() for value in data["inputs"].values() if isinstance(value, list)]}


class FakeCRDT:
    def __init__(self, graphs):
        self.graphs = graphs
        self.states = {wid: types.SimpleNamespace(seeded=True, seq=10, lineage_seq=1) for wid in graphs}
        self.reads = []

    def get_or_create(self, wid):
        self.reads.append(wid)
        return self.states[wid]

    def export_summary(self, wid, *, compact=False, node_ids=None):
        self.reads.append(wid)
        result = summary(self.graphs[wid], wid)
        if node_ids:
            result["nodes"] = [n for n in result["nodes"] if n["id"] in set(map(str, node_ids))]
        return result

    def build_api_prompt(self, wid):
        self.reads.append(wid)
        return self.graphs[wid]


class ValidatorTests(unittest.TestCase):
    def report(self, p):
        return inspect_structure(summary(p), p, CAT)

    def test_screenshot_partial_graph(self):
        r = self.report(partial())
        self.assertEqual(r["status"], "incomplete")
        self.assertEqual(r["node_count"], 5)
        self.assertEqual(r["link_count"], 3)
        self.assertEqual({i["input"] for i in r["issues"] if i["code"] == "missing_required_input"},
                         {"positive", "negative", "samples"})
        self.assertEqual(r["active_output_count"], 0)

    def test_disconnected_preview(self):
        p = partial()
        p["6"] = node("PreviewImage")
        r = self.report(p)
        self.assertEqual(r["status"], "incomplete")
        self.assertTrue(any(i.get("input") == "images" for i in r["issues"]))

    def test_complete(self):
        r = self.report(complete())
        self.assertEqual(r["status"], "structurally_complete")
        self.assertFalse(r["native_validation"])
        self.assertFalse(r["execution_verified"])

    def test_empty(self):
        self.assertEqual(self.report({})["status"], "empty")

    def test_invalid_slot(self):
        p = complete()
        p["6"]["inputs"]["images"] = ["3", 99]
        self.assertIn("invalid_output_slot", {i["code"] for i in self.report(p)["issues"]})

    def test_missing_source(self):
        p = complete()
        p["6"]["inputs"]["images"] = ["99", 0]
        self.assertIn("invalid_source_node", {i["code"] for i in self.report(p)["issues"]})

    def test_wrong_core_type(self):
        p = complete()
        p["6"]["inputs"]["images"] = ["2", 0]
        self.assertIn("incompatible_core_port_types", {i["code"] for i in self.report(p)["issues"]})

    def test_cycle(self):
        p = complete()
        p["2"]["inputs"]["latent_image"] = ["2", 0]
        self.assertIn("cyclic_or_cycle_dependent_nodes", {i["code"] for i in self.report(p)["issues"]})

    def test_unsupported_subgraph(self):
        p = complete()
        s = summary(p)
        s["subgraphs"] = [{"id": "sg1"}]
        self.assertEqual(inspect_structure(s, p, CAT)["status"], "unverified")

    def test_uncompiled_node(self):
        p = complete()
        s = summary(p)
        s["nodes"].append({"id": "9", "type": "UnknownCustom"})
        s["total_nodes"] += 1
        self.assertEqual(inspect_structure(s, p, CAT)["status"], "unverified")

    def test_muted_node_does_not_force_validation(self):
        p = complete()
        s = summary(p)
        s["nodes"].append({"id": "9", "type": "KSampler", "mode": 2})
        s["total_nodes"] += 1
        self.assertEqual(inspect_structure(s, p, CAT)["status"], "structurally_complete")

    def test_isolation_and_no_mutation(self):
        crdt = FakeCRDT({"A": partial(), "B": complete()})
        original = copy.deepcopy(crdt.graphs)
        report = validate_canvas(crdt, "A", lambda: CAT)
        self.assertEqual(report["workflow_id"], "A")
        self.assertEqual(set(crdt.reads), {"A"})
        self.assertEqual(crdt.graphs, original)

    def test_unseeded_and_compile_failure(self):
        crdt = FakeCRDT({"A": partial()})
        crdt.states["A"].seeded = False
        self.assertEqual(validate_canvas(crdt, "A", lambda: CAT)["status"], "unverified")
        crdt.states["A"].seeded = True
        def fail(_wid):
            raise RuntimeError("compiler unavailable")
        crdt.build_api_prompt = fail
        self.assertEqual(validate_canvas(crdt, "A", lambda: CAT)["status"], "unverified")

    def test_changed_snapshot(self):
        crdt = FakeCRDT({"A": partial()})
        def change(wid):
            crdt.states[wid].seq += 1
            return crdt.graphs[wid]
        crdt.build_api_prompt = change
        self.assertEqual(validate_canvas(crdt, "A", lambda: CAT)["status"], "unverified")

    def test_footer(self):
        text = format_validation_footer(self.report(partial()))
        self.assertIn("Grafo incompleto", text)
        self.assertIn("positive", text)
        self.assertIn("no ejecuta", text)

    def test_get_canvas_selected_scope(self):
        # Load actual tool module without importing the ComfyUI extension entrypoint.
        package = types.ModuleType("_localagent_validation_test")
        package.__path__ = [str(ROOT)]
        sys.modules[package.__name__] = package
        tools = importlib.import_module(package.__name__ + ".comfy_tools")
        tools.get_local_object_info = lambda: CAT
        crdt = FakeCRDT({"A": partial(), "B": complete()})
        ctx = types.SimpleNamespace(crdt=crdt, workflow_id="A")
        result, meta = asyncio.run(tools.execute_tool("get_canvas", {"node_ids": ["2"]}, ctx))
        self.assertEqual(len(result["nodes"]), 1)
        self.assertEqual(result["structural_validation"]["node_count"], 5)
        self.assertEqual(result["structural_validation"]["status"], "incomplete")
        self.assertEqual(set(crdt.reads), {"A"})
        self.assertEqual(meta, {})

    def test_turn_integration(self):
        # Actual engine loop with simulated LLM, storage, and CRDT (no Desktop).
        package = types.ModuleType("_localagent_engine_validation_test")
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
        tool_module = importlib.import_module(package.__name__ + ".comfy_tools")
        engine_module.get_local_object_info = tool_module.get_local_object_info = lambda: CAT
        engine = object.__new__(engine_module.LocalAgentEngine)
        engine.crdt = FakeCRDT({"A": partial(), "B": complete()})
        engine._comfy_base_url = "http://127.0.0.1:8188"
        engine._active_turns = {}
        engine._pending_asks = {}
        engine._build_system_prompt = lambda *_: ""
        engine._build_llm_history = lambda *_: [{"role": "user", "text": "Add an unconnected preview"}]
        saved, events, requests = {}, [], []
        engine.storage = types.SimpleNamespace(
            update_message=lambda mid, **kwargs: saved.update(kwargs),
            update_thread_meta=lambda *_args, **_kwargs: None,
        )

        async def broadcast(event):
            events.append(event)
        engine.broadcast = broadcast

        async def simulated_tool(name, args, ctx):
            if name == "add_node":
                ctx.crdt.graphs[ctx.workflow_id]["6"] = node("PreviewImage")
                ctx.crdt.states[ctx.workflow_id].seq += 1
                return {"node_id": 6}, {"op_ids": ["op1"], "workflow_id": ctx.workflow_id}
            return await tool_module.execute_tool(name, args, ctx)
        engine_module.execute_tool = simulated_tool

        async def simulated_llm(**kwargs):
            requests.append(copy.deepcopy(kwargs["messages"]))
            if len(requests) == 1:
                yield llm.StreamEvent(kind="tool_call", tool_call=llm.ToolCallChunk(
                    id="call1", name="add_node", arguments={"node_type": "PreviewImage"}))
                yield llm.StreamEvent(kind="done", finish_reason="tool_calls")
            else:
                yield llm.StreamEvent(kind="text_delta", text="Añadido.")
                yield llm.StreamEvent(kind="done", finish_reason="stop")
        engine_module.stream_llm = simulated_llm
        before_b = copy.deepcopy(engine.crdt.graphs["B"])
        async def run():
            active = engine_module.ActiveTurn(thread_id="thread", turn_id="turn", message_id="msg")
            engine._active_turns["thread"] = active
            await engine._run_turn(active, "A", {})
        asyncio.run(run())
        self.assertEqual(saved["status"], "complete")
        self.assertIn("Grafo incompleto", saved["content"]["text"])
        self.assertTrue(any("Backend structural validation" in item.get("text", "") for item in requests[1]))
        self.assertEqual(events[-1]["type"], "agent_message_done")
        self.assertEqual(engine.crdt.graphs["B"], before_b)
        self.assertEqual(len(engine.crdt.graphs["A"]), 6)
        self.assertEqual(len(requests), 2)


if __name__ == "__main__":
    unittest.main()
