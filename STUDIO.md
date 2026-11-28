# Hit Studio

Use `hit compose` for agent-led editing and return the finished video.
Run `hit studio --demo` for a browser preview of the Paris project, or `hit studio --project NAME`
to start an edit. Use **Import** for a video, photo or generated asset.
On video, **Find** shows motion peaks with frames and source times. Pick a
candidate and adjust its in and out points. Add more shots to build the sequence.
Each shot has separate framing, title, effect and strength. The monitor can
play the source, selection, sequence or finished export.

## Shader choices

| Effect | What it does | Where it works |
|---|---|---|
| Prism | Separates red and blue toward the edges with a drifting optical center. The dispersion grows then recedes across the shot. | Lens distortion on an insert, an abstract render or an action cut. |
| Liquid Glass | Two moving refraction waves offset pixels and a warm caustic pattern travels through the image. | Animated artwork, reflections, abstract animation and stills. |
| Impact Pulse | An expanding, aspect-corrected lens ring briefly displaces the image around the action. A narrow highlight follows it. | Start the shot shortly before an impact so the ring arrives at the payoff. |
| Light sweep | A soft diagonal reflection travels over a still while the full photo can stay in frame. | Still photos, including an image edited by a local model. |

The lens shaders use paired WebGL and Metal implementations. The browser
uses the source texture and an approximate blurred background. Export applies
the shader to the actual 1080 × 1920 frame before drawing the title. Source
audio survives the shader pass. The Mac needs Swift command-line tools, Metal
and the same FFmpeg used by Hit. The renderer caches the compiled Swift worker.

The individual Metal passes took roughly two to three seconds warm on a
3.10-second Paris shot on an M4 Max. All three passed the nine Hit export
checks. On an audible test, the shader pass preserved the normalized input
AAC bitstream. Chrome tests verified actual changed shader pixels at nonzero
strength and playback through a multi-shot sequence.

## Moving mattes

Use the default Vision backend when an isolated foreground stands out and you
want a quick cutout. Seed coordinates run from 0 to 1, with the origin at
the top left of the trimmed video's first frame. The SAM 2.1 backend can pick
a specific part or object, and accepts repeated positive and negative points.
Use RVM for one person with moving hair or motion blur. RVM predicts continuous
human alpha and uses the whole frame, with no click required.

```sh
hit effect matte-setup --backend sam2
hit effect matte singer.mp4 --out out/singer-matte --start 1.8 --end 6 \
  --backend sam2 --x .64 --y .49 --positive .645,.345 --positive .631,.69 \
  --negative .75,.5 --title PARIS --lossless

hit effect matte-setup --backend rvm
hit effect matte windy-hair.mp4 --out out/hair-matte --start .75 --end 4.75 \
  --backend rvm --title 'AFTER THE WIND' --lossless
```

Check `selection.png` for Vision and SAM 2.1. It shows the first analyzed frame
with the matte in cyan, inclusion points in yellow and exclusion points in coral.
The report includes first-frame coverage and the largest other region on that
frame when Vision detects more than one. Adjacent-mask overlap measures
consistency, so a high score can persist on the wrong object. Hit saves the matte
and report on flagged runs. A request that tracks zero frames or withholds a
requested title exits with `matte_needs_review`. Read the saved paths and reasons
in `error.details`. For Vision or SAM, put the point on the intended subject
in the preview and retry to a new directory. Change the trim or framing when
the subject enters late or the mask spills into the background.

Standalone matte files are silent at 24 fps. Vision's mask fits inside
640 × 640 pixels and SAM 2.1's inside 1024 × 1024. RVM crops the mask to the
picture area of its 1280 × 720 input. The default matte format is MP4.
`--lossless` writes 8-bit grayscale FFV1 in Matroska. A successful
`occlusion.mp4` keeps the source aspect ratio, fits inside 1920 × 1920 at 24 fps
and carries the first source audio track as AAC when present.

SAM 2.1 works on up to six seconds per shot and has
a separate Apple Silicon MLX runtime. The SAM 2.1 checkpoint is Apache-2.0.
The `mlx-sam` 0.3.0 wheel and its source repository do not declare a runtime
license. Hit installs the wheel separately.
[SAM 2.1 weights](https://huggingface.co/avbiswas/sam2.1-hiera-tiny-mlx-8bit)
· [MLX wheel](https://pypi.org/project/mlx-sam/0.3.0/)
· [MLX source](https://github.com/avbiswas/sam2-mlx)

RVM uses the original v1.0.0 MobileNetV3
1280 × 720 FP16 `.mlmodel` export with CPU and Neural Engine. Hit verifies
the bytes of optional weights during setup. The RVM executable is Hit Swift
using Core ML. The checkpoint's embedded metadata identifies Shanchuan Lin and
Apache License 2.0. The upstream training repository identifies its code as
GPL-3.0. [RVM tagged model](https://github.com/PeterL1n/RobustVideoMatting/releases/tag/v1.0.0) · [RVM repository license](https://github.com/PeterL1n/RobustVideoMatting/blob/master/LICENSE)

SAM 3.1 is a candidate for selecting the subject by text when a point also
hits an overlapping object. The MIT-licensed `mlx-vlm` 0.4.3 package includes
a text-prompt video tracking command. The public 3.49 GB MLX conversion
identifies Meta's checkpoint as its source. Meta's checkpoint requires Hugging
Face approval. The SAM License requires its terms to accompany redistribution
of the original weights and derivatives. A local video quality comparison is
pending. [Pinned MLX conversion](https://huggingface.co/mlx-community/sam3.1-bf16/tree/a992e302ea9b0f03f41dfd93414a4fd0e818f65b)
· [SAM License](https://huggingface.co/facebook/sam3.1/blob/main/LICENSE)

## Browser and agent handoff

Each export contains the checked MP4, a Hit edit JSON and a vedit project.
A single-video edit also includes the Shotcut trim against the full original.
Keep those sources available. vedit preserves the shot order, trims, framing
mode and source audio. Hit's edit retains its titles and effect parameters.

An agent can prepare a small edit and render a finished MP4 directly.

```json
{
  "version": 1,
  "shots": [
    {
      "source": "footage.mov",
      "start": 3.2,
      "end": 6.3,
      "fit": "fill",
      "title": "",
      "effect": "impact",
      "strength": 0.65,
      "reframe": [{"at": 0, "x": 0.4, "y": 0.5}, {"at": 1.2, "x": 0.6, "y": 0.5}],
      "fade_out": 0.15
    }
  ]
}
```

```sh
hit compose edit.json --dry-run
hit compose edit.json --out out/finished-cut
hit compose edit.json --out out/revised-cut --cache-dir out/compose-cache
```

Relative sources in an edit resolve next to that file. Crop keyframes use
seconds relative to the selected shot, with coordinates from 0 to 1 over
the available crop travel. Hit eases between points. Set `mute: true` for
a deliberate silent shot. An optional `fade_out` gives the audio tail in
seconds. The finished MP4 uses these settings. The vedit and Shotcut files
are rough cuts with the source media available for later editing.
The browser can open the same recipe with `hit studio --project review --edit edit.json`.
Browser changes are
kept for the project in that browser. Export to create the portable edit.
Rough-cut downloads reference the originals. The MP4 is the finished version.

Pass the same `--cache-dir` on successive renders to reuse checked, lossless
shot intermediates. Changes to the sequence transition, global look, and sound
mix can reuse unchanged shots. Changing source bytes, a trim, the shot's look,
or a subject prompt rebuilds that shot. The final MP4 and timelines are built
for each edit. The CLI result and `render-report.json` give cache hits and
misses. Dry runs do not populate the cache. Hit writes cache files under
`compose-shots-v1` in the chosen directory. Use a local scratch location and
remove that subdirectory between runs when you want the disk space back.

## Preview individual effects

`hit effect transition A.mp4 B.mov --out CUT.mp4` accepts original videos with
known durations. It validates both trims before encoding and normalizes framing
and frame rate. Whip uses a directional blur and a moving seam between the shots.
Watch the midpoint on thin, high-contrast details and the cadence on the cut.

Film is a subtle grade at its default strength of 0.55. Compare the same frame
at strength 0 and 0.55 before judging it by a thumbnail. The Film Burn shader
adds a visible moving light leak when that is the intended effect.

Speed Ramp retimes a 30 fps intermediate and exports at 30 fps. Slow spans
reuse its frames, so aggressive slowdowns can look stepped. Decide from
playback at the intended speed.

## Combine effects in a command-line edit

Run `hit effect setup parallax` once to prepare local still animation. On macOS,
Vision is the default subject matte. The speed ramp needs FFmpeg and Rubber Band for
audible footage. All the processing runs locally. See [parallax setup](PARALLAX.md)
for model overrides and installation details.

The following recipe uses the files next to `out/media-tools-bench/composed/compose.json`
in `~/.local/share/hit`. The audio in `ramp-source.mov` and `test-bed.wav` consists
of test tones. Replace those files with your footage and chosen sound bed for a
production edit. The recipe uses the parallax installation prepared by
`hit effect setup parallax`.

```json
{
  "version": 1,
  "shots": [
    {
      "source": "ramp-source.mov", "start": 0.8, "end": 4.6, "fit": "pad",
      "speed_ramp": [
        {"at": 0, "speed": 0.85}, {"at": 1.2, "speed": 0.60},
        {"at": 2.8, "speed": 1.40}, {"at": 3.8, "speed": 1.0}
      ],
      "transition": {"effect": "whip", "seconds": 0.65, "strength": 0.72}
    },
    {
      "source": "../../paris-carousel-edit/slides/03.mp4", "start": 1.8, "end": 6, "fit": "fill",
      "title": "PARIS", "subject": {"x": 0.76, "y": 0.46},
      "look": {"effect": "film", "strength": 0.54}
    },
    {
      "source": "../../paris-carousel-edit/slides/09.jpg", "start": 0, "end": 3, "fit": "pad",
      "parallax": {"strength": 0.008}
    }
  ],
  "look": {"effect": "film", "strength": 0.18},
  "mix": {"source_gain_db": -9, "tracks": [
    {"source": "test-bed.wav", "at": 0, "start": 0, "end": 11,
     "gain_db": -16, "fade_in": 0.15, "fade_out": 0.7}
  ]}
}
```

```sh
cd ~/.local/share/hit/out/media-tools-bench/composed
hit compose compose.json --dry-run
hit compose compose.json --out next-render
```

Use `hit schema` and read its `compose` object for a copyable recipe, field
ranges and the exact effect names from this build. `hit compose --help` also
includes the example and the common constraints. To save the example directly:

```sh
hit schema | jq '.data.compose.example' > EDIT.json
hit compose EDIT.json --dry-run
```

- Speed points use source seconds from the start of the trim. They must span
  the whole trim. `speed` ranges from 0.25 to 4 and `1` is original speed.
  The transition belongs to the outgoing shot and overlaps the next shot.
  Hit rounds overlap and shot lengths to 30 fps frames.
  Choose `"effect": "gridflip"` for a perspective tile flip. The same style
  is available through `hit effect transition LEFT RIGHT --style gridflip --out NEW.mp4`.
- `subject` needs title text. The default Vision backend uses `x` and `y`
  on the **framed** first portrait frame, with the top-left at `(0, 0)`.
  Use `{"backend": "rvm"}` for human alpha from the whole frame.
  SAM 2.1 uses `backend: "sam2"`, the initial `x` and `y`, and optional
  `positive` and `negative` arrays of `{ "x": 0.5, "y": 0.6 }` objects.
  SAM tracks up to six seconds, and Vision and RVM up to 30 seconds. Run
  `hit effect matte-setup --backend sam2` or `--backend rvm` once for the
  optional local workers. If tracking needs review, compose reports
  `matte_needs_review`. On success, inspect `subject-XX.json` and the edges
  on the final video.
- A shot's `effect` and `look` run in that order after retiming and before
  its title or transition. Top-level `look` applies to the entire sequence,
  including transitions and titles. Use a shot `look` with
  `{"effect": "afterimage", "strength": 0.38}` for a motion trail scoped to
  that shot.
- `{"look": {"effect": "zoom-burst", "strength": 0.45}}` builds from 20% to
  50% of the retimed shot and fades by 80%. To move that peak, center a short
  shot around the action before attaching the look.
- Set `{"parallax": {"strength": 0.024}}` on a still for the same displacement
  as `hit effect parallax --motion visible`. Compose accepts a numeric
  `strength` from 0 to 0.05.
- A track in `mix` uses `at` for the final timeline position and `start`/`end`
  for its own trim. Gain is in dB. Fades and timing are in seconds. The source
  audio and additional tracks are mixed and limited in the final export.

The effects use lossless temporary picture files and PCM audio internally.
The final MP4 uses H.264 and AAC. The matte analysis proxy is separate from
the picture pipeline. `render-report.json` has the measured stages, frame
counts and subject diagnostics. Use the bundle's `edit.json` for a faithful
rerender. The browser and vedit can show the source sequence as a rough cut.

### Mix against a finished picture

Use `hit mix MIX.json --out NEW.mp4` to adjust sound while copying the original
picture packets. Save this example beside `picture.mp4` and `bed.wav`. The bed
needs to be at least 0.8 seconds long.

```json
{
  "video": "picture.mp4",
  "tracks": [
    {"source": "bed.wav", "at": 0, "gain_db": -18, "fade_in": 0.2, "fade_out": 0.6}
  ]
}
```

The finished video's audio stays at unity gain by default. Set `source_gain_db`
to adjust it or `mute_source: true` to turn it off. If a track explicitly uses
the video file, its trim, placement and gain control the original audio.
Each requested fade-out ends at the earlier of the track trim and picture end.
The same timing applies to additional tracks in a compose edit's `mix` object.
Standalone tracks are placed relative to the first picture. Original audio
retains its source timing, including any sound before the first picture.
See `hit mix --help` and `hit schema` for the example and field descriptions.

## Stabilize handheld footage

Install Gyroflow 1.7 or later in Applications. Then run
`hit effect stabilize FOOTAGE --out STABILIZED.mp4` and use that working
clip in the edit. Gyroflow estimates camera motion from the video. Hit keeps
the source frame count and displayed resolution. It copies AAC audio and
converts audio that MP4 cannot carry. Gyroflow may zoom or crop the edges to
hold the stabilized frame. Review framing around faces and moving subjects.
Pass `--tracking dis` when the footage has few useful corners.
[Gyroflow releases](https://github.com/gyroflow/gyroflow/releases/tag/v1.7.0) · [Optical tracking options](https://docs.gyroflow.xyz/advanced-usage/command-line-cli)

## What we checked on GitHub

- **vedit / EditorVideo AI** was exercised on an actual Paris sequence. Its
  native project format reopened the same still and two source trims at full
  precision and rendered in a temporary install of vedit 0.6.0. This is the
  full-editor handoff shipped by Studio. Stock vedit 0.6.0 sends
  `-filter_complex_script`, which FFmpeg 9 removed. The render test used
  a temporary wrapper translating that option to `-/filter_complex`.
  [Repo](https://github.com/metiutek/editorvideo-ai) · [Pinned package](https://pypi.org/project/vedit-mcp/0.6.0/)
- **Cutline** implements a real browser timeline over WebCodecs and lets an
  agent group trim, move and split operations into one undoable edit.
  **Editly** exposes an end-to-end edit as a JSON file. Studio follows the
  editable recipe pattern and keeps encoding behind the file-based handoff.
  [Cutline scripting](https://github.com/vjeux/video-editor#timeline-scripting) · [Editly recipes](https://github.com/mifi/editly/tree/master/examples)
- **MakeMyClip** has a local CLI, MCP and browser timeline over whisper.cpp
  and FFmpeg. Its contact-sheet check for potentially clipped words is the
  strongest lead for speech edits. **Shardreel** ranks audio, motion and
  speech together. Studio currently ranks visual motion.
  [MakeMyClip](https://github.com/MakeMyClip/editor) · [Shardreel](https://github.com/shardreel/clipforge)
- **OpenCut** labels the current main repo as a rewrite and points to
  OpenCut Classic for its earlier editor. **LosslessCut** is useful for fast
  bitstream cuts and source range files. Lens effects require rendering new
  pixels. [OpenCut status](https://github.com/OpenCut-app/OpenCut#status) · [LosslessCut CLI](https://github.com/mifi/lossless-cut/blob/master/docs/cli.md)
- **LTX 2.3 on Apple Silicon** can be run independently and its video imported
  into Studio. We installed and checked the upstream MLX CLI. Downloading the
  selected model and text encoder was a separate ~27 GB operation, paused
  because of measured download speed. No local text-to-video speed or quality
  claim comes from that setup. To verify the actual generated-footage workflow,
  we imported two LTX 2.3 outputs from Microsoft's public benchmark, rendered
  Liquid Glass over Ferrofluid and Magnet and Prism over City of Glass, and
  fully decoded both 1080 × 1920 exports. The benchmark files keep their source
  URLs, checksums, and license beside the media on this Mac.
  [MLX runtime and options](https://github.com/dgrauet/ltx-2-mlx) · [Microsoft AVGen-Bench](https://huggingface.co/datasets/microsoft/AVGen-Bench)
