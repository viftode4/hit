# Review one candidate in local footage

`hit clip candidate` checks a visual query against a bounded excerpt of the
original footage. Use it when you already have an approximate location or a
candidate from `hit clip scan`.

```sh
hit clip candidate-status --human
hit clip candidate-setup
hit clip candidate SOURCE.webm --start 81.8 --end 85.2 \
  --query "A skater falls off the board and ends up sitting on the road" \
  --out NEW_REVIEW_DIR
```

Or use the one-based candidate ID shown in `scan.json`.

```sh
hit clip candidate SOURCE.webm --scan SCAN_DIR/scan.json --candidate 2 \
  --query "A skater falls off the board and ends up sitting on the road" \
  --out NEW_REVIEW_DIR
```

The model is the Apache-2.0 Qwen3-VL-4B-Instruct 4-bit conversion by MLX
Community. Model revision `2fd8dacbdb8f1e54b8c005f081ec5bf79c56376b` and
MLX-VLM 0.8.1 are pinned. The model takes 3.11 GB. Use Apple Silicon macOS,
FFmpeg and uv. Hit creates an isolated Python 3.12 runtime. Setup can reuse a
full local model directory after verifying its contents against the pinned
manifest. Use `--offline` with a warm uv cache. `HIT_CLIP_CANDIDATE_CACHE` or the
command’s `--cache` option selects a different persistent cache directory.

```sh
hit clip candidate-setup --adopt-model EXISTING_MODEL_DIR --offline
hit clip candidate-status --verify
```

FFmpeg takes one observed source frame in each occupied ⅛-second bucket. It
preserves the original timeline, with zero at the source container’s starting
time. The sheet prints a yellow frame ID and white source time on each sample.
It has no audio. The offline model sees this same saved sheet. The shared Hit
inference lock is held only while loading and running the model.

Open `contact-sheet.jpg` and `candidate.json`. The receipt records source file
SHA-256, query, requested bounds, observed original-source frame times and
the model and runtime pins. `accepted` means the model supplied two ordered,
observed frame IDs. Hit converts those IDs to source times. It can still
misidentify what happened. `abstained` includes a reason and null proposed
times when the event is unclear or the model reply is invalid. The command
accepts 0.5–10 second candidates and flags durations outside the 2–7.5 second
test profile. The flag makes no prediction about accuracy.

Check the proposed span in the original footage before using `hit clip cut`.
Inspect the frames around both ends for setup and payoff, and listen when the
sound matters. For speech, use the speech clipping tools. This command reviews
one range at a time.


In the measured skate excerpt, the model proposed 83.931–84.207 s inside a
source window of 81.8–85.2 s. Those three frames show the landing and the
skater seated on the road. The approach and start of the fall occur earlier.
Use the earlier frames in the evidence sheet when the viewer needs that setup.
The model loaded in 0.87 s, answered in 2.86 s, and reported 4.18 GB peak
memory on the M4 Max. See `candidate-review-real/` in the local proof gallery.
