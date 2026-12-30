"""Close only a fully matched single ImageScale edit, after normal verification."""
import re

_REQUEST = re.compile(
    r"(?:modific[aá]|cambi[aá]) (?:exclusivamente |solo )?el (ancho|alto) "
    r"del nodo imagescale id ([1-9][0-9]{0,14})(?: de ([1-9][0-9]{0,8}))? a ([1-9][0-9]{0,8})"
    r"(?:\. conserv[aá] todas las conexiones existentes)?"
    r"(?:\. no ejecutes el workflow)?"
    r"(?:\. informame [uú]nicamente el resultado de la modificaci[oó]n)?\.?"
)


def _request(body):
    if body.get("attachments") or body.get("workflow_references"):
        return None
    text = body.get("content")
    if not isinstance(text, str) or len(text) > 512:
        return None
    return _REQUEST.fullmatch(" ".join(text.lower().split()))


def _already(field, nid, source, value):
    note = (f" El valor inicial indicado ({source}) no coincidía con el del nodo."
            if source and value != int(source) else "")
    return (f"ImageScale ID {nid} · el {field} ya era {value}.{note} "
            "El grafo quedó sin cambios. No se ejecutó el workflow.")


def inspected_reply(body, summary, snapshot):
    """Require both a matching get_canvas result and a fresh backend snapshot."""
    match = _request(body)
    if not match or not isinstance(summary.get("nodes"), list):
        return None
    field, nid, source, target = match.groups()
    widget = "width" if field == "ancho" else "height"

    def matches(node):
        if not isinstance(node, dict) or node.get("type") != "ImageScale":
            return False
        widgets = node.get("widgets")
        value = widgets.get(widget) if isinstance(widgets, dict) else None
        return type(value) in (int, float) and value == int(target)

    rows = [row for row in summary["nodes"]
            if isinstance(row, dict) and str(row.get("id")) == nid]
    if len(rows) != 1 or not matches(rows[0]):
        return None
    current = snapshot()
    if (not current or not summary.get("workflow_id")
            or current.get("workflow_id") != summary["workflow_id"]
            or type(summary.get("seq")) is not int or current.get("seq") != summary["seq"]
            or not matches(current["nodes"].get(nid))):
        return None
    return _already(field, nid, source, int(target))


def verified_reply(body, args, report, before, current):
    """Return None on ambiguity, stale evidence or any outstanding task."""
    match = _request(body)
    if not match or not before or not current:
        return None
    field, nid, source, target = match.groups()
    widget = "width" if field == "ancho" else "height"
    if (set(args) != {"node_id", "widget_name", "value"}
            or str(args["node_id"]) != nid or args["widget_name"] != widget
            or type(args["value"]) not in (int, float) or args["value"] != int(target)):
        return None
    changed = report.get("status") == "verified" and report.get("graph_changed") is True
    already_set = (report.get("status") == "no_change"
                   and report.get("reason") == "requested_state_already_present"
                   and report.get("graph_changed") is False)
    if not (changed or already_set):
        return None
    if (report.get("tool") != "set_widget" or report.get("scope") != "backend_crdt"
            or type(before.get("seq")) is not int or current.get("seq") != before["seq"] + 1
            or before.get("lineage_seq") is None
            or report.get("protection_blocked") or not report.get("workflow_id")
            or report["workflow_id"] != before.get("workflow_id")
            or report["workflow_id"] != current.get("workflow_id")
            or report.get("before_seq") != before.get("seq")
            or report.get("after_seq") != current.get("seq")
            or before.get("lineage_seq") != current.get("lineage_seq")
            or before.get("links") != current.get("links")):
        return None
    values = []
    for snap in (before, current):
        node = snap["nodes"].get(nid)
        if not isinstance(node, dict) or node.get("type") != "ImageScale":
            return None
        widgets = node.get("widgets")
        value = widgets.get(widget) if isinstance(widgets, dict) else None
        if type(value) not in (int, float) or not 0 < value < 10**9 or int(value) != value:
            return None
        values.append(int(value))
    old, new = values
    if new != int(target):
        return None
    if already_set:
        if old != new:
            return None
        return _already(field, nid, source, new)
    if old == new or (source and old != int(source)):
        return None
    return (f"ImageScale ID {nid} · {field} actualizado de {old} a {new}. "
            f"Enlaces sin cambios ({len(current['links'])}). No se ejecutó el workflow.")
