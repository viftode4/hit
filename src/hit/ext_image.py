"""Run the workspace's offline Qwen Image Edit backend and save a repeatable edit bundle."""
from __future__ import annotations

import hashlib
import json
import math
import os
import subprocess
import sys
import tempfile
from pathlib import Path

from . import ext_clips, ext_media as media, store
from . import media_lock, media_provenance, studio_qwen

COMMANDS = {
    "image edit": "Prompt-edit one to three local pictures with Qwen Image Edit",
    "image setup": "Prepare and verify the pinned local Qwen Image Edit runtime",
    "image status": "Check local Qwen Image Edit paths without loading the model",
}


def register(sub, common, account):
    group = sub.add_parser("image", help="Local image production")
    actions = group.add_subparsers(dest="action", required=True)
    edit = actions.add_parser("edit", parents=[common], help=COMMANDS["image edit"],
                              epilog="Set HIT_MEDIA_LOCK_TIMEOUT to change the heavy inference queue wait (7200 seconds).")
    edit.add_argument("--ref", type=Path, action="append", required=True, help="reference image, repeated for 1–3 inputs")
    edit.add_argument("--prompt", required=True)
    edit.add_argument("--out", type=Path, required=True, help="new folder for the edited image and recipe")
    edit.add_argument("--width", type=int, help="canvas width in pixels, default follows the first reference")
    edit.add_argument("--height", type=int, help="canvas height in pixels, default follows the first reference")
    edit.add_argument("--seed", type=int)
    edit.add_argument("--steps", type=int)
    edit.add_argument("--full", action="store_true", help="use the slower full-quality Qwen workflow")
    setup = actions.add_parser("setup", parents=[common], help=COMMANDS["image setup"])
    setup.add_argument("--offline", action="store_true", help="use existing files and local package caches only")
    actions.add_parser("status", parents=[common], help=COMMANDS["image status"])


def _reference_size(path, runtime):
    # Read the orientation exactly as ComfyUI's Pillow loader does, without decoding pixels.
    script = """import json, sys
from PIL import Image
with Image.open(sys.argv[1]) as im:
    orientation = im.getexif().get(274)
    print(json.dumps(im.size[::-1] if orientation in (5, 6, 7, 8) else im.size))
"""
    command = [str(studio_qwen._python(Path(runtime))), "-I", "-c", script, str(path)]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=10, check=True)
        width, height = json.loads(result.stdout)
        if min(width, height) > 0:
            return width, height
    except (OSError, subprocess.SubprocessError, ValueError, TypeError):
        pass
    raise store.HitError("invalid_media", f"Qwen could not read the first reference image: {path.name}")


def _canvas(width, height, reference, runtime):
    if width is not None and height is not None:
        return width, height, False
    source_width, source_height = _reference_size(reference, runtime)
    if width is not None:
        scale = width / source_width
    elif height is not None:
        scale = height / source_height
    else:
        scale = min(1, 1216 / max(source_width, source_height),
                    math.sqrt((832 * 1216) / (source_width * source_height)))
    width = width if width is not None else max(16, round(source_width * scale / 16) * 16)
    height = height if height is not None else max(16, round(source_height * scale / 16) * 16)
    return width, height, True


def image_edit(args):
    refs = [media._file(path) for path in args.ref]
    prompt = args.prompt.strip()
    if not 1 <= len(refs) <= 3 or not prompt:
        raise store.HitError("invalid_payload", "provide one to three reference files and a nonempty prompt")
    if any(value is not None and (value <= 0 or value % 16) for value in (args.width, args.height)):
        raise store.HitError("invalid_payload", "width and height must be positive multiples of 16")
    steps = args.steps if args.steps is not None else 20 if args.full else 4
    if steps <= 0 or args.seed is not None and not 0 <= args.seed < 2**64:
        raise store.HitError("invalid_payload", "steps must be positive and seed must be an unsigned 64-bit integer")
    installed = studio_qwen.status()
    if not installed["ready"]:
        raise store.HitError("missing_runtime", f"Run {studio_qwen.SETUP_COMMAND} before editing with Qwen.")
    width, height, fit_reference = _canvas(args.width, args.height, refs[0], installed["runtime"])
    env = dict(os.environ)
    env["HIT_QWEN_COMFY"] = installed["runtime"]
    if installed["model_config"]:
        env["HIT_QWEN_MODEL_CONFIG"] = installed["model_config"]
    else:
        env.pop("HIT_QWEN_MODEL_CONFIG", None)
    out = ext_clips._new_directory(args.out)
    with tempfile.TemporaryDirectory(prefix=".hit-image-", dir=out.parent) as temp:
        staging = Path(temp) / "edit"
        staging.mkdir()
        output = staging / "edited.png"
        command = [sys.executable, str(studio_qwen.CLIENT), "--prompt", prompt, "--out", str(output),
                   "--width", str(width), "--height", str(height), "--steps", str(steps)]
        if fit_reference:
            command.append("--fit-reference")
        for path in refs:
            command += ["--ref", str(path)]
        if args.full:
            command += ["--full"]
        if args.seed is not None:
            command += ["--seed", str(args.seed)]
        with media_lock.hold("Qwen image edit") as lease:
            execution = subprocess.run(command, capture_output=True, text=True, **lease.child_kwargs(env))
        backend_report = json.loads(execution.stdout)
        if execution.returncode or not backend_report.get("ok"):
            detail = backend_report.get("error", "execution failed")
            raise store.HitError("tool_error", f"Local Qwen: {detail}")
        video, _ = media._streams(media._probe(output))
        if video.get("codec_name") != "png" or (video.get("width"), video.get("height")) != (width, height):
            raise store.HitError("invalid_media", "the backend did not return a PNG at the requested size")
        with output.open("rb") as stream:
            image_hash = hashlib.file_digest(stream, "sha256").hexdigest()
        media_provenance.write(output, image_hash)
        recipe = {"image_sha256": image_hash, "model": "Qwen Image Edit 2511", "references": list(map(str, refs)),
                  "prompt": prompt, "seed": backend_report["seed"], "steps": steps,
                  "width": width, "height": height, "fit_reference": fit_reference, "full": args.full,
                  "seconds": backend_report["seconds"], "ai_generated": True}
        media._write(staging / "edit.json", json.dumps(recipe, indent=2, ensure_ascii=False) + "\n")
        ext_clips._save_directory(staging, out)
    return {**recipe, "image": str(out / "edited.png"), "recipe": str(out / "edit.json"),
            "ai_provenance": str(media_provenance.sidecar(out / "edited.png"))}


def run(args):
    if args.command != "image":
        return None
    try:
        if args.action == "status":
            return "image status", studio_qwen.status(), _human_status
        if args.action == "setup":
            return "image setup", studio_qwen.setup(offline=args.offline), _human_status
        return "image edit", image_edit(args), media.human
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
    except (ValueError, KeyError, AttributeError):
        raise store.HitError("tool_error", "Qwen returned an invalid result.") from None
    except RuntimeError as exc:
        raise store.HitError("setup_failed", str(exc)) from None


def _human_status(data):
    if data["ready"]:
        return f"{data['model']} at {data['runtime']}\nModels: {data['model_root']}"
    return f"{data['model']} needs setup. Run {data['setup_command']}."
