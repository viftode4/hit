# Review a local video

```sh
hit review final.mp4 --out final-review
hit review horizontal-cut.mov --out horizontal-review --every 2 --max-cuts 6 --target-lufs -16
hit review final.mp4 --out remix-review --preview-crop 540:1920:270:0 --preview-width 180
```

The command returns `contact.jpg` as `primary`. It shows labeled frames at regular intervals and around likely cuts, with sampled RMS and peak levels along a time axis. Open `review.html` for detailed measurements and notes. Both views use the source image's framing. Review exact frame timestamps in `samples[].seconds` and intended sampling times in `samples[].reasons`. A scene score marks a visual change. Light changes, fast motion and gradual transitions can affect detection.

`--preview-crop WIDTH:HEIGHT:X:Y` adds a crop simulation in `review.html` at the same sample times while retaining the full frames and contact sheet. The rectangle uses source pixels after display rotation. `--preview-width` controls the image width in pixels and defaults to 360. The example simulates the center half of a 1080×1920 source, displayed in a 180 px panel. Check the actual platform crop and overlays in the publishing preview.

`--every` defaults to 1 second and widens automatically to keep a long clip scannable. `--max-cuts` defaults to 8 and accepts 0–20. When the clip has more detected changes, the tool samples the strongest change in each consecutive group across the timeline. Each selected neighborhood requests frames before, at and after the change. Nearby requests can share a frame.

`report.json` records the existing `hit check` measurements for any aspect ratio, primary stream decode status, audio measurements and relative frame paths. Audio uses primary-track integrated loudness (LUFS), true peak (dBTP), and windowed RMS/sample peak (dBFS). Status distinguishes an absent audio stream, digital silence, measured audio, and unavailable measurement. The command exits successfully when the export passes and all present primary streams decode. A measured failure exits nonzero with `error.code` set to `review_failed`. The report, review page, and available contact sheet remain on disk. Their paths and summary warnings are in `error.details`. Stills are rejected as `invalid_media`.

The report flags a black opening frame, near-black picture lasting at least 0.25 seconds, nearly static picture lasting at least one second, silence, and peaks that reach or exceed full scale. A measured mix more than `--quiet-margin` (default 4 LU) below `--target-lufs` (default −14 LUFS) gets a quiet-mix note. The target is an editable creative reference. Static images, dark openings, and quiet music can be deliberate editorial choices. Their notes leave the export and decode results independent.

`agent-notes.json` starts with the measured warnings. Enter timestamped observations in `observations`, changes in `changes`, and the reviewer decision in `ready_to_share`. The command requires a new output directory to preserve older notes. The source is read locally and remains untouched.

## Try with a test clip

In a fresh directory with FFmpeg and ffprobe installed, create a four-second
vertical test pattern with a tone.

```sh
ffmpeg -hide_banner -loglevel error \
  -f lavfi -i testsrc2=size=1080x1920:rate=30 \
  -f lavfi -i sine=frequency=440:sample_rate=48000 \
  -t 4 -c:v libx264 -preset ultrafast -c:a aac -movflags +faststart clip.mp4
hit check clip.mp4 --human
hit review clip.mp4 --out clip-review --preview-crop 1080:1440:0:240 --preview-width 288
```

Open `clip-review/review.html` for the full samples and a centered 3:4 crop
at 288 pixels wide. `clip-review/contact.jpg` contains the full-frame
contact sheet and audio timeline. The test tone can trigger a quiet-mix
note while the export passes.
