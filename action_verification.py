"""Read-only verification of LocalAgent tool postconditions.

Snapshots describe the backend CRDT, not acknowledgement by the frontend.
No retry, rollback, permission change, native execution or graph edit occurs here.
"""
from __future__ import annotations

from copy import deepcopy
from typing import Any

GRAPH_TOOLS = frozenset({
    "add_node", "connect", "connect_nodes", "disconnect", "disconnect_nodes",
    "set_widget", "set_node_field", "delete_node", "delete_nodes", "clear_canvas",
    "load_workflow", "insert_workflow", "add_group", "delete_group", "edit_subgraph_widget",
})
AUDITED_TOOLS = GRAPH_TOOLS | {"run_workflow"}
_LIMIT = 20
_ABSENT = object()


def _id(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _equal(a: Any, b: Any) -> bool:
    # pycrdt serializes numeric values as floats on some versions.
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(_equal(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(_equal(x, y) for x, y in zip(a, b))
    return a == b


def capture(crdt: Any, workflow_id: str) -> dict | None:
    try:
        snapshot = crdt.capture_action_snapshot(workflow_id)
        if snapshot.get("workflow_id") != workflow_id:
            return None
        if not all(isinstance(snapshot.get(k), dict) for k in ("nodes", "links", "definitions")):
            return None
        if not isinstance(snapshot.get("groups"), list):
            return None
        return snapshot
    except Exception:
        return None


def _changed_keys(a: dict, b: dict) -> set:
    return {k for k in a.keys() | b.keys() if not _equal(a.get(k, _ABSENT), b.get(k, _ABSENT))}


def _link_nodes(link: Any) -> set[str]:
    return {_id(link[1]), _id(link[3])} if isinstance(link, list) and len(link) >= 5 else set()


def _slot_index(node: dict, key: str, ref: Any) -> int | None:
    slots = node.get(key) or []
    if type(ref) is int or (isinstance(ref, str) and ref.isdigit()):
        i = int(ref)
        if 0 <= i < len(slots):
            return i
    for i, slot in enumerate(slots):
        if isinstance(slot, dict) and str(slot.get("name", "")).lower() == str(ref).lower():
            return i
    return None


def _link_matches_slots(snap: dict, link: list) -> bool:
    try:
        lid, source, out_idx, target, in_idx = link[:5]
        source_slot = snap["nodes"][_id(source)]["outputs"][int(out_idx)]
        target_slot = snap["nodes"][_id(target)]["inputs"][int(in_idx)]
        return (
            _id(lid) in {_id(v) for v in source_slot.get("links") or []}
            and target_slot.get("link") is not None
            and _id(target_slot["link"]) == _id(lid)
        )
    except (KeyError, IndexError, TypeError, ValueError):
        return False


def _slot_changes_match(before: dict, after: dict, removed: set[str], added: set[str], widget_target: tuple[str, Any] | None = None) -> bool:
    """Check surviving slot metadata and pointers, not just the link-map diff."""
    old_nodes, new_nodes = before["nodes"], after["nodes"]
    touched = set().union(
        *(_link_nodes(before["links"][lid]) for lid in removed),
        *(_link_nodes(after["links"][lid]) for lid in added),
    )
    expected = {
        nid: {
            key: deepcopy(old_nodes[nid].get(key, _ABSENT))
            if key in old_nodes[nid] else _ABSENT
            for key in ("inputs", "outputs")
        }
        for nid in touched if nid in old_nodes and nid in new_nodes
    }
    try:
        for lid in sorted(removed):
            ln = before["links"][lid]
            source, dest = _id(ln[1]), _id(ln[3])
            if source in expected:
                outs = expected[source]["outputs"]
                if isinstance(outs, list) and 0 <= int(ln[2]) < len(outs):
                    slot = outs[int(ln[2])]
                    slot["links"] = [v for v in (slot.get("links") or []) if _id(v) != lid]
            if dest in expected:
                ins = expected[dest]["inputs"]
                if isinstance(ins, list) and 0 <= int(ln[4]) < len(ins):
                    slot = ins[int(ln[4])]
                    if _id(slot.get("link")) == lid:
                        slot["link"] = None
        for lid in sorted(added):
            ln = after["links"][lid]
            source, dest = _id(ln[1]), _id(ln[3])
            if source in expected:
                slot = expected[source]["outputs"][int(ln[2])]
                current = slot.get("links") or []
                if lid not in {_id(v) for v in current}:
                    slot["links"] = [*current, ln[0]]
            if dest in expected:
                ins = expected[dest]["inputs"]
                if ins is _ABSENT and widget_target and widget_target[0] == dest:
                    ins = expected[dest]["inputs"] = []
                index = int(ln[4])
                if index == len(ins):
                    new_slot = new_nodes[dest]["inputs"][index]
                    name = widget_target[1] if widget_target and widget_target[0] == dest else None
                    if (name is None or new_slot.get("name") != str(name)
                            or new_slot.get("widget") != {"name": str(name)}
                            or set(new_slot) - {"name", "type", "widget", "link"}):
                        return False
                    ins.append({"name": str(name), "type": new_slot.get("type"),
                                "widget": {"name": str(name)}, "link": None})
                ins[index]["link"] = ln[0]
        return all(
            _equal(value, new_nodes[nid].get(key, _ABSENT))
            for nid, values in expected.items() for key, value in values.items()
        )
    except (KeyError, IndexError, TypeError, ValueError, AttributeError):
        return False


def _diff(before: dict, after: dict) -> dict:
    bn, an = before["nodes"], after["nodes"]
    bl, al = before["links"], after["links"]
    common = bn.keys() & an.keys()
    fields = {nid: _changed_keys(bn[nid], an[nid]) for nid in common}
    node_fields = {nid: names - {"inputs", "outputs"} for nid, names in fields.items() if names - {"inputs", "outputs"}}
    slot_nodes = {nid for nid, names in fields.items() if names & {"inputs", "outputs"}}
    widget_names = {}
    for nid, names in node_fields.items():
        if "widgets" in names:
            old = bn[nid].get("widgets") or {}
            new = an[nid].get("widgets") or {}
            if isinstance(old, dict) and isinstance(new, dict):
                widget_names[nid] = _changed_keys(old, new)
    return {
        "added_nodes": set(an) - set(bn),
        "removed_nodes": set(bn) - set(an),
        "node_fields": node_fields,
        "widget_names": widget_names,
        "slot_nodes": slot_nodes,
        "added_links": set(al) - set(bl),
        "removed_links": set(bl) - set(al),
        "changed_links": _changed_keys(bl, al) & bl.keys() & al.keys(),
        "groups_changed": not _equal(before["groups"], after["groups"]),
        "changed_definitions": _changed_keys(before["definitions"], after["definitions"]),
    }


def _report_diff(d: dict, after: dict) -> dict:
    # Never include widget values or arbitrary node text in the audit payload.
    result = {}
    for key in ("added_nodes", "removed_nodes", "slot_nodes", "added_links", "removed_links", "changed_links", "changed_definitions"):
        result[key] = sorted(d[key])[:_LIMIT]
        result[key + "_count"] = len(d[key])
    result["added_node_types"] = [
        {"id": nid, "type": after["nodes"][nid].get("type")} for nid in result["added_nodes"]
    ]
    result["node_fields_changed_count"] = len(d["node_fields"])
    result["node_fields"] = [
        {"id": nid, "fields": sorted(d["node_fields"][nid])[:_LIMIT],
         "widgets": sorted(d["widget_names"].get(nid, set()))[:_LIMIT]}
        for nid in sorted(d["node_fields"])[:_LIMIT]
    ]
    result["groups_changed"] = d["groups_changed"]
    return result


def _has_changes(d: dict) -> bool:
    return any(bool(v) for v in d.values())


def _status(result: dict, status: str, reason: str) -> dict:
    result["status"] = status
    result["reason"] = reason
    return result


def verify_graph_action(name: str, args: dict, result: dict, meta: dict, before: dict | None, after: dict | None, workflow_id: str) -> dict:
    """Verify simple tool postconditions and describe other observed changes.

    A correlated sequence is required to attribute changes to a single operation.
    Unverified outcomes must not be reported as successful changes.
    """
    out = {"tool": name, "workflow_id": workflow_id, "scope": "backend_crdt", "frontend_acknowledged": False}
    try:
        if before is None or after is None:
            state = "cancelled" if result.get("cancelled") else "failed" if result.get("error") or result.get("ok") is False else "unverified"
            return _status(out, state, "snapshot_unavailable")
        if before["workflow_id"] != workflow_id or after["workflow_id"] != workflow_id:
            return _status(out, "unverified", "workflow_mismatch")
        out["before_seq"], out["after_seq"] = before["seq"], after["seq"]
        out["before_nodes"], out["after_nodes"] = len(before["nodes"]), len(after["nodes"])
        out["before_links"], out["after_links"] = len(before["links"]), len(after["links"])
        d = _diff(before, after)
        out["changes"] = _report_diff(d, after)
        out["graph_changed"] = _has_changes(d)
        if result.get("cancelled"):
            return _status(out, "cancelled", "tool_cancelled_changes_may_be_external")
        if result.get("error") or result.get("ok") is False:
            return _status(out, "failed", "tool_reported_error_check_observed_changes")
        if name == "load_workflow":
            # A reset can reuse numeric IDs; never infer preservation by ID.
            if after["lineage_seq"] == before["lineage_seq"] + 1 and result.get("loaded"):
                # IDs from two document lineages need not identify the same nodes.
                out.pop("changes", None)
                out["graph_changed"] = True
                return _status(out, "observed", "workflow_reset_observed_content_not_verified")
            return _status(out, "unverified", "workflow_reset_not_confirmed")
        if (
            meta.get("workflow_id") != workflow_id or not meta.get("op_ids")
            or before["lineage_seq"] != after["lineage_seq"]
            or meta.get("doc_lineage_seq") != after["lineage_seq"]
            or meta.get("doc_seq") != after["seq"]
            or after["seq"] != before["seq"] + 1
        ):
            return _status(out, "unverified", "revision_not_isolated_or_operation_not_correlated")

        bn, an, bl, al = before["nodes"], after["nodes"], before["links"], after["links"]
        added, removed = d["added_nodes"], d["removed_nodes"]
        add_links, rm_links = d["added_links"], d["removed_links"]
        fields, slots = d["node_fields"], d["slot_nodes"]
        other = bool(d["groups_changed"] or d["changed_definitions"] or d["changed_links"])
        no_node_or_link_changes = not (added or removed or add_links or rm_links or slots or other)
        matched = False
        allowed = False
        if name == "add_node":
            nid = _id(result.get("node_id"))
            new = an.get(nid, {})
            matched = nid in added and new.get("type") == args.get("node_type")
            if args.get("title"):
                matched = matched and new.get("title") == args.get("title")
            if isinstance(args.get("widgets"), dict):
                matched = matched and all(_equal((new.get("widgets") or {}).get(k, _ABSENT), v) for k,v in args["widgets"].items())
            if isinstance(args.get("pos"), list) and len(args["pos"]) >= 2:
                matched = matched and _equal(new.get("pos"), args["pos"][:2])
            allowed = added == {nid} and not (removed or add_links or rm_links or fields or slots or other)

        elif name in {"connect", "connect_nodes"}:
            lid = _id(result.get("link_id"))
            link = al.get(lid)
            source, target = _id(args.get("from_node_id")), _id(args.get("to_node_id"))
            fi = _slot_index(an.get(source, {}), "outputs", args.get("from_slot"))
            ti = _slot_index(an.get(target, {}), "inputs", args.get("to_slot"))
            matched = (
                lid in add_links and isinstance(link, list) and len(link) >= 6 and fi is not None and ti is not None
                and _id(link[1]) == source and _id(link[3]) == target and link[2] == fi and link[4] == ti
                and _link_matches_slots(after, link)
            )
            expected_removed = {k for k,v in bl.items() if isinstance(v, list) and len(v) >= 5 and _id(v[3]) == target and v[4] == ti}
            related = {source, target} | set().union(*(_link_nodes(bl[k]) for k in expected_removed))
            allowed = (add_links == {lid} and rm_links == expected_removed and slots <= related
                       and not (added or removed or fields or other)
                       and _slot_changes_match(before, after, rm_links, add_links, (target, args.get("to_slot"))))

        elif name in {"disconnect", "disconnect_nodes"}:
            lid = _id(args.get("link_id"))
            matched = lid in bl and lid not in al
            allowed = (rm_links == {lid} and slots <= _link_nodes(bl.get(lid))
                       and not (added or removed or add_links or fields or other)
                       and _slot_changes_match(before, after, rm_links, set()))

        elif name in {"delete_node", "delete_nodes"}:
            raw = args.get("node_ids")
            if raw is None and args.get("node_id") is not None:
                raw = [args["node_id"]]
            requested = {_id(v) for v in (raw or [])}
            expected_links = {k for k,v in bl.items() if _link_nodes(v) & requested}
            related = set().union(*(_link_nodes(bl[k]) for k in expected_links))
            matched = bool(requested) and requested <= bn.keys() and requested.isdisjoint(an)
            allowed = (removed == requested and rm_links == expected_links and slots <= related
                       and not (added or add_links or fields or other)
                       and _slot_changes_match(before, after, rm_links, set()))

        elif name == "set_widget":
            nid, widget = _id(args.get("node_id")), str(args.get("widget_name"))
            matched = nid in an and _equal((an[nid].get("widgets") or {}).get(widget, _ABSENT), args.get("value"))
            allowed = no_node_or_link_changes and set(fields) <= {nid} and fields.get(nid, set()) <= {"widgets"} and d["widget_names"].get(nid, set()) <= {widget}

        elif name == "set_node_field":
            nid, key = _id(args.get("node_id")), str(args.get("field"))
            actual, old = an.get(nid, {}), bn.get(nid, {})
            field_root = key.split(".", 1)[0]
            if key.startswith("flags."):
                flag = key.split(".", 1)[1]
                current = (actual.get("flags") or {}).get(flag, _ABSENT)
                allowed_flag = _changed_keys(old.get("flags") or {}, actual.get("flags") or {}) <= {flag}
            else:
                current, allowed_flag = actual.get(key, _ABSENT), True
            matched = nid in an and _equal(current, args.get("value"))
            allowed = no_node_or_link_changes and set(fields) <= {nid} and fields.get(nid, set()) <= {field_root} and allowed_flag

        elif name == "clear_canvas":
            matched = not (an or al or after["groups"])
            allowed = not (added or add_links or fields or slots or d["changed_links"] or d["changed_definitions"])

        else:
            # Complex operations: report evidence, not exact semantic verification.
            if not _has_changes(d):
                return _status(out, "no_change", "no_graph_change_observed")
            return _status(out, "observed", "complex_operation_diff_only")

        if not _has_changes(d):
            return _status(out, "no_change", "requested_state_already_present" if matched and allowed else "no_graph_change_observed")
        if matched and allowed:
            return _status(out, "verified", "postcondition_and_observed_scope_match")
        if matched:
            return _status(out, "unexpected_changes", "postcondition_met_but_other_changes_observed")
        return _status(out, "not_confirmed", "requested_postcondition_not_met")
    except Exception:
        return _status(out, "unverified", "verification_could_not_complete")


def verify_run(result: dict, workflow_id: str) -> dict:
    """Classify the actual run_tool response without changing queue/approval behavior."""
    out = {"tool": "run_workflow", "workflow_id": workflow_id, "scope": "comfyui_run_result"}
    if result.get("prompt_id"):
        out["prompt_id"] = str(result["prompt_id"])
    status = result.get("status")
    if result.get("cancelled"):
        return _status(out, "cancelled", "run_cancelled_or_declined_completion_not_confirmed")
    if result.get("error") or result.get("ok") is False or (isinstance(status, dict) and status.get("status_str") == "error"):
        return _status(out, "failed", "run_error")
    if result.get("ok") is True and result.get("prompt_id") and isinstance(status, dict) and status.get("completed") is True and status.get("status_str") == "success":
        return _status(out, "execution_succeeded", "comfyui_reported_completed_success")
    if result.get("prompt_id") and status == "still_running":
        return _status(out, "still_running", "execution_not_finished")
    if result.get("prompt_id") and result.get("queued"):
        return _status(out, "queued", "queued_not_executed_yet")
    return _status(out, "unverified", "execution_completion_not_confirmed")


def format_action_footer(reports: list[dict]) -> str:
    """Short deterministic evidence independent of the model text."""
    if not reports:
        return "\n\n**Acciones registradas (backend):** ninguna edición ni ejecución en este turno."
    labels = {
        "verified": "cambio comprobado", "no_change": "sin cambios",
        "observed": "cambios observados, sin comprobación exacta",
        "not_confirmed": "resultado solicitado no comprobado",
        "unexpected_changes": "cambios adicionales detectados",
        "unverified": "no se pudo verificar", "cancelled": "cancelada",
        "failed": "fallida", "execution_succeeded": "ejecución finalizada con éxito",
        "queued": "en cola, finalización no confirmada", "still_running": "aún en ejecución",
    }
    lines = ["", "", "**Acciones registradas (backend):**"]
    # Include counts for all actions and bound the visible detail for very long turns.
    counts: dict[str, int] = {}
    for r in reports:
        key = r["status"]
        counts[key] = counts.get(key, 0) + 1
    lines.append("- " + "; ".join(f"{count} {labels.get(key, key)}" for key, count in counts.items()) + ".")
    multiple_workflows = len({r.get("workflow_id") for r in reports}) > 1
    for r in reports[:12]:
        d = r.get("changes", {})
        changes = []
        for key, label in (("added_nodes", "nodos añadidos"), ("removed_nodes", "nodos eliminados"), ("added_links", "enlaces añadidos"), ("removed_links", "enlaces retirados"), ("changed_links", "enlaces modificados")):
            n = d.get(key + "_count", 0)
            if n:
                ids = ", ".join(str(v).replace("`", "'")[:48] for v in d.get(key, [])[:5])
                changes.append(f"{label}: {n}" + (f" (ID: {ids}{', …' if n > 5 else ''})" if ids else ""))
        if d.get("node_fields_changed_count"):
            changes.append(f"nodos con campos modificados: {d['node_fields_changed_count']}")
        if r.get("tool") == "set_widget" and r.get("status") == "verified":
            for field in d.get("node_fields", [])[:1]:
                nid = str(field.get("id", "")).replace("`", "'")[:48]
                names = ", ".join(str(w).replace("`", "'").replace("\n", " ")[:48]
                                  for w in field.get("widgets", [])[:3])
                if names:
                    changes.append(f"nodo `{nid}`, parámetro `{names}`")
        if d.get("groups_changed"):
            changes.append("grupos modificados")
        if d.get("changed_definitions_count"):
            changes.append("definiciones modificadas")
        if r.get("reason") == "requested_state_already_present":
            changes.append("el valor solicitado ya estaba aplicado")
        if r.get("reason") == "workflow_reset_observed_content_not_verified":
            changes.append(f"canvas reemplazado: {r['before_nodes']} → {r['after_nodes']} nodos; contenido no comprobado")
        name = str(r["tool"]).replace("`", "'")[:64]
        if multiple_workflows:
            name += " @ " + str(r.get("workflow_id", "")).replace("`", "'")[:64]
        if r.get("protection_blocked"):
            reason = str(r.get("protection_reason") or "bloque protegido").replace("`", "'")[:300]
            changes.append(f"bloqueada antes de modificar: {reason}")
        detail = f" ({'; '.join(changes)})" if changes else ""
        lines.append(f"- `{name}`: {labels.get(r['status'], r['status'])}{detail}.")
    if len(reports) > 12:
        lines.append(f"- {len(reports) - 12} operaciones adicionales incluidas en el resumen.")
    if any(r.get("scope") == "backend_crdt" for r in reports):
        lines.append("- Cambios comprobados en el grafo del backend; no confirman recepción en la interfaz.")
    return "\n".join(lines)
