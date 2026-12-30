"""Close only a fully matched single ImageScale edit, after normal verification."""
import re

_REQUEST = re.compile(
    r"(?:modific[aá]|cambi[aá]) (?:exclusivamente |solo )?el (ancho|alto) "
    r"del nodo imagescale id ([1-9][0-9]{0,14})(?: de ([1-9][0-9]{0,8}))? a ([1-9][0-9]{0,8})"
    r"(?:\. conserv[aá] todas las conexiones existentes)?"
    r"(?:\. no ejecutes el workflow)?"
    r"(?:\. informame [uú]nicamente el resultado de la modificaci[oó]n)?\.?"
)


def verified_reply(body, args, report, before, current):
    """Return None on ambiguity, stale evidence or any outstanding task."""
    if body.get("attachments") or body.get("workflow_references"):
        return None
    text = body.get("content")
    if not isinstance(text, str) or len(text) > 512:
        return None
    match = _REQUEST.fullmatch(" ".join(text.lower().split()))
    if not match or not before or not current:
        return None
    field, nid, source, target = match.groups()
    widget = "width" if field == "ancho" else "height"
    if (set(args) != {"node_id", "widget_name", "value"}
            or str(args["node_id"]) != nid or args["widget_name"] != widget
            or type(args["value"]) not in (int, float) or args["value"] != int(target)):
        return None
    if (report.get("status") != "verified" or report.get("tool") != "set_widget"
            or report.get("scope") != "backend_crdt" or not report.get("graph_changed")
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
    if old == new or new != int(target) or (source and old != int(source)):
        return None
    return (f"ImageScale ID {nid} · {field} actualizado de {old} a {new}. "
            f"Enlaces sin cambios ({len(current['links'])}). No se ejecutó el workflow.")
