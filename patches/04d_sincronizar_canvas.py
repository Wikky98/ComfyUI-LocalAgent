#!/usr/bin/env python3
"""04D: reconnect the already-followed local canvas before sending a turn.

Preserves stale-data guards, authentication, credits, model and chat storage.
The native follower may synchronize graph changes; sending stops if the visible snapshot changes.
Requires exact post-03 assets: remove temporary 04C first. Close Desktop before install.
Run --undo to restore the exact post-03 assets.
"""
from __future__ import annotations
import argparse
import hashlib
import json
import os
import socket
import sys
import tempfile
from pathlib import Path

PATCHES = {'AgentPanelRoot-DnvCfHxz.js': {'before': '474a5852dc7b377327b753ed493428701fca9cf7c4a77756518f019c1fc343b7',
                                'after': '5d5691fe8b1333abce36b4b51e6d7433e1eda37ab67752f7e96ed01fa40f0c26',
                                'edits': [('Yt=useAgentSendGates(()=>Y.value,e=>{U.heldSendGate=e}),{detached:Xt,originWorkflow:$t,turnContext:tn,ambiguousTarget:nn,draft:rn,canvasFor:sn,canvasStaleCauseFor:cn,boundRootGraphId:ln,visibleWorkflowIdFor:un,openWorkflowsHoldingNode:dn,turnTab:mn,turnTabFor:hn}=useAgentWorkflowContext({resolver:Xe,boundWorkflowId:()=>Ar.value,crdtStatus:()=>ei.value})',
                                           'Yt=useAgentSendGates(()=>Y.value,e=>{U.heldSendGate=e}),localCanvasSyncPin04d=y(null),localCanvasDoc04d=S(()=>{if(!__localAgentCanvasMode()||!localCanvasSyncPin04d.value||N.liveTurns().length)return '
                                           'Ar.value;const '
                                           'pin=localCanvasSyncPin04d.value,visible=K.activeWorkflow;return '
                                           'visible&&visible.instanceId===pin.instanceId&&rt(visible)===pin.id?pin.id:Ar.value}),{detached:Xt,originWorkflow:$t,turnContext:tn,ambiguousTarget:nn,draft:rn,canvasFor:sn,canvasStaleCauseFor:cn,boundRootGraphId:ln,visibleWorkflowIdFor:un,openWorkflowsHoldingNode:dn,turnTab:mn,turnTabFor:hn}=useAgentWorkflowContext({resolver:Xe,boundWorkflowId:()=>localCanvasDoc04d.value,crdtStatus:()=>ei.value})'),
                                          ('prepare:async(e,t)=>await et($t(t))===`complete`,disowned:tt',
                                           'prepare:prepareLocalCanvas04d,disowned:tt'),
                                          ('F(Od,$r);let{crdtStatus:ei,crdtDebugSnapshot:ti,retrySubscription:ni,canResumeHeldWorkflow:ri,releaseCanvasSyncGate:ii}=useAgentDocumentSync({transport:Te',
                                           'F(Od,$r);const '
                                           'localCanvasDocActive04d=S(()=>{if(!__localAgentCanvasMode()||localCanvasDoc04d.value===Ar.value)return '
                                           '$r.value;const '
                                           'id=localCanvasDoc04d.value,w=K.activeWorkflow;return '
                                           'id!=null&&!!w&&dt(id)?.instanceId===w.instanceId});E(()=>K.activeWorkflow?.instanceId,id=>{if(localCanvasSyncPin04d.value&&localCanvasSyncPin04d.value.instanceId!==id)localCanvasSyncPin04d.value=null});let{crdtStatus:ei,crdtDebugSnapshot:ti,retrySubscription:ni,canResumeHeldWorkflow:ri,releaseCanvasSyncGate:ii}=useAgentDocumentSync({transport:Te'),
                                          ('boundWorkflowId:Ar,isBoundWorkflowActive:$r,userId:Oe,isTurnIdle:()=>br.value===`idle`',
                                           'boundWorkflowId:localCanvasDoc04d,isBoundWorkflowActive:localCanvasDocActive04d,userId:Oe,isTurnIdle:()=>br.value===`idle`'),
                                          ('function localAgentCanvasBusy(){return '
                                           'yr.value||nr.value||rr.value||Lr.value||Ke.gateHold!==null||qe.hasWaiting}',
                                           'async function prepareLocalCanvas04d(sendId,origin,signal){const '
                                           'listing=await et($t(origin));if(!__localAgentCanvasMode())return '
                                           'listing===`complete`;if(signal?.aborted)return '
                                           '`local-sync-unready`;const '
                                           'workflow=$t(origin),visible=K.activeWorkflow;if(!workflow||!visible||workflow.instanceId!==visible.instanceId)return '
                                           '`local-sync-unready`;const id=rt(workflow);if(id===void '
                                           '0||cn(id)===null)return '
                                           'listing===`complete`;if(N.liveTurns().length||dt(id)?.instanceId!==workflow.instanceId)return '
                                           '`local-sync-unready`;let '
                                           'before;try{workflow.changeTracker?.prepareForSave();before=JSON.stringify(workflow.activeState)}catch(_){return '
                                           '`local-sync-unready`}if(before===void 0)return '
                                           '`local-sync-unready`;localCanvasSyncPin04d.value={id,instanceId:workflow.instanceId};const '
                                           'deadline=Date.now()+8e3;let '
                                           'retried=false;while(!signal?.aborted&&Date.now()<deadline){const '
                                           'active=K.activeWorkflow,status=ei.value;if(!active||active.instanceId!==workflow.instanceId||rt(active)!==id||N.liveTurns().length)return '
                                           '`local-sync-unready`;if(status.workflowId===id&&status.connected&&!status.canvasMayBeStale&&!documentMayHaveMissedFrames(id)&&cn(id)===null){try{active.changeTracker?.prepareForSave();if(JSON.stringify(active.activeState)!==before){a.warning(`El '
                                           'canvas se actualizo durante la sincronizacion. Revisalo y volve '
                                           'a enviar el mensaje.`,{duration:6e3});return '
                                           '`local-sync-unready`}}catch(_){return '
                                           '`local-sync-unready`}return '
                                           'true}if(!retried&&status.workflowId===id&&status.terminal!==null){retried=true;ni()}await '
                                           'new Promise(resolve=>setTimeout(resolve,80))}return '
                                           '`local-sync-unready`}function localAgentCanvasBusy(){return '
                                           'yr.value||nr.value||rr.value||Lr.value||Ke.gateHold!==null||qe.hasWaiting}')]},
 'useAgentWorkflowSelection-VM4Q9Ssx.js': {'before': '38e22ec3e3f4ca1d386db8ad8180bddd0ea07293f560742c8512193345278b4f',
                                           'after': '5708e6679bca5cc2fa3f2083aac24ee5fa368d9531246b0d3ee99bbd7cee83a7',
                                           'edits': [('async function prepareWorkflow(e,t){return '
                                                      'b?.prepare?await '
                                                      'Promise.race([b.prepare(e,t).then(()=>`settled`,()=>`settled`),new '
                                                      'Promise(e=>setTimeout(()=>e(`timed-out`),Eo))]):`settled`}',
                                                      'async function '
                                                      'prepareWorkflow(e,t){if(!b?.prepare)return '
                                                      '`settled`;if(!__localAgentCanvasMode())return await '
                                                      'Promise.race([b.prepare(e,t).then(()=>`settled`,()=>`settled`),new '
                                                      'Promise(e=>setTimeout(()=>e(`timed-out`),Eo))]);const '
                                                      'controller=new AbortController;let timer;try{return '
                                                      'await '
                                                      'Promise.race([b.prepare(e,t,controller.signal).then(v=>v===`local-sync-unready`?v:`settled`,()=>`local-sync-unready`),new '
                                                      'Promise(resolve=>{timer=setTimeout(()=>resolve(`local-sync-unready`),12e3)})])}finally{clearTimeout(timer);controller.abort()}}'),
                                                     ('try{await prepareWorkflow(s,d.turnOrigin);let '
                                                      'l=withOriginBinding(b?.current(d.turnOrigin),d.originContext),u=b?.draft?.(d.turnOrigin);if(refusesTarget(e,t,d.originContext,l,u,s,v,b?.hasTab?.(d.turnOrigin)??!1,d.turnOrigin))return!1;',
                                                      'try{const prepared=await '
                                                      'prepareWorkflow(s,d.turnOrigin);if(__localAgentCanvasMode()&&prepared===`local-sync-unready`){failTargetUnavailable(e,t,s,`agent.canvasNotReadyForSend`);return!1}let '
                                                      'l=withOriginBinding(b?.current(d.turnOrigin),d.originContext),u=b?.draft?.(d.turnOrigin);if(refusesTarget(e,t,d.originContext,l,u,s,v,b?.hasTab?.(d.turnOrigin)??!1,d.turnOrigin))return!1;')]}}

def sha(data):
    return hashlib.sha256(data).hexdigest()

def transform(data, spec):
    assert sha(data)==spec["before"]
    for old,new in spec["edits"]:
        old=old.encode("utf-8");new=new.encode("utf-8")
        if data.count(old)!=1:
            raise RuntimeError("Bloque no reconocido.")
        data=data.replace(old,new,1)
    if sha(data)!=spec["after"]:
        raise RuntimeError("Resultado inesperado.")
    return data

def ensure_closed():
    with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        try:
            sock.connect(("127.0.0.1",8188))
        except ConnectionRefusedError:
            return
        except OSError as e:
            raise RuntimeError("No se pudo verificar que ComfyUI este cerrado.") from e
    raise RuntimeError("ComfyUI sigue escuchando en el puerto 8188. Cerralo primero.")

def atomic(path,data):
    fd,tmp=tempfile.mkstemp(prefix=path.name+".",suffix=".tmp",dir=path.parent)
    tmp=Path(tmp)
    try:
        with os.fdopen(fd,"wb") as f:
            f.write(data);f.flush();os.fsync(f.fileno())
        os.chmod(tmp,path.stat().st_mode);os.replace(tmp,path)
    finally:
        if tmp.exists():tmp.unlink()

def main():
    p=argparse.ArgumentParser(description="Sincronizacion de canvas 04D")
    p.add_argument("--base",type=Path,required=True)
    mode=p.add_mutually_exclusive_group()
    mode.add_argument("--check",action="store_true")
    mode.add_argument("--undo",action="store_true")
    args=p.parse_args()
    base=args.base.resolve(strict=True)
    frontend=base/".venv"/"Lib"/"site-packages"/"comfyui_frontend_package"
    repo=base/"custom_nodes"/"ComfyUI-LocalAgent"
    if not frontend.is_dir() or not (repo/"agent_engine.py").is_file():
        raise RuntimeError("No se encontro la instalacion auditada.")
    paths={}
    for name in PATCHES:
        found=list(frontend.rglob(name))
        if len(found)!=1:
            raise RuntimeError(f"Se esperaba exactamente una copia de {name}; encontradas {len(found)}.")
        paths[name]=found[0]
    data={name:path.read_bytes() for name,path in paths.items()}
    states={}
    for name,spec in PATCHES.items():
        h=sha(data[name])
        if h==spec["before"]:states[name]="original"
        elif h==spec["after"]:states[name]="instalado"
        else:raise RuntimeError(f"Version no reconocida: {name}. No se modifico nada.")
        print(name,states[name])
    backup=repo/"data"/"backup-sincronizacion-04d"
    manifest={name:{"before":spec["before"],"after":spec["after"]} for name,spec in PATCHES.items()}
    def originals():
        if json.loads((backup/"manifest.json").read_text(encoding="utf-8"))!=manifest:
            raise RuntimeError("Manifiesto de respaldo incompatible.")
        res={name:(backup/name).read_bytes() for name in paths}
        for name,v in res.items():
            if sha(v)!=PATCHES[name]["before"]:raise RuntimeError(f"Respaldo alterado: {name}")
        return res
    if args.check:
        if len(set(states.values()))!=1:raise RuntimeError("Estado mixto; ejecuta --undo.")
        if states[next(iter(states))]=="instalado":originals()
        else:
            for name,spec in PATCHES.items():transform(data[name],spec)
        print("Comprobacion correcta. Sin cambios.")
        return
    ensure_closed()
    if args.undo:
        desired=originals()
    else:
        if len(set(states.values()))!=1:raise RuntimeError("Estado mixto; ejecuta --undo.")
        if all(v=="instalado" for v in states.values()):
            originals();print("Parche 04D ya instalado.");return
        desired={name:transform(data[name],spec) for name,spec in PATCHES.items()}
        if not backup.exists():
            backup.mkdir(parents=True,exist_ok=False)
            for name,v in data.items():(backup/name).write_bytes(v)
            (backup/"manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
        originals()
    for name,path in paths.items():
        if path.read_bytes()!=data[name]:raise RuntimeError(f"Archivo cambio durante comprobacion: {name}")
    written=[]
    try:
        for name,path in paths.items():
            if data[name]==desired[name]:continue
            atomic(path,desired[name]);written.append(name)
            if path.read_bytes()!=desired[name]:raise RuntimeError(f"Fallo al verificar {name}")
    except Exception:
        for name in reversed(written):atomic(paths[name],data[name])
        raise
    print("Parche 04D revertido." if args.undo else "Parche 04D instalado. Realiza una prueba de lectura en el canvas afectado.")
    print("Respaldo:",backup)

if __name__=="__main__":
    try:main()
    except Exception as exc:
        print("ERROR:",exc,file=sys.stderr);sys.exit(1)
