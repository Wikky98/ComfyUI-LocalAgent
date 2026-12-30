"""Match one explicit widget request against the catalog and observed backend state."""
import math
import re
from dataclasses import dataclass
from decimal import Decimal

_FIELDS = {
    "ImageScale": {"width": "INT", "height": "INT", "crop": "COMBO", "upscale_method": "COMBO"},
    "KSampler": {"steps": "INT", "cfg": "FLOAT", "denoise": "FLOAT", "seed": "INT"},
    "EmptyLatentImage": {"width": "INT", "height": "INT", "batch_size": "INT"},
    "SaveImage": {"filename_prefix": "STRING"},
    "CLIPTextEncode": {"text": "STRING"},
}
_ALIASES = {"ancho": "width", "alto": "height", "pasos": "steps", "semilla": "seed",
            "recorte": "crop", "texto": "text", "prefijo": "filename_prefix"}
_TOKEN = r'(?:"[^"\r\n]{0,256}"|[a-z0-9_-]+(?:[.,][0-9]+)?)'
_REQUEST = re.compile(
    r"(?:modific[aá]|cambi[aá])\s+(?:exclusivamente\s+|solo\s+)?"
    r"(?:(?:el|la|los)\s+)?(?:par[aá]metro\s+)?([a-z_]+)\s+del\s+nodo\s+"
    r"([a-z]+)\s+id\s+([1-9][0-9]{0,14})"
    rf"(?:\s+de\s+({_TOKEN}))?\s+a\s+({_TOKEN})"
    r"(?:\.\s+conserv[aá] todas las conexiones existentes)?"
    r"(?:\.\s+no ejecutes el workflow)?"
    r"(?:\.\s+informame [uú]nicamente el resultado de la modificaci[oó]n)?\.?",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class Request:
    node_type: str
    nid: str
    field: str
    widget: str
    kind: str
    source: object
    target: object

    @property
    def label(self):
        return f"{self.node_type} ID {self.nid} · {self.field}"

    def valid(self, value):
        if self.kind in ("STRING", "COMBO"):
            return isinstance(value, str)
        if type(value) not in (int, float) or not -2**53 < value < 2**53:
            return False
        return self.kind == "FLOAT" or int(value) == value

    def value(self, node):
        if not isinstance(node, dict) or node.get("type") != self.node_type:
            return None
        inputs = node.get("inputs", [])
        if not isinstance(inputs, list) or any(
            not isinstance(slot, dict) or
            (slot.get("name") == self.widget and slot.get("link") is not None)
            for slot in inputs
        ):
            return None
        widgets = node.get("widgets")
        value = widgets.get(self.widget) if isinstance(widgets, dict) else None
        if not self.valid(value):
            return None
        return int(value) if self.kind == "INT" else value

    def answer(self, old, links=None):
        if old == self.target:
            if self.field in ("ancho", "alto"):
                message = f"{self.node_type} ID {self.nid} · el {self.field} ya era {old}."
            else:
                message = f"{self.label} ya tenía el valor solicitado."
            if self.source is not None and old != self.source:
                message += f" El valor inicial indicado ({self.source}) no coincidía con el del nodo."
            return message + " El grafo quedó sin cambios. No se ejecutó el workflow."
        if self.source is not None and old != self.source:
            return None
        # Never echo arbitrary widget strings or previous prompts.
        detail = f" de {old} a {self.target}" if self.kind in ("INT", "FLOAT") else ""
        return (f"{self.label} actualizado{detail}. Enlaces sin cambios ({links}). "
                "No se ejecutó el workflow.")


def _convert(token, kind, opts):
    if kind == "STRING":
        if not token.startswith('"'):
            raise ValueError
        return token[1:-1]
    if kind == "COMBO":
        value = token[1:-1] if token.startswith('"') else token
        choices = opts.get("options")
        if not isinstance(choices, (tuple, list)) or value not in choices:
            raise ValueError
        return value
    if not re.fullmatch(r"[0-9]{1,16}(?:[.,][0-9]{1,12})?", token):
        raise ValueError
    literal = token.replace(",", ".")
    value = int(literal) if kind == "INT" else float(literal)
    if value >= 2**53 or Decimal(str(value)) != Decimal(literal):
        raise ValueError
    for key in ("min", "max"):
        if key in opts and (type(opts[key]) not in (int, float) or not math.isfinite(opts[key])):
            raise ValueError
    if value < opts.get("min", 0) or value > opts.get("max", 2**53 - 1):
        raise ValueError
    return value


def _request(body, catalog_loader):
    text = body.get("content")
    if (body.get("attachments") or body.get("workflow_references")
            or not isinstance(text, str) or len(text) > 512):
        return None
    match = _REQUEST.fullmatch(text.strip())
    if not match:
        return None
    field, name, nid, source, target = match.groups()
    field = field.lower()
    widget = _ALIASES.get(field, field)
    node_type = next((k for k in _FIELDS if k.lower() == name.lower()), None)
    kind = _FIELDS.get(node_type, {}).get(widget)
    if not kind or (source and kind in ("COMBO", "STRING")):
        return None
    try:
        catalog = catalog_loader() if catalog_loader else {}
        inputs = catalog.get(node_type, {}).get("input", {})
        spec = inputs.get("required", {}).get(widget, inputs.get("optional", {}).get(widget))
        if spec is None and node_type == "ImageScale" and kind == "INT" and node_type not in catalog:
            # Legacy 7G behavior when no catalog is available.
            spec = ("INT", {"min": 1, "max": 999999999})
        if not isinstance(spec, (list, tuple)) or not spec:
            return None
        actual = spec[0]
        opts = spec[1] if len(spec) > 1 else {}
        if not isinstance(opts, dict) or opts.get("forceInput"):
            return None
        if isinstance(actual, (list, tuple)):
            opts = dict(opts, options=actual)
            actual = "COMBO"
        if actual != kind:
            return None
        return Request(node_type, nid, field, widget, kind,
                       _convert(source, kind, opts) if source else None, _convert(target, kind, opts))
    except Exception:
        # Catalog errors must never interrupt an otherwise valid turn.
        return None


def inspected_reply(body, summary, snapshot, catalog_loader=None):
    req = _request(body, catalog_loader)
    if not req or not isinstance(summary.get("nodes"), list):
        return None
    rows = [row for row in summary["nodes"]
            if isinstance(row, dict) and str(row.get("id")) == req.nid]
    if len(rows) != 1 or req.value(rows[0]) != req.target:
        return None
    current = snapshot()
    if (not current or not summary.get("workflow_id")
            or current.get("workflow_id") != summary["workflow_id"]
            or type(summary.get("seq")) is not int or current.get("seq") != summary["seq"]
            or req.value(current["nodes"].get(req.nid)) != req.target):
        return None
    return req.answer(req.target)


def verified_reply(body, args, report, before, current, catalog_loader=None):
    req = _request(body, catalog_loader)
    if not req or not before or not current:
        return None
    if (set(args) != {"node_id", "widget_name", "value"}
            or str(args["node_id"]) != req.nid or args["widget_name"] != req.widget
            or not req.valid(args["value"]) or args["value"] != req.target):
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
    old = req.value(before["nodes"].get(req.nid))
    new = req.value(current["nodes"].get(req.nid))
    if old is None or new != req.target or (old == new) != already_set:
        return None
    return req.answer(old, len(current["links"]))
