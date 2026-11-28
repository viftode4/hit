#!/usr/bin/env python3
"""Local Qwen Image Edit 2511 client. Requires Python 3.9+ (stdlib only)."""

import argparse
from contextlib import contextmanager
from functools import partial
import json
import mimetypes
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

if __package__:
    from . import media_lock
else:
    import media_lock


ROOT = Path(os.environ.get("HIT_HOME") or Path.home() / ".local" / "share" / "hit")
COMFY = Path(os.environ.get("HIT_QWEN_COMFY") or ROOT / "vendor" / "ComfyUI").expanduser().resolve()
LEGACY_SERVER = "http://127.0.0.1:8288"
LOG = COMFY / ".server.log"
HTTP = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def build_workflow(refs, prompt, seed, width=832, height=1216, steps=4, full=False, fit_reference=False):
    # comfyui-workflow-templates 0.11.109 (JSON component 0.1.135):
    # image_qwen_image_edit_2511.json, SHA256
    # fd2d7ebc17c80ab1e55f8320babd13a568de94c26b67807dbdf2a74cea18b65b,
    # subgraph cdb2cf24-c432-439b-b5c8-5f69838580c9, turbo branch enabled.
    # Original node IDs make the flattened graph easy to compare to the template.
    # Node 171 sizes the output. With inferred dimensions it preserves the
    # entire first reference for both the initial latent and prompt conditioning.
    def node(kind, **inputs):
        return {"class_type": kind, "inputs": inputs}

    conditioning = ["171", 0] if fit_reference else ["160", 0]
    workflow = {
        "161": node("UNETLoader", unet_name="qwen_image_edit_2511_fp8mixed.safetensors",
                    weight_dtype="default"),
        "162": node("CLIPLoader", clip_name="qwen_2.5_vl_7b_fp8_scaled.safetensors",
                    type="qwen_image", device="default"),
        "146": node("VAELoader", vae_name="qwen_image_vae.safetensors"),
        "145": node("ModelSamplingAuraFlow", model=["161", 0], shift=3.1),
        "152": node("CFGNorm", model=["145", 0], strength=1.0, pre_cfg=False),
        "153": node("LoraLoaderModelOnly", model=["152", 0], strength_model=1.0,
                    lora_name="Qwen-Image-Edit-2511-Lightning-4steps-V1.0-bf16.safetensors"),
        "160": node("FluxKontextImageScale", image=["41", 0]),
        "171": node("ImageScale", image=["41", 0] if fit_reference else ["160", 0], upscale_method="lanczos",
                    width=width, height=height, crop="disabled" if fit_reference else "center"),
        "156": node("VAEEncode", pixels=["171", 0], vae=["146", 0]),
        "149": node("TextEncodeQwenImageEditPlus", clip=["162", 0], vae=["146", 0],
                    image1=conditioning, prompt=""),
        "151": node("TextEncodeQwenImageEditPlus", clip=["162", 0], vae=["146", 0],
                    image1=conditioning, prompt=prompt),
        "147": node("FluxKontextMultiReferenceLatentMethod", conditioning=["149", 0],
                    reference_latents_method="index_timestep_zero"),
        "148": node("FluxKontextMultiReferenceLatentMethod", conditioning=["151", 0],
                    reference_latents_method="index_timestep_zero"),
        "169": node("KSampler", model=["152" if full else "153", 0], positive=["148", 0],
                    negative=["147", 0], latent_image=["156", 0], seed=seed,
                    steps=steps, cfg=4.0 if full else 1.0, sampler_name="euler", scheduler="simple", denoise=1.0),
        "158": node("VAEDecode", samples=["169", 0], vae=["146", 0]),
        "9": node("SaveImage", images=["158", 0], filename_prefix="Qwen_Edit_2511"),
    }
    if full:  # the template's slow branch: no speed-up LoRA, guidance 4.0
        del workflow["153"]
    if fit_reference:
        del workflow["160"]
    for index, (node_id, ref) in enumerate(zip(("41", "83", "84"), refs)):
        workflow[node_id] = node("LoadImage", image=ref)
        if index:
            for encode in ("149", "151"):
                workflow[encode]["inputs"]["image%s" % (index + 1)] = [node_id, 0]
    return workflow


def request(url, path, data=None, content_type="application/json", raw=False, *, timeout=30):
    if isinstance(data, dict):
        data = json.dumps(data).encode()
    req = urllib.request.Request(url + path, data=data)
    if data is not None:
        req.add_header("Content-Type", content_type)
    try:
        with HTTP.open(req, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError("ComfyUI HTTP %s: %s" %
                           (exc.code, exc.read().decode(errors="replace"))) from exc
    return body if raw else json.loads(body)


def check_legacy_queue():
    try:
        queue = request(LEGACY_SERVER, "/queue", timeout=2)
    except (OSError, RuntimeError, ValueError):
        return
    if isinstance(queue, dict) and (queue.get("queue_running") or queue.get("queue_pending")):
        raise RuntimeError("The existing ComfyUI on port 8288 has jobs. Wait for that queue to finish, then retry hit image edit.")


def _stop_process(process):
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=8)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=8)


@contextmanager
def start_server(lease):
    """Start a loopback ComfyUI with one edit's own queue and work directories."""
    python = COMFY / ".venv" / "bin" / "python"
    if not python.is_file():
        raise RuntimeError("Missing ComfyUI environment: %s" % python)
    check_legacy_queue()
    with tempfile.TemporaryDirectory(prefix=".hit-qwen-", dir=COMFY) as temporary:
        work = Path(temporary)
        for name in ("input", "output", "temp", "user"):
            (work / name).mkdir()
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        command = [
            str(python), str(COMFY / "main.py"), "--listen", "127.0.0.1", "--port", str(port),
            "--offline", "--disable-all-custom-nodes", "--disable-auto-launch", "--disable-product-tips",
            "--input-directory", str(work / "input"), "--output-directory", str(work / "output"),
            "--temp-directory", str(work / "temp"), "--user-directory", str(work / "user"),
        ]
        if config := os.environ.get("HIT_QWEN_MODEL_CONFIG"):
            command.extend(["--extra-model-paths-config", config])
        env = {name: os.environ[name] for name in ("HOME", "LANG", "LC_ALL") if name in os.environ}
        env.update({
            "PATH": "/opt/homebrew/opt/ffmpeg-full/bin:/opt/homebrew/bin:/usr/bin:/bin",
            "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1", "DO_NOT_TRACK": "1",
            "HF_HOME": str(COMFY / ".cache" / "huggingface"), "TORCH_HOME": str(COMFY / ".cache" / "torch"),
            "XDG_CACHE_HOME": str(COMFY / ".cache"), "TMPDIR": str(work / "temp"),
            "PYTHONUNBUFFERED": "1", "PYTORCH_ENABLE_MPS_FALLBACK": "1",
        })
        with LOG.open("ab") as log:
            process = subprocess.Popen(command, cwd=COMFY, stdin=subprocess.DEVNULL, stdout=log,
                                       stderr=subprocess.STDOUT, start_new_session=True, **lease.child_kwargs(env))
        get = partial(request, "http://127.0.0.1:" + str(port))
        try:
            deadline = time.monotonic() + 240
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"ComfyUI exited with code {process.returncode}. See {LOG}")
                try:
                    stats = get("/system_stats", timeout=2)
                except (OSError, RuntimeError, ValueError):
                    time.sleep(0.5)
                    continue
                argv = stats.get("system", {}).get("argv", [])
                if not argv or argv[0] != str(COMFY / "main.py") or str(work / "user") not in argv:
                    raise RuntimeError("The private ComfyUI port belongs to another server.")
                if not any(device.get("type") == "mps" for device in stats.get("devices", [])):
                    raise RuntimeError(f"ComfyUI did not start with Apple MPS. See {LOG}")
                break
            else:
                raise RuntimeError(f"ComfyUI startup timed out. See {LOG}")
            yield get
        finally:
            _stop_process(process)


def upload(get, path):
    boundary = uuid.uuid4().hex
    filename = uuid.uuid4().hex + path.suffix.lower()
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    body = (
        '--%s\r\nContent-Disposition: form-data; name="image"; filename="%s"\r\n'
        'Content-Type: %s\r\n\r\n' % (boundary, filename, mime)
    ).encode() + path.read_bytes() + ("\r\n--%s--\r\n" % boundary).encode()
    result = get("/upload/image", body, "multipart/form-data; boundary=" + boundary)
    return "/".join(part for part in (result.get("subfolder"), result["name"]) if part)


def validate_workflow(workflow, info):
    """Check node contracts without submitting a prompt or loading any weights."""
    for node_id, node in workflow.items():
        kind = node["class_type"]
        if kind not in info:
            raise RuntimeError("Missing ComfyUI node: " + kind)
        schema = info[kind]["input"]
        allowed = dict(schema.get("required", {}), **schema.get("optional", {}))
        inputs = node["inputs"]
        unknown = set(inputs) - set(allowed)
        missing = set(schema.get("required", {})) - set(inputs)
        if unknown or missing:
            raise RuntimeError("%s (%s): unknown inputs %s; missing inputs %s" %
                               (node_id, kind, sorted(unknown), sorted(missing)))
        for name, value in inputs.items():
            if isinstance(value, list) and len(value) == 2:
                source, slot = value
                if source not in workflow:
                    raise RuntimeError("Broken workflow link: %s.%s" % (node_id, name))
                outputs = info[workflow[source]["class_type"]]["output"]
                if not isinstance(slot, int) or not 0 <= slot < len(outputs):
                    raise RuntimeError("Invalid output slot: %s.%s" % (node_id, name))
                expected = allowed[name][0]
                if isinstance(expected, str) and expected != outputs[slot]:
                    raise RuntimeError("Type mismatch: %s.%s" % (node_id, name))


def wait_image(get, prompt_id):
    deadline = time.monotonic() + 7200
    while time.monotonic() < deadline:
        history = get("/history/" + urllib.parse.quote(prompt_id))
        item = history.get(prompt_id)
        if item:
            status = item.get("status", {})
            if status.get("status_str") == "error":
                raise RuntimeError("ComfyUI execution failed: " + json.dumps(status.get("messages")))
            if status.get("completed"):
                images = [image for output in item.get("outputs", {}).values()
                          for image in output.get("images", [])]
                if len(images) != 1:
                    raise RuntimeError("Expected one output image, received %s" % len(images))
                return get("/view?" + urllib.parse.urlencode(images[0]), raw=True)
        time.sleep(1)
    raise RuntimeError("Generation timed out after two hours; prompt ID " + prompt_id)


class Parser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def run_edit(args):
    with media_lock.hold("Qwen image edit") as lease, start_server(lease) as get:
        seed = args.seed if args.seed is not None else secrets.randbits(64)
        refs = [upload(get, path) for path in args.ref]
        workflow = build_workflow(refs, args.prompt, seed, args.width, args.height, args.steps, args.full,
                                  fit_reference=args.fit_reference)
        validate_workflow(workflow, get("/object_info"))
        result = get("/prompt", {"prompt": workflow, "client_id": uuid.uuid4().hex})
        if result.get("node_errors") or "prompt_id" not in result:
            raise RuntimeError("ComfyUI rejected workflow: " + json.dumps(result))
        image = wait_image(get, result["prompt_id"])
        out = args.out.expanduser().resolve()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(image)
        return seed, out


def _interrupt(_number, _frame):
    raise KeyboardInterrupt


def main(argv=None):
    started = time.monotonic()
    try:
        parser = Parser(description=__doc__)
        parser.add_argument("--ref", action="append", type=Path, default=[],
                            help="Reference photo; repeat for one to three photos")
        parser.add_argument("--prompt", help="Editing instruction")
        parser.add_argument("--out", type=Path, help="Destination PNG file")
        parser.add_argument("--seed", type=int, help="Seed (random when omitted)")
        parser.add_argument("--width", type=int, default=832)
        parser.add_argument("--height", type=int, default=1216)
        parser.add_argument("--fit-reference", action="store_true", help="Scale the first reference without cropping")
        parser.add_argument("--steps", type=int,
                            help="Default 4, or 20 with --full")
        parser.add_argument("--full", action="store_true",
                            help="Skip the 4-step speed-up for full quality (about ten times slower)")
        args = parser.parse_args(argv)
        if not 1 <= len(args.ref) <= 3 or not args.prompt or args.out is None:
            parser.error("Provide one to three --ref photos, --prompt and --out")
        if args.width <= 0 or args.height <= 0 or args.width % 16 or args.height % 16:
            parser.error("Width and height must be positive multiples of 16")
        if args.steps is None:
            args.steps = 20 if args.full else 4
        if args.steps <= 0:
            parser.error("Steps must be positive")
        if args.seed is not None and not 0 <= args.seed < 2**64:
            parser.error("Seed must be between 0 and 18446744073709551615")
        for path in args.ref:
            if not path.is_file():
                parser.error("Reference photo does not exist: " + str(path))
        COMFY.mkdir(parents=True, exist_ok=True)
        seed, out = run_edit(args)
        print(json.dumps({"ok": True, "out": str(out) if out else None,
                          "seconds": round(time.monotonic() - started, 3), "seed": seed}))
        return 0
    except (Exception, KeyboardInterrupt) as exc:
        print(json.dumps({"ok": False, "error": str(exc) or "Interrupted"}))
        return 1


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, _interrupt)
    sys.exit(main())
