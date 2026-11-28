"""Generate a short clip from a local reference still with an Apple Silicon backend."""

from __future__ import annotations

import json
import math
import os
import platform
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from . import ext_clips, ext_media as media, local_video_assets as assets, media_lock, store


COMMANDS = {
    "generate status": "Inspect local image-to-video model and runtime availability",
    "generate setup": "Install one pinned local image-to-video backend and its model assets",
    "generate clip": "Generate an AI video from a still image and motion prompt on Apple Silicon",
}
WAN_RUNTIME_COMMIT = "52491bd9f1fc15281791723bdff13baab7fd6819"
WAN_RUNTIME_ARCHIVE = "sd-master-52491bd-bin-Darwin-macOS-26.7.2-arm64.zip"
WAN_RUNTIME_SHA256 = "083968d8cd095c221041ad5fce7a940b0fddf3e9ddb785bbecf67dabe28c2fec"
WAN_RUNTIME_URL = (
    "https://github.com/leejet/stable-diffusion.cpp/releases/download/master-1133-52491bd/"
    + WAN_RUNTIME_ARCHIVE
)
LTX_RUNTIME_COMMIT = "b82b97e3d000e01361f8cfcb745244b15b89a521"
LTX_RUNTIME_TAG = "v0.18.0"
MODELS = {
    "wan": {"name": "Wan 2.2 TI2V-5B Q4", "runtime_name": "stable-diffusion.cpp Metal",
            "license": "Apache-2.0", "dimension_step": 32, "frame_step": 4, "default_steps": 24},
    "ltx": {"name": "LTX 2.3 Distilled 1.1 Q4", "runtime_name": "LTX 2 MLX",
            "license": "LTX Community License and Gemma Terms", "dimension_step": 64, "frame_step": 8},
}
OFFLINE = {
    "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
    "HF_HUB_DISABLE_IMPLICIT_TOKEN": "1",
}
DEFAULT_INFERENCE_TIMEOUT = 7200
PROGRESS_INTERVAL = 30
WAN_VAE_MODES = ("auto", "tiled", "cpu")
FAILURE_LOG_DIR = "HIT_GENERATE_FAILURE_LOG_DIR"
_WAN_DENOISE_STEP = re.compile(rb"\|[=> ]+\|\s*(\d+/\d+) -")
_LTX_DENOISE_STEP = re.compile(rb"Denoising[^\r\n]*?\|\s*(\d+/\d+)\s*\[")
_LOG_LINE_END = re.compile(rb"[\r\n]|\x1b\[K")


def register(sub, common, account):
    options = sub.add_parser("generate", help="Local image-to-video generation").add_subparsers(
        dest="action", required=True,
    )
    status = options.add_parser("status", parents=[common], help=COMMANDS["generate status"])
    status.add_argument("--verify", action="store_true", help="Hash all installed model files")
    setup = options.add_parser("setup", parents=[common], help=COMMANDS["generate setup"])
    setup.add_argument("--model", choices=tuple(MODELS), required=True)
    setup.add_argument("--workers", type=int, choices=range(1, 41), default=assets.TRANSFER_WORKERS, metavar="1–40")
    setup.add_argument("--hf-endpoint", help="Optional HTTPS Hugging Face mirror for public weights")
    clip = options.add_parser("clip", parents=[common], help=COMMANDS["generate clip"],
                              epilog="Set HIT_MEDIA_LOCK_TIMEOUT to change the heavy inference queue wait (7200 seconds).")
    clip.add_argument("image", type=Path)
    clip.add_argument("--model", choices=tuple(MODELS), default="ltx",
                      help="Local image-to-video model (default: LTX). On the 384-square Paris test, LTX took 74 s and Wan took 21 min 28 s.")
    clip.add_argument("--prompt", required=True, help="Describe what moves and what stays still")
    clip.add_argument("--out", type=Path, required=True, help="New folder for the clip and recipe")
    clip.add_argument("--width", type=int, help="Width in pixels (LTX 384, Wan 512)")
    clip.add_argument("--height", type=int, help="Height in pixels (LTX 384, Wan 512)")
    clip.add_argument("--frames", type=int, help="Frame count (LTX 25, Wan 49)")
    clip.add_argument("--fps", type=int, help="Playback frame rate (LTX 12, Wan 24)")
    clip.add_argument("--seed", type=int, default=146)
    clip.add_argument("--steps", type=int, help="Wan sampling steps")
    clip.add_argument("--timeout", type=float, default=DEFAULT_INFERENCE_TIMEOUT,
                      help="Native inference deadline in seconds after lock acquisition (default: %(default)s)")
    clip.add_argument("--vae-mode", choices=WAN_VAE_MODES, default="auto",
                      help="Wan VAE execution mode (default: auto). Tiled limits memory; CPU is a slow fallback")
    clip.add_argument("--verify", action="store_true", help="Hash all model assets before generating")
    for action in (status, setup, clip):
        action.add_argument("--cache", type=Path, default=None, help="Model and runtime cache directory")


def _supported() -> bool:
    return platform.system() == "Darwin" and platform.machine() == "arm64"


def _cache(args) -> Path:
    return (args.cache or store.home() / "vendor" / "local-video").expanduser().resolve()


def _ltx_checkout_commit(path: Path) -> str:
    if not (path / ".git").exists():
        return ""
    result = subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True, text=True)
    return result.stdout.strip() if result.returncode == 0 else ""


def _runtime(cache: Path, model: str) -> Path:
    if model == "wan":
        return cache / "runtimes" / "sd-cpp-52491bd" / "sd-cli"
    name = "ltx-2-mlx-" + LTX_RUNTIME_TAG
    installed = cache / "runtimes" / name
    existing = cache.parent / name
    legacy_runtime = existing / ".venv/bin/ltx-2-mlx"
    root = existing if os.access(legacy_runtime, os.X_OK) and _ltx_checkout_commit(existing) == LTX_RUNTIME_COMMIT else installed
    return root / ".venv/bin/ltx-2-mlx"


def _runtime_ready(executable: Path, model: str) -> bool:
    if not os.access(executable, os.X_OK):
        return False
    return model == "wan" or _ltx_checkout_commit(executable.parents[2]) == LTX_RUNTIME_COMMIT


def _missing(cache: Path, model: str, verify: bool) -> list[str]:
    missing = []
    for spec in assets.model_files(model):
        path = cache / spec.path
        if not path.is_file() or path.stat().st_size != spec.bytes or (verify and not assets.verified(path, spec)):
            missing.append(spec.path)
    return missing


def _status(cache: Path, verify: bool) -> dict:
    supported = _supported()
    models = []
    for key, model in MODELS.items():
        missing = _missing(cache, key, verify)
        executable = _runtime(cache, key)
        runtime_present = _runtime_ready(executable, key)
        models.append({
            **model, "key": key, "weight_bytes": sum(spec.bytes for spec in assets.model_files(key)),
            "missing_files": missing, "runtime": str(executable), "runtime_present": runtime_present,
            "ready": supported and not missing and runtime_present,
        })
    return {"cache": str(cache), "apple_silicon": supported, "file_verification": "sha256" if verify else "size", "models": models}


def _install_runtime(cache: Path, model: str) -> None:
    runtime = _runtime(cache, model)
    if _runtime_ready(runtime, model):
        return
    runtime_dir = cache / "runtimes"
    runtime_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".runtime-", dir=runtime_dir) as stage:
        staging = Path(stage)
        if model == "wan":
            archive = staging / WAN_RUNTIME_ARCHIVE
            media._run(["curl", "--fail", "--location", "--silent", "--show-error", "--retry", "2",
                        "--max-time", "240", "--output", str(archive), WAN_RUNTIME_URL])
            if assets.sha256(archive) != WAN_RUNTIME_SHA256:
                raise store.HitError("bad_checksum", "Wan Metal runtime archive did not match the pinned checksum")
            destination = staging / "wan"
            with zipfile.ZipFile(archive) as package:
                package.extractall(destination)
                for entry in package.infolist():
                    if (entry.external_attr >> 16) & 0o111:
                        (destination / entry.filename).chmod(0o755)
            ext_clips._save_directory(destination, runtime.parent)
        else:
            destination = runtime.parents[2]
            checkout = destination
            if not destination.exists():
                checkout = staging / "ltx"
                media._run(["git", "clone", "--quiet", "--depth", "1", "--branch", LTX_RUNTIME_TAG,
                            "https://github.com/dgrauet/ltx-2-mlx.git", str(checkout)])
            if _ltx_checkout_commit(checkout) != LTX_RUNTIME_COMMIT:
                raise store.HitError("bad_checksum", f"LTX runtime checkout at {checkout} did not match the pinned release")
            if checkout != destination:
                # uv console scripts include the environment's absolute path.
                ext_clips._save_directory(checkout, destination)
            media._run(["uv", "sync", "--frozen", "--no-dev", "--no-default-groups",
                        "--default-index", "https://pypi.org/simple"], cwd=destination)
    if not _runtime_ready(_runtime(cache, model), model):
        raise store.HitError("missing_tool", f"Runtime executable was not installed for {model}")


def _validate(args) -> str:
    config = MODELS[args.model]
    side, frames, fps = (384, 25, 12) if args.model == "ltx" else (512, 49, 24)
    for key, default in (("width", side), ("height", side), ("frames", frames), ("fps", fps)):
        if getattr(args, key) is None:
            setattr(args, key, default)
    dimension_step = config["dimension_step"]
    if min(args.width, args.height) <= 0 or args.width % dimension_step or args.height % dimension_step:
        raise store.HitError("invalid_payload", f"Width and height must be positive multiples of {dimension_step}")
    if args.frames <= 1 or (args.frames - 1) % config["frame_step"]:
        raise store.HitError("invalid_payload", f"Frame count must be {config['frame_step']}n+1 with n ≥ 1")
    if args.fps <= 0 or not 0 <= args.seed < 2**32:
        raise store.HitError("invalid_payload", "FPS must be positive and seed must fit an unsigned 32-bit integer")
    if args.steps is not None and (args.model != "wan" or args.steps <= 0):
        raise store.HitError("invalid_payload", "Only Wan accepts a custom positive sampling step count")
    if not math.isfinite(args.timeout) or args.timeout <= 0:
        raise store.HitError("invalid_payload", "Generation timeout must be a finite positive number of seconds")
    if args.model != "wan" and args.vae_mode != "auto":
        raise store.HitError("invalid_payload", "Only Wan accepts a non-auto --vae-mode")
    prompt = args.prompt.strip()
    if not prompt:
        raise store.HitError("invalid_payload", "A nonempty motion prompt is required")
    return prompt


def _generate_args(args, cache: Path, source: Path, staging: Path, prompt: str) -> tuple[list[str], list[str], str]:
    runtime = str(_runtime(cache, args.model))
    if args.model == "wan":
        model = cache / "wan-2.2-5b-q4"
        steps = args.steps or MODELS["wan"]["default_steps"]
        backend = "diffusion=MTL0,te=MTL0,vae=cpu" if args.vae_mode == "cpu" else "MTL0"
        tiling = (["--temporal-tiling", "--vae-tiling", "--vae-tile-size", "256x256",
                   "--extra-tiling-args", "temporal_tile_frames=4,temporal_decode_frames=1"]
                  if args.vae_mode == "tiled" else [])
        return [runtime, "-M", "vid_gen", "--backend", backend, "--diffusion-model",
                str(model / "Wan2.2-TI2V-5B-Q4_K_S.gguf"), "--vae", str(model / "wan2.2_vae.safetensors"),
                "--t5xxl", str(model / "text/umt5-xxl-encoder-Q4_K_M.gguf"), "--init-img", str(source),
                "--width", str(args.width), "--height", str(args.height), "--video-frames", str(args.frames),
                "--fps", str(args.fps), "--seed", str(args.seed), "--steps", str(steps), "--cfg-scale", "5.0",
                "--flow-shift", "3.0", "--sampling-method", "euler", "--flash-attn", "on",
                *tiling, "--prompt", prompt, "--output-begin-idx", "0", "--output", str(staging / "frames/%05d.png"),
                ], ["-framerate", str(args.fps), "-start_number", "0", "-i", str(staging / "frames/%05d.png"),
                    "-c:v", "libx264", "-crf", "17", "-pix_fmt", "yuv420p"], WAN_RUNTIME_COMMIT
    return [runtime, "generate", "--distilled", "--no-audio", "--model", str(cache / "ltx-2.3-q4"),
            "--gemma", str(cache / "gemma-3-12b-qat-q3"), "--width", str(args.width), "--height", str(args.height),
            "--frames", str(args.frames), "--frame-rate", str(args.fps), "--seed", str(args.seed),
            "--image", str(source), "0", "1.0", "--prompt", prompt, "--output", str(staging / "native.mp4"),
            ], ["-i", str(staging / "native.mp4"), "-c:v", "copy"], LTX_RUNTIME_COMMIT


class _Progress:
    def __init__(self, model, started):
        self.model = model
        self.started = self.stage_started = self.last_notice = started
        self.stage = "loading and conditioning"
        self.last_step = b""
        self.pending = b""
        self.pattern = _WAN_DENOISE_STEP if model == "wan" else _LTX_DENOISE_STEP

    def notice(self, detail=""):
        now = self.last_notice = time.monotonic()
        print(f"hit generate {self.model}: {self.stage}{detail} "
              f"({now - self.stage_started:.0f}s in stage, {now - self.started:.0f}s elapsed)",
              file=sys.stderr, flush=True)

    def change(self, stage):
        if self.stage != stage:
            self.stage = stage
            self.stage_started = time.monotonic()
            self.last_step = b""
            self.notice()

    def read(self, reader):
        chunk = reader.read(65536)
        if not chunk:
            return
        records = _LOG_LINE_END.split(self.pending + chunk)
        self.pending = records[-1][-4096:]
        for line in records:
            if b"sampling started:" in line:
                self.change("denoising")
            if (b"sampling completed, taking" in line
                    or line.startswith(b"[Decoding video") and b"] ..." in line):
                self.change("VAE decode")
            if (b"computing vae decode graph completed" in line or b"save result image" in line
                    or line.startswith(b"[Decoding video") and b"] done in" in line):
                self.change("writing native frames")
            if self.model == "wan" and self.stage != "denoising":
                continue
            if (step := self.pattern.search(line)) and step[1] != self.last_step:
                self.change("denoising")
                self.last_step = step[1]
                self.notice(f" step {step[1].decode()}")


def _stop_backend(process):
    # Session ownership isolates the backend and its delegates from the caller.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        # A stuck child still holds its inherited lease until the OS reaps it.
        pass


def _run_backend(command, log, env, lease, model, timeout):
    started = time.monotonic()
    progress = _Progress(model, started)
    terminating = False

    def cancel(_signum, _frame):
        nonlocal terminating
        terminating = True

    main_thread = threading.current_thread() is threading.main_thread()
    previous = signal.signal(signal.SIGTERM, cancel) if main_thread else None
    try:
        with log.open("wb") as writer, log.open("rb") as reader:
            progress.notice()
            process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=writer, stderr=subprocess.STDOUT,
                                       start_new_session=True, **lease.child_kwargs(env))
            try:
                while True:
                    progress.read(reader)
                    elapsed = time.monotonic() - started
                    if terminating:
                        raise KeyboardInterrupt
                    if (code := process.poll()) is not None:
                        if code:
                            raise store.HitError("tool_error", f"{MODELS[model]['name']} exited with status {code} "
                                                 f"during {progress.stage}.", details={"stage": progress.stage, "exit_status": code})
                        return elapsed
                    if elapsed >= timeout:
                        hint = ("For a smaller Wan test, use --width 384 --height 384 --frames 13 --vae-mode tiled."
                                if model == "wan" else "For a smaller LTX test, use --width 384 --height 384 --frames 9.")
                        raise store.HitError("generation_timeout", f"{MODELS[model]['name']} reached the {timeout:g}s "
                                             f"native deadline during {progress.stage}. {hint} Increase --timeout for longer runs.",
                                             details={"stage": progress.stage, "timeout_seconds": timeout,
                                                      "elapsed_seconds": round(elapsed, 3)})
                    if time.monotonic() - progress.last_notice >= PROGRESS_INTERVAL:
                        progress.notice()
                    time.sleep(min(0.25, timeout - elapsed))
            except BaseException:
                _stop_backend(process)
                raise
    except KeyboardInterrupt:
        raise store.HitError("generation_interrupted", f"{MODELS[model]['name']} was interrupted during {progress.stage}.",
                             details={"stage": progress.stage}) from None
    finally:
        if main_thread:
            signal.signal(signal.SIGTERM, previous)


def _retain_failure_log(log, out, error):
    if not log.exists():
        return error
    destination = Path(os.environ.get(FAILURE_LOG_DIR, out.parent))
    with log.open("rb") as stream:
        stream.seek(max(0, log.stat().st_size - 4200))
        tail = stream.read().decode(errors="replace")
    # A named sibling preserves diagnostics without reserving the requested output.
    with tempfile.NamedTemporaryFile(dir=destination, prefix=out.name[:48] + ".backend-", suffix=".log", delete=False) as stream:
        saved = Path(stream.name)
    try:
        log.chmod(0o600)
        os.replace(log, saved)
    except OSError:
        saved.unlink(missing_ok=True)
        raise
    return store.HitError(error.code, f"{error.message} Backend log at {saved}",
                          details={**(error.details or {}), "backend_log": str(saved), "backend_tail": tail})


def _render(args, cache: Path) -> dict:
    prompt = _validate(args)
    source = media._file(args.image)
    runtime = _runtime(cache, args.model)
    missing = _missing(cache, args.model, args.verify)
    if missing or not _runtime_ready(runtime, args.model):
        reason = f"Missing or invalid model files beginning with {missing[0]}" if missing else f"Runtime missing at {runtime}"
        raise store.HitError("missing_tool", f"{reason}. Run hit generate setup --model {args.model}.")
    out = ext_clips._new_directory(args.out)
    ffmpeg = media._tool("ffmpeg")
    fit = f"scale={args.width}:{args.height}:force_original_aspect_ratio=increase:flags=lanczos,crop={args.width}:{args.height},setsar=1"
    started = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".hit-generation-", dir=out.parent) as directory:
        staging = Path(directory) / "generation"
        staging.mkdir()
        (staging / "frames").mkdir()
        plate = staging / "source.png"
        media._run([ffmpeg, "-hide_banner", "-v", "error", "-i", str(source), "-vf", fit,
                    "-frames:v", "1", str(plate)])
        command, transcode, runtime_commit = _generate_args(args, cache, plate, staging, prompt)
        log = staging / "backend.log"
        env = {**os.environ, **OFFLINE, "PYTHONUNBUFFERED": "1",
               "PATH": str(Path(ffmpeg).parent) + os.pathsep + os.environ.get("PATH", "")}
        try:
            with media_lock.hold(f"{args.model} video generation") as lease:
                inference_seconds = _run_backend(command, log, env, lease, args.model, args.timeout)
        except store.HitError as error:
            raise _retain_failure_log(log, out, error) from None
        specs = assets.model_files(args.model)
        recipe = {
            "ai_generated": True, "model": MODELS[args.model]["name"], "backend": args.model,
            "model_manifest_sha256": assets.sha256(assets.MANIFEST), "runtime_commit": runtime_commit,
            "model_weight_bytes": sum(spec.bytes for spec in specs), "model_license": MODELS[args.model]["license"],
            "source": str(source), "source_sha256": assets.sha256(source), "conditioning": fit,
            "width": args.width, "height": args.height, "frames": args.frames, "fps": args.fps,
            "prompt": prompt, "seed": args.seed, "steps": args.steps or MODELS[args.model].get("default_steps"),
            "inference_seconds": round(inference_seconds, 3), "timeout_seconds": args.timeout,
        }
        if args.model == "wan":
            recipe["vae_mode"] = args.vae_mode
        output = staging / "clip.mp4"
        provenance = json.dumps({key: recipe[key] for key in ("ai_generated", "model", "runtime_commit")})
        media._run([ffmpeg, "-hide_banner", "-v", "error", *transcode, "-map", "0:v:0", "-an", "-map_metadata", "-1",
                    "-metadata", "title=AI-generated video",
                    "-metadata", "comment=" + provenance, "-movflags", "+faststart", str(output)])
        media._run([ffmpeg, "-v", "error", "-xerror", "-i", str(output), "-f", "null", "-"])
        stream, _ = media._streams(media._probe(output))
        if not stream or (stream.get("width"), stream.get("height")) != (args.width, args.height):
            raise store.HitError("invalid_media", "The generated clip did not decode at the requested dimensions")
        if int(stream.get("nb_frames", 0)) != args.frames:
            raise store.HitError("invalid_media", "The generated clip did not contain the requested frame count")
        recipe.update({
            "wall_seconds": round(time.monotonic() - started, 3),
            "duration_seconds": round(args.frames / args.fps, 6),
            "video_sha256": assets.sha256(output),
        })
        (staging / "generation.json").write_text(json.dumps(recipe, indent=2, ensure_ascii=False) + "\n")
        for path in (staging / "frames", staging / "native.mp4"):
            if path.is_dir():
                for frame in path.iterdir():
                    frame.unlink()
                path.rmdir()
            else:
                path.unlink(missing_ok=True)
        ext_clips._save_directory(staging, out)
    return {**recipe, "video": str(out / "clip.mp4"), "recipe": str(out / "generation.json")}


def run(args):
    if args.command != "generate":
        return None
    cache = _cache(args)
    try:
        if args.action == "status":
            data = _status(cache, args.verify)
        else:
            if not _supported():
                raise store.HitError("unsupported_platform", "This generation backend requires Apple Silicon macOS")
            if args.action == "setup":
                with assets.cache_lock(cache, ".runtime.lock"):
                    _install_runtime(cache, args.model)
                assets.pull_models(cache, args.model, args.workers, args.hf_endpoint)
                data = _status(cache, False)
            else:
                data = _render(args, cache)
    except OSError as error:
        raise store.HitError("io_error", str(error)) from None
    except (RuntimeError, ValueError) as error:
        raise store.HitError("tool_error", str(error)) from None
    return f"generate {args.action}", data, media.human
