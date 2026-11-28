"""Run local media steps and publish the latest complete pipeline manifest."""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from . import __version__, ext_generate, ext_media as media, media_provenance, store, studio_stabilize
from . import pipeline_recipe as recipe

FORMAT = 1
STATE = ".hit-pipeline"
MANIFEST = "pipeline.json"
FINGERPRINT = re.compile(r"[0-9a-f]{64}\Z")
PICTURE_SUFFIXES = {".mp4", ".mov", ".webm", ".mkv"}


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, default=asdict)


def _hash(value):
    return hashlib.sha256(_json(value).encode()).hexdigest()


def _signature(path):
    st = path.stat()
    return st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns


def _digest(path, memo):
    signature = _signature(path)
    if path in memo and signature == memo[path][0]:
        return memo[path][1]
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    if signature != _signature(path):
        raise store.HitError("input_changed", f"A file changed while reading it: {path}")
    memo[path] = signature, digest
    return digest


def _tools(memo):
    package = Path(__file__).parent
    code = {str(path.relative_to(package)): _digest(path, memo) for path in sorted(package.rglob("*"))
            if path.suffix in {".py", ".swift", ".metal", ".json"} and path.is_file()}
    versions = {"fingerprint_format": FORMAT, "hit": __version__, "hit_source": _hash(code),
                "python": platform.python_version(), "platform": platform.platform()}
    for binary in ("ffmpeg", "ffprobe"):
        result = media._run([media._tool(binary), "-version"])
        versions[binary] = result.stdout.splitlines()[0]
    for binary in ("swift", "rubberband", "parakeet-mlx", "mlx_whisper"):
        executable = shutil.which(binary)
        if executable:
            path = Path(executable).resolve()
            stat = path.stat()
            versions[binary] = {"path": str(path), "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns}
    return versions


def _inputs(step):
    if step.command in recipe.DOCUMENTS:
        yield from recipe.document_files(step.input)
        if step.document is not None:
            yield step.document
    elif isinstance(step.input, str):
        yield Path(step.input)
    for name in recipe.ACTIONS[step.command].path_options:
        value = step.options.get(name)
        if isinstance(value, str):
            yield Path(value)


def _candidate_versions():
    from . import clip_candidate_setup

    state = clip_candidate_setup.status()
    keys = ("ready", "cache", "runtime", "requirements", "model_repo", "model_revision", "model_files")
    versions = {key: state[key] for key in keys}
    assets = [Path(state["model_path"]) / item["path"] for item in state["model_files"]]
    if state["runtime"]:
        runtime = Path(state["runtime"])
        assets += [runtime, runtime.parent.parent / "pyvenv.cfg"]
    signatures = {}
    for path in assets:
        try:
            signatures[str(path)] = list(_signature(path))
        except FileNotFoundError:
            signatures[str(path)] = None
    return {**versions, "installed_file_signatures": signatures}


def _proof(step, steps, versions, memo):
    files = {str(path): _digest(path, memo) for path in _inputs(step)}
    previous = {key: steps[key]["result"] for key in step.dependencies}
    upstream = {key: {"fingerprint": steps[key]["fingerprint"], "fields": {}} for key in step.dependencies}
    for ref in recipe.refs([step.input, step.options]):
        value = recipe.resolve(ref, previous)
        if ref.kind == "path":
            value = {"sha256": _digest(Path(value), memo)}
        upstream[ref.step]["fields"][ref.field] = value
    if step.command == "effect stabilize":
        binary = studio_stabilize.find_tool()
        status = studio_stabilize.tool_status(binary)
        versions = {**versions, "gyroflow": {**status, "path": str(binary) if binary else None,
                                           "sha256": _digest(binary, memo) if binary else None}}
    if step.command == "clip candidate":
        versions = {**versions, "candidate": _candidate_versions()}
    if step.command.startswith("sound "):
        from . import pipeline_sound

        backend = pipeline_sound.dependencies(step.command, step.options, lambda path: _digest(path, memo))
        if backend:
            versions = {**versions, "sound": backend}
    proof = {"definition": {"command": step.command, "input": step.input, "options": step.options},
             "file_sha256": files, "upstream": upstream, "tools": versions}
    if step.command in recipe.PICTURE_FIELDS:
        picture = recipe.resolve(step.input, previous)
        proof["generated_picture"] = any(
            media_provenance.marked(path, _digest(path, memo), memo)
            for path in media_provenance.source_paths(step.command, picture)
        )
    return proof


def _owned_output(output):
    path = output.expanduser()
    if path.is_symlink() or (path.exists() and not path.is_dir()):
        raise store.HitError("output_exists", f"Choose a pipeline-owned directory: {path}")
    out = path.resolve()
    owned = out / STATE
    if owned.is_symlink() or (out.exists() and any(out.iterdir()) and not owned.is_dir()):
        raise store.HitError("output_exists", f"Choose a new or previously used pipeline directory: {out}")
    return out


@contextmanager
def _locked(out, *, create=False):
    try:
        import fcntl
    except ImportError:
        raise store.HitError("unsupported_platform", "The pipeline cache currently requires macOS or Linux.") from None
    state = out / STATE
    if state.is_symlink() or (not create and not state.is_dir()):
        raise store.HitError("invalid_pipeline", f"Expected an existing pipeline cache under {out}.")
    if create:
        state.mkdir(parents=True, exist_ok=True)
    flags = os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0)
    descriptor = os.open(state / "lock", flags, 0o600)
    with os.fdopen(descriptor, "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield state


def _final_picture(finished, selected):
    for entry in reversed(tuple(finished.values())):
        if entry["status"] == "skipped" or (selected is not None and entry["step"] != selected):
            continue
        field = recipe.PICTURE_FIELDS.get(entry["command"])
        path = entry["result"].get(field) if field else None
        if isinstance(path, str) and Path(path).suffix.lower() in PICTURE_SUFFIXES:
            return entry["step"], path
    return selected, None


def _final_target(out, artifact):
    if not isinstance(artifact, str):
        return None
    target = Path(artifact)
    if (target.suffix.lower() not in PICTURE_SUFFIXES or ".." in target.parts
            or not target.is_relative_to(out / STATE / "steps")):
        raise store.HitError("pipeline_artifact", "The selected picture must be a file in the pipeline cache.")
    return target.relative_to(out)


def _previous_final(out):
    manifest = out / MANIFEST
    if manifest.is_symlink():
        raise store.HitError("output_exists", f"Unexpected symlink for the pipeline manifest: {manifest}")
    if not manifest.exists():
        return None
    body = media._json(manifest)
    target = _final_target(out, body.get("final_artifact"))
    # Older manifests recorded only a direct cache path and own no publication link.
    if target is None:
        return None
    alias = out / f"final{target.suffix.lower()}"
    if body.get("final_output") == str(alias) and alias.is_symlink() and alias.readlink() == target:
        return alias, target
    return None


def _publish(out, manifest):
    before = _previous_final(out)
    target = _final_target(out, manifest["final_artifact"])
    alias = out / f"final{target.suffix.lower()}" if target else None
    if target is not None and not (out / target).is_file():
        raise store.HitError("pipeline_artifact", f"The selected picture is missing: {out / target}")
    if alias is not None and (alias.exists() or alias.is_symlink()) and (before is None or before[0] != alias):
        raise store.HitError("output_exists", f"The pipeline cannot replace an unmanaged file: {alias}")
    manifest["final_output"] = str(alias) if alias else None
    if before == ((alias, target) if target else None):
        _write(out / MANIFEST, manifest)
        return

    # Stage the link on the same volume. Readers see either whole rendered revision.
    with tempfile.TemporaryDirectory(prefix=".final-", dir=out / STATE) as staging:
        staged = Path(staging) / "new"
        backup = Path(staging) / "old"
        if before:
            backup.symlink_to(before[1])
        if target is not None:
            staged.symlink_to(target)
        installed = retired = False
        try:
            if alias is not None:
                if before is not None and before[0] == alias:
                    staged.replace(alias)
                else:
                    try:
                        alias.symlink_to(target)
                    except FileExistsError:
                        raise store.HitError("output_exists", f"The pipeline cannot replace an unmanaged file: {alias}") from None
                installed = True
            if before is not None and before[0] != alias:
                before[0].unlink()
                retired = True
            _write(out / MANIFEST, manifest)
        except BaseException:
            if before is not None and (retired or installed and before[0] == alias):
                backup.replace(before[0])
            if installed and (before is None or before[0] != alias):
                alias.unlink()
            raise


def _recorded_paths(value):
    if isinstance(value, str) and value.startswith(os.sep):
        yield Path(value)
    elif isinstance(value, dict):
        for key, child in value.items():
            yield from _recorded_paths(key)
            yield from _recorded_paths(child)
    elif isinstance(value, list):
        for child in value:
            yield from _recorded_paths(child)


def _prune_entries(base):
    entries = {}
    if base.is_symlink():
        raise store.HitError("invalid_pipeline", f"Unexpected symlink in pipeline cache: {base}")
    if not base.is_dir():
        return entries
    for step in sorted(base.iterdir()):
        if step.is_symlink() or not step.is_dir() or not recipe.ID.fullmatch(step.name):
            continue
        for directory in sorted(step.iterdir()):
            if directory.is_symlink() or not directory.is_dir() or not FINGERPRINT.fullmatch(directory.name):
                continue
            receipt = directory / "receipt.json"
            if receipt.is_symlink() or not receipt.is_file():
                continue
            try:
                body = media._json(receipt)
            except store.HitError:
                continue
            if (body.get("step") != step.name or body.get("fingerprint") != directory.name
                    or not isinstance(body.get("artifacts"), dict)):
                continue
            files = list(directory.rglob("*"))
            inventory = {str(path.relative_to(directory)) for path in files if path.is_file() and path != receipt}
            removable = not any(path.is_symlink() for path in files) and inventory == body["artifacts"].keys()
            size = sum(path.stat().st_size for path in files if not path.is_symlink() and path.is_file())
            entries[directory] = body, removable, size
    return entries


def _prune_keep(latest, base, entries):
    def referenced(body):
        for path in _recorded_paths(body):
            if path.is_relative_to(base) and len(path.relative_to(base).parts) >= 2:
                yield base.joinpath(*path.relative_to(base).parts[:2])

    keep = set(referenced(latest)) | {path for path, (_, removable, _) in entries.items() if not removable}
    pending = list(keep)
    while pending:
        body, _, _ = entries.get(pending.pop(), ({}, False, 0))
        upstream = body.get("provenance", {}).get("upstream", {})
        if not isinstance(upstream, dict) or any(
                not recipe.ID.fullmatch(step) or not isinstance(data, dict)
                or not isinstance(data.get("fingerprint"), str) or not FINGERPRINT.fullmatch(data["fingerprint"])
                for step, data in upstream.items()):
            raise store.HitError("invalid_pipeline", "Cannot identify all protected pipeline cache dependencies.")
        dependencies = set(referenced(body)) | {base / step / data["fingerprint"] for step, data in upstream.items()}
        new = dependencies - keep
        pending.extend(new)
        keep.update(new)
    return keep


def prune(output, apply=False):
    """Remove inactive revisions under the same lock used for pipeline runs."""
    try:
        out = _owned_output(output)
        with _locked(out) as state:
            latest = out / MANIFEST
            if latest.is_symlink() or not latest.is_file():
                raise store.HitError("invalid_pipeline", "Prune requires a successful pipeline manifest.")
            manifest = media._json(latest)
            active = manifest.get("steps")
            if (manifest.get("version") != FORMAT or manifest.get("out") != str(out)
                    or not isinstance(active, list) or not active
                    or any(not isinstance(step, dict) or step.get("status") not in ("rendered", "cached", "skipped")
                           for step in active)):
                raise store.HitError("invalid_pipeline", "The latest pipeline manifest does not match this cache.")
            base = state / "steps"
            entries = _prune_entries(base)
            for step in active:
                if step["status"] == "skipped":
                    continue
                pointer = step.get("receipt")
                if (not isinstance(pointer, str) or Path(pointer).name != "receipt.json"
                        or Path(pointer).parent not in entries):
                    raise store.HitError("invalid_pipeline", "A latest pipeline receipt is missing or invalid.")
            keep = _prune_keep(manifest, base, entries)
            items = [{"step": path.parent.name, "fingerprint": path.name, "path": str(path), "bytes": size}
                     for path, (_, removable, size) in entries.items() if removable and path not in keep]
            if apply:
                for item in items:
                    shutil.rmtree(item["path"])
            return {"out": str(out), "manifest": str(latest), "applied": apply,
                    "revisions": items, "bytes": sum(item["bytes"] for item in items)}
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None


def _artifact_files(directory, memo):
    files = {}
    for path in sorted(directory.rglob("*")):
        if path.is_symlink():
            raise store.HitError("pipeline_artifact", f"Unexpected symlink in pipeline output: {path}")
        if path.is_file() and path != directory / "receipt.json":
            files[str(path.relative_to(directory))] = _digest(path, memo)
    return files


def _receipt(directory, fingerprint, memo):
    path = directory / "receipt.json"
    if not path.is_file() or path.is_symlink():
        return None
    try:
        receipt = media._json(path)
        if (receipt.get("fingerprint") == fingerprint and isinstance(receipt.get("result"), dict)
                and receipt.get("artifacts") == _artifact_files(directory, memo)):
            return receipt
    except store.HitError:
        pass
    return None


def _invoke(step, source, options, output):
    args = recipe.argv(step.command, source, options, output)
    # Use this installation even if PATH or the recipe directory contains a different Hit.
    installation = Path(__file__).resolve().parents[1]
    environment = dict(os.environ, HIT_LOCAL_MEDIA="1", HF_HUB_OFFLINE="1", TRANSFORMERS_OFFLINE="1",
                       PYTHONPATH=str(installation))
    capture_stderr = step.command != "generate clip"
    if not capture_stderr:
        # Failed cache entries are discarded. Keep only the backend log beside them.
        environment[ext_generate.FAILURE_LOG_DIR] = str(output.parent.parent)
    result = subprocess.run([sys.executable, "-m", "hit.cli", *args], env=environment,
                            cwd=installation, stdout=subprocess.PIPE, stderr=subprocess.PIPE if capture_stderr else None,
                            text=True, stdin=subprocess.DEVNULL)
    try:
        body = json.loads(result.stdout)
    except (ValueError, UnicodeError):
        body = {}
    if (isinstance(body, dict) and body.get("ok") and result.returncode == 0
            and body.get("command") == step.command and isinstance(body.get("data"), dict)):
        return body["data"]
    error = body.get("error", {}) if isinstance(body, dict) else {}
    details = error.get("details")
    # Review writes evidence even when the measured export or decode fails QA.
    if (step.command == "review" and result.returncode == 1 and isinstance(body, dict)
            and body.get("command") == "review" and body.get("ok") is False
            and error.get("code") == "review_failed" and isinstance(details, dict) and details.get("ok") is False):
        return details
    raise store.HitError(error.get("code", "tool_error"),
                         error.get("message") or (result.stderr or "").strip()[-1600:] or f"Hit exited with {result.returncode}.",
                         details=details)


def _write(path, value):
    # Format before creating or replacing a published artifact.
    media._write(path, json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False, default=asdict) + "\n")


def _skip_for_candidate(step, finished):
    blocked = []
    for ref in dict.fromkeys(recipe.refs([step.input, step.options])):
        upstream = finished.get(ref.step)
        if upstream is None:
            continue
        if upstream["status"] == "skipped":
            reason = "upstream_skipped"
        elif (upstream["command"] == "clip candidate" and upstream["result"]["status"] == "abstained"
              and ref.field in ("start", "end")):
            reason = "candidate_abstained"
        else:
            continue
        blocked.append({"step": ref.step, "field": ref.field, "reason": reason})
    if blocked:
        return {"step": step.id, "command": step.command, "status": "skipped", "blocked_by": blocked}
    return None


def _validate_ready_composes(dependents, finished, relative):
    for step in dependents:
        if _skip_for_candidate(step, finished):
            continue
        results = {key: finished[key]["result"] for key in step.dependencies if key in finished}
        try:
            recipe.validate_compose(recipe.resolve(step.input, results, deferred=True), relative)
        except store.HitError as exc:
            raise store.HitError(exc.code, f"Step {step.id!r}: {exc.message}", details=exc.details) from None


def _run_step(step, state, finished, versions, memo):
    skipped = _skip_for_candidate(step, finished)
    if skipped:
        return skipped
    proof = _proof(step, finished, versions, memo)
    fingerprint = _hash(proof)
    directory = state / "steps" / step.id / fingerprint
    if any(path.is_symlink() for path in (directory, directory.parent, directory.parent.parent)):
        raise store.HitError("output_exists", f"Unexpected symlink in pipeline cache: {directory}")
    if directory.exists():
        cached = _receipt(directory, fingerprint, memo)
        if cached is not None:
            return {**cached, "status": "cached", "receipt": str(directory / "receipt.json")}
        shutil.rmtree(directory)

    previous = {key: finished[key]["result"] for key in step.dependencies}
    source = recipe.resolve(step.input, previous)
    options = recipe.resolve(step.options, previous)
    if step.command == "compose":
        cache = state / "compose-shots"
        if cache.is_symlink():
            raise store.HitError("output_exists", f"Unexpected symlink in pipeline cache: {cache}")
        options["cache-dir"] = str(cache)
    action = recipe.ACTIONS[step.command]
    output = directory / action.output if action.output is not None else None
    if step.command == "sound finish":
        picture, _ = media._streams(media._probe(Path(source)))
        if picture:
            suffix = ".mp4" if picture.get("codec_name") in ("h264", "hevc", "av1", "mpeg4") else ".mov"
            output = output.with_suffix(suffix)
    directory.mkdir(parents=True)
    try:
        if step.command in recipe.DOCUMENTS:
            document = directory / "recipe.json"
            _write(document, source)
            source = str(document)
        result = _invoke(step, source, options, output)
        if output is not None and not output.exists():
            raise store.HitError("pipeline_artifact", "The command completed without its expected output.")
        if step.command == "review":
            measured = media._json(output / "report.json")
            result.update(export=measured["export"], decode=measured["decode"])
        if proof.get("generated_picture") or (step.command == "generate clip" and result.get("ai_generated") is True):
            picture = media._file(result[recipe.PICTURE_FIELDS[step.command]])
            if not picture.is_relative_to(directory):
                raise store.HitError("pipeline_artifact", "Provenance needs a picture in the current pipeline artifact.")
            marker = media_provenance.write(picture, _digest(picture, memo))
            result.update(ai_generated=True, ai_provenance=str(marker))
        if _proof(step, finished, versions, memo) != proof:
            raise store.HitError("input_changed", "The inputs changed during execution. Rerun the pipeline.")
        receipt = {"step": step.id, "command": step.command, "fingerprint": fingerprint, "provenance": proof,
                   "created_at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
                   "result": result, "artifacts": _artifact_files(directory, memo)}
        _write(directory / "receipt.json", receipt)
    except BaseException:
        shutil.rmtree(directory)
        raise
    return {**receipt, "status": "rendered", "receipt": str(directory / "receipt.json")}


def run(plan, out, dry_run):
    token = media.LOCAL_PROTOCOLS.set(True)
    try:
        memo = {}
        plan = media._file(plan)
        original = _digest(plan, memo)
        plan, steps, selected = recipe.load(plan)
        if _digest(plan, memo) != original:
            raise store.HitError("input_changed", "The pipeline recipe changed while it was being read. Rerun it.")
        out = _owned_output(out)
        if dry_run:
            return {"recipe": str(plan), "out": str(out), "dry_run": True,
                    "final_step": selected or next((step.id for step in reversed(steps)
                                                   if step.command in recipe.PICTURE_FIELDS), None),
                    "steps": [{"id": step.id, "command": step.command, "depends_on": step.dependencies,
                               "options": json.loads(_json(step.options)),
                               "references": [asdict(ref) for ref in recipe.refs([step.input, step.options])]}
                              for step in steps]}
        with _locked(out, create=True) as state:
            finished = {}
            versions = _tools(memo)
            compose_dependencies = {}
            for step in steps:
                if step.command == "compose":
                    for dependency in step.dependencies:
                        compose_dependencies.setdefault(dependency, []).append(step)
            for step in steps:
                try:
                    finished[step.id] = _run_step(step, state, finished, versions, memo)
                except store.HitError as exc:
                    raise store.HitError(exc.code, f"Step {step.id!r}: {exc.message}", details=exc.details) from None
                _validate_ready_composes(compose_dependencies.get(step.id, ()), finished, plan.parent)
            if _digest(plan, memo) != original:
                raise store.HitError("input_changed", "The pipeline recipe changed during execution. Rerun it.")
            for step in steps:
                entry = finished[step.id]
                if entry["status"] == "skipped":
                    continue
                if _hash(_proof(step, finished, versions, memo)) != entry["fingerprint"]:
                    raise store.HitError("input_changed", f"Inputs for {step.id!r} changed during execution. Rerun it.")
            final, picture = _final_picture(finished, selected)
            manifest = {"version": FORMAT, "recipe": str(plan), "recipe_sha256": original,
                        "out": str(out), "manifest": str(out / MANIFEST),
                        "final_step": final, "final_artifact": picture,
                        "steps": [{k: value for k, value in entry.items() if k not in ("artifacts", "provenance")}
                                  for entry in finished.values()]}
            _publish(out, manifest)
        return manifest
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
    finally:
        media.LOCAL_PROTOCOLS.reset(token)
