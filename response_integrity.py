"""Separate model prose from server-owned audit sections. No storage writes."""
from __future__ import annotations

import re
import unicodedata

# Only server headings, at line start. Retain ordinary discussion of verification.
_HEADER = re.compile(
    r"(?im)^[^\w\n]*(?:acciones registradas|protecci[oó]n temporal|"
    r"comprobaci[oó]n estructural local)\s*\(backend\)\s*[*_:]*"
)
_NO_ACTION = re.compile(r"(?i)ninguna edición ni ejecución en este turno")
_VERB = r"(?:modific|cambi|agreg|anad|cre|conect|desconect|elimin|actualiz|ajust|establec|configur|borr|quit|reemplaz|insert)"
_EDIT = re.compile(
    rf"\b(?:(?:he|hemos) {_VERB}(?:ado|ido)|se {_VERB}(?:o|io|aron|ieron)|"
    rf"{_VERB}(?:e|i)|(?:modifique|agregue|conecte|desconecte)|"
    r"(?:tarea|operacion|modificacion|cambio)s? (?:completad|realizad|aplicad|verificad)[oa]s?|"
    r"(?:i |i have |i've )(?:changed|updated|added|deleted|connected|modified|created))\b"
)
_RUN = re.compile(
    r"\b(?:ejecute|ejecuto|he ejecutado|ejecucion (?:exitosa|finalizada|completada)"
    r"|execution-succeeded|successfully executed|workflow completed)\b"
)
_NEG = re.compile(r"\b(?:no|sin|nunca|ni|tampoco|not|never|didn't)\b(?:\s+\w+){0,5}\s*$")
_TOOL_SUCCESS = re.compile(r"\b(?:estado|status)\s*:?\s*(?:verified|verificado|success)\b")
_UNCONFIRMED = "El backend no confirmó la operación anunciada. Revisá el registro de este turno."
_EMPTY = "El modelo no aportó una respuesta independiente del registro del backend."


def prose(text: str) -> str:
    """Stop at the first reserved heading, even if the model appended several."""
    heading = _HEADER.search(text)
    return (text[:heading.start()] if heading else text).strip()


def _claims(text: str, pattern: re.Pattern) -> bool:
    for match in pattern.finditer(text):
        prefix = text[max(0, match.start() - 80):match.start()]
        if not _NEG.search(prefix) and not re.search(r"\b(?:si|cuando|que) $", prefix):
            return True
    return False


def _normalized(text: str) -> str:
    text = re.sub(r"\x60\x60\x60[\s\S]*?\x60\x60\x60", "", text)
    # Preserve the difference between "el ajuste" and "ajusté".
    text = re.sub(r"\b(?:ajuste|cree|cambie|ejecute|modifique|agregue|elimine|conecte|desconecte|borre)\b",
                  "neutral", text, flags=re.IGNORECASE)
    text = re.sub(r"[*_\x60]", "", text.lower().replace("execution_succeeded", "execution-succeeded"))
    return "".join(c for c in unicodedata.normalize("NFD", text) if not unicodedata.combining(c))


def history_prose(text: str) -> str:
    """Older messages may contain an invented footer followed by a real one."""
    body = prose(text)
    headings = list(_HEADER.finditer(text))
    if not headings:
        return body
    # Old negative audit records supersede a contradictory model narrative.
    last_actions = [m for m in headings if "acciones registradas" in m[0].lower()]
    if last_actions and _NO_ACTION.match(text[last_actions[-1].end():].lstrip("*: ")):
        if response_text(body, []) == _UNCONFIRMED:
            return "No se registraron ediciones ni ejecuciones en ese turno."
    return body


def response_text(raw: str, reports: list[dict]) -> str:
    """Conservative claim filter, not semantic validation of every sentence."""
    body = prose(raw)
    if not body:
        return _EMPTY
    text = _normalized(body)
    if not reports and re.search(
        r"\b(?:protectionblocked\s*:\s*true|intento fallido.{0,8}proteccion de bloque activa"
        r"|(?:disconnect|connect|setwidget|deletenode)\s*:?\s*(?:fallo|fallida|bloqueada))\b", text
    ):
        return _UNCONFIRMED
    edits = [r for r in reports if r.get("scope") == "backend_crdt"]
    ran = any(r.get("status") == "execution_succeeded" for r in reports)
    # Require supporting evidence for each explicitly claimed tool, even
    # when another operation in the turn was successful.
    claimed = {
        "set_widget": r"\b(?:he modificado|modifique|cambie|he cambiado|ajuste) (?:el |la |los |las )?(?:ancho|alto|dimensiones|steps|width|height)\b",
        "add_node": r"\b(?:cree|agregue|he creado|he agregado) (?:un |el |otro )?(?:nuevo )?nodo\b",
        "delete_node": r"\b(?:elimine|he eliminado|borre) (?:el |un )?nodo\b",
    }
    for tool, pattern in claimed.items():
        if _claims(text, re.compile(pattern)) and not any(
            r.get("status") == "verified" and r.get("tool") in {tool, tool + "s"} for r in edits
        ):
            return _UNCONFIRMED
    verified = any(r.get("status") == "verified" for r in edits)
    if not ran and _claims(text, _RUN):
        return _UNCONFIRMED
    if not verified and not ran and (_claims(text, _EDIT) or _claims(text, _TOOL_SUCCESS)):
        return _UNCONFIRMED
    return body
