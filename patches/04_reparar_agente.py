#!/usr/bin/env python3
"""ComfyUI-LocalAgent: etapa 04, correcciones locales reversibles.
Usar con ComfyUI Desktop cerrado. No modifica la base de datos, configuracion,
frontend, autenticacion, run mode, ni el respaldo del parche 03.
Los cambios verifican SHA-256 de los archivos auditados y de los resultados.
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

PATCHES = {'comfy_tools.py': {'before': 'd3d9edd3c70a855f037d466aff29e2fca2d0af39e23cd9024c0552505b3ae3e5',
                    'after': '371abd09f00fd644f4e790b3f636c5f798397174b168db88749f49642cfa198a',
                    'edits': [(633,
                               634,
                               '                    "action": "clear_canvas",\r\n',
                               '                    # The native approval card accepts only delete_nodes '
                               'as its wire action.\r\n'
                               '                    "action": "delete_nodes",\r\n'),
                              (789,
                               790,
                               '                    "action": "load_workflow",\r\n',
                               '                    # The operation still loads the workflow only after '
                               'explicit approval.\r\n'
                               '                    "action": "delete_nodes",\r\n')]},
 'llm_client.py': {'before': 'ed8c9650a6c4b1fc6f594f37f4907ca412c750e11b48fb7e19b903e9361a0c36',
                   'after': 'c8d4ead17522fb92fdcdab9adfec12ffe925b641c95681b85ec9c2afa19af742',
                   'edits': [(34, 34, '', '    finish_reason: str | None = None\r\n'),
                             (246,
                              246,
                              '',
                              '    finish_reason: str | None = None\r\n    stream_done = False\r\n'),
                             (267, 267, '', '                    stream_done = True\r\n'),
                             (284,
                              285,
                              '                delta = choices[0].get("delta") or {}\r\n',
                              '                choice = choices[0]\r\n'
                              '                reason = choice.get("finish_reason")\r\n'
                              '                if isinstance(reason, str) and reason:\r\n'
                              '                    finish_reason = reason\r\n'
                              '                delta = choice.get("delta") or {}\r\n'),
                             (306,
                              306,
                              '',
                              '    if not stream_done and not finish_reason:\r\n'
                              '        finish_reason = "incomplete_stream"\r\n'
                              '\r\n'),
                             (311,
                              313,
                              '            if not isinstance(parsed, dict):\r\n'
                              '                parsed = {"value": parsed}\r\n',
                              ''),
                             (314,
                              315,
                              '            parsed = {"_raw": raw_args}\r\n',
                              '            finish_reason = finish_reason if finish_reason in ("length", '
                              '"content_filter") else "invalid_tool_arguments"\r\n'
                              '            continue\r\n'
                              '        if not isinstance(parsed, dict) or not slot["name"]:\r\n'
                              '            finish_reason = finish_reason if finish_reason in ("length", '
                              '"content_filter") else "invalid_tool_arguments"\r\n'
                              '            continue\r\n'),
                             (325,
                              326,
                              '    yield StreamEvent(kind="done")\r\n',
                              '    yield StreamEvent(kind="done", finish_reason=finish_reason)\r\n'),
                             (373,
                              373,
                              '',
                              '    finish_reason: str | None = None\r\n'
                              '    stream_done = False\r\n'
                              '    invalid_arguments = False\r\n'),
                             (407,
                              407,
                              '',
                              '                    reason = (ev.get("delta") or {}).get("stop_reason")\r\n'
                              '                    if isinstance(reason, str) and reason:\r\n'
                              '                        finish_reason = reason\r\n'),
                             (461,
                              463,
                              '                            if not isinstance(parsed, dict):\r\n'
                              '                                parsed = {"value": parsed}\r\n',
                              ''),
                             (464,
                              465,
                              '                            parsed = {"_raw": raw}\r\n',
                              '                            invalid_arguments = True\r\n'
                              '                            continue\r\n'
                              '                        if not isinstance(parsed, dict) or not '
                              'blk["name"]:\r\n'
                              '                            invalid_arguments = True\r\n'
                              '                            continue\r\n'),
                             (473,
                              473,
                              '',
                              '                elif ev_type == "message_stop":\r\n'
                              '                    stream_done = True\r\n'),
                             (477,
                              477,
                              '',
                              '    if invalid_arguments and finish_reason not in ("max_tokens", '
                              '"refusal"):\r\n'
                              '        finish_reason = "invalid_tool_arguments"\r\n'
                              '    elif not stream_done and not finish_reason:\r\n'
                              '        finish_reason = "incomplete_stream"\r\n'),
                             (479,
                              480,
                              '    yield StreamEvent(kind="done")\r\n',
                              '    yield StreamEvent(kind="done", finish_reason=finish_reason)\r\n')]},
 'agent_engine.py': {'before': 'c1df4611ba556a072e50f4cfab0a5d73b7f48602cf389331554ee892174c6752',
                     'after': '030313aa737388d837c35de0f0b3876d38519eed555571067495def683f99588',
                     'edits': [(459,
                                461,
                                '            max_rounds = int(cfg.get("max_tool_rounds") or 20)\r\n'
                                '            for _round in range(max_rounds):\r\n',
                                '            max_rounds = max(1, int(cfg.get("max_tool_rounds") or 20))\r\n'
                                '            final_only = False\r\n'
                                '            # At most one extra generation to close the turn, with no '
                                'tools.\r\n'
                                '            # Never replay mutations to obtain a missing final answer.\r\n'
                                '            for _round in range(max_rounds + 1):\r\n'
                                '                if _round == max_rounds and not final_only:\r\n'
                                '                    final_only = True\r\n'
                                '                    llm_messages.append({\r\n'
                                '                        "role": "user",\r\n'
                                '                        "text": "The tool-round limit has been reached. '
                                'Give a concise final response "\r\n'
                                '                                "in the user\'s language based only on '
                                'confirmed results so far. "\r\n'
                                '                                "Clearly identify unfinished work. Do not '
                                'call tools or claim unperformed actions.",\r\n'
                                '                    })\r\n'),
                               (468,
                                468,
                                '',
                                '                finish_reason: str | None = None\r\n'
                                '                round_output_tokens = 0\r\n'),
                               (473,
                                474,
                                '                    tools=TOOL_SCHEMAS,\r\n',
                                '                    tools=[] if final_only else TOOL_SCHEMAS,\r\n'),
                               (506,
                                506,
                                '',
                                '                        round_output_tokens = '
                                'int(ev.usage.get("output_tokens") or 0)\r\n'),
                               (508,
                                508,
                                '',
                                '                    elif ev.kind == "done":\r\n'
                                '                        finish_reason = ev.finish_reason\r\n'),
                               (516,
                                516,
                                '',
                                '                logger.info(\r\n'
                                '                    "LocalAgent round=%d final_only=%s finish=%s '
                                'output_tokens=%d "\r\n'
                                '                    "max_tokens=%s text_chars=%d thinking_chars=%d '
                                'calls=%d",\r\n'
                                '                    _round + 1, final_only, finish_reason or "unknown", '
                                'round_output_tokens,\r\n'
                                '                    profile.get("max_tokens"), '
                                'len(assistant_round_text),\r\n'
                                '                    sum(len(p) for p in round_thinking), '
                                'len(round_tool_calls),\r\n'
                                '                )\r\n'
                                '                # A truncated or malformed round is not a valid set of '
                                'actions.\r\n'
                                '                # In particular, do not execute a complete-looking '
                                'destructive call\r\n'
                                '                # if another call or its arguments were cut off in this '
                                'round.\r\n'
                                '                blocked_reasons = {"content_filter", "refusal", "error", '
                                '"incomplete_stream", "invalid_tool_arguments"}\r\n'
                                '                truncated = finish_reason in {"length", "max_tokens"}\r\n'
                                '                missing_calls = finish_reason in {"tool_calls", '
                                '"tool_use"} and not round_tool_calls\r\n'
                                '                if (finish_reason in blocked_reasons or missing_calls\r\n'
                                '                        or (truncated and (round_tool_calls or '
                                'assistant_round_text.strip()))\r\n'
                                '                        or (final_only and round_tool_calls)):\r\n'
                                '                    raise RuntimeError(\r\n'
                                '                        "El modelo no completo la respuesta de forma '
                                'valida "\r\n'
                                '                        f"(motivo: {finish_reason or \'unknown\'}). "\r\n'
                                '                        "No se ejecutaron las herramientas de esta ronda. '
                                '"\r\n'
                                '                        "Las operaciones de rondas anteriores, si las '
                                'hubo, se conservan."\r\n'
                                '                    )\r\n'),
                               (517,
                                518,
                                '                    break\r\n',
                                '                    if assistant_round_text.strip() and not truncated:\r\n'
                                '                        break\r\n'
                                '                    if final_only:\r\n'
                                '                        raise RuntimeError(\r\n'
                                '                            "El modelo termino sin respuesta final "\r\n'
                                '                            f"(motivo: {finish_reason or \'unknown\'}). '
                                '"\r\n'
                                '                            "Revisa el limite de generacion del modelo y '
                                'el registro de ComfyUI. "\r\n'
                                '                            "No se repitieron operaciones anteriores."\r\n'
                                '                        )\r\n'
                                '                    final_only = True\r\n'
                                '                    llm_messages.append({\r\n'
                                '                        "role": "user",\r\n'
                                '                        "text": "The previous generation produced no '
                                'visible final answer. "\r\n'
                                '                                "Give a short direct final answer in the '
                                'user\'s language based on "\r\n'
                                '                                "the original request and confirmed tool '
                                'results, if any. "\r\n'
                                '                                "If the task was not completed, say '
                                'exactly what is still pending. "\r\n'
                                '                                "Do not use tools or claim unperformed '
                                'actions.",\r\n'
                                '                    })\r\n'
                                '                    continue\r\n')]}}

PARTS = {
    "aprobaciones": ("04a", ("comfy_tools.py",)),
    "respuestas": ("04b", ("llm_client.py", "agent_engine.py")),
}

def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def transformed(data: bytes, spec: dict, name: str) -> bytes:
    if digest(data) != spec["before"]:
        raise RuntimeError(f"Version no reconocida: {name}")
    lines = data.decode("utf-8").splitlines(keepends=True)
    for start, end, old, new in reversed(spec["edits"]):
        if "".join(lines[start:end]) != old:
            raise RuntimeError(f"Bloque incompatible: {name}")
        lines[start:end] = new.splitlines(keepends=True)
    result = "".join(lines).encode("utf-8")
    if digest(result) != spec["after"]:
        raise RuntimeError(f"Resultado inesperado: {name}")
    compile(result, name, "exec")
    return result

def ensure_closed() -> None:
    # The audited Desktop installation uses the local API at 127.0.0.1:8188.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(10)
        try:
            sock.connect(("127.0.0.1", 8188))
        except ConnectionRefusedError:
            print("Puerto 8188 sin listener en 127.0.0.1.")
            return
        except OSError as exc:
            raise RuntimeError(
                "No se pudo verificar que ComfyUI este cerrado. "
                "No se realizaron cambios."
            ) from exc
    raise RuntimeError("ComfyUI sigue escuchando en el puerto 8188. Cerralo primero.")

def atomic_write(path: Path, data: bytes) -> None:
    fd, name = tempfile.mkstemp(prefix=path.name+".", suffix=".tmp", dir=path.parent)
    tmp = Path(name)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        # Keep the original file permission bits where supported.
        if path.exists():
            os.chmod(tmp, path.stat().st_mode)
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()

def validate_backup(backup: Path, names: tuple[str, ...], part: str) -> dict[str, bytes]:
    mf = backup / "manifest.json"
    if not mf.is_file():
        raise RuntimeError(f"Respaldo incompleto: {backup}")
    info = json.loads(mf.read_text(encoding="utf-8"))
    expected = {"part":part,"files":{name: {"before":PATCHES[name]["before"],"after":PATCHES[name]["after"]} for name in names}}
    if info != expected:
        raise RuntimeError("El manifiesto de respaldo no coincide. No se modificara nada.")
    result = {}
    for name in names:
        data = (backup / name).read_bytes()
        if digest(data) != PATCHES[name]["before"]:
            raise RuntimeError(f"Respaldo alterado: {name}")
        result[name] = data
    return result

def transact(repo: Path, current: dict[str,bytes], desired: dict[str,bytes]) -> None:
    # Recheck all inputs immediately before writing.
    for name, data in current.items():
        if (repo/name).read_bytes() != data:
            raise RuntimeError(f"El archivo cambio durante la comprobacion: {name}")
    written = []
    try:
        for name, data in desired.items():
            if data == current[name]:
                continue
            atomic_write(repo/name,data)
            written.append(name)
            if (repo/name).read_bytes() != data:
                raise RuntimeError(f"Fallo de verificacion: {name}")
    except Exception:
        for name in reversed(written):
            atomic_write(repo/name,current[name])
        raise

def main() -> None:
    ap=argparse.ArgumentParser(description="Parche local ComfyUI-LocalAgent 04")
    ap.add_argument("--repo", required=True, type=Path)
    ap.add_argument("--part", choices=PARTS, required=True)
    mode=ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true")
    mode.add_argument("--undo", action="store_true")
    args=ap.parse_args()
    repo=args.repo.resolve(strict=True)
    if not repo.is_dir() or not (repo/"agent_engine.py").is_file():
        raise RuntimeError("La ruta no corresponde al repositorio ComfyUI-LocalAgent.")
    suffix,names=PARTS[args.part]
    backup=repo/"data"/("backup-ciclo-"+suffix)
    current={name:(repo/name).read_bytes() for name in names}
    states={}
    for name,data in current.items():
        spec=PATCHES[name]
        hash_=digest(data)
        if hash_==spec["before"]:
            states[name]="original"
        elif hash_==spec["after"]:
            states[name]="instalado"
        else:
            raise RuntimeError(f"Version no reconocida: {name}. No se modifico nada.")
        print(f"{name}: {states[name]}")
    if args.check:
        if any(v=="instalado" for v in states.values()):
            validate_backup(backup,names,args.part)
        if len(set(states.values()))>1:
            raise RuntimeError("Estado mixto. Usa --undo para restaurar esta parte.")
        for name,data in current.items():
            if states[name]=="original":
                transformed(data,PATCHES[name],name)
        print("Comprobacion correcta. No se modificaron archivos.")
        return
    ensure_closed()
    if args.undo:
        originals=validate_backup(backup,names,args.part)
        transact(repo,current,originals)
        print("Parte revertida. Se conserva el respaldo:", backup)
        return
    if len(set(states.values()))>1:
        raise RuntimeError("Estado mixto. Usa --undo para recuperar esta parte antes de instalar.")
    if all(v=="instalado" for v in states.values()):
        validate_backup(backup,names,args.part)
        print("La parte ya esta instalada.")
        return
    desired={name:transformed(data,PATCHES[name],name) for name,data in current.items()}
    if backup.exists():
        validate_backup(backup,names,args.part)
    else:
        backup.mkdir(parents=True,exist_ok=False)
        for name,data in current.items():
            (backup/name).write_bytes(data)
        manifest={"part":args.part,"files":{name:{"before":PATCHES[name]["before"],"after":PATCHES[name]["after"]} for name in names}}
        (backup/"manifest.json").write_text(json.dumps(manifest,indent=2),encoding="utf-8")
        validate_backup(backup,names,args.part)
    transact(repo,current,desired)
    print("Parte instalada:", args.part)
    print("Respaldo:",backup)
    print("Abri ComfyUI Desktop y realiza la prueba indicada.")

if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("ERROR:",exc,file=sys.stderr)
        sys.exit(1)
