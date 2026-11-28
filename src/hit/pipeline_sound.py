"""Validate local sound stages and fingerprint their installed backends."""
from __future__ import annotations

import re
from pathlib import Path

from . import ext_sound as sound, store


def _range(option, value, low, high=None):
    if value is not None and (value < low or (high is not None and value > high)):
        allowed = f"{low:g} to {high:g}" if high is not None else f"{low:g} or greater"
        raise store.HitError("invalid_pipeline", f"{option} is {value:g}. Use {allowed}.")


def _text(option, value, limit):
    if not value.strip() or len(value) > limit:
        raise store.HitError("invalid_pipeline", f"{option} must contain 1 to {limit} characters.")


def validate(args, *, pending_script=False):
    action = args.action
    if action == "finish":
        _range("target", args.target, -40, -5)
        _range("true-peak", args.true_peak, -12, 0)
        _range("fade-in", args.fade_in, 0)
        _range("fade-out", args.fade_out, 0)
    elif action == "beats":
        _range("fps", args.fps, 1, 120)
    elif action == "voice":
        if (args.text is None) == (args.text_file is None):
            raise store.HitError("invalid_pipeline", "Use input for a script file or options.text for inline speech.")
        if not re.fullmatch(r"[ab][fm]_[a-z0-9_]+", args.voice):
            raise store.HitError("invalid_pipeline", f"Voice {args.voice!r} needs a stock Kokoro voice name, such as af_heart.")
        _range("speed", args.speed, 0.5, 2)
        if not pending_script:
            try:
                if args.text_file is None:
                    script = args.text
                else:
                    script = args.text_file.read_text(encoding="utf-8")
            except (OSError, UnicodeError) as exc:
                raise store.HitError("invalid_pipeline", f"Use a readable UTF-8 voice script: {exc}") from None
            _text("Voice text", script.strip(), 5000)
    elif action in ("music", "sfx"):
        _text("prompt", args.prompt, 1000)
        _range("seconds", args.seconds, *((5, 120) if action == "music" else (0.5, 30)))
        _range("steps", args.steps, 1, 100)
        _range("seed", args.seed, 0, 2**31 - 1)
        if action == "music":
            _range("bpm", args.bpm, 40, 220)
            return {"seed": args.seed, "steps": args.steps, "seconds": args.seconds, "backend": args.backend}
        _range("at", args.at, 0)
        return {"seed": args.seed, "steps": args.steps, "seconds": args.seconds}
    elif action == "foley":
        if not (args.cue or args.ambience):
            raise store.HitError("invalid_pipeline", "Give at least one cue or an ambience prompt.")
        if len(args.cue) > 8:
            raise store.HitError("invalid_pipeline", "Use at most 8 Foley cues.")
        for cue in args.cue:
            _, prompt = sound._cue(cue)
            _text("Cue prompt", prompt, 1000)
        if args.ambience is not None:
            _text("Ambience prompt", args.ambience, 1000)
        _range("cue-seconds", args.cue_seconds, 0.5, 30)
        _range("cue-gain", args.cue_gain, -96, 24)
        _range("ambience-gain", args.ambience_gain, -96, 24)
        offset = 100 if args.ambience else len(args.cue) - 1
        _range("seed", args.seed, 0, 2**31 - 1 - offset)
        return {"seed": args.seed}
    return {}


def _asset(path):
    try:
        stat = path.stat()
    except FileNotFoundError:
        return {"path": str(path), "present": False}
    return {"path": str(path.resolve()), "bytes": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            "ctime_ns": stat.st_ctime_ns}


def _weights(root, files):
    return [{**_asset(root / name), "expected_sha256": pin} for name, _, pin, _ in files]


def dependencies(command, options, digest):
    action = command.split()[1]
    if action in ("check", "finish"):
        return {}
    if action == "music" and options["backend"] == "ace":
        home = sound._ace_home()
        return {"backend": "ace", "revision": sound.ACE_COMMIT,
                "runtime": _asset(home / "acestep.cpp/build/ace-synth"),
                "weights": _weights(home / "models", sound.FILES["ace"])}
    home = sound._home()
    lock = home / "envs/core/.hit-requirements"
    core = {"python": _asset(sound._python()), "requirements_sha256": digest(sound.REQUIREMENTS),
            "installed_requirements": lock.read_text() if lock.is_file() else None}
    if action in ("beats", "stems"):
        return {"backend": action, "core": core, "weights": _weights(home, sound.FILES[action])}
    if action == "voice":
        model = sound.KOKORO
        root = home / "hf/hub" / ("models--" + model["repo"].replace("/", "--")) / "snapshots" / model["revision"]
        weights = sorted(path for path in root.glob("*") if path.is_file())
        weights.append(root / "voices" / f'{options.get("voice", "af_heart")}.safetensors')
        return {"backend": model["repo"], "revision": model["revision"], "core": core,
                "assets": [_asset(path) for path in weights]}
    runtime = sound._sa3_runtime()
    assets = sound.FILES["generate"]
    weights = [*assets[:2], assets[3 if action == "music" else 2]]
    return {"backend": "sa3", "revision": sound.SA3_COMMIT, "core": core,
            "runtime": _asset(runtime / "scripts/sa3_mlx.py"), "weights": _weights(home, weights),
            "runtime_weights": [_asset(runtime / "models/mlx" / Path(name).name) for name, *_ in weights]}
