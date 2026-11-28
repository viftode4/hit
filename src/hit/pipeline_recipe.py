"""Resolve the local Hit commands a pipeline recipe can call."""
from __future__ import annotations

import contextlib
import io
import re
from dataclasses import dataclass
from pathlib import Path

from . import ext_media as media, store


@dataclass(frozen=True)
class Action:
    output: str | None
    fields: dict
    options: tuple = ()
    path_options: tuple = ()
    text_options: tuple = ()
    input_kind: str = "file"


SCAN = {"source": "path", "manifest": "path", "review": "path",
        "candidates.*.start": "number", "candidates.*.end": "number"}
SOUND_FILE = {"file": "path", "seconds": "number"}
GENERATED_SOUND = {**SOUND_FILE, "recipe": "path", "mix_track.at": "number"}
GENERATION_OPTIONS = ("prompt", "seconds", "seed", "steps", "negative")
ACTIONS = {
    "clip scan": Action("artifact", SCAN, ("strategy", "words", "rate", "limit", "before", "after"), ("words",)),
    "clip speech": Action("artifact", SCAN, ("words", "limit"), ("words",)),
    "clip candidate": Action("artifact", {"file": "path", "sheet": "path", "source": "path",
                                          "start": "number", "end": "number",
                                          "input_start": "number", "input_end": "number"},
                             ("start", "end", "query"), text_options=("query",)),
    "clip cut": Action("artifact", {"preview": "path", "timeline": "path", "source": "path",
                                     "start": "number", "end": "number", "requested_start": "number",
                                     "requested_end": "number"}, ("start", "end", "fit", "handles")),
    "transcribe": Action("words.json", {"file": "path"}, ("backend", "lang")),
    "generate clip": Action("artifact", {"video": "path", "recipe": "path"},
                            ("model", "prompt", "width", "height", "frames", "fps", "seed", "steps",
                             "timeout", "vae-mode", "verify")),
    "captions": Action("captions.ass", {"file": "path"}, ("max-words", "style")),
    "render": Action("preview.mp4", {"file": "path"}, ("captions", "start", "end", "fit", "mute", "text"),
                     ("captions",)),
    "compose": Action("artifact", {"preview": "path", "edit": "path", "vedit": "path", "timeline": "path",
                                   "render_report": "path", "duration": "number"}),
    "effect stabilize": Action("stabilized.mp4", {"file": "path"}, ("tracking",)),
    "mix": Action("preview.mp4", {"file": "path"}),
    "sound check": Action(None, SOUND_FILE, ("target", "true-peak")),
    "sound finish": Action("finished.wav", {"file": "path", "source": "path", "after.seconds": "number"},
                           ("target", "true-peak", "mode", "fade-in", "fade-out")),
    "sound beats": Action("beats.json", {**SOUND_FILE, "saved": "path", "beats.*": "number",
                                       "bar_starts.*": "number", "downbeats_detected.*": "number",
                                       "cut_plan.points.*": "number",
                                       "cut_plan.shots.*.at": "number", "cut_plan.shots.*.length": "number"},
                          ("every", "fps"), text_options=("every",)),
    "sound stems": Action("artifact", {"source": "path", "seconds": "number", **{
        f"stems.{name}.file": "path" for name in ("vocals", "drums", "bass", "other", "no_vocals")
    }}),
    "sound voice": Action("artifact", {**SOUND_FILE, "words_file": "path", "recipe": "path"},
                          ("text", "voice", "speed", "verify"), text_options=("text", "voice"), input_kind="script"),
    "sound music": Action("artifact", GENERATED_SOUND, (*GENERATION_OPTIONS, "backend", "bpm", "key"),
                          input_kind="none"),
    "sound sfx": Action("artifact", {**GENERATED_SOUND, "hit.time": "number", "hit.peak_time": "number",
                                    "mix_track.start": "number"},
                        (*GENERATION_OPTIONS, "at"), input_kind="none"),
    "sound foley": Action("artifact", {"file": "path", "mix": "path", "video": "path", "cues.*.file": "path",
                                       "cues.*.target": "number"},
                          ("cue", "ambience", "cue-seconds", "cue-gain", "ambience-gain", "seed")),
    "review": Action("artifact", {"primary": "path", "contact_sheet": "path", "report": "path",
                                   "sheet": "path", "agent_notes": "path"},
                     ("every", "max-cuts", "target-lufs", "quiet-margin")),
    "check": Action(None, {}),
}
ID = re.compile(r"[a-z][a-z0-9_-]{0,63}\Z")
INDEX = re.compile(r"(?:0|[1-9][0-9]{0,5})\Z")
TEXT_FLAGS = {"backend", "lang", "fit", "strategy", "style", "model", "prompt", "tracking",
              "mode", "negative", "key", "ambience", "vae-mode"}
DOCUMENTS = {"compose", "mix"}
PICTURE_FIELDS = {"clip cut": "preview", "compose": "preview", "generate clip": "video", "render": "file",
                  "mix": "file", "effect stabilize": "file", "sound foley": "file", "sound finish": "file"}
FILE_FIELDS = {"shots.*.source", "mix.tracks.*.source", "tracks.*.source", "video"}
TIME_FIELDS = {"shots.*.start", "shots.*.end"} | {
    f"{prefix}.{field}" for prefix in ("mix.tracks.*", "tracks.*") for field in ("at", "start", "end")
}


@dataclass(frozen=True)
class Ref:
    step: str
    field: str
    kind: str


@dataclass(frozen=True)
class Step:
    id: str
    command: str
    input: object
    options: dict
    dependencies: tuple[str, ...]
    document: Path | None = None


def reject(message):
    raise store.HitError("invalid_pipeline", message)


def local_path(value, base):
    if not isinstance(value, str) or not value or "\0" in value:
        reject("Each local media input must be a path to a file.")
    return str(media._file(base / Path(value).expanduser()))


def _pattern(parts):
    return ".".join("*" if INDEX.fullmatch(part) else part for part in parts)


def _ref(value, kind, parents):
    if not isinstance(value, dict) or not {"step", "field"} & value.keys():
        return None
    if set(value) != {"step", "field"} or not kind:
        reject("A step reference needs step and field, at a supported input or timestamp.")
    step, field = value["step"], value["field"]
    if not isinstance(step, str) or step not in parents:
        reject(f"Reference {step!r} must name an earlier step.")
    schema = ACTIONS[parents[step].command].fields
    if not isinstance(field, str) or schema.get(_pattern(field.split("."))) != kind or "*" in field:
        reject(f"Field {field!r} of {step!r} is unavailable as a {kind} reference.")
    if field.startswith("candidates.") and int(field.split(".")[1]) >= parents[step].options.get("limit", 5):
        reject(f"Field {field!r} exceeds the candidate limit of {step!r}.")
    return Ref(step, field, kind)


def _value(value, kind, parents, base):
    ref = _ref(value, kind, parents)
    if ref:
        return ref
    if kind == "path":
        return local_path(value, base)
    if media._number(value) is None:
        reject("Edit timestamps must be finite numbers.")
    return value


def _document(node, base, parents, field=()):
    address = _pattern(field)
    if isinstance(node, (int, float)) and not isinstance(node, bool) and media._number(node) is None:
        reject("Edit values must use finite numbers.")
    if address in FILE_FIELDS:
        return _value(node, "path", parents, base)
    if address in TIME_FIELDS:
        return _value(node, "number", parents, base)
    _ref(node, None, parents)
    if isinstance(node, dict):
        if address == "shots.*.parallax" and {"python", "model"} & node.keys():
            reject("Pipeline parallax uses the installed Hit model and interpreter.")
        return {key: _document(value, base, parents, (*field, key)) for key, value in node.items()}
    if isinstance(node, list):
        return [_document(value, base, parents, (*field, str(i))) for i, value in enumerate(node)]
    return node


def document_files(node, field=()):
    if isinstance(node, str) and _pattern(field) in FILE_FIELDS:
        yield Path(node)
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from document_files(value, (*field, key))
    elif isinstance(node, list):
        for i, value in enumerate(node):
            yield from document_files(value, (*field, str(i)))


def _options(raw, action, parents, base):
    if not isinstance(raw, dict) or set(raw) - set(action.options):
        reject(f"Supported options are {', '.join(action.options) or 'none'}. The pipeline chooses --out.")
    normalized = {}
    for key, value in raw.items():
        if key in action.path_options:
            value = _value(value, "path", parents, base)
        elif key in ("start", "end", "at", "handles"):
            value = _value(value, "number", parents, base)
        if isinstance(value, Ref):
            normalized[key] = value
            continue
        if key in ("text", "cue") and key not in action.text_options:
            if not isinstance(value, list) or not all(isinstance(item, str) and "\0" not in item for item in value):
                reject(f"{key} must be a list of strings.")
        elif key in ("mute", "verify"):
            if not isinstance(value, bool):
                reject(f"{key} must be a boolean.")
        elif key in TEXT_FLAGS or key in action.path_options or key in action.text_options:
            if not isinstance(value, str) or not value or "\0" in value:
                reject(f"{key} must be a valid string.")
        elif not isinstance(value, (int, float)) or media._number(value) is None:
            reject(f"{key} must be a finite number.")
        normalized[key] = value
    return normalized


def refs(value):
    if isinstance(value, Ref):
        yield value
    elif isinstance(value, (list, dict)):
        for item in value.values() if isinstance(value, dict) else value:
            yield from refs(item)


def resolve(value, results=None, *, deferred=False):
    if isinstance(value, Ref):
        if results is None:
            return "/__hit_pending__" if value.kind == "path" else 1
        if deferred and value.step not in results:
            return value
        cursor = results[value.step]
        try:
            for part in value.field.split("."):
                cursor = cursor[int(part)] if isinstance(cursor, list) else cursor[part]
        except (KeyError, TypeError, IndexError):
            reject(f"Step {value.step!r} has no value at {value.field!r}. Inspect that step's result for available values.")
        if value.kind == "path":
            return local_path(cursor, Path("/"))
        if media._number(cursor) is None:
            reject(f"Step {value.step!r} did not return a timestamp for {value.field!r}.")
        return cursor
    if isinstance(value, dict):
        return {key: resolve(item, results, deferred=deferred) for key, item in value.items()}
    if isinstance(value, list):
        return [resolve(item, results, deferred=deferred) for item in value]
    return value


def validate_compose(value, relative):
    from .studio_compose import selection

    selection(value, relative, force=True, deferred=lambda candidate: isinstance(candidate, Ref))


def argv(command, source, options, output):
    args = command.split()
    for key, value in sorted(options.items()):
        if isinstance(value, bool):
            if value:
                args.append(f"--{key}")
        elif isinstance(value, list):
            args.extend(f"--{key}={item}" for item in value)
        else:
            args.append(f"--{key}={value}")
    if output is not None:
        args.append(f"--out={output}")
    if source is None:
        return args
    if ACTIONS[command].input_kind == "script":
        return [*args, f"--text-file={source}"]
    return [*args, "--", str(source)]


def _validate_flags(step, parser):
    out = ACTIONS[step.command].output
    source = "/__hit_recipe__.json" if step.command in DOCUMENTS else resolve(step.input)
    diagnostic = io.StringIO()
    with contextlib.redirect_stderr(diagnostic):
        try:
            args = parser.parse_args(argv(step.command, source, resolve(step.options), out))
        except SystemExit:
            reject(diagnostic.getvalue().strip().split("\n")[-1])
    if step.command == "clip cut":
        from .ext_clips import validate_cut_range

        start, end, handles = (
            None if isinstance(step.options.get(key), Ref) else getattr(args, key)
            for key in ("start", "end", "handles")
        )
        validate_cut_range(start, end, handles)
    if step.command == "generate clip":
        from .ext_generate import _validate

        _validate(args)
        step.options["seed"] = args.seed
    if step.command == "review":
        from .ext_review import validate_options

        validate_options(args.every, args.max_cuts, args.target_lufs, args.quiet_margin)
    if step.command == "clip candidate":
        from .clip_candidate import validate_request

        start, end = (step.options.get(key) for key in ("start", "end"))
        if start is None or end is None:
            reject("A candidate review needs options.start and options.end.")
        # Use a possible compatible window when an upstream timestamp is unresolved.
        if isinstance(start, Ref):
            start = 0 if isinstance(end, Ref) else max(0, end - 1)
        if isinstance(end, Ref):
            end = start + 1
        validate_request(args.query, start, end)
    if step.command.startswith("sound "):
        from . import pipeline_sound

        step.options.update(pipeline_sound.validate(args, pending_script=isinstance(step.input, Ref)))


def load(path):
    from .cli import build_parser

    path = media._file(path)
    body = media._json(path)
    items = body.get("steps")
    if type(body.get("version")) is not int or body["version"] != 1 or set(body) - {"version", "name", "steps", "final"}:
        reject("Use a version 1 pipeline recipe with steps and optional name and final fields.")
    if not isinstance(items, list) or not items:
        reject("Add at least one named step.")
    parser, steps = build_parser(), {}
    for raw in items:
        if not isinstance(raw, dict) or set(raw) - {"id", "command", "input", "options"}:
            reject("Each step needs id and command. Use input and options where the action accepts them.")
        identifier, command = raw.get("id"), raw.get("command")
        if not isinstance(identifier, str) or not ID.fullmatch(identifier) or identifier in steps:
            reject("Step IDs must be unique and use lowercase letters, numbers, hyphens or underscores.")
        if not isinstance(command, str) or command not in ACTIONS:
            reject(f"Step {identifier!r} needs an allowed local Hit command.")
        raw_input, document = raw.get("input"), None
        try:
            action = ACTIONS[command]
            options = _options(raw.get("options", {}), action, steps, path.parent)
            if command in DOCUMENTS:
                parent = path.parent
                if isinstance(raw_input, str):
                    document = Path(local_path(raw_input, parent))
                    parent, raw_input = document.parent, media._json(document)
                if not isinstance(raw_input, dict):
                    reject("Use an inline edit object or a local edit JSON file.")
                value = _document(raw_input, parent, steps)
                if command == "compose":
                    validate_compose(value, parent)
                elif not isinstance(value.get("video"), (str, Ref)) or not isinstance(value.get("tracks"), list):
                    reject("Mix needs a video and a tracks list.")
            elif action.input_kind == "none":
                if raw_input is not None:
                    reject("This action uses options.prompt and has no input file.")
                value = None
            elif action.input_kind == "script" and raw_input is None:
                value = None
            else:
                value = _value(raw_input, "path", steps, path.parent)
            dependencies = tuple(sorted({ref.step for ref in refs([value, options])}))
            step = Step(identifier, command, value, options, dependencies, document)
            _validate_flags(step, parser)
        except store.HitError as exc:
            raise store.HitError(exc.code, f"Step {identifier!r}: {exc.message}") from None
        steps[identifier] = step
    final = body.get("final")
    if "final" in body and (not isinstance(final, str) or final not in steps or steps[final].command not in PICTURE_FIELDS):
        reject("Final must name a picture-producing step in this recipe.")
    return path, tuple(steps.values()), final
