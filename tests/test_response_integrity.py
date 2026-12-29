"""Offline replay of the duplicated footer and unsupported edit incidents."""
import asyncio
import copy
import importlib
import pathlib
import sys
import types
import unittest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from response_integrity import history_prose, response_text, prose
from action_verification import format_action_footer, verify_graph_action

FAKE = "\n\n**Acciones registradas (backend):**\n- 1 cambio comprobado.\n- set_widget: éxito."
REAL = format_action_footer([])
GUARD = "\n\n**Protección temporal (backend):** nodos 2, sin ejecución."
CLAIM = "He modificado las dimensiones del nodo 5 a 1280 × 720."
EDIT = {"status":"verified", "scope":"backend_crdt", "tool":"set_widget"}


class IntegrityTests(unittest.TestCase):
    def test_history_duplicate_and_no_edit(self):
        body = history_prose(CLAIM + FAKE + GUARD + REAL + GUARD)
        self.assertNotIn("1280", body)
        self.assertNotIn("backend", body)
        self.assertIn("No se registraron", body)

    def test_history_regular_text(self):
        self.assertEqual(history_prose("El nodo 5 mide 768 × 512." + REAL), "El nodo 5 mide 768 × 512.")
        self.assertEqual(history_prose("El backend implementa protección temporal."), "El backend implementa protección temporal.")

    def test_heading_forms(self):
        for h in ("## Acciones registradas (backend):", "**Protección temporal (backend):**",
                  "### **Comprobación estructural local (backend):**", "✅ **ACCIONES REGISTRADAS (BACKEND)**"):
            self.assertEqual(prose("Respuesta.\n" + h + " inventado"), "Respuesta.")

    def test_claim_with_and_without_evidence(self):
        self.assertEqual(response_text(CLAIM+FAKE,[EDIT]), CLAIM)
        for reports in ([], [dict(EDIT,status="failed")], [dict(EDIT,tool="add_node")],
                        [dict(EDIT,status="unverified")], [dict(EDIT,status="no_change")]):
            self.assertIn("no confirmó",response_text(CLAIM+FAKE,reports))

    def test_fake_disconnect_incident(self):
        text = "## ⚠️ Intento Fallido - Protección de Bloque Activa\nEstado: protection_blocked: true"
        self.assertIn("no confirmó", response_text(text+FAKE, []))
        self.assertEqual(response_text(text, [dict(EDIT, status="failed", tool="disconnect")]),text)

    def test_ordinary_explanation(self):
        for text in ("El ajuste de ancho afecta la imagen.", "Para que se ejecute, conectá la salida."):
            self.assertEqual(response_text(text, []),text)

    def test_no_fake_tool_status(self):
        self.assertIn("no confirmó",response_text("Estado: `verified`",[]))
        self.assertNotIn("comprobado",response_text(FAKE, []))

    def test_no_run_without_completion(self):
        for status in ("queued","still_running","cancelled","failed"):
            self.assertIn("no confirmó", response_text("Ejecuté el workflow.",[{"status":status}]))
        self.assertEqual(response_text("Ejecuté el workflow.",[{"status":"execution_succeeded"}]),"Ejecuté el workflow.")

    def test_read_only_and_negations(self):
        for line in ("No se ejecutó el workflow.", "No modifiqué el ancho.",
                     "El nodo 5 está conectado al 4.", "No he cambiado el ancho.",
                     "Inspección completa. No se realizaron cambios.", "El nodo ya estaba creado."):
            self.assertEqual(response_text(line, []),line)

    def test_audit_widget_name_only(self):
        from test_action_verification import snap, meta, node
        b = snap({"5":node(widgets={"width":768})})
        a = snap({"5":node(widgets={"width":1280})},seq=8)
        report = verify_graph_action("set_widget", {"node_id":5,"widget_name":"width","value":1280}, {}, meta(), b,a,"A")
        footer = format_action_footer([report])
        self.assertIn("nodo `5`", footer)
        self.assertIn("`width`", footer)
        self.assertNotIn("1280", footer)

    def engine(self):
        package = types.ModuleType("_integrity_sim")
        package.__path__ = [str(ROOT)]
        sys.modules[package.__name__] = package
        for suffix, attrs in {
            "config":{"load_config":lambda:{}, "get_active_profile":lambda cfg:{"base_url":"http://127.0.0.1"}},
            "storage":{"AgentStorage":object}, "crdt_engine":{"CrdtWorkflowManager":object},
        }.items():
            mod = types.ModuleType(package.__name__+"."+suffix)
            mod.__dict__.update(attrs)
            sys.modules[mod.__name__] = mod
        module = importlib.import_module(package.__name__+".agent_engine")
        return module, object.__new__(module.LocalAgentEngine)

    def test_user_history_storage_and_canvas(self):
        mod,engine = self.engine()
        rows = [{"role":role,"content":{"text":text},"status":"complete","workflow_id":wid}
                for role,text,wid in [("user","Consulta","B"),("assistant","Texto útil."+FAKE+GUARD,"B"),
                                      ("user","Explicá esto"+FAKE,"A")]]
        original = copy.deepcopy(rows)
        engine.storage = types.SimpleNamespace(get_messages=lambda tid: rows)
        history = engine._build_llm_history("t",{"_local_agent_active_workflow_id":"A"})
        self.assertEqual(history[1]["text"],"[Previous canvas: B]\nTexto útil.")
        self.assertEqual(history[2]["text"],rows[2]["content"]["text"])
        self.assertEqual(rows,original)

    def test_stream_split_header_not_sent_or_saved_twice(self):
        mod,engine = self.engine()
        llm = importlib.import_module(mod.__package__+".llm_client")
        events, saved, calls = [], {}, []
        async def stream(**kwargs):
            calls.append(1)
            for chunk in (CLAIM, FAKE[:12], FAKE[12:], GUARD):
                yield llm.StreamEvent(kind="text_delta",text=chunk)
            yield llm.StreamEvent(kind="done",finish_reason="stop")
        async def broadcast(frame):
            events.append(frame)
        mod.stream_llm = stream
        engine.broadcast = broadcast
        engine.crdt = object()
        engine._active_turns = {}
        engine._comfy_base_url = "http://127.0.0.1"
        engine.storage = types.SimpleNamespace(update_message=lambda mid,**kw:saved.update(kw),
            update_thread_meta=lambda *args,**kw:None)
        engine._build_system_prompt = lambda *args:""
        engine._build_llm_history = lambda *args:[{"role":"user","text":"Modificá las dimensiones"}]
        asyncio.run(engine._run_turn(mod.ActiveTurn("t","turn","m"),"A",{}))
        text = "".join(e["data"]["delta"] for e in events if e["type"]=="agent_message_delta")
        self.assertEqual(text,saved["content"]["text"])
        self.assertEqual(saved["status"],"complete")
        self.assertEqual(text.count("Acciones registradas"),1)
        self.assertIn("ninguna edición",text)
        self.assertNotIn("1280",text)
        self.assertNotIn("Protección temporal",text)
        self.assertEqual(len(calls),1)
