"""Local image watermark processing. Processing is not provider verification."""
from __future__ import annotations

import hashlib
import json
import math
import os
import platform
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

from . import ext_media as media, store

VERSION = "1.17.1"
REPO = "https://github.com/froggeric/gemini-watermark-and-synthid-remover"
ASSETS = {
    ("Darwin", "arm64"): ("wmr-macos-arm64.zip", "30b0189c4a7e16f5c5dc10c7407637dcadc370854d906a3dd6e4636072d97f14"),
    ("Darwin", "x86_64"): ("wmr-macos-x86_64.zip", "eba04a5a0562374394b0b10f03b824ffcb1efa3d6ff843bdf667d321f0d2ee2b"),
    ("Linux", "x86_64"): ("wmr-linux-x86_64.tar.gz", "fba8b93e7165169d7b4ba5f798f394455e7e6ed2a7d53e002e3f2e0dd67a97b7"),
    ("Windows", "amd64"): ("wmr-windows-x86_64.zip", "38c1bc3842565ba2e02ff844d7b86bf7d630ddd2d0ee161d11f4d4d244cff2cf"),
}
VERIFY = {
    "chatgpt": "https://openai.com/research/verify/",
    "gemini": "https://synthid.com/ (or Gemini: Verify with SynthID)",
    "unknown": "Use the generating provider's official watermark verifier.",
}
COMMANDS = {
    "watermark setup": "Install a checksum-pinned local image watermark backend",
    "watermark doctor": "Check the local watermark backend and image tools",
    "watermark inspect": "Inspect image provenance and Gemini's visible logo; no hidden-watermark detector",
    "watermark clean": "Process visible marks, metadata or hidden marks into a separate image and report",
}


def register(sub, common, account):
    commands = sub.add_parser("watermark", help="Local ChatGPT/Gemini image processing").add_subparsers(dest="action", required=True)
    p = commands.add_parser("setup", parents=[common], help=COMMANDS["watermark setup"])
    p.add_argument("--archive", type=Path, help="use an already downloaded release archive (same SHA-256 check)")
    commands.add_parser("doctor", parents=[common], help=COMMANDS["watermark doctor"])
    p = commands.add_parser("inspect", parents=[common], help=COMMANDS["watermark inspect"])
    p.add_argument("input", type=Path)
    p.add_argument("--provider", choices=tuple(VERIFY), default="unknown")
    p = commands.add_parser("clean", parents=[common], help=COMMANDS["watermark clean"])
    p.add_argument("input", type=Path)
    p.add_argument("--out", required=True, type=Path)
    p.add_argument("--provider", choices=tuple(VERIFY), required=True)
    p.add_argument("--mode", choices=("visible", "metadata", "hidden", "all"), required=True,
                   help="visible/all: Gemini logo; hidden/all: lossy whole-image regeneration")
    p.add_argument("--download-models", action="store_true", help="allow first-use model download (~4.7 GB CoreML on Apple Silicon; ~7.3 GB elsewhere)")
    p.add_argument("--strength", type=float, default=0.10, help="hidden/all regeneration strength, 0.02-0.15")
    p.add_argument("--no-restore-detail", action="store_true", help="hidden/all: omit original detail restoration (more image changes)")


def _sha(path):
    with Path(path).open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def _asset():
    key = (platform.system(), platform.machine().lower())
    if key not in ASSETS:
        raise store.HitError("unsupported_platform", f"no pinned wmr build for {key}; see {REPO}")
    return ASSETS[key]


def _root():
    return store.home().expanduser().resolve() / "vendor" / "wmr" / f"v{VERSION}"


def _exe(root=None):
    asset, _ = _asset()
    bundle = asset.removesuffix(".zip").removesuffix(".tar.gz")
    return (root or _root()) / bundle / ("wmr.exe" if platform.system() == "Windows" else "wmr")


def _model_dir():
    cache = Path.home() / ".cache" / "wmr"
    if (platform.system(), platform.machine().lower()) != ("Darwin", "arm64"):
        return cache
    override = os.environ.get("WMR_COREML_SD_MODELS_DIR")
    if override:
        return Path(override).expanduser().resolve()
    exe = _exe()
    for folder in (exe.parent / ".." / "share" / "wmr" / "coreml-sdxl", exe.parent / "coreml-sdxl"):
        if folder.exists():
            return folder.resolve()
    return cache / "coreml-sdxl"


def _download_space():
    targets = [_model_dir()]
    if (platform.system(), platform.machine().lower()) == ("Darwin", "arm64"):
        targets.append(Path.home() / "Library" / "Caches" / "wmr")
    for target in targets:
        existing = target
        while not existing.exists():
            existing = existing.parent
        if shutil.disk_usage(existing).free < 12 * 1024 ** 3:
            raise store.HitError("disk_space", f"at least 12 GiB free is needed on the model/cache volume for {target}")


def _run(args, timeout=120, live=False):
    process = None
    lines = []
    try:
        command = [str(a) for a in args]
        if live:
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")

            def drain():
                for line in process.stdout:
                    lines.append(line)
                    sys.stderr.write(line)
                    sys.stderr.flush()

            reader = threading.Thread(target=drain, daemon=True)
            reader.start()
            code = process.wait(timeout=timeout)
            reader.join()
            process.stdout.close()
            log = "".join(lines).strip()
        else:
            result = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
            code = result.returncode
            log = (result.stdout + "\n" + result.stderr).strip()
    except subprocess.TimeoutExpired:
        if process:
            process.kill()
            process.wait()
            reader.join(timeout=5)
        raise store.HitError("tool_timeout", f"watermark command exceeded {timeout} seconds; no output published") from None
    except OSError as exc:
        raise store.HitError("tool_error", str(exc)) from None
    if code:
        raise store.HitError("tool_error", f"wmr exited {code}: {log[-4000:]}")
    return log[-32000:]


def _backend():
    exe = _exe()
    receipt = _root() / "install.json"
    try:
        manifest = json.loads(receipt.read_text())
        if not isinstance(manifest, dict) or manifest.get("archive_sha256") != _asset()[1] or not isinstance(manifest.get("files"), dict) or not manifest["files"]:
            raise ValueError("wrong release receipt")
        for relative, digest in manifest["files"].items():
            if not isinstance(relative, str) or not isinstance(digest, str):
                raise ValueError("invalid file receipt")
            path = _root() / relative
            if not path.resolve().is_relative_to(_root()) or _sha(path) != digest:
                raise ValueError(f"changed backend file: {relative}")
        if not exe.is_file():
            raise ValueError("missing executable")
    except (OSError, KeyError, ValueError) as exc:
        raise store.HitError("missing_tool", f"run hit watermark setup: {exc}") from None
    return exe


def _extract(archive, destination):
    """Reject links, devices and archive traversal, including on Windows."""
    def safe(name):
        if "\\" in name or ":" in name or not (destination / name).resolve().is_relative_to(destination.resolve()):
            raise store.HitError("invalid_archive", f"unsafe archive path: {name}")
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            for member in z.infolist():
                safe(member.filename)
                if stat.S_ISLNK(member.external_attr >> 16):
                    raise store.HitError("invalid_archive", "release archive contains a symbolic link")
            z.extractall(destination)
            for member in z.infolist():
                if not member.is_dir():
                    (destination / member.filename).chmod((member.external_attr >> 16) & 0o777 or 0o644)
    else:
        with tarfile.open(archive) as t:
            for member in t.getmembers():
                safe(member.name)
                if not (member.isfile() or member.isdir()):
                    raise store.HitError("invalid_archive", "release archive contains links or devices")
            t.extractall(destination, filter="data")


def setup(archive=None):
    target = _root()
    if target.exists():
        _backend()
        return doctor()
    asset, digest = _asset()
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix=".wmr-install-", dir=target.parent) as tmp:
            tmp = Path(tmp)
            if archive:
                downloaded = media._file(archive)
            else:
                downloaded = tmp / asset
                request = urllib.request.Request(f"{REPO}/releases/download/v{VERSION}/{asset}", headers={"User-Agent": "hit-social"})
                with urllib.request.urlopen(request, timeout=120) as response, downloaded.open("wb") as out:
                    shutil.copyfileobj(response, out)
            if _sha(downloaded) != digest:
                raise store.HitError("checksum_mismatch", "wmr release checksum differs from the pinned SHA-256; nothing installed")
            staged = tmp / "installed"
            staged.mkdir()
            _extract(downloaded, staged)
            exe = _exe(staged)
            if not exe.is_file():
                raise store.HitError("invalid_archive", f"release has no executable at {exe.name}")
            exe.chmod(0o755)
            binary = exe.with_name("wmr.bin")
            if binary.exists():
                binary.chmod(0o755)
            version = _run([exe, "--version"])
            if f"{VERSION}" not in version:
                raise store.HitError("wrong_version", f"expected {VERSION}, got {version}")
            files = {str(p.relative_to(staged)): _sha(p) for p in staged.rglob("*") if p.is_file()}
            (staged / "install.json").write_text(json.dumps({"version": VERSION, "archive_sha256": digest, "files": files}, indent=2) + "\n")
            staged.rename(target)
    except (OSError, urllib.error.URLError, tarfile.TarError, zipfile.BadZipFile) as exc:
        raise store.HitError("setup_failed", str(exc)) from None
    return doctor()


def doctor():
    try:
        exe = str(_backend())
        backend = {"ready": True, "executable": exe, "version": VERSION}
    except store.HitError as exc:
        backend = {"ready": False, "reason": exc.message}
    tools = {}
    for name in ("ffmpeg", "ffprobe"):
        try:
            tools[name] = media._tool(name)
        except store.HitError:
            tools[name] = None
    return {"backend": backend, "tools": tools, "ready": backend["ready"] and all(tools.values()),
            "ready_scope": "backend_and_image_tools_only; models are validated by wmr on use",
            "hidden_watermark_detector": False, "model_cache": str(_model_dir()),
            "hidden_processing": "CoreML on Apple Silicon; CPU elsewhere. First run needs models; clean is offline unless --download-models.",
            "verification": "Processing success never means watermark absence. Check before/after with the provider."}


def _image(path):
    probe = media._probe(path)
    streams = probe.get("streams", [])
    image = next((s for s in streams if s.get("codec_type") == "video"), {})
    w, h = image.get("width", 0), image.get("height", 0)
    if image.get("codec_name") not in ("png", "mjpeg") or not w or not h or w * h > 25_000_000:
        raise store.HitError("invalid_image", "use a still PNG/JPEG of at most 25 megapixels")
    if image.get("nb_frames") not in (None, "N/A", "1", 1):
        raise store.HitError("invalid_image", "animated images are not supported")
    return {"width": w, "height": h, "codec": image["codec_name"]}


def _pixels(path, info):
    try:
        result = subprocess.run([media._tool("ffmpeg"), "-v", "error", "-i", str(path), "-frames:v", "1", "-f", "rawvideo", "-pix_fmt", "rgba", "-"], capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise store.HitError("invalid_image", f"could not decode image: {exc}") from None
    if result.returncode or len(result.stdout) != info["width"] * info["height"] * 4:
        raise store.HitError("invalid_image", "could not decode the complete image")
    return result.stdout


def _quality(before, after):
    step = max(1, math.ceil(len(before) / 4 / 262144)) * 4
    samples = range(0, len(before), step)
    squared = absolute = changed = maximum = count = 0
    for i in samples:
        diff = [abs(before[i + c] - after[i + c]) for c in range(3)]
        squared += sum(d * d for d in diff)
        absolute += sum(diff)
        maximum = max(maximum, *diff)
        changed += any(diff)
        count += 1
    mse = squared / (count * 3)
    return {"sampled_pixels": count, "rgb_mae": round(absolute / (count * 3), 4),
            "rgb_psnr_db": round(10 * math.log10(255 ** 2 / mse), 3) if mse else None,
            "identical_rgb": mse == 0, "changed_pixel_fraction": round(changed / count, 6),
            "max_channel_difference": maximum,
            "note": "Uniform sample of at most 262144 pixels; PSNR null when identical. Review faces, text and texture visually."}


def inspect(path, provider):
    path = media._file(path)
    info = _image(path)
    exe = _backend()
    data = {"input": str(path), "sha256": _sha(path), "image": info, "provider_declared": provider,
            "metadata_log": _run([exe, "metadata", path, "--dry-run", "--no-update-check", "--no-progress"]),
            "hidden_watermark": {"status": "unverified", "detector_available": False, "check": VERIFY[provider]}}
    if provider == "gemini":
        data["visible_gemini_log"] = _run([exe, "detect", path, "--no-update-check", "--no-progress"])
    return data


def clean(path, out, provider, mode, download_models=False, strength=0.10, no_restore_detail=False):
    path = media._file(path)
    requested_out = Path(out).expanduser()
    if os.path.lexists(requested_out):
        raise store.HitError("output_exists", "choose a new output path; existing files and symlinks are never overwritten")
    out = requested_out.resolve()
    report = out.with_name(out.name + ".watermark.json")
    if out == path or os.path.lexists(out) or os.path.lexists(report):
        raise store.HitError("output_exists", "choose a new output path; originals, existing images and reports are never overwritten")
    hidden = mode in ("hidden", "all")
    if mode in ("visible", "all") and provider != "gemini":
        raise store.HitError("unsupported_mode", "visible/all uses Gemini's logo profile; use hidden or metadata for ChatGPT/unknown")
    if not math.isfinite(strength) or not 0.02 <= strength <= 0.15:
        raise store.HitError("invalid_option", "strength must be between 0.02 and 0.15")
    if not hidden and (download_models or no_restore_detail or strength != 0.10):
        raise store.HitError("invalid_option", "regeneration options require hidden or all mode")
    info = _image(path)
    expected = (".png",) if mode != "metadata" else ((".png",) if info["codec"] == "png" else (".jpg", ".jpeg"))
    if out.suffix.lower() not in expected:
        raise store.HitError("invalid_output", f"this mode requires output suffix {expected} to avoid an extra lossy encode")
    exe = _backend()
    before = _pixels(path, info)
    if mode != "metadata" and min(before[3::4]) < 255:
        raise store.HitError("unsupported_alpha", "pixel processing would discard transparency; flatten a copy deliberately first")
    source_hash = _sha(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if hidden and download_models:
        _download_space()
    start = time.monotonic()
    try:
        with tempfile.TemporaryDirectory(prefix=".hit-watermark-", dir=out.parent) as tmp:
            tmp = Path(tmp)
            candidate = tmp / out.name
            native_mode = {"metadata": "metadata", "visible": "remove", "hidden": "synthid", "all": "remove"}[mode]
            command = [exe, native_mode, path, "-o", candidate, "--no-update-check", "--no-progress"]
            if hidden:
                command += ["--regen-strength", str(strength), "--regen-steps", "50", "--regen-backend",
                            "coreml" if (platform.system(), platform.machine().lower()) == ("Darwin", "arm64") else "cpu"]
                if mode == "all":
                    command += ["--synthid-attack", "regen"]
                if not download_models:
                    command += ["--regen-no-download"]
                if no_restore_detail:
                    command += ["--no-regen-restore-detail"]
            log = _run(command, timeout=3600 if hidden else 120, live=hidden)
            if not candidate.is_file() or candidate.stat().st_size == 0:
                note = " (visible mode also does this when no logo is detected; run watermark inspect)" if mode == "visible" else ""
                raise store.HitError("missing_output", f"backend returned without an image{note}; nothing published")
            result_info = _image(candidate)
            if (info["width"], info["height"]) != (result_info["width"], result_info["height"]):
                raise store.HitError("dimension_change", "backend changed dimensions; nothing published")
            after = _pixels(candidate, result_info)
            if before[3::4] != after[3::4]:
                raise store.HitError("alpha_change", "backend changed transparency; nothing published")
            if _sha(path) != source_hash:
                raise store.HitError("source_changed", "input changed during processing; nothing published")
            if mode == "metadata" and before != after:
                raise store.HitError("pixel_change", "metadata operation changed pixels; nothing published")
            quality = _quality(before, after)
            if hidden and before == after:
                raise store.HitError("no_pixel_change", "regeneration returned identical pixels; nothing published")
            data = {"created_at": store.now_iso(), "input": str(path), "input_sha256": source_hash,
                    "output": str(out), "output_sha256": _sha(candidate), "report": str(report),
                    "image": result_info, "provider_declared": provider, "mode": mode,
                    "backend": {"name": "wmr", "version": VERSION, "source": REPO, "archive_sha256": _asset()[1]},
                    "processing": "completed", "elapsed_seconds": round(time.monotonic() - start, 2),
                    "quality": quality, "ai_generated": True if hidden or provider in ("chatgpt", "gemini") else None,
                    "verification": {"status": "unverified", "detector_available": False, "check": VERIFY[provider],
                                     "note": "No provider verification was performed. A processed image may still carry a detectable watermark."},
                    "backend_log": log}
            if hidden:
                data["regeneration"] = {"strength": strength, "steps": 50,
                                        "detail_restoration": "disabled" if no_restore_detail else "automatic luminance gate",
                                        "provider_validation": "experimental for ChatGPT; this backend's published validation is Gemini"}
            if mode in ("visible", "all"):
                data["visible_gemini_log"] = _run([exe, "detect", candidate, "--no-update-check", "--no-progress"])
            staged_report = tmp / "report.json"
            staged_report.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            # Publish only complete artifacts, without replacing anything, even in a race.
            os.link(candidate, out)
            try:
                os.link(staged_report, report)
            except OSError:
                out.unlink()
                raise
            return data
    except FileExistsError:
        raise store.HitError("output_exists", "output or report appeared while processing; nothing overwritten") from None
    except OSError as exc:
        raise store.HitError("output_error", str(exc)) from None


def run(args):
    if args.command != "watermark":
        return None
    if args.action == "setup":
        data = setup(args.archive)
    elif args.action == "doctor":
        data = doctor()
    elif args.action == "inspect":
        data = inspect(args.input, args.provider)
    else:
        data = clean(args.input, args.out, args.provider, args.mode, args.download_models, args.strength, args.no_restore_detail)
    return f"watermark {args.action}", data, lambda d: json.dumps(d, indent=2, ensure_ascii=False)
