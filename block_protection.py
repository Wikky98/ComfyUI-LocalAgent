"""Turn-local, fail-closed policy for completed blocks in the backend CRDT.

The user, not the model, selects the protected node IDs. No persistence or
frontend changes. Checks consume the exact snapshot held by the CRDT lock.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any


class ProtectionBlocked(ValueError):
    """An agent operation was refused before its first graph mutation."""

    def __init__(self, reason: str):
        super().__init__(f"Protección de bloque: {reason}")
        self.reason = reason


def parse_protection_request(text: str, selected_ids: list[str]) -> tuple[str, ...] | None:
    """Explicit /proteger [ID, ID] task, or /proteger task with canvas selection."""
    # Desktop serializes a leading slash command as a Markdown skill link.
    # Match its exact target, independent of the translated label. Never scan
    # quoted examples or normalize the stored message itself.
    text = text.strip()
    skill = re.match(
        r"^\[([^\]\r\n]*)\]\(skill://proteger(?:\?[^()\s]*)?\)(?=\s|$|\[)",
        text, re.IGNORECASE,
    )
    if skill:
        text = "/proteger" + text[skill.end():]
    elif re.match(r"^\[[^\]\r\n]*/proteger\b[^\]\r\n]*\]\(skill://", text, re.IGNORECASE):
        raise ProtectionBlocked("enlace de /proteger inválido. Revisá el comando antes de continuar.")
    match = re.match(r"^/proteger(?:\s|$|\[)", text, re.IGNORECASE)
    if not match:
        return None
    rest = text[len("/proteger"):].strip()
    if rest.startswith("["):
        end = rest.find("]")
        if end < 0:
            raise ProtectionBlocked("falta cerrar la lista de IDs con ].")
        raw_ids = rest[1:end].split(",")
        ids = [part.strip() for part in raw_ids]
        rest = rest[end + 1:].strip()
        if not all(re.fullmatch(r"[A-Za-z0-9_.:-]+", nid) for nid in ids):
            raise ProtectionBlocked("lista de IDs inválida.")
    else:
        ids = selected_ids
    if not ids:
        raise ProtectionBlocked("seleccioná los nodos o indicá /proteger [ID, ID] seguido de la tarea.")
    if not rest:
        raise ProtectionBlocked("indicá la tarea a realizar después de /proteger.")
    return tuple(dict.fromkeys(ids))


@dataclass(frozen=True)
class TurnRules:
    ids: tuple[str, ...] = ()
    existing: bool = False
    links: bool = False
    no_run: bool = False
    read_only: bool = False


def parse_turn_rules(text: str, selected_ids: list[str]) -> TurnRules | None:
    """Spanish imperative patterns in the current user message only."""
    explicit = parse_protection_request(text, selected_ids)
    ids = list(explicit or ())
    # Ignore quoted examples and fenced code. Never rewrite the chat history.
    plain = re.sub(r'```[\s\S]*?```|`[^`]*`|"[^"]*"|«[^»]*»|“[^”]*”', " ", text)
    plain = re.sub(r"(?m)^\s*>.*$", " ", plain)
    plain = plain.lower().translate(str.maketrans("áéíóúü", "aeiouu"))
    plain = re.sub(r"\s+", " ", plain)
    read_only = bool(re.search(
        r"\b(?:(?:solo|solamente|unicamente|exclusivamente) (?:inspecciona|revisa|analiza|consulta|mostra|muestra)"
        r"|(?:inspecciona|revisa|analiza) (?:exclusivamente|solamente|unicamente)|modo (?:de )?solo lectura|sin (?:hacer|realizar) cambios|no hagas cambios)\b", plain))
    no_run = read_only or bool(re.search(
        r"\b(?:no (?:lo |la |me )?(?:ejecutes|corras|encoles|ejecutar|correr|encolar)"
        r"|sin (?:ejecutar(?:lo|la)?|correr(?:lo|la)?|encolar(?:lo|la)?))\b", plain))
    existing = links = False
    prefix = (
        r"\b(?:no (?:me )?(?:toques|modifiques|cambies|borres|elimines|desconectes|alteres)"
        r"|sin (?:tocar|modificar|cambiar|borrar|eliminar|desconectar|alterar)"
        r"|mantene|manten|conserva|preserva|respeta|protege|respetando|conservando"
        r"|deja(?: intact[oa]s?)?)\s+")
    for match in re.finditer(prefix, plain):
        tail = plain[match.end():]
        verb = match.group().strip()
        if re.search(r"\bno $", plain[:match.start()]):
            continue
        if verb == "deja" and not re.match(r"[^.,;!?]{1,70}\b(?:intact[oa]s?|como (?:esta|estan)|sin cambios)\b", tail):
            continue
        target = re.sub(r"^(?:(?:a |de )?(?:el|la|los|las|todos los|todas las) |al )", "", tail)
        if re.match(r"(?:conexiones|enlaces|links)(?: (?:actuales|existentes|anteriores))?\b", target):
            links = True
        elif re.match(r"(?:nodos? seleccionados?|seleccion(?: actual)?|lo seleccionado)\b", target):
            if not selected_ids:
                raise ProtectionBlocked("seleccioná los nodos que querés conservar o indicá sus IDs.")
            ids.extend(selected_ids)
        elif re.match(r"(?:(?:nada de |todo )?lo (?:anterior|existente|que (?:ya )?hicimos|que (?:ya )?esta)"
                      r"|nodos (?:existentes|actuales|anteriores)|todo lo que (?:ya )?hay"
                      r"|todo (?:intacto|como esta|lo previo)|(?:workflow|grafo|canvas) (?:actual|existente))\b", target):
            existing = True
        elif re.match(r"nada de lo que hay", target):
            existing = True
        elif re.match(r"nada\b", target):
            read_only = no_run = True
        elif re.match(r"nodos?\b", target):
            found = re.match(r"nodos? (?:con )?(?:ids?\s*[:#]?\s*)?#?(\d+(?:(?:,\s*| y )#?\d+)*)\b", target)
            if not found or re.match(r"\s*(?:[-–]\s*\d|(?:a|al|hasta|o) \d|y (?:el )?nodo\b)", target[found.end():]):
                raise ProtectionBlocked("indicá los IDs de los nodos, por ejemplo «no cambies los nodos 2 y 3».")
            ids.extend(re.findall(r"\d+", found[1]))
        elif re.match(r"(?:bloque|rama|grupo|esto|eso|imagen original|realesrgan|supir|este bloque|esa rama|ese bloque|esta rama)\b", target):
            raise ProtectionBlocked("¿Qué nodos querés conservar? Seleccionalos y escribí «no toques los nodos seleccionados» o indicá sus IDs.")
    if not (ids or existing or links or no_run):
        return None
    return TurnRules(tuple(dict.fromkeys(ids)), existing, links, no_run, read_only)


def _id(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _slot_index(slots: Any, ref: Any) -> int | None:
    # Match CrdtWorkflowManager._resolve_slot_index, including numeric strings.
    if not isinstance(slots, list):
        return None
    if isinstance(ref, int):
        return ref if 0 <= ref < len(slots) else None
    if isinstance(ref, str) and ref.isdigit():
        index = int(ref)
        if 0 <= index < len(slots):
            return index
    for index, slot in enumerate(slots):
        if isinstance(slot, dict) and str(slot.get("name") or "").lower() == str(ref).lower():
            return index
    return None


@dataclass
class TurnProtection:
    owner: str
    workflow_id: str
    lineage_seq: int
    expected_seq: int
    node_ids: frozenset[str]
    initial_ids: frozenset[str]
    rules: TurnRules = field(default_factory=TurnRules)
    initial_links: frozenset[str] = frozenset()
    invalidated: bool = False
    blocked_count: int = 0
    blocked_reasons: list[str] = field(default_factory=list)

    @classmethod
    def begin(cls, owner: str, snapshot: dict, node_ids: tuple[str, ...] | TurnRules) -> TurnProtection:
        rules = TurnRules(node_ids) if isinstance(node_ids, tuple) else node_ids
        ids = frozenset(rules.ids)
        all_ids = frozenset(snapshot["nodes"])
        if rules.existing:
            ids = ids | all_ids
        if (not ids and not (rules.no_run or rules.links or rules.existing or rules.read_only)) or not ids <= all_ids:
            missing = ", ".join(sorted(ids - all_ids))
            raise ProtectionBlocked(f"IDs no encontrados en el canvas activo: {missing or '(ninguno seleccionado)'}.")
        for nid in ids:
            node = snapshot["nodes"][nid]
            if not isinstance(node, dict) or _id(node.get("id")) != nid:
                raise ProtectionBlocked(f"identidad del nodo {nid} no verificable.")
        return cls(owner, snapshot["workflow_id"], snapshot["lineage_seq"], snapshot["seq"], ids, all_ids, rules, frozenset(snapshot["links"]))

    def status(self) -> dict:
        return {
            "status": "invalidated" if self.invalidated else "active",
            "workflow_id": self.workflow_id,
            "lineage_seq": self.lineage_seq,
            "node_ids": sorted(self.node_ids),
            "allow_outgoing_to_new_nodes": not self.rules.read_only,
            "preserve_existing_nodes": self.rules.existing,
            "preserve_existing_links": self.rules.links,
            "execution_blocked": self.rules.no_run or self.rules.read_only,
            "read_only": self.rules.read_only,
            "blocked_count": self.blocked_count,
            "blocked_reasons": list(self.blocked_reasons),
            "scope": "current_turn_backend",
        }

    def deny(self, reason: str) -> None:
        self.blocked_count += 1
        if reason not in self.blocked_reasons and len(self.blocked_reasons) < 8:
            self.blocked_reasons.append(reason[:300])
        raise ProtectionBlocked(reason)

    def check(self, snapshot: dict, operation: str, args: dict) -> None:
        if (self.invalidated or snapshot["workflow_id"] != self.workflow_id
                or snapshot["lineage_seq"] != self.lineage_seq
                or snapshot["seq"] != self.expected_seq
                or not self.node_ids <= snapshot["nodes"].keys()):
            self.invalidated = True
            self.deny("el canvas cambió fuera de las operaciones autorizadas del agente. Iniciá otro turno y seleccioná nuevamente los nodos.")

        if self.rules.read_only:
            self.deny("solo lectura: el agente no puede editar, cambiar de mesa ni ejecutar.")
        if operation in {"remember", "forget"}:
            return
        if operation == "run_workflow" and self.rules.no_run:
            self.deny("el usuario pidió no ejecutar el workflow.")
        if operation in {"new_tab", "switch_tab"}:
            self.deny("el turno está limitado al canvas actual.")
        if not (self.node_ids or self.rules.existing or self.rules.links):
            return  # Execution-only restriction; normal edit and approval paths apply.
        protected = self.node_ids
        if operation in {"add_node", "insert_workflow", "run_workflow"}:
            return
        if operation in {"clear_canvas", "load_workflow", "new_tab", "switch_tab"}:
            self.deny(f"{operation} no está permitido durante este turno protegido.")
        if operation in {"add_group", "delete_group", "edit_subgraph_widget"}:
            self.deny(f"{operation} no está permitido mientras hay un bloque protegido (grupos y definiciones compartidas no aislados).")
        if operation in {"set_widget", "set_node_field"}:
            if _id(args["node_id"]) in protected:
                self.deny(f"no se puede modificar el nodo protegido {args['node_id']}.")
            return

        if operation not in {"connect", "disconnect", "delete_node"}:
            self.deny(f"operación no evaluada: {operation}.")

        # A malformed topology cannot safely be used for indirect-effect checks.
        links = snapshot["links"]
        for link in links.values():
            if (not isinstance(link, list) or len(link) < 6
                    or type(link[4]) not in (int, float)
                    or int(link[4]) != link[4]):
                self.deny("no se pueden verificar todos los enlaces del canvas.")
        if self.rules.links and any(_id(link[0]) != lid for lid, link in links.items()):
            self.deny("identidad de enlace no verificable.")
        def touches(link: list) -> bool:
            return (self.rules.links and _id(link[0]) in self.initial_links
                    or _id(link[1]) in protected or _id(link[3]) in protected)

        if operation == "disconnect":
            link = links.get(_id(args["link_id"]))
            if self.rules.links and _id(args["link_id"]) in self.initial_links:
                self.deny(f"el enlace {args['link_id']} estaba protegido al inicio del turno.")
            if link is not None and touches(link):
                self.deny(f"el enlace {args['link_id']} pertenece a un nodo protegido.")
            return
        if operation == "delete_node":
            targets = {_id(nid) for nid in args["node_ids"]}
            if protected & targets:
                self.deny("la eliminación incluye nodos protegidos: " + ", ".join(sorted(protected & targets)) + ".")
            if any(touches(link) and targets & {_id(link[1]), _id(link[3])} for link in links.values()):
                self.deny("la eliminación retiraría un enlace protegido.")
            return

        source, target = _id(args["from_node_id"]), _id(args["to_node_id"])
        if target in protected:
            self.deny(f"no se puede conectar a una entrada del nodo protegido {target}.")
        if source in protected and target in self.initial_ids:
            self.deny("una salida protegida solo puede alimentar un nodo creado después de activar la protección.")
        nodes = snapshot["nodes"]
        for nid in (source, target):
            # The link builder uses the node's own id, not only its map key.
            if nid not in nodes or not isinstance(nodes[nid], dict) or _id(nodes[nid].get("id")) != nid:
                self.deny(f"identidad del nodo {nid} no verificable.")
        inputs = nodes[target].get("inputs")
        index = _slot_index(inputs, args["to_slot"])
        if index is None:
            # Dynamic widget input is appended, never inserted into an old slot.
            index = len(inputs) if isinstance(inputs, list) else 0
        replaced = [link for link in links.values() if _id(link[3]) == target and int(link[4]) == index]
        if any(touches(link) for link in replaced):
            self.deny("la conexión sustituiría un enlace protegido.")
        if source in protected:
            # Only an additive connection is permitted from a protected output.
            if replaced or (isinstance(inputs, list) and index < len(inputs)
                            and isinstance(inputs[index], dict) and inputs[index].get("link") is not None):
                self.deny("la salida protegida requiere una entrada nueva o libre, sin reemplazar enlaces.")
            out_index = _slot_index(nodes[source].get("outputs"), args["from_slot"])
            if out_index is None:
                self.deny("salida protegida no verificable.")
            slot = nodes[source]["outputs"][out_index]
            if not isinstance(slot, dict) or (slot.get("links") is not None and not isinstance(slot["links"], list)):
                self.deny("metadatos de la salida protegida no verificables.")


def format_protection_footer(status: dict) -> str:
    ids = ", ".join(str(x).replace("`", "'") for x in status["node_ids"][:20])
    if len(status["node_ids"]) > 20:
        ids += ", …"
    scopes = ["nodos " + ids] if ids else []
    if status.get("preserve_existing_nodes"):
        scopes.append("conservar nodos iniciales")
    if status.get("preserve_existing_links"):
        scopes.append("conservar enlaces iniciales")
    if status.get("read_only"):
        scopes.append("solo lectura")
    elif status.get("execution_blocked"):
        scopes.append("sin ejecución")
    note = ("La protección perdió su revisión válida por un cambio externo; no se puede garantizar conservación. "
            if status["status"] == "invalidated" else "")
    return (
        "\n\n**Protección temporal (backend):** "
        f"{', '.join(scopes)}; {status['blocked_count']} operaciones bloqueadas. "
        + note + "La protección termina con este turno; no bloquea ediciones manuales."
        + "".join("\n- " + reason.replace("`", "'") for reason in status.get("blocked_reasons", []))
    )
