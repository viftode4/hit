"""Cloud image and video generation through OpenRouter: stills with optional reference images, and
image-to-video from a first frame. Every result is written into a new folder with its recipe (prompt, model,
references and their hashes, measured cost) and an AI-provenance sidecar, and every call is appended to
HIT_HOME/cloud-ledger.jsonl so spending is visible. Video calls are refused before they start when the
model's advertised price for the requested clip is above --max-cost.

The API key comes from HIT_OPENROUTER_KEY (a key meant for hit alone), else OPENROUTER_API_KEY; either may also be a
line in HIT_HOME/.env. Before every paid call hit reads the remaining OpenRouter credit (the account's, and the key's
own limit if it has one) and refuses when the call would leave less than the reserve: HIT_OPENROUTER_RESERVE dollars,
default 10. Other things (a website's agent) may live on the same credit. This is a preflight check,
not a reserved allocation: concurrent spending and actual costs above estimates can cross the reserve.
When account credit or the key limit can't be read, hit refuses rather than guesses.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import mimetypes
import os
import re
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import ext_clips, media_provenance, store

API = "https://openrouter.ai/api/v1"
DEFAULT_IMAGE = "google/gemini-3.1-flash-image"
DEFAULT_VIDEO = "google/veo-3.1-lite"
ASPECTS = ("1:1", "4:5", "3:4", "9:16", "16:9", "4:3", "3:2", "2:3", "21:9")
# Words that pull image models toward the generic glossy "AI" look and add nothing an author meant.
BOILERPLATE = re.compile(
    r"\b(stunning|epic|breathtaking|masterpiece|8k|4k|hyper-?realistic|ultra-?detailed|award-winning|"
    r"trending on \w+|cinematic lighting|octane render|unreal engine)\b,?\s*", re.I)

COMMANDS = {
    "cloud models": "List OpenRouter image and video models with their advertised prices",
    "cloud image": "Generate one still with an OpenRouter image model, optionally from reference images",
    "cloud clip": "Animate a still into a short silent clip with an OpenRouter video model",
}


def register(sub, common, account):
    group = sub.add_parser("cloud", help="Cloud image and video generation (OpenRouter, paid per call)")
    actions = group.add_subparsers(dest="action", required=True)
    actions.add_parser("models", parents=[common], help=COMMANDS["cloud models"])

    image = actions.add_parser("image", parents=[common], help=COMMANDS["cloud image"])
    image.add_argument("--prompt", required=True)
    image.add_argument("--ref", type=Path, action="append", default=[], help="reference image, repeatable (up to 4)")
    image.add_argument("--aspect", default="4:5", choices=ASPECTS)
    image.add_argument("--model", default=DEFAULT_IMAGE)
    image.add_argument("--out", type=Path, required=True, help="new folder for image.png and recipe.json")
    image.add_argument("--keep-boilerplate", action="store_true",
                       help="send the prompt as written; by default words like 'stunning, 8k, masterpiece' are removed")

    clip = actions.add_parser("clip", parents=[common], help=COMMANDS["cloud clip"])
    clip.add_argument("still", type=Path)
    clip.add_argument("--prompt", required=True, help="what moves; say what must stay unchanged")
    clip.add_argument("--model", default=DEFAULT_VIDEO)
    clip.add_argument("--seconds", type=int, default=4)
    clip.add_argument("--resolution", default="720p")
    clip.add_argument("--aspect", default="9:16")
    clip.add_argument("--last", type=Path, help="optional last frame")
    clip.add_argument("--audio", action="store_true", help="ask for generated audio (costs more)")
    clip.add_argument("--max-cost", type=float, default=1.0, help="refuse when the advertised price is higher (USD)")
    clip.add_argument("--out", type=Path, required=True, help="new folder for clip.mp4, check.png and recipe.json")


def _setting(name):
    value = os.environ.get(name, "").strip()
    if not value:
        env = store.home() / ".env"
        if env.exists():
            for line in env.read_text().splitlines():
                key, _, rest = line.partition("=")
                if key.strip() == name:
                    value = rest.strip().strip('"').strip("'")
    return value


def _key():
    key = _setting("HIT_OPENROUTER_KEY") or _setting("OPENROUTER_API_KEY")
    if not key:
        raise store.HitError("no_token", "set HIT_OPENROUTER_KEY or OPENROUTER_API_KEY (or put it in HIT_HOME/.env)")
    return key


DEFAULT_RESERVE = 10.0
IMAGE_ESTIMATE = 0.20  # an upper guess for one still; image models don't advertise a per-image price


def _number(value, *, nonnegative=False):
    if isinstance(value, bool) or not isinstance(value, (int, float, str)):
        raise ValueError("expected a number")
    number = float(value)
    if not math.isfinite(number) or (nonnegative and number < 0):
        raise ValueError("expected a finite" + (" nonnegative" if nonnegative else "") + " number")
    return number


def _reserve():
    raw = _setting("HIT_OPENROUTER_RESERVE")
    try:
        return _number(raw, nonnegative=True) if raw else DEFAULT_RESERVE
    except (ValueError, OverflowError):
        raise store.HitError("invalid_payload", "HIT_OPENROUTER_RESERVE must be a finite nonnegative number") from None


def _remaining():
    """Account credit is required; a key limit can only reduce that balance."""
    try:
        credits = _call("/credits", timeout=30)["data"]
        remaining = (_number(credits["total_credits"], nonnegative=True)
                     - _number(credits["total_usage"], nonnegative=True))
        key = _call("/key", timeout=30)["data"]
        # Explicit null means unlimited. A missing field is unknown, not unlimited.
        key_left = key["limit_remaining"]
        if key_left is not None:
            remaining = min(remaining, _number(key_left))
        if not math.isfinite(remaining):
            raise ValueError("nonfinite balance")
    except (store.HitError, KeyError, TypeError, ValueError, OverflowError):
        raise store.HitError("credit_unknown", "could not read valid OpenRouter account credit and key limit, so nothing was spent") from None
    return remaining


def _guard(estimate):
    """Refuse a paid call that would leave less than the reserve. Returns (remaining, reserve) for the recipe."""
    try:
        estimate = _number(estimate, nonnegative=True)
    except (ValueError, OverflowError):
        raise store.HitError("invalid_payload", "estimated cost must be a finite nonnegative number") from None
    reserve, remaining = _reserve(), _remaining()
    if remaining - (estimate or 0) < reserve:
        raise store.HitError("over_budget",
                             f"OpenRouter credit left ${remaining:.2f}; this call (~${estimate or 0:.2f}) would go under the "
                             f"${reserve:.2f} reserve kept for others on the same credit. Use a separate HIT_OPENROUTER_KEY "
                             f"with its own credit, or lower HIT_OPENROUTER_RESERVE only if nothing else depends on it.")
    return remaining, reserve


def _call(path, body=None, *, raw=False, timeout=300):
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(API + path, data, {"Authorization": "Bearer " + _key(),
                                                        "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = response.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read()[:500].decode("utf-8", "replace")
        raise store.HitError("api_error", f"OpenRouter {exc.code}: {detail}") from None
    except (urllib.error.URLError, TimeoutError) as exc:
        raise store.HitError("network_error", f"OpenRouter: {exc}") from None
    return payload if raw else json.loads(payload)


def _data_url(path: Path):
    path = path.expanduser()
    if not path.is_file():
        raise store.HitError("file_not_found", str(path))
    kind = mimetypes.guess_type(path.name)[0] or "image/png"
    return f"data:{kind};base64," + base64.b64encode(path.read_bytes()).decode()


def _sha(path: Path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _ledger(row):
    store.append_jsonl(store.home() / "cloud-ledger.jsonl", [{"at": store.now_iso(), **row}])


def models(_args):
    listing = _call("/models")["data"]
    images = [{"id": m["id"], "per_image": m["pricing"].get("image"), "per_output_token": m["pricing"].get("completion")}
              for m in listing if "image" in (m.get("architecture", {}).get("output_modalities") or [])
              and not m["id"].startswith("openrouter/")]
    videos_raw = _call("/videos/models")
    videos_raw = videos_raw.get("data", videos_raw)
    videos = [{"id": m["id"], "seconds": m.get("supported_durations"), "aspects": m.get("supported_aspect_ratios"),
               "frames": m.get("supported_frame_images"), "prices": m.get("pricing_skus")} for m in videos_raw]
    return {"image_models": images, "video_models": videos, "defaults": {"image": DEFAULT_IMAGE, "video": DEFAULT_VIDEO}}


def image(args):
    prompt = args.prompt.strip()
    if not prompt:
        raise store.HitError("invalid_payload", "the prompt is empty")
    if len(args.ref) > 4:
        raise store.HitError("invalid_payload", "use at most four reference images")
    sent = prompt if args.keep_boilerplate else BOILERPLATE.sub("", prompt).strip()
    content = [{"type": "text", "text": sent}] + [
        {"type": "image_url", "image_url": {"url": _data_url(ref)}} for ref in args.ref]
    body = {"model": args.model, "modalities": ["image", "text"], "messages": [{"role": "user", "content": content}],
            "image_config": {"aspect_ratio": args.aspect}, "usage": {"include": True}}
    _guard(IMAGE_ESTIMATE)
    out = ext_clips._new_directory(args.out)
    started = time.time()
    reply = _call("/chat/completions", body)
    message = reply["choices"][0]["message"]
    pictures = message.get("images") or []
    cost = (reply.get("usage") or {}).get("cost")
    _ledger({"command": "cloud image", "model": args.model, "cost": cost, "out": str(out), "ok": bool(pictures)})
    if not pictures:
        raise store.HitError("api_error", "the model returned no image: " + str(message.get("content"))[:300])
    with tempfile.TemporaryDirectory(prefix=".hit-cloud-", dir=out.parent) as temp:
        staging = Path(temp) / "image"
        staging.mkdir()
        picture = staging / "image.png"
        picture.write_bytes(base64.b64decode(pictures[0]["image_url"]["url"].split(",", 1)[1]))
        digest = _sha(picture)
        media_provenance.write(picture, digest)
        recipe = {"image_sha256": digest, "model": args.model, "prompt": prompt, "prompt_sent": sent,
                  "aspect": args.aspect, "references": [{"path": str(r), "sha256": _sha(r.expanduser())} for r in args.ref],
                  "cost_usd": cost, "seconds": round(time.time() - started, 1), "ai_generated": True,
                  "model_note": (message.get("content") or "")[:300]}
        (staging / "recipe.json").write_text(json.dumps(recipe, indent=2, ensure_ascii=False) + "\n")
        ext_clips._save_directory(staging, out)
    return {**recipe, "image": str(out / "image.png"), "recipe": str(out / "recipe.json")}


def _advertised(model, seconds, resolution, audio):
    """Lowest advertised price for this clip, in USD, or None when the model's pricing can't be read."""
    listing = _call("/videos/models")
    listing = listing.get("data", listing)
    entry = next((m for m in listing if m["id"] == model), None)
    if entry is None:
        raise store.HitError("invalid_payload", f"unknown video model {model}; see hit cloud models")
    if entry.get("supported_durations") and seconds not in entry["supported_durations"] and -1 not in entry["supported_durations"]:
        raise store.HitError("invalid_payload", f"{model} supports {entry['supported_durations']} seconds")
    prices = entry.get("pricing_skus") or {}
    per_second = []
    for name, value in prices.items():
        try:
            value = float(value)
        except (TypeError, ValueError):
            continue
        if "input" in name or "continuation" in name or "reference" in name or "video_tokens" in name:
            continue
        if ("without_audio" in name) == audio and "audio" in name:
            continue
        if resolution in name or not re.search(r"\d+p|\dk", name):
            per_second.append(value / 100 if name.startswith("cents") else value)
    return round(min(per_second) * seconds, 4) if per_second else None


def clip(args):
    still = args.still.expanduser()
    if not still.is_file():
        raise store.HitError("file_not_found", str(still))
    estimate = _advertised(args.model, args.seconds, args.resolution, args.audio)
    if estimate is not None and estimate > args.max_cost:
        raise store.HitError("over_budget", f"{args.model} advertises ${estimate} for this clip, above --max-cost {args.max_cost}")
    _guard(estimate if estimate is not None else args.max_cost)
    frames = [{"type": "image_url", "frame_type": "first_frame", "image_url": {"url": _data_url(still)}}]
    if args.last:
        frames.append({"type": "image_url", "frame_type": "last_frame", "image_url": {"url": _data_url(args.last)}})
    body = {"model": args.model, "prompt": args.prompt.strip(), "duration": args.seconds, "resolution": args.resolution,
            "aspect_ratio": args.aspect, "generate_audio": args.audio, "frame_images": frames}
    out = ext_clips._new_directory(args.out)
    started = time.time()
    job = _call("/videos", body)
    while job.get("status") not in ("completed", "failed", "cancelled", "expired"):
        if time.time() - started > 1200:
            raise store.HitError("timeout", f"video job {job.get('id')} still running after 20 minutes")
        time.sleep(8)
        job = _call(f"/videos/{job['id']}")
    cost = (job.get("usage") or {}).get("cost")
    _ledger({"command": "cloud clip", "model": args.model, "cost": cost, "estimate": estimate, "out": str(out),
             "ok": job["status"] == "completed"})
    if job["status"] != "completed":
        raise store.HitError("api_error", f"video job {job['status']}: {str(job.get('error'))[:300]}")
    with tempfile.TemporaryDirectory(prefix=".hit-cloud-", dir=out.parent) as temp:
        staging = Path(temp) / "clip"
        staging.mkdir()
        video = staging / "clip.mp4"
        video.write_bytes(_call(f"/videos/{job['id']}/content?index=0", raw=True))
        digest = _sha(video)
        media_provenance.write(video, digest)
        check = None
        ffmpeg = shutil.which("ffmpeg")
        if ffmpeg:
            sheet = staging / "check.png"
            subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(video), "-vf",
                            "select='eq(n\\,0)+eq(n\\,floor(n_frames/2))+gte(n\\,n_frames-1)',scale=320:-1,tile=3x1",
                            "-frames:v", "1", str(sheet)], capture_output=True)
            if not sheet.exists():  # n_frames is not always known; fall back to time-based picks
                subprocess.run([ffmpeg, "-v", "error", "-y", "-i", str(video), "-vf",
                                f"fps=3/{args.seconds},scale=320:-1,tile=3x1", "-frames:v", "1", str(sheet)],
                               capture_output=True)
            check = "check.png" if sheet.exists() else None
        recipe = {"video_sha256": digest, "model": args.model, "prompt": args.prompt.strip(), "still": str(still),
                  "still_sha256": _sha(still), "seconds": args.seconds, "resolution": args.resolution,
                  "aspect": args.aspect, "audio": args.audio, "cost_usd": cost, "advertised_usd": estimate,
                  "wall_seconds": round(time.time() - started, 1), "ai_generated": True}
        (staging / "recipe.json").write_text(json.dumps(recipe, indent=2, ensure_ascii=False) + "\n")
        ext_clips._save_directory(staging, out)
    return {**recipe, "clip": str(out / "clip.mp4"), "check": str(out / check) if check else None,
            "recipe": str(out / "recipe.json")}


def run(args):
    if args.command != "cloud":
        return None
    if args.action == "models":
        return "cloud models", models(args), _human_models
    if args.action == "image":
        return "cloud image", image(args), _human_result
    return "cloud clip", clip(args), _human_result


def _human_models(data):
    lines = ["image models:"] + [f"  {m['id']}" for m in data["image_models"]]
    lines += ["video models:"] + [f"  {m['id']}  {m['seconds']}s  {m['prices']}" for m in data["video_models"]]
    return "\n".join(lines)


def _human_result(data):
    path = data.get("image") or data.get("clip")
    return f"{path}\n  {data['model']}  ${data.get('cost_usd')}  recipe: {data['recipe']}"
