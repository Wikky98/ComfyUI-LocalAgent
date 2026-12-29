"""ComfyUI LocalAgent: chat independiente de la mesa de trabajo (modo A).

Aplica cambios quirÃºrgicos a tres archivos exactos de la instalaciÃ³n analizada.
No toca la autenticaciÃ³n, SQLite, configuraciÃ³n ni traducciÃ³n del fork.
Ejecutar con ComfyUI Desktop cerrado. --check inspecciona, --undo revierte.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import socket
import sys
from pathlib import Path

ROOT_NAME = "AgentPanelRoot-DnvCfHxz.js"
SELECTION_NAME = "useAgentWorkflowSelection-VM4Q9Ssx.js"
EXPECTED = {
    "agent_engine.py": "6aeefd487f089c2d6c8041e43e0a3fb26b6d0f7fa0f96fbb68dcef0a9dfb3932",
    ROOT_NAME: "59164dcf4d30a4faed341bf3192a5e7dc65db704c563906534c3c93044fdd794",
    SELECTION_NAME: "66e74f0884f90c77e67bc31bec5671aa30cac2c98e9e3dedf6875c2283a770ef",
}
LOCAL_JS = (
    'function __localAgentCanvasMode(){return typeof location!==`undefined`&&'
    '(`http:`===location.protocol||`https:`===location.protocol)&&'
    '[`127.0.0.1`,`localhost`,`[::1]`].includes(location.hostname)}\n'
)
# Do not replace a module that differs from the actual supplied version.
MARKER = "LOCAL_AGENT_CANVAS_MODE_03"


def digest(data):
    return hashlib.sha256(data).hexdigest()


def replace_once(source, old, new):
    if source.count(old) != 1:
        raise RuntimeError(f"PatrÃ³n no Ãºnico: {old[:100]}")
    return source.replace(old, new, 1)


def patch_root(source):
    source = f"/* {MARKER} */\n" + LOCAL_JS + source
    changes = [
        # History / startup: use the native 'following' target instead of restoring
        # the last canvas, leaving transcript hydration and real permissions intact.
        ("workflow:{initialize:U.initializeTargetTracking,current:tn,",
         "workflow:{initialize:e=>__localAgentCanvasMode()?U.startFollowingVisibleWorkflow():U.initializeTargetTracking(e),current:tn,"),
        ("if(ea+=1,Hi(),Yr(),Fi.value&&e===Y.value)return Wn(t,bt);",
         "if(__localAgentCanvasMode()&&(yr.value||nr.value||Ke.gateHold!==null)){a.warning(`EsperÃ¡ a que termine el turno antes de abrir otro chat.`,{duration:5e3});return!1}if(ea+=1,Hi(),Yr(),Fi.value&&e===Y.value)return __localAgentCanvasMode()?(U.startFollowingVisibleWorkflow(),!0):Wn(t,bt);"),
        ("Mt(),U.beginWorkflowRestoration(),J.stopNodePicking();",
         "Mt(),__localAgentCanvasMode()?U.startFollowingVisibleWorkflow():U.beginWorkflowRestoration(),J.stopNodePicking();"),
        # User activation: do not open another chat when a tab is selected.
        ("K.onUserActivation(e=>{e.instanceId!==ta&&(ea+=1),Vi(e)})",
         "K.onUserActivation(e=>{e.instanceId!==ta&&(ea+=1);if(__localAgentCanvasMode()){Hi(),localAgentFollowCanvas();return}Vi(e)})"),
        ("let Wi=K.activeWorkflow;Wi!==null&&Je.value!==null&&",
         "let Wi=K.activeWorkflow;!__localAgentCanvasMode()&&Wi!==null&&Je.value!==null&&"),
        # When idle follow the visible tab. During a turn retain the origin captured
        # by the original native send pipeline (no redirection of a live turn).
        ("function userEngaged(){return Ke.hasDraft||Lr.value||Z.value||qe.hasWaiting}",
         "function localAgentCanvasBusy(){return yr.value||nr.value||rr.value||Lr.value||Ke.gateHold!==null||qe.hasWaiting}"
         "function localAgentFollowCanvas(){if(__localAgentCanvasMode()&&!localAgentCanvasBusy()&&!U.followsVisibleWorkflow)U.startFollowingVisibleWorkflow()}"
         "function userEngaged(){return Ke.hasDraft||Lr.value||Z.value||qe.hasWaiting}"),
        ("E(Je,_n.retarget,{flush:`sync`}),E(()=>K.activeWorkflow,()=>{J.stopNodePicking()},{flush:`sync`}),sr(",
         "E(Je,_n.retarget,{flush:`sync`}),E(()=>K.activeWorkflow,()=>{J.stopNodePicking()},{flush:`sync`}),"
         "E([()=>K.activeWorkflow?.instanceId,yr,nr,rr,Lr,()=>Ke.gateHold,()=>qe.hasWaiting],localAgentFollowCanvas,{flush:`sync`}),sr("),
        # Explicit send: select the visible target now; preserve the native
        # submission/confirmation/approval pipeline and captured instance ID.
        ("function onDeletePendingSend(e){Hr(e)}",
         "function localAgentCanvasSend(...args){if(!__localAgentCanvasMode())return Qi(...args);"
         "if(localAgentCanvasBusy()){a.warning(`EsperÃ¡ a que termine el turno o retirÃ¡ los mensajes en cola.`,{duration:5e3});return}"
         "if(K.activeWorkflow===null){a.warning(`AbrÃ­ una mesa de trabajo antes de enviar.`,{duration:5e3});return}"
         "U.startFollowingVisibleWorkflow();return Qi(...args)}"
         "function localAgentCanvasRetry(e){if(!__localAgentCanvasMode())return $i(e);"
         "let t=N.getPendingSend(e),w=K.activeWorkflow;"
         "if(localAgentCanvasBusy()||!t||!w||t.targetTabInstanceId!==w.instanceId){a.warning(`AbrÃ­ el canvas original de ese envÃ­o o escribÃ­ un mensaje nuevo.`,{duration:5e3});return}"
         "U.startFollowingVisibleWorkflow();return $i(e)}"
         "function onDeletePendingSend(e){Hr(e)}"),
        ("onSend:_(Qi),onStop:_(Xn)", "onSend:localAgentCanvasSend,onStop:_(Xn)"),
        ("onRetryPending:_($i),onDeletePending:onDeletePendingSend",
         "onRetryPending:localAgentCanvasRetry,onDeletePending:onDeletePendingSend"),
        # No background automatic queue replay in independent mode. Existing
        # queued prompts remain visible and can be removed, not silently moved.
        ("sendItem:async n=>{let r=p.draftGeneration.value",
         "sendItem:async n=>{if(__localAgentCanvasMode())return `deferred`;let r=p.draftGeneration.value"),
    ]
    for old, new in changes:
        source = replace_once(source, old, new)
    return source


def patch_selection(source):
    source = f"/* {MARKER} */\n" + LOCAL_JS + source
    source = replace_once(source,
        "function isUnboundTarget(e,t,n,r){return ",
        "function isUnboundTarget(e,t,n,r){if(__localAgentCanvasMode())return e!==void 0&&e.id===void 0&&e.canMint===!0&&n!==void 0;return ")
    source = replace_once(source,
        "function lacksCanvasForRemint(e,t,n){return ",
        "function lacksCanvasForRemint(e,t,n){if(__localAgentCanvasMode())return e===void 0||t===void 0||e.id===void 0&&e.canMint!==!0;return ")
    return source


def patch_engine(source):
    source = replace_once(source,
        '        workflow_id = str(body.get("workflow_id") or body.get("current_tab") or f"wf_{thread_id[:8]}")',
        '''        # A conversation can span canvases. An unbound canvas gets its own ID,
        # not a deterministic ID derived from the shared chat.
        body = dict(body)
        explicit_workflow_id = body.get("workflow_id")
        unbound = body.get("current_tab_unbound") is True
        draft = body.get("draft")
        draft_content = draft.get("content") if isinstance(draft, dict) else None
        valid_draft = isinstance(draft_content, dict) and isinstance(draft_content.get("nodes"), list)
        if unbound:
            if explicit_workflow_id or not valid_draft:
                return 400, {"error": "Unbound canvas requires its own fresh workflow snapshot"}
            workflow_id = f"wf_{uuid.uuid4().hex}"
        else:
            workflow_id = str(explicit_workflow_id or body.get("current_tab") or f"wf_{thread_id[:8]}")
        previous_thread = self.storage.get_thread(thread_id)
        previous_workflow_id = previous_thread.get("workflow_id") if previous_thread else None
        switching = bool(previous_workflow_id and previous_workflow_id != workflow_id)
        if switching and not valid_draft:
            return 400, {"error": "Canvas changed: a fresh snapshot is required before sending"}
        if switching and any(t.task is not None and not t.task.done() for t in self._active_turns.values()):
            return 409, {"error": "Finish other active agent turns before switching the canvas"}
        body["_local_agent_active_workflow_id"] = workflow_id''')
    source = replace_once(source,
        "            if not was_seeded or (len(state.nodes) == 0 and len(draft_nodes) > 0):",
        "            if not was_seeded or switching or (len(state.nodes) == 0 and len(draft_nodes) > 0):")
    source = replace_once(source,
        "            self.storage.update_thread_meta(thread_id, preview=user_text[:160])",
        "            self.storage.update_thread_meta(thread_id, preview=user_text[:160], workflow_id=workflow_id)")
    source = replace_once(source,
        '        ctx_lines = [f"Active workflow_id: {workflow_id}"]',
        '''        ctx_lines = [
            f"Active workflow_id: {workflow_id}",
            "A conversation may span several workflows. Treat previous canvas descriptions and node IDs "
            "as historical, not as live state. Inspect the active canvas and verify the node identity "
            "before modifying or running it. Do not switch to a different canvas unless the current user "
            "explicitly requests it; ask for clarification if a reference only exists in a previous canvas.",
        ]''')
    source = replace_once(source,
        '            text = str(content_obj.get("text") or "")\n            if role == "user"',
        '''            text = str(content_obj.get("text") or "")
            current_workflow = latest_body.get("_local_agent_active_workflow_id")
            historical_workflow = row.get("workflow_id")
            if text and current_workflow and historical_workflow and historical_workflow != current_workflow:
                text = f"[Previous canvas: {historical_workflow}]\\n{text}"
            if role == "user"''')
    return source


PATCHERS = {
    "agent_engine.py": patch_engine,
    ROOT_NAME: patch_root,
    SELECTION_NAME: patch_selection,
}


def server_running():
    try:
        with socket.create_connection(("127.0.0.1", 8188), timeout=10):
            return True
    except ConnectionRefusedError:
        return False
    except OSError as exc:
        raise RuntimeError("No se pudo verificar que el servidor estÃ© cerrado.") from exc


def collect(repo):
    package = repo.parent.parent / ".venv" / "Lib" / "site-packages" / "comfyui_frontend_package"
    out = {"agent_engine.py": repo / "agent_engine.py"}
    for name in (ROOT_NAME, SELECTION_NAME):
        matches = list(package.rglob(name))
        if len(matches) != 1:
            raise RuntimeError(f"Frontend distinto o ambiguo ({name}). No se modificÃ³ nada.")
        out[name] = matches[0]
    return out


def prepare(files):
    prepared = []
    for name, path in files.items():
        raw = path.read_bytes()
        # Windows Git can check out Python as CRLF, preserving its normalized hash.
        canonical = raw.replace(b"\r\n", b"\n") if name.endswith(".py") else raw
        if digest(canonical) != EXPECTED[name]:
            raise RuntimeError(f"VersiÃ³n diferente de la analizada: {path.name}. No se modificÃ³ nada.")
        changed = PATCHERS[name](canonical.decode("utf-8")).encode("utf-8")
        if name.endswith(".py"):
            compile(changed, str(path), "exec")
            if b"\r\n" in raw:
                changed = changed.replace(b"\n", b"\r\n")
        prepared.append((name, path, raw, changed))
    return prepared


def atomic_write(path, data):
    tmp = path.with_name(path.name + ".localagent-mode03.tmp")
    with tmp.open("xb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(prepared, backup_dir):
    if backup_dir.exists():
        raise RuntimeError("Ya existe un respaldo de esta etapa. No se sobrescribe.")
    backup_dir.mkdir(parents=True, exist_ok=False)
    manifest = {}
    for name, path, raw, changed in prepared:
        (backup_dir / name).write_bytes(raw)
        manifest[name] = {
            "path": str(path.resolve()), "original": digest(raw), "patched": digest(changed)
        }
    (backup_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    done = []
    try:
        for name, path, raw, changed in prepared:
            if digest(path.read_bytes()) != digest(raw):
                raise RuntimeError(f"CambiÃ³ mientras se preparaba: {name}")
            atomic_write(path, changed)
            done.append((path, raw))
    except BaseException:
        for path, raw in reversed(done):
            atomic_write(path, raw)
        raise


def undo(backup_dir, files):
    manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
    prepared = []
    for name, path in files.items():
        entry = manifest[name]
        if path.resolve() != Path(entry["path"]).resolve():
            raise RuntimeError("La ubicaciÃ³n cambiÃ³. No se sobrescribe ninguna instalaciÃ³n.")
        original = (backup_dir / name).read_bytes()
        current = path.read_bytes()
        if digest(original) != entry["original"] or digest(current) != entry["patched"]:
            raise RuntimeError(f"El archivo cambiÃ³ desde la aplicaciÃ³n: {name}. ReversiÃ³n detenida.")
        prepared.append((path, current, original))
    done = []
    try:
        for path, current, original in prepared:
            atomic_write(path, original)
            done.append((path, current))
    except BaseException:
        for path, current in reversed(done):
            atomic_write(path, current)
        raise
    # Retain a complete backup; use --undo only once.
    print("Archivos originales restaurados. El respaldo se conserva.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", required=True, type=Path)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--undo", action="store_true")
    args = parser.parse_args()
    repo = args.repo.resolve()
    backup_dir = repo / "data" / "backup-canvas-activo-03"
    files = collect(repo)
    if not args.check and server_running():
        raise RuntimeError("CerrÃ¡ ComfyUI Desktop completamente antes de aplicar/revertir.")
    if args.undo:
        undo(backup_dir, files)
        return
    prepared = prepare(files)
    print("Archivos comprobados:")
    for name, path, _, _ in prepared:
        print(" -", name)
    if args.check:
        print("VerificaciÃ³n correcta; no se modificÃ³ nada.")
        return
    apply(prepared, backup_dir)
    print("Modo A instalado. Respaldo completo:", backup_dir)
    print("AbrÃ­ ComfyUI Desktop y probÃ¡ chats antiguos y dos canvases distintos.")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt) as exc:
        print("OperaciÃ³n detenida:", exc or "Cancelada", file=sys.stderr)
        sys.exit(1)
