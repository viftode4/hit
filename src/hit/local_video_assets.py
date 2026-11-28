"""Resumable acquisition of the pinned models used for local video generation."""

from __future__ import annotations

import argparse
import concurrent.futures
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit


MANIFEST = Path(__file__).with_name("local_video_models.json")
DEFAULT_CACHE = Path.home() / ".local/share/hit/vendor/local-video"
CHUNK_BYTES = 32 * 1024 * 1024
TRANSFER_WORKERS = 24
REDIRECT_BYTES = 64 * 1024
CONTENT_RANGE = re.compile(rb"(?im)^content-range: bytes (\d+)-(\d+)/(\d+)\r?$")
HF_ORIGIN = "https://huggingface.co"


@dataclass(frozen=True)
class ModelFile:
    path: str
    bytes: int
    sha256: str
    url: str


def model_files(model: str) -> list[ModelFile]:
    specs = json.loads(MANIFEST.read_bytes())
    rows = specs["wan"] + specs["ltx"] if model == "all" else specs[model]
    return [ModelFile(**row) for row in rows]


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verified(path: Path, model_file: ModelFile) -> bool:
    return path.is_file() and path.stat().st_size == model_file.bytes and sha256(path) == model_file.sha256


def file_parts(cache: Path, model_file: ModelFile) -> list[tuple[Path, int, int]]:
    folder = cache / ".partial" / model_file.sha256
    folder.mkdir(parents=True, exist_ok=True)
    return [
        (folder / f"{start:012d}.part", start, min(start + CHUNK_BYTES, model_file.bytes))
        for start in range(0, model_file.bytes, CHUNK_BYTES)
    ]


def _recover_attempt(model_file: ModelFile, part: Path, start: int, stop: int, whole_file: bool = False) -> int:
    """Append only the missing suffix of a previously accepted HTTP response."""
    attempt = part.with_suffix(".incoming")
    headers = part.with_suffix(".headers")
    have = part.stat().st_size if part.is_file() else 0
    received = attempt.stat().st_size if attempt.is_file() else 0
    matches = CONTENT_RANGE.findall(headers.read_bytes()) if headers.is_file() else []
    if matches:
        offset, last, total = map(int, matches[-1])
        accepted = start <= offset <= start + have and last == stop - 1 and total == model_file.bytes
    else:
        offset = start
        # HF serves small regular Git objects as a full 200 response.
        accepted = whole_file and start == 0 and stop == model_file.bytes and received == stop
    if accepted and offset + received <= stop:
        skip = start + have - offset
        if received > skip:
            with part.open("ab") as dest, attempt.open("rb") as src:
                src.seek(skip)
                shutil.copyfileobj(src, dest)
            have += received - skip
    attempt.unlink(missing_ok=True)
    headers.unlink(missing_ok=True)
    return have


def download_part(model_file: ModelFile, part: Path, start: int, stop: int, endpoint: str | None) -> int:
    """Keep received bytes after a stall or restart and request only the missing suffix."""
    needed = stop - start
    attempt = part.with_suffix(".incoming")
    headers = part.with_suffix(".headers")
    have = _recover_attempt(model_file, part, start, stop)
    if have > needed:
        raise ValueError(f"Oversize partial file {part}")
    failures = 0
    while have < needed:
        offset = start + have
        url = model_file.url
        if endpoint and failures < 2 and url.startswith(HF_ORIGIN + "/"):
            url = endpoint + url[len(HF_ORIGIN):]
        command = [
            "curl", "--fail", "--location", "--silent", "--show-error", "--connect-timeout", "15",
            "--speed-limit", "64", "--speed-time", "90",
            # Curl applies this limit to redirect bodies too. Tiny pinned files
            # can be smaller than the Hub's redirect and still have an exact hash.
            "--max-filesize", str(max(REDIRECT_BYTES, stop - offset)),
            "--range", f"{offset}-{stop - 1}",
            "--dump-header", str(headers), "--output", str(attempt), url,
        ]
        result = subprocess.run(command, capture_output=True)
        previous = have
        have = _recover_attempt(model_file, part, start, stop, whole_file=result.returncode == 0)
        if have > previous:
            failures = 0
        else:
            failures += 1
            if failures == 6:
                detail = result.stderr.decode(errors="replace").strip().splitlines()
                cause = f" ({detail[-1]})" if detail else ""
                raise RuntimeError(f"Could not finish {model_file.path} bytes {start}-{stop - 1}{cause}. Re-run setup to resume.")
            time.sleep(min(2 ** failures, 8))
    return needed


def assemble_file(cache: Path, model_file: ModelFile, parts: list[tuple[Path, int, int]]) -> None:
    target = cache / model_file.path
    target.parent.mkdir(parents=True, exist_ok=True)
    assembled = target.with_name(f".{target.name}.joining")
    with assembled.open("wb") as dest:
        for part, _, _ in parts:
            with part.open("rb") as source:
                shutil.copyfileobj(source, dest, length=1024 * 1024)
    if not verified(assembled, model_file):
        assembled.unlink()
        raise RuntimeError(f"Hash mismatch for {model_file.path}. Cached ranges are under {parts[0][0].parent}.")
    assembled.replace(target)
    for part, _, _ in parts:
        part.unlink()
    parts[0][0].parent.rmdir()


@contextmanager
def cache_lock(cache: Path, name: str):
    import fcntl

    cache.mkdir(parents=True, exist_ok=True)
    with (cache / name).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def _transfer_bytes(records: dict) -> int:
    bytes_received = 0
    for parts in records.values():
        for part, start, stop in parts:
            sizes = 0
            for path in (part, part.with_suffix(".incoming")):
                try:
                    sizes += path.stat().st_size
                except FileNotFoundError:
                    pass
            bytes_received += min(sizes, stop - start)
    return bytes_received


def pull_models(cache: Path, model: str, workers: int = TRANSFER_WORKERS, endpoint: str | None = None) -> None:
    pull_files(cache, model_files(model), workers, endpoint)


def pull_files(cache: Path, files: list[ModelFile], workers: int = TRANSFER_WORKERS,
               endpoint: str | None = None) -> None:
    if endpoint:
        endpoint = endpoint.rstrip("/")
        parsed = urlsplit(endpoint)
        if parsed.scheme != "https" or not parsed.netloc or parsed.username or parsed.path or parsed.query or parsed.fragment:
            raise ValueError("The Hugging Face endpoint must be an HTTPS origin without a path or credentials")
    with cache_lock(cache, ".download.lock"):
        groups = {}
        for item in files:
            if not verified(cache / item.path, item):
                groups.setdefault(item.sha256, []).append(item)
        missing = [items[0] for items in groups.values()]
        bytes_total = sum(item.bytes for item in missing)
        if not missing:
            print("All pinned model files are verified.", file=sys.stderr, flush=True)
            return
        records = {item: file_parts(cache, item) for item in missing}
        outstanding = {item: len(parts) for item, parts in records.items()}
        print(f"Preparing {bytes_total:,} bytes across {len(missing)} files with {workers} connections", file=sys.stderr, flush=True)
        if endpoint:
            print(f"Using {endpoint} with Hugging Face origin fallback. SHA-256 verification remains required.", file=sys.stderr, flush=True)
        started = time.monotonic()
        last_progress = started
        already_received = _transfer_bytes(records)
        verified_bytes = 0
        transfer_queue = (
            (item, part, start, stop)
            for item, parts in list(records.items())
            for part, start, stop in parts
        )
        pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
        jobs = {pool.submit(download_part, item, part, start, stop, endpoint): item
                for item, part, start, stop in islice(transfer_queue, workers)}
        try:
            while jobs:
                done, _ = concurrent.futures.wait(jobs, timeout=15, return_when=concurrent.futures.FIRST_COMPLETED)
                for job in done:
                    item = jobs.pop(job)
                    job.result()
                    outstanding[item] -= 1
                    if outstanding[item] == 0:
                        assemble_file(cache, item, records[item])
                        for alias in groups[item.sha256][1:]:
                            target = cache / alias.path
                            target.parent.mkdir(parents=True, exist_ok=True)
                            stage = target.with_name(f".{target.name}.joining")
                            shutil.copyfile(cache / item.path, stage)
                            stage.replace(target)
                        del records[item]
                        verified_bytes += item.bytes
                        print(f"Verified {item.path} ({item.bytes:,} bytes)", file=sys.stderr, flush=True)
                    replacement = next(transfer_queue, None)
                    if replacement:
                        new_item, part, start, stop = replacement
                        jobs[pool.submit(download_part, new_item, part, start, stop, endpoint)] = new_item
                now = time.monotonic()
                if now - last_progress >= 15 or not jobs:
                    bytes_received = verified_bytes + _transfer_bytes(records)
                    speed = max(0, bytes_received - already_received) / 1e6 / (now - started)
                    print(f"{bytes_received:,}/{bytes_total:,} bytes received ({speed:.2f} MB/s)", file=sys.stderr, flush=True)
                    last_progress = now
        finally:
            pool.shutdown(cancel_futures=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", choices=["wan", "ltx", "all"])
    parser.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    parser.add_argument("--workers", type=int, choices=range(1, 41), default=TRANSFER_WORKERS, metavar="1–40")
    parser.add_argument("--hf-endpoint", help="Optional HTTPS Hugging Face mirror for public weights")
    args = parser.parse_args()
    try:
        pull_models(args.cache.expanduser().resolve(), args.model, args.workers, args.hf_endpoint)
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
