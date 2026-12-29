"""Offline provider, history and terminal-only per-turn metrics tests."""
import asyncio
import importlib
import json
import pathlib
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import test_response_integrity as integrity
from turn_metrics import TurnMetrics, window_chars


class MetricsTests(unittest.TestCase):
    def test_no_counts_is_not_zero(self):
        m = TurnMetrics()
        m.begin_round()
        m.usage({})
        self.assertEqual(m.tokens("total_tokens"), "N/D")
        m.usage({"output_tokens": 0})
        self.assertEqual(m.tokens("output_tokens"), "0")
        self.assertEqual(m.tokens("total_tokens"), "N/D")

    def test_multiple_rounds_last_cumulative_count_wins(self):
        m = TurnMetrics()
        m.begin_round()
        m.usage({"input_tokens":30, "output_tokens":2})
        m.usage({"output_tokens":5})
        m.begin_round()
        m.usage({"input_tokens":43, "output_tokens":7, "total_tokens":50})
        self.assertEqual(m.tokens("total_tokens"), "85")
        self.assertEqual(m.tokens("input_tokens"), "73")

    def test_missing_round_and_invalid(self):
        m = TurnMetrics()
        m.begin_round()
        m.usage({"total_tokens":30})
        m.begin_round()
        m.usage({"input_tokens":True, "output_tokens":-1})
        self.assertEqual(m.tokens("total_tokens"), "N/D (parcial 30 en 1/2)")
        self.assertEqual(m.tokens("input_tokens"), "N/D")

    def test_counts_and_redaction(self):
        m = TurnMetrics()
        m.tools["started"] = 4
        for item in ({"error":"secret","protection_blocked":True}, {"ok":False}, {"cancelled":True}, {}):
            m.tool_result(item)
        text = m.render("id\ninjected","t","complete",[{"status":"verified"},{"status":"execution_succeeded"}])
        self.assertNotIn("secret",text)
        self.assertNotIn("\ninjected",text)
        for part in ("bloqueadas=1","fallidas=1","canceladas=1","ediciones_verificadas=1","ejecuciones_exitosas=1"):
            self.assertIn(part,text)

    def test_cutoff(self):
        lengths = [("user",30),("assistant",4),("user",3),("assistant",2),("user",1)]
        self.assertEqual(window_chars(lengths,4,100),6)
        self.assertEqual(window_chars(lengths,10,7),6)
        self.assertEqual(window_chars([],40,100),0)

    def test_history_parity(self):
        mod,engine = integrity.IntegrityTests().engine()
        rows = [dict(role="assistant" if i%2 else "user", workflow_id="B",status="complete",
                     content={"text":"text"+(integrity.REAL if i%2 else "")}) for i in range(51)]
        rows.append(dict(role="user",workflow_id="A",status="complete",content={"attachments":["fake"]}))
        engine.storage = types.SimpleNamespace(get_messages=lambda _:rows)
        body={"_local_agent_active_workflow_id":"A"}
        m = TurnMetrics()
        with patch.object(mod,"_load_attachment_images",return_value=[]), patch.object(mod,"MAX_HISTORY_CHARS",500):
            result=engine._build_llm_history("t",body,m)
            self.assertEqual(result,engine._build_llm_history("t",body))
            with patch.object(mod,"history_prose",side_effect=lambda s:s):
                baseline=engine._build_llm_history("t",body)
        self.assertEqual(m.before,sum(len(e["text"]) for e in baseline))
        self.assertEqual(m.after,sum(len(e["text"]) for e in result))
        self.assertEqual(m.messages,len(result))

    def provider(self, rows, provider="openai"):
        mod,_ = integrity.IntegrityTests().engine()
        llm = importlib.import_module(mod.__package__+".llm_client")
        class Fake:
            status_code=200
            async def __aenter__(self): return self
            async def __aexit__(self,*args): return False
            def stream(self,*args,**kwargs): return self
            async def aiter_lines(self):
                for row in rows:
                    yield "data: "+json.dumps(row)
                yield "data: [DONE]"
        async def replay():
            profile={"base_url":"http://127.0.0.1:1234/v1","provider":provider}
            return [ev async for ev in llm.stream_llm(profile,"",[],[]) if ev.kind=="usage"][0]
        with patch.object(llm.httpx,"AsyncClient",return_value=Fake()):
            return asyncio.run(replay())

    def test_openai_missing(self):
        ev=self.provider([{"usage":None},{"usage":{}}])
        self.assertEqual(ev.measured_usage,{})
        self.assertEqual(ev.usage["total_tokens"],0)

    def test_openai_cache_not_added_twice(self):
        ev=self.provider([{"usage":{"prompt_tokens":40,"completion_tokens":3,"total_tokens":43,
                                   "prompt_tokens_details":{"cached_tokens":20}}}])
        self.assertEqual(ev.measured_usage,{"input_tokens":40,"output_tokens":3,"total_tokens":43})
        self.assertEqual(ev.usage["cache_read_input_tokens"],20)

    def test_anthropic_separate_cache(self):
        ev=self.provider([{"type":"message_start","message":{"usage":{"input_tokens":30,
            "cache_read_input_tokens":7,"cache_creation_input_tokens":3}}},
            {"type":"message_delta","usage":{"output_tokens":1}},
            {"type":"message_delta","usage":{"output_tokens":5}},{"type":"message_stop"}],"anthropic")
        self.assertEqual(ev.measured_usage["input_tokens"],40)
        self.assertEqual(ev.measured_usage["output_tokens"],5)
        self.assertEqual(ev.usage["total_tokens"],35)

    def replay(self,cancel=False):
        mod,engine=integrity.IntegrityTests().engine()
        llm=importlib.import_module(mod.__package__+".llm_client")
        saved, events, calls = {}, [], []
        async def stream(**kw):
            calls.append(1)
            if cancel:
                raise asyncio.CancelledError()
            if len(calls)==1:
                yield llm.StreamEvent(kind="tool_call",tool_call=llm.ToolCallChunk("a","set_widget",{}))
            else:
                yield llm.StreamEvent(kind="text_delta",text="Sin cambios.")
            yield llm.StreamEvent(kind="usage",usage={"input_tokens":10,"output_tokens":2,"total_tokens":12})
            yield llm.StreamEvent(kind="done",finish_reason="tool_calls" if len(calls)==1 else "stop")
        async def blocked(*args):
            return {"error":"blocked","protection_blocked":True},{}
        async def broadcast(frame):
            events.append(frame)
        engine.broadcast=broadcast
        engine.crdt=object()
        engine._active_turns={}
        engine._comfy_base_url="http://127.0.0.1"
        engine.storage=types.SimpleNamespace(get_messages=lambda _:[dict(role="user",status="complete",
            content={"text":"private prompt"})],update_message=lambda mid,**kw:saved.update(kw),
            update_thread_meta=lambda *a,**kw:None)
        engine._build_system_prompt=lambda *a:""
        with patch.object(mod,"stream_llm",stream), patch.object(mod,"execute_tool",blocked), self.assertLogs(mod.logger,"INFO") as logs:
            asyncio.run(engine._run_turn(mod.ActiveTurn("t","turn","m"),"A",{}))
        perf=[line for line in logs.output if "PERFORMANCE" in line]
        self.assertEqual(len(perf),1)
        self.assertNotIn("private prompt",perf[0])
        self.assertNotIn("PERFORMANCE",str(saved)+str(events))
        return perf[0],events[-1]["data"]["usage"]

    def test_terminal_only(self):
        log,usage=self.replay()
        self.assertIn("llamadas_LLM=2",log)
        self.assertIn("total=24",log)
        self.assertIn("bloqueadas=1",log)
        self.assertIn("fallidas=0",log)
        self.assertEqual(usage["total_tokens"],24)

    def test_interrupted(self):
        log,_=self.replay(True)
        self.assertIn("Estado=interrupted",log)
        self.assertIn("total=N/D",log)
