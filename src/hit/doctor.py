"""Report the local production tools available to this Hit installation."""

from __future__ import annotations

import os
import platform
import shlex
import shutil
import subprocess
from pathlib import Path

from . import clip_candidate_setup, ext_generate, ext_graphics, ext_media, ext_sound, local_video_assets, parallax_setup, store
from . import speech_analysis, speech_models, studio_qwen, studio_rvm, studio_sam2, studio_shader, studio_stabilize


VISION_SOURCE = Path(__file__).with_name("vision_matte.swift")


def _run_ok(args: list[str]) -> bool:
    try:
        return subprocess.run(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, timeout=5,
        ).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _binary(path: str | None) -> dict:
    return {"path": path, "runnable": bool(path and _run_ok([path, "-version"]))}


def _media_binaries(darwin: bool) -> dict:
    report = {}
    for name in ("ffmpeg", "ffprobe"):
        on_path = shutil.which(name)
        try:
            used = ext_media._tool(name)
        except store.HitError:
            used = None
        path_binary = _binary(on_path)
        report[name] = {
            "path_default": path_binary,
            "hit_selected": path_binary if used == on_path else _binary(used),
            "hit_override": str(ext_media.FULL / name) if used and used == str(ext_media.FULL / name) else None,
        }
    selected = tuple(report.values())
    override = report["ffmpeg"]["hit_override"]
    if (darwin and override and all(item["hit_selected"]["runnable"] for item in selected)
            and any(not item["path_default"]["runnable"] for item in selected)):
        report["path_fix"] = f'export PATH={shlex.quote(str(Path(override).parent))}:"$PATH"'
    return report


def _component(name: str, path: Path | str | None, present: bool) -> dict:
    return {"name": name, "path": str(path) if path else None, "present": present}


def _weights(path: Path, expected: int) -> dict:
    try:
        size = path.stat().st_size if path.is_file() else 0
    except OSError:
        size = 0
    return {**_component("Model weights", path, size == expected), "expected_bytes": expected, "installed_bytes": size}


def _executable(path: Path) -> bool:
    return path.is_file() and os.access(path, os.X_OK)


def _capability(key: str, name: str, components: list[dict], *, supported=True, setup=None, detail=None, models=()) -> dict:
    if not supported:
        state = "unavailable"
    elif all(item["present"] for item in components):
        state = "ready"
    elif any(item["present"] and item["path"] for item in components):
        state = "partial"
    else:
        state = "needs_setup"
    return {
        "id": key, "name": name, "state": state, "components": components,
        "setup_command": setup if supported else None, "detail": detail, "models": list(models),
    }


def _generation(home: Path, media_ready: bool) -> list[dict]:
    cache = home / "vendor" / "local-video"
    manifest = local_video_assets.sha256(local_video_assets.MANIFEST)
    status = ext_generate._status(cache, False)
    revisions = {"wan": ext_generate.WAN_RUNTIME_COMMIT, "ltx": ext_generate.LTX_RUNTIME_COMMIT}
    result = []
    for row in status["models"]:
        model = row["key"]
        files = [
            _weights(cache / item.path, item.bytes) for item in local_video_assets.model_files(model)
        ]
        model_record = {
            "name": row["name"], "weight_bytes": row["weight_bytes"], "runtime_revision": revisions[model],
            "manifest_sha256": manifest, "missing_files": row["missing_files"], "license": row["license"],
        }
        result.append(_capability(
            f"generate_{model}", row["name"],
            [_component(row["runtime_name"], row["runtime"], row["runtime_present"])] + files
            + [_component("FFmpeg and ffprobe", None, media_ready)],
            supported=status["apple_silicon"], setup=f"hit generate setup --model {model}",
            detail="Apple Silicon macOS. Run hit generate status --verify for full checksum validation.",
            models=[model_record],
        ))
        if model == "wan":
            result[-1]["measured_example"] = (
                "M4 Max reference: 25 frames at 384×384 and 12 fps with 10 steps took "
                "21 min 28 s for a 2.08 s clip. VAE decoding took 15 min 22 s."
            )
        elif model == "ltx":
            result[-1]["measured_example"] = (
                "M4 Max matched reference: 25 frames at 384×384 and 12 fps took 74 s for a 2.08 s clip. "
                "VAE decode took 0.8 s. The backend reported 6.75 GB peak Metal memory in decode. "
                "A separate 448×832, 49-frame attempt stopped on system memory pressure at 50 s, "
                "with 15.87 GiB sampled peak footprint and 11.42 GiB RSS."
            )
    return result


def _visual_candidate(media_ready: bool) -> dict:
    status = clip_candidate_setup.status()
    return _capability(
        "clip_candidate", "Qwen3-VL visual candidate review",
        [_component("Pinned MLX-VLM runtime", status["runtime"], status["runtime_ready"]),
         _component("Registered model weights", status["model_path"], status["model_registered"] and status["model_verified"]),
         _component("FFmpeg and ffprobe", None, media_ready)],
        supported=status["supported"], setup=status["setup_command"],
        detail="Reviews a short source window against a visual question and saves its timestamped frames.",
        models=[{"name": status["model_repo"], "revision": status["model_revision"]}],
    )


def _parallax(apple: bool, media_ready: bool) -> dict:
    root = parallax_setup._cache()
    paths = parallax_setup._paths(root)
    try:
        parallax_setup.installed()
        receipt = True
    except store.HitError:
        receipt = False
    components = [
        _component("Compiled depth model", paths["compiled_model"], paths["compiled_model"].is_dir()),
        _component("Depth worker", paths["infer"], _executable(paths["infer"])),
        _component("Warp interpreter", paths["python"], _executable(paths["python"])),
        _component("Complete install receipt", root / "install.json", receipt),
        _component("FFmpeg and ffprobe", None, media_ready),
    ]
    return _capability(
        "parallax", "Core ML parallax", components, supported=apple, setup="hit effect setup parallax",
        detail="Apple Silicon macOS.", models=[{
            "name": parallax_setup.MODEL, "archive_bytes": parallax_setup.ARCHIVE_SIZE,
            "archive_sha256": parallax_setup.ARCHIVE_DIGEST,
        }],
    )


def _mattes(apple: bool, native_ready: bool, media_ready: bool) -> list[dict]:
    checkpoint = studio_sam2.CACHE / studio_sam2.CHECKPOINT
    sidecar = checkpoint.with_suffix(".safetensors.json")
    try:
        quantization_ready = ext_media._json(sidecar).get("quantization") == studio_sam2.QUANTIZATION
    except (store.HitError, OSError):
        quantization_ready = False
    sam_runtime = apple and studio_sam2.PYTHON.is_file() and _run_ok([
        str(studio_sam2.PYTHON), "-B", "-c",
        f"from importlib.metadata import version; assert version('mlx-sam') == {studio_sam2.VERSION!r}; "
        "from mlx_sam import SAM2VideoPredictor; import mlx.core as mx; assert mx.metal.is_available()",
    ])
    return [
        _capability(
            "sam2", "SAM 2.1 video matte",
            [_component("MLX runtime", studio_sam2.PYTHON, sam_runtime),
             _weights(checkpoint, studio_sam2.SIZE), _component("Quantization sidecar", sidecar, quantization_ready),
             _component("FFmpeg and ffprobe", None, media_ready)],
            supported=apple, setup="hit effect matte-setup --backend sam2", detail="Apple Silicon macOS.",
            models=[{"name": studio_sam2.MODEL, "revision": studio_sam2.REVISION, "bytes": studio_sam2.SIZE,
                     "sha256": studio_sam2.CHECKSUM, "runtime_version": studio_sam2.VERSION}],
        ),
        _capability(
            "rvm", "RVM Core ML human matte",
            [_component("Compiled Core ML matting model", studio_rvm.COMPILED, studio_rvm.COMPILED.is_dir()),
             _component("Swift and FFmpeg", None, native_ready and media_ready)],
            supported=apple, setup="hit effect matte-setup --backend rvm", detail="Apple Silicon macOS.",
            models=[{"name": studio_rvm.MODEL, "release": "v1.0.0", "bytes": studio_rvm.SIZE,
                     "sha256": studio_rvm.CHECKSUM, "checkpoint": _weights(studio_rvm.CACHE / studio_rvm.MODEL, studio_rvm.SIZE)}],
        ),
    ]


def _vision(darwin: bool, swift: str | None, native_ready: bool, media_ready: bool) -> dict:
    version = platform.mac_ver()[0].partition(".")[0] if darwin else ""
    return _capability(
        "vision_matte", "Vision foreground matte",
        [_component("Swift toolchain", swift, native_ready),
         _component("Bundled Vision worker source", VISION_SOURCE, VISION_SOURCE.is_file()),
         _component("FFmpeg and ffprobe", None, media_ready)],
        supported=version.isdecimal() and int(version) >= 14,
        setup=None if native_ready else "xcode-select --install",
        detail="Unseeded foreground instances, built into macOS 14 or later. The worker compiles on first render.",
    )


def _speech(locale: str, binaries: dict, apple: bool, native_ready: bool, media_ready: bool) -> list[dict]:
    supported = speech_analysis.apple_supported()
    asset = speech_analysis.apple_asset_status(locale) if native_ready and supported else {
        "requested_locale": locale, "locale": None, "asset_status": "unknown" if supported else "unavailable",
        "swift": binaries["swift"]["path"],
    }
    status = asset["asset_status"]
    setup = None
    if supported and not native_ready:
        setup = "xcode-select --install"
    if status == "supported":
        setup = f"hit transcribe INPUT --backend apple --lang {shlex.quote(locale)} --install-asset --out WORDS.json"
    result = [_capability(
        "apple_speech", f"Apple SpeechAnalyzer ({locale})",
        [_component("Swift toolchain", asset["swift"], native_ready and bool(asset["swift"])),
         _component("FFmpeg and ffprobe", None, media_ready),
         _component("Installed speech asset", None, status == "installed")],
        supported=supported and status not in {"unavailable", "unsupported"}, setup=setup,
        detail=f"macOS 26 or later. Speech asset status: {status}.",
        models=[{**asset, "name": "Apple system speech asset"}],
    )]
    for key, engine, title, language in (
        ("parakeet_mlx", "parakeet-mlx", "Parakeet MLX", "en"),
        ("whisper_mlx", "mlx_whisper", "Whisper Turbo MLX", "auto"),
    ):
        cli = binaries[engine]["path"]
        package = engine.replace("_", "-")
        installed = speech_models.inspect(cli, parakeet=engine == "parakeet-mlx", apple=apple)
        model = installed["model"]
        files = model["files"] if model else []
        setup = []
        if not cli:
            setup.append(f"uv tool install {package}")
        if model and any(not item["present"] for item in files):
            download = speech_models.download_command(engine == "parakeet-mlx")
            if download:
                setup.append(download)
        model_detail = "The selected model has no local verification manifest." if apple and not model else (
            "Weights and configuration are checked by SHA-256. The CLI runs offline."
        )
        result.append(_capability(
            key, f"{title} ({'auto or ro' if language == 'auto' else language})",
            [_component("CLI installed", cli, bool(cli)),
             _component("Compatible transcription CLI verified", cli, installed["runtime_verified"]),
             _component("FFmpeg on PATH", binaries["ffmpeg"]["path_default"]["path"],
                        binaries["ffmpeg"]["path_default"]["runnable"]), *files],
            supported=apple, setup=" && ".join(setup) or None,
            detail=f"Used by hit transcribe --backend mlx --lang {language}. {model_detail}",
            models=[model] if model else [],
        ))
    return result


def _image(media_ready: bool) -> dict:
    status = studio_qwen.status()
    weights = [
        {**_component("Model weights", item["path"], item["present"]), "expected_bytes": item["bytes"]}
        for item in status["models"]
    ]
    return _capability(
        "image_edit", status["model"], [*status["components"], *weights,
         _component("Local Qwen runtime check", None, status["ready"]),
         _component("FFmpeg and ffprobe", None, media_ready)], supported=status["supported"],
        setup=status["setup_command"], detail="Account-free local ComfyUI runner on Apple MPS.",
        models=[{"name": status["model"], "comfyui_revision": status["comfyui_revision"],
                 "weight_bytes": sum(item["bytes"] for item in status["models"]), "files": status["models"]}],
    )


def _graphics(media_ready: bool) -> dict:
    cache = ext_graphics._cache()
    try:
        chrome = ext_graphics._browser(None)
    except store.HitError:
        chrome = None
    try:
        node = ext_graphics._node()
    except store.HitError:
        node = None
    capability = _capability(
        "graphics", "HyperFrames graphics",
        [_component("Pinned HyperFrames and GSAP", cache, ext_graphics._ready(cache)),
         _component("Local Chrome or Chromium", chrome, chrome is not None),
         _component("Node.js 22.12 or newer", node, node is not None),
         _component("FFmpeg and ffprobe", None, media_ready)],
        setup="hit graphics setup",
        detail="The browser can be set with hit graphics setup --browser PATH.",
    )
    capability["hit_render_environment"] = dict(ext_graphics.RENDER_PREFERENCES)
    return capability


def _sound(media_ready: bool, ffmpeg_setup: str | None) -> list[dict]:
    status = ext_sound.status(probe_memory=False)
    parts = status["parts"]
    result = []
    for command, key, name in (
        ("music", "sound_music", "Stable Audio 3 music"),
        ("music --backend ace", "sound_music_ace", "ACE-Step 1.5 music"),
        ("sfx", "sound_sfx", "Stable Audio 3 sound effects"),
        ("stems", "sound_stems", "HTDemucs stem separation"),
        ("beats", "sound_beats", "Beat This! beat analysis"),
        ("voice", "sound_voice", "Kokoro local speech"),
    ):
        needs = status["commands"][command]["needs"]
        components = []
        setup = None
        for dependency in needs:
            part = parts[dependency]
            components.append(_component(part["what"], part.get("path"), part["ready"]))
            for key_name in ("runtime", "binary"):
                if key_name in part:
                    components.append(_component(f"Sound {key_name}", part[key_name], part[f"{key_name}_present"]))
            components.extend(
                {**_component(Path(file["path"]).name, file["path"], file["present"]),
                 "expected_bytes": file.get("bytes")}
                for file in part.get("files", ())
            )
            if not part["ready"]:
                # Installing a model part also installs its core prerequisite.
                setup = part["setup_command"]
        detail = f"File and launcher checks from hit sound status. See hit sound {command} --help."
        if not media_ready:
            detail += " Working FFmpeg and ffprobe are required."
            setup = " && ".join(step for step in (ffmpeg_setup, setup) if step) or None
        result.append(_capability(
            key, name, [*components, _component("FFmpeg and ffprobe", None, media_ready)],
            supported=status["apple_silicon"], setup=setup, detail=detail,
        ))
    return result


def _stabilize(tool: dict, media_ready: bool) -> dict:
    state, version = tool["state"], tool["version"]
    ready = state == "ready"
    detail = {
        "ready": f"Gyroflow {version} read from the local application bundle.",
        "missing": "Install Gyroflow 1.7 or newer in Applications or on PATH.",
        "unsupported_version": f"Gyroflow {version} requires an upgrade to 1.7 or newer.",
        "version_unverified": "A Gyroflow executable was found. Its version could not be confirmed without launching it.",
    }[state]
    if not media_ready:
        detail += " Hit also needs working FFmpeg and ffprobe."
    capability = _capability(
        "stabilize", "Gyroflow optical stabilization",
        [{**_component("Gyroflow 1.7 or newer", tool["path"], ready), "version": version, "status": state},
         _component("FFmpeg and ffprobe", None, media_ready)],
        detail=detail,
    )
    if state == "version_unverified":
        capability["state"] = "partial"
    if not ready:
        capability["setup_url"] = studio_stabilize.RELEASE_URL
    return capability


def inspect(locale: str = "en-US") -> dict:
    system, machine = platform.system(), platform.machine()
    darwin = system == "Darwin"
    apple = darwin and machine == "arm64"
    binaries = _media_binaries(darwin)
    media_ready = all(binaries[name]["hit_selected"]["runnable"] for name in ("ffmpeg", "ffprobe"))
    for tool in ("brew", "curl", "git", "node", "npm", "uv", "swift", "swiftc", "whisper-cli", "mlx_whisper", "parakeet-mlx"):
        binaries[tool] = {"path": shutil.which(tool)}
    ffmpeg_setup = "brew install ffmpeg-full" if darwin and binaries["brew"]["path"] else None
    gyroflow = studio_stabilize.find_tool()
    binaries["gyroflow"] = {**studio_stabilize.tool_status(gyroflow), "path": str(gyroflow) if gyroflow else None}
    swift = binaries["swiftc"]["path"]
    native_ready = darwin and bool(swift and _run_ok(["/usr/bin/xcode-select", "-p"]) and _run_ok([swift, "--version"]))
    home = store.home()
    sources = studio_shader.SOURCES
    shader_assets = [sources / name for name in ("studio.swift", "studio.metal", "transitions.metal")]
    capabilities = [
        _capability(
            "ffmpeg", "FFmpeg production and clipping",
            [_component(name, binaries[name]["hit_selected"]["path"], binaries[name]["hit_selected"]["runnable"])
             for name in ("ffmpeg", "ffprobe")],
            setup=ffmpeg_setup,
            detail="Used for rendering, checking, captions, audio mixing and clip analysis.",
        ),
        _capability(
            "metal_studio", "Metal Studio shaders and transitions",
            [_component("Swift toolchain", swift, native_ready),
             _component("Bundled shader sources", sources, all(path.is_file() for path in shader_assets)),
             _component("FFmpeg and ffprobe", None, media_ready)],
            supported=darwin, setup="xcode-select --install",
            detail="macOS with a Metal device. The worker compiles on first render.",
        ),
        _stabilize(binaries["gyroflow"], media_ready),
        _parallax(apple, media_ready),
        _vision(darwin, swift, native_ready, media_ready),
        *_mattes(apple, native_ready, media_ready),
        *_speech(locale, binaries, apple, native_ready, media_ready),
        _visual_candidate(media_ready),
        _graphics(media_ready),
        *_sound(media_ready, ffmpeg_setup),
        _image(media_ready),
        *_generation(home, media_ready),
    ]
    return {
        "platform": {"system": system, "machine": machine, "apple_silicon_macos": apple},
        "hit_home": str(home), "binaries": binaries, "capabilities": capabilities,
        "model_verification": "file presence and size with pins where available; MLX speech also validates SHA-256",
    }


def human(data: dict) -> str:
    host = data["platform"]
    lines = [f"Hit doctor · {host['system']} {host['machine']}", ""]
    for capability in data["capabilities"]:
        state = capability["state"].replace("_", " ")
        lines.append(f"{state:12} {capability['name']}")
        if capability.get("measured_example"):
            lines.append(f"             {capability['measured_example']}")
        if capability["id"] == "stabilize":
            lines.append(f"             {capability['detail']}")
        if capability["id"] == "apple_speech":
            lines.append(f"             Speech asset {capability['models'][0]['asset_status']}")
        if capability.get("hit_render_environment", {}).get("HYPERFRAMES_NO_TELEMETRY") == "1":
            lines.append("             Telemetry disabled for Hit renders")
        if capability["state"] in {"needs_setup", "partial"}:
            setup = capability["setup_command"] or capability.get("setup_url")
            if setup:
                lines.append(f"             {setup}")
    lines.append("")
    for name in ("ffmpeg", "ffprobe"):
        info = data["binaries"][name]
        for label, key in (("PATH", "path_default"), ("Hit uses", "hit_selected")):
            binary = info[key]
            state = "unrunnable" if binary["path"] and not binary["runnable"] else None
            path = binary["path"] or "missing"
            lines.append(f"{name} {label:<8} {path}" + (f" ({state})" if state else ""))
    if data["binaries"].get("path_fix"):
        lines.extend(["", data["binaries"]["path_fix"]])
    return "\n".join(lines)
