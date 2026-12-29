"""Read-only structural checks of the LocalAgent CRDT compiler's API prompt.

This is not ComfyUI's native prompt validation and never queues a job.
Checks are deliberately conservative for frontend-only/custom/subgraph nodes.
"""
from __future__ import annotations

from collections import deque
from typing import Any

_VIRTUAL_TYPES = {"Reroute", "PrimitiveNode", "Note", "MarkdownNote"}
_MAX_DETAILS = 20
_CORE_PORT_TYPES = {"MODEL", "CLIP", "VAE", "LATENT", "IMAGE", "MASK", "CONDITIONING"}


def _id(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def inspect_structure(summary: dict, prompt: dict, catalog: dict) -> dict:
    """Inspect all compiled nodes, including draft branches not feeding outputs."""
    graph_nodes = {
        _id(node["id"]): node
        for node in summary.get("nodes", [])
        if isinstance(node, dict) and "id" in node
    }
    report = {
        "workflow_id": summary.get("workflow_id"),
        "seq": summary.get("seq"),
        "scope": "whole_canvas_backend_compiled_prompt",
        "native_validation": False,
        "execution_verified": False,
        "node_count": summary.get("total_nodes", len(graph_nodes)),
        "link_count": len(summary.get("links", [])),
        "compiled_node_count": len(prompt),
        "active_output_count": 0,
    }
    issues: list[dict] = []
    uncertainties: list[dict] = []

    def problem(code: str, node_id: str | None = None, **details: Any) -> None:
        issues.append({"code": code, **({"node_id": node_id} if node_id is not None else {}), **details})

    def uncertain(code: str, **details: Any) -> None:
        uncertainties.append({"code": code, **details})

    if report["node_count"] != len(graph_nodes):
        uncertain("partial_canvas_snapshot")

    if summary.get("subgraphs"):
        uncertain("subgraph_definitions_not_validated")
    if not catalog and graph_nodes:
        uncertain("node_catalog_unavailable")
    for nid, node in graph_nodes.items():
        if node.get("mode", 0) in (2, 4) or node.get("type") in _VIRTUAL_TYPES:
            continue
        if nid not in prompt:
            uncertain("node_not_compiled", node_id=nid, node_type=node.get("type"))

    dependencies: dict[str, set[str]] = {nid: set() for nid in prompt}
    output_nodes: set[str] = set()
    for nid, node in prompt.items():
        node_type = node.get("class_type")
        spec = catalog.get(node_type)
        if not isinstance(spec, dict):
            uncertain("node_definition_unavailable", node_id=nid, node_type=node_type)
            continue
        if spec.get("output_node"):
            output_nodes.add(nid)
        sections = spec.get("input")
        inputs = node.get("inputs")
        if not isinstance(sections, dict) or not isinstance(inputs, dict):
            uncertain("input_schema_unavailable", node_id=nid, node_type=node_type)
            continue
        required = sections.get("required", {})
        optional = sections.get("optional", {})
        if not isinstance(required, dict) or not isinstance(optional, dict):
            uncertain("input_schema_unavailable", node_id=nid, node_type=node_type)
            continue
        for name in required:
            if name not in inputs or inputs[name] is None:
                problem("missing_required_input", nid, node_type=node_type, input=name)
        for name, value in inputs.items():
            # Standard ComfyUI API prompt links are [node_id, output_index].
            if not isinstance(value, list):
                continue
            if len(value) != 2 or not isinstance(value[0], (str, int)) or type(value[1]) is not int:
                uncertain("list_input_not_checked", node_id=nid, input=name)
                continue
            source_id, slot = _id(value[0]), value[1]
            source = prompt.get(source_id)
            if not isinstance(source, dict):
                problem("invalid_source_node", nid, input=name, source_id=source_id)
                continue
            dependencies[nid].add(source_id)
            source_spec = catalog.get(source.get("class_type"), {})
            outputs = source_spec.get("output")
            if not isinstance(outputs, (list, tuple)):
                uncertain("output_schema_unavailable", node_id=source_id)
            elif slot < 0 or slot >= len(outputs):
                problem("invalid_output_slot", nid, input=name, source_id=source_id, slot=slot)
            else:
                expected_spec = required.get(name, optional.get(name))
                expected = expected_spec[0] if isinstance(expected_spec, (list, tuple)) and expected_spec else None
                actual = outputs[slot]
                if (isinstance(expected, str) and isinstance(actual, str)
                        and expected in _CORE_PORT_TYPES and actual in _CORE_PORT_TYPES and expected != actual):
                    problem("incompatible_core_port_types", nid, input=name, expected=expected, actual=actual)

    report["active_output_count"] = len(output_nodes)
    if graph_nodes and not output_nodes:
        problem("no_active_output_node")

    # Detect dependency cycles without recursion (large graphs are possible).
    dependents: dict[str, set[str]] = {nid: set() for nid in prompt}
    remaining = {nid: len(deps) for nid, deps in dependencies.items()}
    for nid, deps in dependencies.items():
        for dep in deps:
            dependents[dep].add(nid)
    ready = deque(nid for nid, count in remaining.items() if count == 0)
    while ready:
        nid = ready.popleft()
        for other in dependents[nid]:
            remaining[other] -= 1
            if remaining[other] == 0:
                ready.append(other)
    if any(remaining.values()):
        problem("cyclic_or_cycle_dependent_nodes", count=sum(count > 0 for count in remaining.values()))

    # A partial branch is useful during editing; distinguish it from output paths.
    reachable = set(output_nodes)
    pending = list(output_nodes)
    while pending:
        nid = pending.pop()
        for dep in dependencies[nid] - reachable:
            reachable.add(dep)
            pending.append(dep)
    for issue in issues:
        if "node_id" in issue:
            issue["feeds_active_output"] = issue["node_id"] in reachable
    report["nodes_outside_output_paths"] = len(set(prompt) - reachable)
    report["issue_count"] = len(issues)
    report["uncertainty_count"] = len(uncertainties)
    report["issues"] = issues[:_MAX_DETAILS]
    report["uncertainties"] = uncertainties[:_MAX_DETAILS]
    if uncertainties:
        report["status"] = "unverified"
    elif not graph_nodes:
        report["status"] = "empty"
    elif issues:
        report["status"] = "incomplete"
    else:
        report["status"] = "structurally_complete"
    return report


def validate_canvas(crdt: Any, workflow_id: str, catalog_loader: Any) -> dict:
    """Return a report for the turn's canvas only; failure is not a tool failure."""
    try:
        # No awaits: the three synchronous reads run in the same event-loop turn.
        state = crdt.get_or_create(workflow_id)
        if not state.seeded:
            raise ValueError("workflow_not_seeded")
        before = (state.seq, state.lineage_seq)
        summary = crdt.export_summary(workflow_id, compact=True)
        catalog = catalog_loader()
        prompt = crdt.build_api_prompt(workflow_id)
        state_after = crdt.get_or_create(workflow_id)
        if state_after is not state or (state_after.seq, state_after.lineage_seq) != before:
            raise ValueError("workflow_changed_during_validation")
        return inspect_structure(summary, prompt, catalog)
    except Exception as exc:
        return {
            "workflow_id": workflow_id,
            "status": "unverified",
            "native_validation": False,
            "execution_verified": False,
            "uncertainty_count": 1,
            "uncertainties": [{"code": "snapshot_or_compilation_unavailable", "detail": type(exc).__name__}],
        }


def format_validation_footer(report: dict) -> str:
    """Deterministic evidence displayed independently of the model's prose."""
    status = report.get("status")
    labels = {
        "empty": "Canvas vacío.",
        "incomplete": "Grafo incompleto.",
        "unverified": "Validación estructural no concluyente.",
        "structurally_complete": "Sin problemas estructurales detectados.",
    }
    lines = ["", "", "**Comprobación estructural local (backend):** " + labels.get(status, labels["unverified"])]
    if report.get("node_count") is not None:
        lines.append(f"- {report['node_count']} nodos; {report['link_count']} enlaces; {report['active_output_count']} nodos de salida activos.")
    missing = [i for i in report.get("issues", []) if i.get("code") == "missing_required_input"]
    for item in missing[:8]:
        # Escape code backticks in arbitrary custom-node metadata.
        node = str(item.get("node_type", "")).replace("`", "'").replace("\n", " ")[:100]
        name = str(item.get("input", "")).replace("`", "'").replace("\n", " ")[:100]
        nid = str(item.get("node_id", "")).replace("`", "'").replace("\n", " ")[:48]
        lines.append(f"- Nodo `{nid}` (`{node}`): falta `{name}`.")
    if any(i.get("code") == "no_active_output_node" for i in report.get("issues", [])):
        lines.append("- No hay un nodo de salida activo reconocido.")
    other = [i for i in report.get("issues", []) if i.get("code") not in {"missing_required_input", "no_active_output_node"}]
    for item in other[:4]:
        lines.append(f"- Problema estructural: `{item['code']}`.")
    if report.get("issue_count", 0):
        lines.append(f"- Problemas detectados: {report['issue_count']} (incluye ramas en construcción).")
    if report.get("uncertainty_count", 0):
        lines.append(f"- Aspectos no comprobados: {report['uncertainty_count']}.")
    lines.append("- Esta comprobación no ejecuta el workflow ni sustituye la validación nativa de ComfyUI.")
    return "\n".join(lines)
