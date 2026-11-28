"""Optional Apple Silicon SAM 2.1 worker, run in Hit's separate MLX environment."""

from __future__ import annotations

import json
import resource
import sys
from pathlib import Path
from time import perf_counter

import mlx.core as mx
import numpy as np
from mlx_sam import SAM2VideoPredictor


def track(source: Path, output: Path, checkpoint: Path, prompts: dict) -> None:
    start = perf_counter()
    mx.reset_peak_memory()
    worker = SAM2VideoPredictor(checkpoint=checkpoint, model_id="facebook/sam2.1-hiera-tiny")
    state = worker.init_state(source)
    width, height = state["video_width"], state["video_height"]
    points = np.asarray(prompts["points"], dtype=np.float32) * np.array([width - 1, height - 1], dtype=np.float32)
    worker.add_new_points_or_box(
        state, frame_idx=0, obj_id=1, points=points, labels=np.asarray(prompts["labels"], dtype=np.int32),
    )
    prepared = perf_counter()
    frame_start = prepared
    frames = []
    previous = None
    box = np.indices((height, width), dtype=np.float32, sparse=True)
    with (output / "sam2-mask.gray").open("wb") as alpha:
        for index, objects, logits in worker.propagate_in_video(state):
            if index != len(frames) or list(objects) != [1]:
                raise RuntimeError("SAM 2.1 returned an unexpected frame or object")
            logits = logits[0, 0]
            if logits.shape != (height, width) or not np.isfinite(logits).all():
                raise RuntimeError("SAM 2.1 returned an invalid mask")
            selected = logits > 0
            pixels = int(np.count_nonzero(selected))
            overlap = 1.0
            if pixels and previous is not None:
                intersection = np.count_nonzero(previous & selected)
                overlap = float(intersection / np.count_nonzero(previous | selected))
            frame = {
                "t": index / prompts["fps"],
                "instance": int(bool(pixels)),
                "coverage": pixels / selected.size,
                "iouFromPrevious": overlap,
            }
            if pixels:
                frame["centroidX"] = float((box[1] * selected).sum() / (pixels * width))
                frame["centroidY"] = float((box[0] * selected).sum() / (pixels * height))
            # Preserve a narrow, smooth transition around the learned boundary.
            alpha.write(np.rint(np.clip(logits + 0.5, 0, 1) * 255).astype(np.uint8).tobytes())
            previous = selected if pixels else None
            frame["wallMs"] = (perf_counter() - frame_start) * 1000
            frames.append(frame)
            frame_start = perf_counter()
    if len(frames) != state["num_frames"]:
        raise RuntimeError("SAM 2.1 did not return every decoded frame")
    mx.synchronize()
    report = {
        "width": width,
        "height": height,
        "frames": frames,
        "wallSeconds": perf_counter() - start,
        "prepareSeconds": prepared - start,
        "peakRssBytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "peakMlxBytes": mx.get_peak_memory(),
    }
    (output / "sam2-metrics.json").write_text(json.dumps(report, allow_nan=False), encoding="utf-8")


if __name__ == "__main__":
    video, folder, weights, command = sys.argv[1:]
    track(Path(video), Path(folder), Path(weights), json.loads(command))
