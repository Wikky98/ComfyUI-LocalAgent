"""Core Agent execution engine, WebSocket hub, and turn/ask lifecycle manager.

Implements the exact wire contract expected by ComfyUI's official agent frontend
(agentApiSchema.ts, agentEventSource.ts, docFrameClient.ts).
"""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import mimetypes
import os
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

from aiohttp import WSMsgType, web

from .comfy_tools import TOOL_SCHEMAS, ToolContext, execute_tool, get_local_object_info, read_local_workflow
from .config import get_active_profile, load_config
from .crdt_engine import CrdtWorkflowManager
from .llm_client import ToolCallChunk, stream_llm
from .storage import AgentStorage
from .workflow_validation import format_validation_footer, validate_canvas
from .block_protection import ProtectionBlocked, parse_turn_rules, format_protection_footer
from .round_metrics import RoundTrace
from .verified_reply import inspected_reply, verified_reply
from .turn_metrics import TurnMetrics, window_chars
from .response_integrity import history_prose, prose, response_text
from .action_verification import (
    AUDITED_TOOLS, GRAPH_TOOLS, capture, format_action_footer, verify_graph_action, verify_run,
)

logger = logging.getLogger("ComfyUI-LocalAgent")

VIEWABLE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
READABLE_EXTS = {".txt", ".md", ".json", ".yaml", ".yml", ".csv", ".log", ".py"}
PROBEABLE_EXTS = {".mp4", ".mov", ".webm", ".mkv", ".avi", ".mp3", ".wav", ".flac"}
REFERENCE_EXTS = {".glb", ".gltf", ".obj", ".fbx", ".exr", ".hdr"}

MAX_HISTORY_MESSAGES = 40
MAX_HISTORY_CHARS = 120_000


@dataclass
class PendingAsk:
    ask_id: str
    thread_id: str
    message_id: str
    payload: dict[str, Any]
    future: asyncio.Future[dict[str, Any]]
    committed: dict[str, Any] | None = None


@dataclass
class ActiveTurn:
    thread_id: str
    turn_id: str
    message_id: str
    cancel_event: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task[None] | None = None
    active_prompt_ids: set[str] = field(default_factory=set)


class LocalAgentEngine:
    def __init__(self) -> None:
        self.storage = AgentStorage()
        self.crdt = CrdtWorkflowManager(get_local_object_info)
        self._sockets: set[web.WebSocketResponse] = set()
        self._active_turns: dict[str, ActiveTurn] = {}
        self._pending_asks: dict[str, PendingAsk] = {}
        self._comfy_base_url = "http://127.0.0.1:8188"

    # ------------------------------------------------------------------
    # WebSocket connection & frame broadcast
    # ------------------------------------------------------------------
    async def handle_websocket(self, request: web.Request) -> web.WebSocketResponse:
        # Derive exact local ComfyUI base URL from incoming request
        scheme = request.scheme or "http"
        if request.host:
            self._comfy_base_url = f"{scheme}://{request.host}"

        ws = web.WebSocketResponse(heartbeat=30.0, max_msg_size=16 * 1024 * 1024)
        await ws.prepare(request)
        self._sockets.add(ws)
        try:
            async for msg in ws:
                if msg.type == WSMsgType.TEXT:
                    await self._handle_ws_text(ws, msg.data)
                elif msg.type == WSMsgType.ERROR:
                    break
        finally:
            self._sockets.discard(ws)
        return ws

    async def _handle_ws_text(self, ws: web.WebSocketResponse, raw: str) -> None:
        try:
            frame = json.loads(raw)
        except json.JSONDecodeError:
            return
        if not isinstance(frame, dict):
            return
        ftype = frame.get("type")
        data = frame.get("data") or {}
        if not isinstance(data, dict):
            return

        if ftype == "doc_subscribe":
            for resp_frame in self.crdt.handle_subscribe(data):
                await self._send_one(ws, resp_frame)
        elif ftype == "doc_reseed":
            frames = self.crdt.handle_reseed(data)
            if frames:
                await self._send_one(ws, frames[0])
                for f in frames[1:]:
                    await self.broadcast(f)
        elif ftype == "doc_ops":
            result_frame, update_frame = self.crdt.handle_doc_ops(data)
            await self._send_one(ws, result_frame)
            if update_frame:
                await self.broadcast(update_frame)
        elif ftype == "doc_unsubscribe":
            pass

    async def _send_one(self, ws: web.WebSocketResponse, frame: dict[str, Any]) -> None:
        if ws.closed:
            return
        try:
            await ws.send_str(json.dumps(frame, ensure_ascii=False))
        except Exception:
            self._sockets.discard(ws)

    async def broadcast(self, frame: dict[str, Any]) -> None:
        if not self._sockets:
            return
        text = json.dumps(frame, ensure_ascii=False)
        dead: list[web.WebSocketResponse] = []
        for ws in list(self._sockets):
            if ws.closed:
                dead.append(ws)
                continue
            try:
                await ws.send_str(text)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self._sockets.discard(ws)

    # ------------------------------------------------------------------
    # Turn submission, cancellation & ask answering
    # ------------------------------------------------------------------
    def start_turn(
        self,
        thread_id: str,
        body: dict[str, Any],
        comfy_base_url: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        if comfy_base_url:
            self._comfy_base_url = comfy_base_url.rstrip("/")

        if not thread_id or thread_id == "new":
            thread_id = str(uuid.uuid4())

        existing = self._active_turns.get(thread_id)
        if existing and existing.task and not existing.task.done():
            return (
                409,
                {
                    "type": "TURN_IN_PROGRESS",
                    "active_message_id": existing.message_id,
                    "turn_id": existing.turn_id,
                    "error": "A turn is already in progress on this thread",
                },
            )

        user_text = str(body.get("content") or "").strip()
        try:
            rules = parse_turn_rules(
                user_text, _extract_selected_node_ids(body.get("canvas_selection") or body.get("selection"))
            )
        except ProtectionBlocked as exc:
            return 400, {"error": str(exc)}
        # A conversation can span canvases. An unbound canvas gets its own ID,
        # not a deterministic ID derived from the shared chat.
        body = dict(body)
        explicit_workflow_id = body.get("workflow_id")
        unbound = body.get("current_tab_unbound") is True
        draft = body.get("draft")
        draft_content = draft.get("content") if isinstance(draft, dict) else None
        valid_draft = isinstance(draft_content, dict) and isinstance(draft_content.get("nodes"), list)
        if rules and valid_draft and not set(rules.ids) <= {
            str(n["id"]) for n in draft_content["nodes"] if isinstance(n, dict) and "id" in n
        }:
            return 400, {"error": "Los IDs protegidos no pertenecen al snapshot del canvas activo."}
        if unbound:
            if explicit_workflow_id or not valid_draft:
                return 400, {"error": "Unbound canvas requires its own fresh workflow snapshot"}
            workflow_id = f"wf_{uuid.uuid4().hex}"
        else:
            workflow_id = str(explicit_workflow_id or body.get("current_tab") or f"wf_{thread_id[:8]}")
        # A protected turn cannot be bypassed by another thread or a new seed.
        if self.crdt.protection_status(workflow_id):
            return 409, {"error": "Hay un turno protegido en este canvas. Esperá a que termine."}
        if rules and any(t.task is not None and not t.task.done() for t in self._active_turns.values()):
            return 409, {"error": "Finalizá los otros turnos antes de activar la protección."}
        previous_thread = self.storage.get_thread(thread_id)
        previous_workflow_id = previous_thread.get("workflow_id") if previous_thread else None
        switching = bool(previous_workflow_id and previous_workflow_id != workflow_id)
        if switching and not valid_draft:
            return 400, {"error": "Canvas changed: a fresh snapshot is required before sending"}
        if switching and any(t.task is not None and not t.task.done() for t in self._active_turns.values()):
            return 409, {"error": "Finish other active agent turns before switching the canvas"}
        body["_local_agent_active_workflow_id"] = workflow_id
        turn_id = f"turn_{uuid.uuid4().hex[:12]}"
        assistant_msg_id = str(uuid.uuid4())
        user_msg_id = str(body.get("client_message_id") or uuid.uuid4())

        # Seed CRDT from draft snapshot if provided and server doc is still empty.
        # If the doc was already seeded (e.g. via doc_subscribe empty baseline), bump lineage
        # and broadcast doc_reset + full doc_update so connected clients drop the old Doc cleanly.
        draft = body.get("draft")
        state = self.crdt.get_or_create(workflow_id)
        draft_sync_frames: list[dict[str, Any]] = []
        if isinstance(draft, dict) and isinstance(draft.get("content"), dict):
            draft_nodes = draft["content"].get("nodes") or []
            was_seeded = state.seeded
            if not was_seeded or switching or (len(state.nodes) == 0 and len(draft_nodes) > 0):
                state, upd = self.crdt.mint_from_workflow(
                    workflow_id,
                    draft["content"],
                    bump_lineage=was_seeded,
                    mark_user_nodes=True,
                )
                if was_seeded:
                    draft_sync_frames = [
                        {
                            "type": "doc_reset",
                            "data": {
                                "v": 1,
                                "workflow_id": workflow_id,
                                "seq": state.seq,
                                "lineage_seq": state.lineage_seq,
                                "actor": "system:mint",
                            },
                        },
                        {
                            "type": "doc_update",
                            "data": {
                                "v": 1,
                                "workflow_id": workflow_id,
                                "seq": state.seq,
                                "lineage_seq": state.lineage_seq,
                                "update_b64": base64.b64encode(upd).decode("ascii"),
                                "actor": "system:mint",
                            },
                        },
                    ]
        else:
            self.crdt.ensure_seeded(workflow_id)

        if rules:
            try:
                self.crdt.begin_protection(workflow_id, turn_id, rules)
            except (ProtectionBlocked, ValueError) as exc:
                return 400, {"error": str(exc)}
        # Release even if storage or task creation fails before the coroutine starts.
        try:
            return self._schedule_turn(
                thread_id, workflow_id, turn_id, assistant_msg_id, user_msg_id,
                user_text, body, draft_sync_frames, bool(rules),
            )
        except BaseException:
            if rules:
                self.crdt.end_protection(workflow_id, turn_id)
            raise

    def _schedule_turn(
        self, thread_id: str, workflow_id: str, turn_id: str, assistant_msg_id: str,
        user_msg_id: str, user_text: str, body: dict[str, Any],
        draft_sync_frames: list[dict[str, Any]], protected: bool,
    ) -> tuple[int, dict[str, Any]]:
        thread = self.storage.ensure_thread(thread_id, workflow_id=workflow_id)
        if not thread.get("title") and user_text:
            self.storage.update_thread_meta(thread_id, title=user_text[:80], preview=user_text[:160], workflow_id=workflow_id)
        else:
            self.storage.update_thread_meta(thread_id, preview=user_text[:160], workflow_id=workflow_id)

        attachments = body.get("attachments") or []
        user_content: dict[str, Any] = {"text": user_text}
        if attachments:
            user_content["attachments"] = attachments
            user_content["attachment_refs"] = [
                {"name": str(a), "display_name": os.path.basename(str(a)), "kind": "image"}
                for a in attachments
            ]
        if body.get("workflow_references"):
            user_content["workflow_references"] = body["workflow_references"]

        self.storage.add_message(
            thread_id=thread_id,
            role="user",
            turn_id=turn_id,
            content=user_content,
            status="complete",
            workflow_id=workflow_id,
            message_id=user_msg_id,
        )
        self.storage.add_message(
            thread_id=thread_id,
            role="assistant",
            turn_id=turn_id,
            content={"text": "", "thinking": [], "tool_calls": []},
            status="streaming",
            workflow_id=workflow_id,
            message_id=assistant_msg_id,
        )

        active = ActiveTurn(thread_id=thread_id, turn_id=turn_id, message_id=assistant_msg_id)
        self._active_turns[thread_id] = active
        active.task = asyncio.create_task(
            self._run_turn(active, workflow_id, body, draft_sync_frames=draft_sync_frames)
        )
        if protected:
            # Also covers cancel() before the coroutine's first instruction.
            active.task.add_done_callback(lambda _task: self.crdt.end_protection(workflow_id, turn_id))
        return (
            202,
            {
                "message_id": assistant_msg_id,
                "thread_id": thread_id,
                "workflow_id": workflow_id,
            },
        )

    async def cancel_turn(self, thread_id: str, message_id: str) -> tuple[int, dict[str, Any]]:
        active = self._active_turns.get(thread_id)
        # Resolve any parked asks on this thread as cancelled so cards unlock immediately
        for ask_id, pending in list(self._pending_asks.items()):
            if pending.thread_id == thread_id:
                self._pending_asks.pop(ask_id, None)
                self.storage.update_message(pending.message_id, pending_ask=None)
                await self.broadcast(
                    {
                        "type": "agent_ask_resolved",
                        "data": {
                            "ask_id": ask_id,
                            "message_id": pending.message_id,
                            "thread_id": thread_id,
                            "status": "cancelled",
                            "selected": None,
                        },
                    }
                )
                if not pending.future.done():
                    pending.future.cancel()

        if not active or active.message_id != message_id:
            # No matching live turn in memory (e.g. stale/orphaned); force-unstick that message without killing another turn
            self.storage.update_message(message_id, status="interrupted", pending_ask=None)
            await self.broadcast(
                {
                    "type": "agent_message_done",
                    "data": {
                        "message_id": message_id,
                        "thread_id": thread_id,
                        "usage": None,
                    },
                }
            )
            return 202, {"status": "cancelling"}

        active.cancel_event.set()
        if active.task and not active.task.done():
            active.task.cancel()

        # Only interrupt ComfyUI GPU execution if THIS turn actually queued a running workflow
        if active.active_prompt_ids:
            try:
                import httpx

                async with httpx.AsyncClient(timeout=3.0, trust_env=False) as client:
                    for pid in list(active.active_prompt_ids):
                        await client.post(f"{self._comfy_base_url}/interrupt", json={"prompt_id": pid})
            except Exception:
                pass

        return 202, {"status": "cancelling"}

    async def answer_ask(
        self,
        thread_id: str,
        ask_id: str,
        selected: list[str],
        other_text: str | None = None,
    ) -> tuple[int, dict[str, Any]]:
        pending = self._pending_asks.get(ask_id)
        if not pending or pending.thread_id != thread_id:
            return 409, {"error": "Ask is no longer pending", "status": "expired"}

        if pending.committed is not None:
            return 202, {"status": "answered", **pending.committed}

        committed: dict[str, Any] = {"selected": list(selected)}
        if other_text is not None:
            committed["other_text"] = other_text
        pending.committed = committed

        # Clear pending_ask on persisted message
        self.storage.update_message(pending.message_id, pending_ask=None)

        await self.broadcast(
            {
                "type": "agent_ask_resolved",
                "data": {
                    "ask_id": ask_id,
                    "message_id": pending.message_id,
                    "thread_id": thread_id,
                    "status": "answered",
                    "selected": list(selected),
                    **({"other_text": other_text} if other_text is not None else {}),
                },
            }
        )
        if not pending.future.done():
            pending.future.set_result(committed)
        return 202, {"status": "answered", **committed}

    # ------------------------------------------------------------------
    # Async Agent Execution Loop
    # ------------------------------------------------------------------
    async def _run_turn(
        self,
        active: ActiveTurn,
        workflow_id: str,
        body: dict[str, Any],
        *,
        draft_sync_frames: list[dict[str, Any]] | None = None,
    ) -> None:
        thread_id = active.thread_id
        msg_id = active.message_id
        full_text_parts: list[str] = []
        thinking_entries: list[dict[str, Any]] = []
        tool_summaries: list[dict[str, Any]] = []
        metrics = TurnMetrics()
        trace = RoundTrace(active.turn_id, TOOL_SCHEMAS)
        action_reports: list[dict[str, Any]] = []
        total_usage = {
            "input_tokens": 0,
            "output_tokens": 0,
            "total_tokens": 0,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
        }
        final_status = "complete"

        def protection_footer() -> str:
            status_fn = getattr(self.crdt, "protection_status", None)
            status = status_fn(workflow_id) if status_fn else None
            return format_protection_footer(status) if status else ""

        async def publish_answer(raw, report=None):
            # Validate complete text before any prose reaches the UI.
            # Tool and thinking events continue to stream independently.
            answer = response_text(raw, action_reports)
            trace.row["answer_chars"] = len(answer)
            full_text_parts.append(answer)
            await self.broadcast({
                "type": "agent_message_delta",
                "data": {"delta": answer, "message_id": msg_id, "thread_id": thread_id},
            })
            if canvas_inspected_or_edited and report is None:
                report = validate_canvas(self.crdt, tool_ctx.workflow_id, get_local_object_info)
            if report is not None:
                footer = format_validation_footer(report)
                full_text_parts.append(footer)
                await self.broadcast({
                    "type": "agent_message_delta",
                    "data": {"delta": footer, "message_id": msg_id, "thread_id": thread_id},
                })
            action_footer = format_action_footer(action_reports) + protection_footer()
            full_text_parts.append(action_footer)
            await self.broadcast({
                "type": "agent_message_delta",
                "data": {"delta": action_footer, "message_id": msg_id, "thread_id": thread_id},
            })

        try:
            for frame in draft_sync_frames or []:
                await self.broadcast(frame)

            cfg = load_config()
            profile = get_active_profile(cfg)
            if not profile.get("api_key") and "localhost" not in str(profile.get("base_url", "")) and "127.0.0.1" not in str(profile.get("base_url", "")):
                raise RuntimeError(
                    "尚未配置模型 API Key。请点击左下角设置图标（或顶部的「模型配置」按钮）填写 OpenAI 兼容 API 或 Anthropic API Key。"
                )

            system_prompt = self._build_system_prompt(cfg, workflow_id, body)
            llm_messages = self._build_llm_history(thread_id, body, metrics)

            async def _ask_and_wait(ask_payload: dict[str, Any]) -> dict[str, Any]:
                ask_id = ask_payload["ask_id"]
                loop = asyncio.get_running_loop()
                fut: asyncio.Future[dict[str, Any]] = loop.create_future()
                pending = PendingAsk(
                    ask_id=ask_id,
                    thread_id=thread_id,
                    message_id=msg_id,
                    payload=ask_payload,
                    future=fut,
                )
                self._pending_asks[ask_id] = pending
                self.storage.update_message(msg_id, pending_ask=ask_payload)
                await self.broadcast(
                    {
                        "type": "agent_ask",
                        "data": {**ask_payload, "thread_id": thread_id},
                    }
                )
                try:
                    return await fut
                finally:
                    self._pending_asks.pop(ask_id, None)
                    self.storage.update_message(msg_id, pending_ask=None)

            tool_ctx = ToolContext(
                thread_id=thread_id,
                message_id=msg_id,
                workflow_id=workflow_id,
                client_id=body.get("client_id"),
                comfy_base_url=self._comfy_base_url,
                crdt=self.crdt,
                storage=self.storage,
                broadcast=self.broadcast,
                ask_and_wait=_ask_and_wait,
                active_prompt_ids=active.active_prompt_ids,
            )

            max_rounds = max(1, int(cfg.get("max_tool_rounds") or 20))
            initial_read_seq = None
            final_only = False
            canvas_inspected_or_edited = False
            # At most one extra generation to close the turn, with no tools.
            # Never replay mutations to obtain a missing final answer.
            for _round in range(max_rounds + 1):
                if _round == max_rounds and not final_only:
                    final_only = True
                    llm_messages.append({
                        "role": "user",
                        "text": "The tool-round limit has been reached. Give a concise final response "
                                "in the user's language based only on confirmed results so far. "
                                "Clearly identify unfinished work. Do not call tools or claim unperformed actions.",
                    })
                if active.cancel_event.is_set():
                    raise asyncio.CancelledError()

                round_text: list[str] = []
                round_thinking: list[str] = []
                round_thinking_blocks: list[dict[str, Any]] = []
                round_tool_calls: list[ToolCallChunk] = []
                finish_reason: str | None = None

                metrics.begin_round()
                trace.begin(system_prompt, llm_messages, final_only)
                async for ev in stream_llm(
                    profile=profile,
                    system_prompt=system_prompt,
                    messages=llm_messages,
                    tools=[] if final_only else TOOL_SCHEMAS,
                    cancel_event=active.cancel_event,
                ):
                    trace.observe(ev)
                    if ev.kind == "thinking_delta":
                        round_thinking.append(ev.text)
                        await self.broadcast(
                            {
                                "type": "agent_thinking",
                                "data": {
                                    "delta": ev.text,
                                    "message_id": msg_id,
                                    "thread_id": thread_id,
                                },
                            }
                        )
                    elif ev.kind == "thinking_block" and ev.thinking_block:
                        round_thinking_blocks.append(ev.thinking_block)
                    elif ev.kind == "text_delta":
                        round_text.append(ev.text)
                    elif ev.kind == "tool_call" and ev.tool_call:
                        round_tool_calls.append(ev.tool_call)
                    elif ev.kind == "usage" and ev.usage:
                        measured = getattr(ev, "measured_usage", None)
                        metrics.usage(ev.usage if measured is None else measured)
                        for k in total_usage:
                            total_usage[k] += int(ev.usage.get(k) or 0)
                    elif ev.kind == "done":
                        finish_reason = ev.finish_reason

                trace.end_stream(finish_reason, metrics.calls[-1])
                if round_thinking:
                    entry: dict[str, Any] = {"text": "".join(round_thinking)}
                    if round_tool_calls:
                        entry["tool_call_id"] = round_tool_calls[0].id
                    thinking_entries.append(entry)

                assistant_round_text = "".join(round_text)
                # A truncated or malformed round is not a valid set of actions.
                # In particular, do not execute a complete-looking destructive call
                # if another call or its arguments were cut off in this round.
                blocked_reasons = {"content_filter", "refusal", "error", "incomplete_stream", "invalid_tool_arguments"}
                truncated = finish_reason in {"length", "max_tokens"}
                missing_calls = finish_reason in {"tool_calls", "tool_use"} and not round_tool_calls
                if (finish_reason in blocked_reasons or missing_calls
                        or (truncated and (round_tool_calls or assistant_round_text.strip()))
                        or (final_only and round_tool_calls)):
                    raise RuntimeError(
                        "El modelo no completo la respuesta de forma valida "
                        f"(motivo: {finish_reason or 'unknown'}). "
                        "No se ejecutaron las herramientas de esta ronda. "
                        "Las operaciones de rondas anteriores, si las hubo, se conservan."
                    )
                if not round_tool_calls:
                    if assistant_round_text.strip() and not truncated:
                        await publish_answer(assistant_round_text)
                        break
                    if final_only:
                        raise RuntimeError(
                            "El modelo termino sin respuesta final "
                            f"(motivo: {finish_reason or 'unknown'}). "
                            "Revisa el limite de generacion del modelo y el registro de ComfyUI. "
                            "No se repitieron operaciones anteriores."
                        )
                    final_only = True
                    llm_messages.append({
                        "role": "user",
                        "text": "The previous generation produced no visible final answer. "
                                "Give a short direct final answer in the user's language based on "
                                "the original request and confirmed tool results, if any. "
                                "If the task was not completed, say exactly what is still pending. "
                                "Do not use tools or claim unperformed actions.",
                    })
                    continue

                assistant_msg: dict[str, Any] = {
                    "role": "assistant",
                    "text": prose(assistant_round_text),
                    "tool_calls": [
                        {"id": tc.id, "name": tc.name, "arguments": tc.arguments}
                        for tc in round_tool_calls
                    ],
                }
                if round_thinking_blocks:
                    assistant_msg["thinking_blocks"] = round_thinking_blocks
                llm_messages.append(assistant_msg)

                pending_inspect: list[tuple[str, list[dict[str, str]]]] = []
                canvas_changed_this_round = False
                for tc in round_tool_calls:
                    if active.cancel_event.is_set():
                        raise asyncio.CancelledError()
                    started = time.monotonic()
                    await self.broadcast(
                        {
                            "type": "agent_tool_call",
                            "data": {
                                "message_id": msg_id,
                                "thread_id": thread_id,
                                "tool_call_id": tc.id,
                                "tool_name": tc.name,
                                "status": "running",
                            },
                        }
                    )
                    ok = True
                    meta: dict[str, Any] = {}
                    audited_workflow_id = tool_ctx.workflow_id
                    before_action = capture(self.crdt, audited_workflow_id) if tc.name in GRAPH_TOOLS else None
                    try:
                        metrics.tools["started"] += 1
                        trace.start_tool(tc.name)
                        try:
                            result_obj, meta = await execute_tool(tc.name, tc.arguments, tool_ctx)
                        finally:
                            trace.stop_tool()
                        if tc.name == "get_canvas":
                            canvas_inspected_or_edited = True
                        if isinstance(result_obj, dict) and not result_obj.get("error") and not result_obj.get("cancelled") and result_obj.get("ok") is not False and (
                            meta.get("op_ids") or tc.name in {"load_workflow", "new_tab", "switch_tab"}
                        ):
                            canvas_inspected_or_edited = True
                            canvas_changed_this_round = True
                        if isinstance(result_obj, dict) and (result_obj.get("error") or result_obj.get("ok") is False):
                            ok = False
                    except asyncio.CancelledError:
                        metrics.tools["cancelled"] += 1
                        if tc.name in GRAPH_TOOLS:
                            action_reports.append(verify_graph_action(
                                tc.name, tc.arguments, {"cancelled": True}, meta, before_action,
                                capture(self.crdt, audited_workflow_id), audited_workflow_id,
                            ))
                        elif tc.name == "run_workflow":
                            action_reports.append(verify_run({"cancelled": True}, audited_workflow_id))
                        dur_ms = max(1, int((time.monotonic() - started) * 1000))
                        await asyncio.shield(
                            self.broadcast(
                                {
                                    "type": "agent_tool_call",
                                    "data": {
                                        "message_id": msg_id,
                                        "thread_id": thread_id,
                                        "tool_call_id": tc.id,
                                        "tool_name": tc.name,
                                        "status": "error",
                                        "error_code": "cancelled",
                                        "duration_ms": dur_ms,
                                    },
                                }
                            )
                        )
                        raise
                    except Exception as e:
                        ok = False
                        result_obj = {"error": str(e)}

                    metrics.tool_result(result_obj if isinstance(result_obj, dict) else {})
                    if tc.name in AUDITED_TOOLS:
                        actual_result = result_obj if isinstance(result_obj, dict) else {}
                        if tc.name in GRAPH_TOOLS:
                            verification = verify_graph_action(
                                tc.name, tc.arguments, actual_result, meta, before_action,
                                capture(self.crdt, audited_workflow_id), audited_workflow_id,
                            )
                        else:
                            verification = verify_run(actual_result, audited_workflow_id)
                        if actual_result.get("protection_blocked"):
                            verification["protection_blocked"] = True
                            verification["protection_reason"] = actual_result.get("error")
                        action_reports.append(verification)
                        # Evidence first so it survives large tool-result truncation.
                        result_obj = {"action_verification": verification, **actual_result}
                        if verification.get("graph_changed"):
                            canvas_inspected_or_edited = True
                            canvas_changed_this_round = True

                    serialized = json.dumps(result_obj, ensure_ascii=False)
                    outcome = verification["status"] if tc.name in AUDITED_TOOLS else ("ok" if ok else "failed")
                    trace.result(result_obj if isinstance(result_obj, dict) else {}, len(serialized), outcome)
                    dur_ms = max(1, int((time.monotonic() - started) * 1000))
                    status_str = "success" if ok else "error"
                    done_tc_data: dict[str, Any] = {
                        "message_id": msg_id,
                        "thread_id": thread_id,
                        "tool_call_id": tc.id,
                        "tool_name": tc.name,
                        "status": status_str,
                        "duration_ms": dur_ms,
                    }
                    if meta.get("workflow_id") and meta.get("op_ids"):
                        done_tc_data["workflow_id"] = meta["workflow_id"]
                        done_tc_data["op_ids"] = meta["op_ids"]
                        if meta.get("doc_seq") and meta.get("doc_lineage_seq"):
                            done_tc_data["doc_seq"] = meta["doc_seq"]
                            done_tc_data["doc_lineage_seq"] = meta["doc_lineage_seq"]
                    if meta.get("job_id") and meta.get("job_workflow_id"):
                        done_tc_data["job_id"] = meta["job_id"]
                        done_tc_data["job_workflow_id"] = meta["job_workflow_id"]
                    if meta.get("download"):
                        done_tc_data["download"] = meta["download"]

                    await self.broadcast({"type": "agent_tool_call", "data": done_tc_data})

                    tool_summaries.append(
                        {
                            "id": tc.id,
                            "tool_call_id": tc.id,
                            "name": tc.name,
                            "tool_name": tc.name,
                            "status": status_str,
                            "duration_ms": dur_ms,
                        }
                    )
                    llm_messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": tc.id,
                            "text": serialized[:64000],
                            "is_error": not ok,
                        }
                    )
                    if meta.get("_inspect_images"):
                        pending_inspect.append((tc.name, meta["_inspect_images"]))

                # Permit exactly one successful, read-only inspection before the edit.
                if (_round == 0 and len(round_tool_calls) == 1 and tc.name == "get_canvas"
                        and ok and not pending_inspect and not canvas_changed_this_round
                        and tool_ctx.workflow_id == workflow_id and isinstance(result_obj, dict)
                        and result_obj.get("workflow_id") == workflow_id
                        and not result_obj.get("cancelled") and not result_obj.get("protection_blocked")
                        and type(result_obj.get("seq")) is int):
                    initial_read_seq = result_obj["seq"]
                    if finish_reason in {"tool_calls", "tool_use", "stop", "end_turn"}:
                        if active.cancel_event.is_set():
                            raise asyncio.CancelledError()
                        local_answer = inspected_reply(
                            body, result_obj, lambda: capture(self.crdt, workflow_id),
                            catalog_loader=get_local_object_info,
                        )
                        if local_answer:
                            trace.row["local_reply"] = True
                            trace.row["local_outcome"] = "already_present"
                            await publish_answer(local_answer)
                            break

                if canvas_changed_this_round:
                    report = validate_canvas(self.crdt, tool_ctx.workflow_id, get_local_object_info)
                    after_read = (_round == 1 and initial_read_seq is not None
                                  and tc.name == "set_widget" and before_action is not None
                                  and before_action.get("seq") == initial_read_seq)
                    if ((_round == 0 or after_read) and len(round_tool_calls) == 1 and not pending_inspect
                            and tc.name == "set_widget" and ok and len(action_reports) == 1
                            and action_reports[0].get("status") in {"verified", "no_change"}
                            and tool_ctx.workflow_id == workflow_id
                            and finish_reason in {"tool_calls", "tool_use", "stop", "end_turn"}):
                        if active.cancel_event.is_set():
                            raise asyncio.CancelledError()
                        local_answer = verified_reply(
                            body, tc.arguments, action_reports[0], before_action,
                            capture(self.crdt, workflow_id), catalog_loader=get_local_object_info,
                        )
                        if local_answer:
                            trace.row["local_reply"] = True
                            trace.row["local_outcome"] = action_reports[0]["status"]
                            await publish_answer(local_answer, report)
                            break
                    llm_messages.append({
                        "role": "user",
                        "text": "[Backend structural validation after tool operations; read-only evidence, "
                                "not permission to modify anything: " + json.dumps(report, ensure_ascii=False)
                                + "] Report its limitations accurately; do not repair unless the user requested it.",
                    })

                # Append visual inspection images AFTER all tool_result messages so OpenAI/Anthropic stay valid
                if pending_inspect:
                    all_imgs = [img for _, imgs in pending_inspect for img in imgs][:4]
                    src_names = ", ".join(dict.fromkeys(name for name, _ in pending_inspect))
                    llm_messages.append(
                        {
                            "role": "user",
                            "text": f"[Visual output from tool(s) '{src_names}' — inspect the image(s) above and report/verify quality to the user.]",
                            "images": all_imgs,
                        }
                    )

        except asyncio.CancelledError:
            final_status = "interrupted"
            notice = "\n\n*[已停止生成]*"
            if action_reports:
                notice += format_action_footer(action_reports)
            notice += protection_footer()
            full_text_parts.append(notice)
            await self.broadcast(
                {
                    "type": "agent_message_delta",
                    "data": {"delta": notice, "message_id": msg_id, "thread_id": thread_id},
                }
            )
        except Exception as e:
            logger.exception("LocalAgent turn failed")
            final_status = "error"
            err_text = f"\n\n**错误**: {e}"
            if action_reports:
                err_text += format_action_footer(action_reports)
            err_text += protection_footer()
            full_text_parts.append(err_text)
            await self.broadcast(
                {
                    "type": "agent_message_delta",
                    "data": {"delta": err_text, "message_id": msg_id, "thread_id": thread_id},
                }
            )
        finally:
            try:
                logger.info("%s", metrics.render(workflow_id, active.turn_id, final_status, action_reports))
            except Exception:
                logger.debug("LocalAgent metrics unavailable")
            try:
                trace.emit(logger, metrics, final_status)
            except Exception:
                logger.warning("LocalAgent: no se pudo registrar la telemetria de rondas")
            final_text = "".join(full_text_parts)
            self.storage.update_message(
                msg_id,
                status=final_status,
                content={
                    "text": final_text,
                    "thinking": thinking_entries,
                    "tool_calls": tool_summaries,
                },
                pending_ask=None,
            )
            self.storage.update_thread_meta(thread_id, preview=final_text[:160])
            # The task done callback covers failures in this finalization path.
            if getattr(self.crdt, "end_protection", None):
                self.crdt.end_protection(workflow_id, active.turn_id)
            if self._active_turns.get(thread_id) is active:
                self._active_turns.pop(thread_id, None)
            try:
                await asyncio.shield(
                    self.broadcast(
                        {
                            "type": "agent_message_done",
                            "data": {
                                "message_id": msg_id,
                                "thread_id": thread_id,
                                "usage": total_usage,
                            },
                        }
                    )
                )
            except Exception:
                pass

    def _build_system_prompt(self, cfg: dict[str, Any], workflow_id: str, body: dict[str, Any]) -> str:
        parts = [str(cfg.get("system_prompt") or "")]
        memories = self.storage.list_memories()
        if memories:
            mem_lines = "\n".join(f"- {k}: {v}" for k, v in memories.items())
            parts.append(f"\nSaved user preferences:\n{mem_lines}")

        # Inject always-on skills and any /skill or @skill mentioned in user message
        all_skills = self.storage.list_skills()
        user_content_lower = str(body.get("content") or "").lower()
        active_skills = [
            s for s in all_skills
            if s.get("always")
            or f"/{str(s.get('name', '')).lower()}" in user_content_lower
            or f"@{str(s.get('name', '')).lower()}" in user_content_lower
        ]
        if active_skills:
            skill_blocks = [f"### Skill: {s['name']}\n{s['body']}" for s in active_skills]
            parts.append("\nActive Skill Packs:\n" + "\n\n".join(skill_blocks))

        ctx_lines = [
            f"Active workflow_id: {workflow_id}",
            "Answer concisely. Never reproduce backend audit sections. Use only this turn's "
            "tool results for actions. If an operation was not performed, say so. "
            "Never invent tool calls, verification statuses or current canvas values.",
            "A conversation may span several workflows. Treat previous canvas descriptions and node IDs "
            "as historical, not as live state. Inspect the active canvas and verify the node identity "
            "before modifying or running it. Do not switch to a different canvas unless the current user "
            "explicitly requests it; ask for clarification if a reference only exists in a previous canvas.",
            "For workflow inspection, call get_canvas and use structural_validation. "
            "After edits use the latest backend validation report. A partial graph is allowed; "
            "do not add or connect anything merely to make validation pass unless requested. "
            "Report missing required inputs and uncertainty; even structurally_complete is not "
            "proof of native validation or execution. Do not claim a successful run without a "
            "completed successful run_workflow result. Do not claim an edit without a tool result. "
            "A queued, still-running, cancelled or failed operation is not completed.",
            "Every graph edit and run tool returns action_verification from the backend. "
            "Only status verified confirms a simple graph postcondition; observed means a "
            "difference was detected but the exact operation was not verified. Explicitly "
            "state no_change, unverified, not_confirmed, unexpected_changes, failed or cancelled "
            "when applicable; never claim these were successful changes. Do not automatically "
            "repeat a mutation just because its verification is uncertain. A node field or link "
            "changed by a tool is not permission to change unrelated nodes or links. "
            "Only execution_succeeded confirms ComfyUI reported completed execution; queued "
            "and still_running do not. Verification concerns backend state, not frontend acknowledgement.",
        ]
        status_fn = getattr(self.crdt, "protection_status", None)
        protection = status_fn(workflow_id) if status_fn else None
        if protection:
            ctx_lines.append(
                "Current turn backend constraints: " + json.dumps(protection, ensure_ascii=False)
                + ". Stay on this canvas. read_only: inspect only. execution_blocked: never run. "
                "Protect listed nodes and incident links. If editable, a protected output may feed "
                "a free input on a new node created this turn. Preserve initial links when flagged. "
                "Do permitted work. Never retry a refusal or invent audit reports. "
                "Only run if requested and allowed. Restrictions expire after this turn."
            )
        if body.get("attachments"):
            img_names = [str(a) for a in body["attachments"] if os.path.splitext(str(a))[1].lower() in VIEWABLE_EXTS]
            if img_names:
                ctx_lines.append(
                    f"Uploaded image attachment filename(s) in ComfyUI input/ (can be wired into LoadImage.image): {json.dumps(img_names, ensure_ascii=False)}"
                )
            att_notes = _describe_non_image_attachments(body["attachments"])
            if att_notes:
                ctx_lines.append("Attached non-image files:\n" + "\n".join(att_notes))
        if body.get("open_tabs"):
            ctx_lines.append(f"Open tabs: {json.dumps(body['open_tabs'], ensure_ascii=False)}")
        if body.get("canvas_selection") or body.get("selection"):
            sel = body.get("canvas_selection") or body.get("selection")
            ctx_lines.append(f"User selected nodes on canvas: {json.dumps(sel, ensure_ascii=False)}")
            sel_ids = _extract_selected_node_ids(sel)
            if sel_ids:
                details = self.crdt.export_summary(workflow_id, node_ids=sel_ids, compact=False)
                if details.get("nodes"):
                    ctx_lines.append(
                        f"Selected nodes full details: {json.dumps(details, ensure_ascii=False)[:12000]}"
                    )
        if body.get("workflow_references"):
            refs = []
            for ref in body["workflow_references"]:
                wid = ref.get("workflow_id")
                wf_json = read_local_workflow(str(wid)) if wid else None
                refs.append({"ref": ref, "workflow": wf_json})
            ctx_lines.append(f"Referenced workflows: {json.dumps(refs, ensure_ascii=False)[:8000]}")
        parts.append("\nCurrent workspace context:\n" + "\n".join(ctx_lines))
        return "\n".join(parts)

    def _build_llm_history(self, thread_id: str, latest_body: dict[str, Any], metrics: TurnMetrics | None = None) -> list[dict[str, Any]]:
        rows = self.storage.get_messages(thread_id)
        raw_lengths = []
        history: list[dict[str, Any]] = []
        for row in rows:
            if row["status"] == "streaming":
                continue
            role = row["role"]
            content_obj = row.get("content") or {}
            text = str(content_obj.get("text") or "")
            original_length = len(text)
            if role == "assistant":
                text = history_prose(text)
            current_workflow = latest_body.get("_local_agent_active_workflow_id")
            historical_workflow = row.get("workflow_id")
            prefix = ""
            if current_workflow and historical_workflow and historical_workflow != current_workflow:
                prefix = f"[Previous canvas: {historical_workflow}]\n"
            if original_length and role in ("user", "assistant"):
                raw_lengths.append((role, original_length + len(prefix)))
            elif role == "user" and content_obj.get("attachments"):
                raw_lengths.append((role, len("[Attached file(s)]")))
            if text:
                text = prefix + text
            if role == "user" and (text or content_obj.get("attachments")):
                entry: dict[str, Any] = {"role": "user", "text": text or "[Attached file(s)]"}
                if content_obj.get("attachments"):
                    entry["_attachments"] = list(content_obj["attachments"])
                history.append(entry)
            elif role == "assistant" and text:
                history.append({"role": "assistant", "text": text})

        # Context window guard: keep newest messages within message & char budget
        trimmed = False
        if len(history) > MAX_HISTORY_MESSAGES:
            history = history[-MAX_HISTORY_MESSAGES:]
            trimmed = True
        total_chars = sum(len(m["text"]) for m in history)
        while len(history) > 2 and total_chars > MAX_HISTORY_CHARS:
            removed = history.pop(0)
            total_chars -= len(removed["text"])
            trimmed = True
        if trimmed and history:
            # Ensure conversation starts with a user turn (required by Anthropic)
            while len(history) > 1 and history[0]["role"] != "user":
                history.pop(0)

        if metrics is not None:
            metrics.before = window_chars(raw_lengths, MAX_HISTORY_MESSAGES, MAX_HISTORY_CHARS)
            metrics.after = sum(len(m["text"]) for m in history)
            metrics.messages = len(history)

        # Load images for up to the 2 most recent user turns carrying attachments
        attached_turns = 0
        for entry in reversed(history):
            atts = entry.pop("_attachments", None)
            if not atts or attached_turns >= 2:
                continue
            images = _load_attachment_images(atts)
            if images:
                entry["images"] = images
                attached_turns += 1

        latest_atts = latest_body.get("attachments") or []
        if latest_atts and history and history[-1]["role"] == "user" and "images" not in history[-1]:
            images = _load_attachment_images(latest_atts)
            if images:
                history[-1]["images"] = images
        return history


def _extract_selected_node_ids(sel: Any) -> list[str]:
    ids: list[str] = []
    if isinstance(sel, list):
        for item in sel:
            if isinstance(item, (int, str)):
                ids.append(str(item))
            elif isinstance(item, dict) and item.get("id") is not None:
                ids.append(str(item["id"]))
    elif isinstance(sel, dict):
        for key in ("node_ids", "nodes", "selected_node_ids", "ids"):
            val = sel.get(key)
            if isinstance(val, list):
                ids.extend(_extract_selected_node_ids(val))
        if sel.get("id") is not None:
            ids.append(str(sel["id"]))
    return list(dict.fromkeys(ids))


def _describe_non_image_attachments(attachments: list[str]) -> list[str]:
    notes: list[str] = []
    for raw in attachments[:20]:
        name = str(raw)
        ext = os.path.splitext(name)[1].lower()
        if ext in VIEWABLE_EXTS:
            continue
        if ext in READABLE_EXTS:
            notes.append(f"- [readable text] {name} (use read_asset to read contents)")
        elif ext in PROBEABLE_EXTS:
            notes.append(f"- [media] {name} (use probe_media to inspect metadata or extract a frame)")
        elif ext in REFERENCE_EXTS:
            notes.append(f"- [reference file] {name} (wire filename directly into Load3D/LoadImage node)")
        else:
            notes.append(f"- [attached file] {name}")
    return notes


def _encode_image_for_vlm(path: str, max_side: int = 1536, max_bytes: int = 3_500_000) -> dict[str, str] | None:
    """Read an image from disk and resize/compress via Pillow if large so VLM APIs always accept it."""
    import io

    try:
        file_size = os.path.getsize(path)
        mtype = mimetypes.guess_type(path)[0] or "image/png"
        if file_size <= max_bytes and mtype in ("image/jpeg", "image/png", "image/webp"):
            with open(path, "rb") as f:
                raw = f.read()
            return {"media_type": mtype, "data": base64.b64encode(raw).decode("ascii")}

        # Large image (e.g. 26MB lossless PNG): downscale & JPEG-encode using Pillow
        from PIL import Image  # type: ignore

        with Image.open(path) as im:
            im = im.convert("RGB")
            w, h = im.size
            if max(w, h) > max_side:
                scale = max_side / float(max(w, h))
                im = im.resize((max(1, int(w * scale)), max(1, int(h * scale))), Image.Resampling.LANCZOS)
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=85, optimize=True)
            return {"media_type": "image/jpeg", "data": base64.b64encode(buf.getvalue()).decode("ascii")}
    except Exception:
        return None


def _load_attachment_images(attachments: list[str]) -> list[dict[str, str]]:
    images: list[dict[str, str]] = []
    try:
        import folder_paths  # type: ignore

        input_dir = folder_paths.get_input_directory()
    except Exception:
        input_dir = os.path.abspath("input")

    abs_input_dir = os.path.abspath(input_dir)
    for name in attachments[:8]:
        ext = os.path.splitext(str(name))[1].lower()
        if ext not in VIEWABLE_EXTS:
            continue
        candidate = os.path.abspath(os.path.join(abs_input_dir, str(name).lstrip("/\\")))
        try:
            within = os.path.commonpath([abs_input_dir, candidate]) == abs_input_dir
        except ValueError:
            within = False
        if not within or not os.path.isfile(candidate):
            continue
        encoded = _encode_image_for_vlm(candidate)
        if encoded:
            images.append(encoded)
    return images
