"""Typed replies using offline ComfyUI INPUT_TYPES fixtures."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_verified_reply as base
from verified_reply import inspected_reply, verified_reply
from action_verification import verify_graph_action


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.spec = ("INT", {"min": 1, "max": 10000})
        self.name, self.field, self.old, self.new = "KSampler", "steps", 20.0, 25
        self.token = "25"

    def catalog(self):
        return {self.name: {"input": {"required": {self.field: self.spec}}}}

    def body(self):
        return {"content": f"Modificá exclusivamente el parámetro {self.field} del nodo "
                f"{self.name} ID 5 a {self.token}.\n\nConservá todas las conexiones existentes.\n"
                "No ejecutes el workflow.\n\nInformame únicamente el resultado de la modificación."}

    def node(self, value):
        return base.av.node(self.name, id=5, widgets={self.field: value})

    def check(self, loader=None):
        before = base.av.snap({"5": self.node(self.old)})
        after = base.av.snap({"5": self.node(self.new)}, seq=8)
        args = dict(node_id=5, widget_name=self.field, value=self.new)
        report = verify_graph_action("set_widget", args, {}, base.av.meta(), before, after, "A")
        return verified_reply(self.body(), args, report, before, after, loader or self.catalog)

    def read(self, node=None):
        summary = dict(workflow_id="A", seq=7, nodes=[node or self.node(self.new)])
        snap = base.av.snap({"5": self.node(self.new)})
        return inspected_reply(self.body(), summary, lambda: snap, self.catalog)

    def test_steps(self):
        self.assertIn("20 a 25", self.check())
        self.assertIn("ya tenía", self.read())

    def test_int_no_change(self):
        self.old = 25
        self.assertIn("sin cambios", self.check())

    def test_float_decimal_comma(self):
        self.field, self.old, self.new, self.token = "cfg", 8, 6.5, "6,5"
        self.spec = ("FLOAT", {"min": 0, "max": 100})
        self.assertIn("6.5", self.check())

    def test_denoise(self):
        self.field, self.old, self.new, self.token = "denoise", 1, 0.75, "0.75"
        self.spec = ("FLOAT", {"min": 0, "max": 1})
        self.assertIsNotNone(self.check())
        self.new, self.token = 1.1, "1.1"
        self.assertIsNone(self.check())

    def test_seed_exact(self):
        self.field = "seed"
        self.spec = ("INT", {"min": 0, "max": 2**64 - 1})
        self.new, self.token = 0, "0"
        self.assertIsNotNone(self.check())
        self.new, self.token = 2**53, str(2**53)
        self.assertIsNone(self.check())

    def test_empty_latent(self):
        self.name = "EmptyLatentImage"
        for self.field in ("batch_size", "width", "height"):
            self.assertIsNotNone(self.check())

    def test_combo(self):
        self.name, self.field = "ImageScale", "crop"
        self.old, self.new, self.token = "disabled", "center", "center"
        self.spec = (["disabled", "center"],)
        self.assertIsNotNone(self.check())
        self.spec = (["disabled"],)
        self.assertIsNone(self.check())

    def test_combo_options(self):
        self.name, self.field = "ImageScale", "upscale_method"
        self.old, self.new, self.token = "bilinear", "nearest-exact", "nearest-exact"
        self.spec = ("COMBO", {"options": ["bilinear", "nearest-exact"]})
        self.assertIsNotNone(self.check())

    def test_private_string_exact(self):
        self.name, self.field, self.spec = "CLIPTextEncode", "text", ("STRING",)
        self.old, self.new, self.token = "private", "Azul  cielo", '"Azul  cielo"'
        answer = self.check()
        self.assertNotIn("private", answer)
        self.assertNotIn("Azul", answer)
        self.token = '"azul cielo"'
        self.assertIsNone(self.check())

    def test_filename_requires_quotes(self):
        self.name, self.field, self.spec = "SaveImage", "filename_prefix", ("STRING",)
        self.old, self.new, self.token = "abc", "def", "def"
        self.assertIsNone(self.check())
        self.token = '"def"'
        self.assertIsNotNone(self.check())

    def test_catalog_unavailable(self):
        self.assertIsNone(self.check(lambda: {}))
        self.assertIsNone(self.check(lambda: 1 / 0))

    def test_catalog_mismatch(self):
        for self.spec in (("FLOAT",), ("INT", {"forceInput": True}), ("INT", {"max": 24}),
                          ("INT", {"min": 26}), ("INT", {"max": True}), None):
            self.assertIsNone(self.check())

    def test_linked_input(self):
        node = self.node(25)
        node["inputs"] = [{"name": "steps", "link": 0}]
        self.assertIsNone(self.read(node))

    def test_wrong_type(self):
        for self.new in (True, "25", 25.1, float("nan")):
            self.assertIsNone(self.check())

    def test_unknown_widget(self):
        self.field = "unknown"
        self.assertIsNone(self.check())

    def test_engine_steps(self):
        case = base.ReplyTests()
        case.setUp()
        case.before["nodes"]["5"] = self.node(20)
        case.after["nodes"]["5"] = self.node(25)
        case.args.update(widget_name="steps", value=25)
        engine, _ = base.integrity.IntegrityTests().engine()
        with patch.object(engine, "get_local_object_info", self.catalog):
            count, text, logs = case.replay(self.body()["content"])
            self.assertEqual(count, 1)
            self.assertIn("20 a 25", text)
            self.assertIn('"local_outcome":"verified"', logs)
            case.before["nodes"]["5"] = self.node(25)
            count, text, logs = case.replay(self.body()["content"], reads=1,
                                             inspection={"nodes": [self.node(25)]})
            self.assertEqual(count, 1)
            self.assertIn('"local_outcome":"already_present"', logs)
