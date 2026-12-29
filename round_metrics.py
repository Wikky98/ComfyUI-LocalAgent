"""Turn-local numeric measurements. Never serialize provider or user payloads."""
from __future__ import annotations

import json
import os
import re
import threading
import time
from pathlib import Path

_FINISH = {"stop", "end_turn", "tool_calls", "tool_use", "max_tokens", "length",
           "refusal", "content_filter", "error", "incomplete_stream",
           "invalid_tool_arguments", "stop_sequence", "pause_turn", "cancelled"}
_OUTCOMES = {"verified", "failed", "no_change", "observed", "unexpected_changes",
             "not_confirmed", "unverified", "cancelled", "queued", "still_running",
             "execution_succeeded", "blocked", "ok"}
_WRITE_LOCK = threading.Lock()
_CAP = 5 * 1024 * 1024


def _ms(start):
    return max(0, round((time.monotonic() - start) * 1000))


def _append(directory, record):
    # Explicit opt-in. One JSON line per turn, one rotated backup.
    if record.get("turn") == "local" or not (directory / "telemetry.enabled").is_file():
        return
    path = directory / "rounds.jsonl"
    encoded = (json.dumps(record, ensure_ascii=True, separators=(",", ":")) + "\n").encode()
    if len(encoded) > _CAP:
        raise ValueError("oversized record")
    with _WRITE_LOCK:
        if path.is_symlink():
            raise OSError("invalid destination")
        if path.exists() and path.stat().st_size + len(encoded) > _CAP:
            path.replace(directory / "rounds.jsonl.1")
        with path.open("ab") as out:
            out.write(encoded)


class RoundTrace:
    def __init__(self, turn_id, schemas):
        self.turn = turn_id if re.fullmatch(r"turn_[a-f0-9]{12}", turn_id) else "local"
        self.names = {s["name"] for s in schemas} | {"connect_nodes", "disconnect_nodes", "delete_nodes"}
        self.catalog = len(json.dumps(schemas, ensure_ascii=False, separators=(",", ":")))
        self.rows = []
        self.pending = None
        root = os.getenv("LOCALAPPDATA") or Path.home() / ".local" / "state"
        self.directory = Path(root) / "ComfyUI-LocalAgent" / "telemetry"

    def begin(self, system, messages, final_only):
        self.close()
        self.row = dict(round=len(self.rows) + 1, final_only=bool(final_only),
                        system_chars=len(system), catalog_chars=0 if final_only else self.catalog,
                        message_text_chars=sum(len(m.get("text") or "") for m in messages),
                        prior_tool_chars=sum(len(m.get("text") or "") for m in messages if m.get("role") == "tool"),
                        input_tokens=None, output_tokens=None, total_tokens=None,
                        first_delta_ms=None, first_kind=None, llm_ms=None, round_ms=None,
                        text_chars=0, thinking_chars=0, answer_chars=0, requested=0,
                        finish=None, tools=[])
        self.rows.append(self.row)
        self.start = time.monotonic()

    def observe(self, ev):
        r = self.row
        if ev.kind in ("text_delta", "thinking_delta") and ev.text:
            if r["first_delta_ms"] is None:
                r.update(first_delta_ms=_ms(self.start), first_kind=ev.kind.split("_")[0])
            r["text_chars" if ev.kind == "text_delta" else "thinking_chars"] += len(ev.text)
        elif ev.kind == "tool_call" and ev.tool_call:
            r["requested"] += 1
        elif ev.kind == "usage":
            stamp = getattr(ev, "first_delta", None)
            if stamp and stamp[1] in ("text","thinking","tool"):
                r.update(first_delta_ms=max(0, round((stamp[0] - self.start) * 1000)), first_kind=stamp[1])

    def end_stream(self, reason, counts):
        r = self.row
        r["llm_ms"] = _ms(self.start)
        r["finish"] = reason if reason in _FINISH else "unknown"
        for key in ("input_tokens","output_tokens","total_tokens"):
            if type(counts.get(key)) is int and counts[key] >= 0:
                r[key] = counts[key]
        if r["total_tokens"] is None and None not in (r["input_tokens"], r["output_tokens"]):
            r["total_tokens"] = r["input_tokens"] + r["output_tokens"]

    def start_tool(self, name):
        self.pending = dict(name=name if name in self.names else "unknown",
                            tool_ms=None, outcome=None, result_chars=None, context_chars=None)
        self.row["tools"].append(self.pending)
        self.tool_start = time.monotonic()

    def stop_tool(self):
        if self.pending is not None and self.pending["tool_ms"] is None:
            self.pending["tool_ms"] = _ms(self.tool_start)

    def result(self, obj, size, outcome):
        self.stop_tool()
        if obj.get("protection_blocked"):
            outcome = "blocked"
        elif obj.get("cancelled"):
            outcome = "cancelled"
        self.pending.update(outcome=outcome if outcome in _OUTCOMES else "unknown",
                            result_chars=size, context_chars=min(size, 64000))
        self.pending = None

    def close(self, status="complete", counts=None):
        if not self.rows or self.row["round_ms"] is not None:
            return
        reason = "cancelled" if status == "interrupted" else "error"
        if self.pending is not None:
            self.stop_tool()
            self.pending["outcome"] = reason if reason == "cancelled" else "failed"
            self.pending = None
        if self.row["llm_ms"] is None:
            self.end_stream(reason, counts or {})
        self.row["round_ms"] = _ms(self.start)

    def emit(self, logger, metrics, status):
        self.close(status, metrics.calls[-1] if metrics.calls else {})
        record = dict(version=1, turn=self.turn, unix_end=int(time.time()),
                      status=status if status in {"complete","interrupted","error"} else "unknown",
                      duration_ms=_ms(metrics.started), history_before=metrics.before,
                      history_after=metrics.after, rounds=self.rows)
        for row in self.rows:
            logger.info("[LocalAgent] ROUND %s %s", self.turn, json.dumps(row, separators=(",",":")))
        _append(self.directory, record)
