"""Per-turn counters. Never retain prompts, tool arguments, assets or responses."""
from __future__ import annotations

import re
import time
from collections import Counter
from dataclasses import dataclass, field


def window_chars(lengths, max_messages, max_chars):
    """Mirror the history cutoff on (role, length) pairs, without loading images."""
    window = lengths[-max_messages:]
    total = sum(size for _, size in window)
    start = 0
    while len(window) - start > 2 and total > max_chars:
        total -= window[start][1]
        start += 1
    if start or len(lengths) > max_messages:
        while len(window) - start > 1 and window[start][0] != "user":
            total -= window[start][1]
            start += 1
    return total


def _count(value):
    return type(value) is int and value >= 0


@dataclass
class TurnMetrics:
    started: float = field(default_factory=time.monotonic)
    calls: list[dict] = field(default_factory=list)
    tools: Counter = field(default_factory=Counter)
    before: int | None = None
    after: int | None = None
    messages: int = 0

    def begin_round(self):
        self.calls.append({})

    def usage(self, values):
        if self.calls and isinstance(values, dict):
            # Provider events may be cumulative within one stream.
            for key in ("input_tokens", "output_tokens", "total_tokens"):
                if _count(values.get(key)):
                    self.calls[-1][key] = values[key]

    def tokens(self, key):
        observed = []
        for row in self.calls:
            value = row.get(key)
            if key == "total_tokens" and value is None and {"input_tokens","output_tokens"} <= row.keys():
                value = row["input_tokens"] + row["output_tokens"]
            if value is not None:
                observed.append(value)
        if not observed:
            return "N/D"
        if len(observed) != len(self.calls):
            return f"N/D (parcial {sum(observed)} en {len(observed)}/{len(self.calls)})"
        return str(sum(observed))

    def tool_result(self, result):
        if result.get("protection_blocked"):
            self.tools["blocked"] += 1
        elif result.get("cancelled"):
            self.tools["cancelled"] += 1
        elif result.get("error") or result.get("ok") is False:
            self.tools["failed"] += 1

    def render(self, workflow_id, turn_id, status, reports):
        safe = lambda value: re.sub(r"[^a-zA-Z0-9_.-]", "_", str(value))[:64]
        duration = max(0, time.monotonic() - self.started)
        verified = sum(r.get("status") == "verified" for r in reports)
        runs = sum(r.get("status") == "execution_succeeded" for r in reports)
        reduction = "N/D"
        if self.before and self.after is not None:
            reduction = f"{100*(self.before-self.after)/self.before:.2f}%"
        history = "N/D" if self.after is None else f"{self.messages} mensajes | caracteres {self.before} -> {self.after}"
        return (
            f"[LocalAgent] PERFORMANCE | turno={safe(turn_id)} | canvas_inicial={safe(workflow_id)}\n"
            f"Estado={status} | duracion={duration:.2f}s | llamadas_LLM={len(self.calls)}\n"
            f"Tokens entrada={self.tokens('input_tokens')} | salida={self.tokens('output_tokens')} | "
            f"total={self.tokens('total_tokens')}\n"
            f"Herramientas={self.tools['started']} | ediciones_verificadas={verified} | "
            f"ejecuciones_exitosas={runs} | bloqueadas={self.tools['blocked']} | "
            f"fallidas={self.tools['failed']} | canceladas={self.tools['cancelled']}\n"
            f"Historial inicial={history} | reduccion_texto={reduction}"
        )
