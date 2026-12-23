# hit

Agent-first command-line toolset for social media work, Instagram first. It
reads an account through Instagram's official API, says what worked and why,
looks at what works for others, prepares video, and publishes only what its
owner approved. It is Python standard library
only, one JSON object per command, `--human` for a readable view.

## What it prints

A landscape test clip fails the Reel check; the rendered file passes
(real output, `--human`, FFmpeg 9.0.2, commit 1175a32):

```text
$ hit check clip.mp4 --human
FAIL  clip.mp4
  640x360  25.0 fps  4.0 seconds  0.07 MB
  FAIL  faststart
  !     9:16 is recommended; this video's aspect ratio differs

$ hit render clip.mp4 --out reel.mp4 --text "hello"
$ hit check reel.mp4 --human
PASS  reel.mp4
  1080x1920  30.0 fps  4.0 seconds  0.32 MB
  pass  video_codec, frame_rate, width, audio_codec, duration, file_size, faststart
```

```sh
uv tool install git+https://github.com/viftode4/hit   # or, from a clone: uv tool install .
hit schema                    # every command
hit doctor --human            # local production tools and exact setup commands
```

### Try it in a minute, no account needed

With `ffmpeg` and `ffprobe` on PATH, use your own `clip.mp4` or
[generate a test clip](REVIEW.md#try-with-a-test-clip).

```sh
hit check clip.mp4 --human              # does it meet Instagram's Reel requirements? (codec, size, fps, faststart...)
hit render clip.mp4 --out reel.mp4 --text "hello"   # 1080x1920, 30 fps, H.264/AAC, faststart, burned-in label
hit check reel.mp4 --human              # PASS
hit review reel.mp4 --out reel-review
```

Open `reel-review/review.html` to see frames around cuts, audio levels and
timed warnings. The [review guide](REVIEW.md) shows how to add a phone-size
crop preview.

`hit render` was tested with FFmpeg 9. Older builds such as FFmpeg 6.1 on
Ubuntu 24.04 can leave the audio one AAC frame longer than the picture.

### With your own Instagram account

Reading insights, scouting other public accounts and publishing need a token
from a Meta app using the Instagram API with Instagram Login (a professional,
i.e. Business or Creator, account). Put it in the environment as
`IG_ACCESS_TOKEN` or in `~/.config/kit/IG_ACCESS_TOKEN`, then:

```sh
hit sync --account YOUR_HANDLE --check      # confirms the token reaches the account; prints followers
hit sync --account YOUR_HANDLE              # posts and their insights, stored locally
hit audit --account YOUR_HANDLE --human     # what worked with non-followers and why
hit scout account --account YOUR_HANDLE --target OTHER_PUBLIC_HANDLE   # what works for someone else
```

Publishing is gated: `hit queue add` then `hit queue approve --said "..."`
records the owner's yes for that exact file and caption before `hit publish`.

`hit doctor` reports which capabilities are ready, need setup, are partly
installed, or are unavailable on this host. The JSON includes binary paths,
model sizes and pins, and the setup command for each optional Hit backend.
It checks the actual FFmpeg on PATH and the binary Hit selects. Use
`hit doctor --locale en-US --human` to see the Apple SpeechAnalyzer asset
status for a specific locale. The English Parakeet and multilingual Whisper
MLX checks verify the exact local model files before reporting readiness.
The command doesn't use an account, download models, or open media.

## Generate with cloud models

`hit cloud image` and `hit cloud clip` make stills and short clips with paid OpenRouter
models (any host, no GPU), with a cost guard, a recipe and a ledger for every call. See
[CLOUD.md](CLOUD.md).

## Compose a sequence

`hit compose EDIT.json --out NEW_DIRECTORY` builds a checked MP4 and
editable project files from source trims, crop keyframes, titles, and
effects. `hit compose EDIT.json --dry-run` validates and shows the edit.
See the [recipe format](STUDIO.md).

`hit mix MIX.json --out NEW.mp4` edits sound against a finished picture.
See the [standalone mix recipe](STUDIO.md#mix-against-a-finished-picture).

`hit sound status` reports which local music, effects, beat detection, voice
and stem-separation backends are available. Generate a bed with
`hit sound music --backend ace --prompt "soft brushed drums and piano" --seconds 10 --out score`.
Use `hit sound beats score/bed.wav --every bar --fps 30` for edit points, or
`hit sound check FINAL.mp4` to measure the finished mix. Sound results can
feed other stages in a [saved pipeline](PIPELINE.md).


`hit graphics setup` installs the pinned local HyperFrames runtime.
`hit graphics render PROJECT --out FILE.mp4` renders HTML motion graphics
with Chrome and FFmpeg. See the [authoring example](GRAPHICS.md).

Use `hit pipeline RECIPE.json --out DIR` to save discovery, selection, editing
and review as a single editable recipe. Reruns reuse matching steps. See the
[pipeline format and example](PIPELINE.md).

## Interactive preview

`hit studio` opens the local browser editor. `hit studio --demo` loads the
Paris project on the machine where the footage lives. Import video or stills,
find motion peaks, trim at the source playhead, arrange shots, add titles,
and adjust effects. Preview the sequence and export a checked portrait MP4.
The editor also saves an edit JSON and a vedit project, plus a Shotcut source
timeline for single-video trims.

Name a project with `--project NAME`. Add source files with repeated
`--source PATH` flags. Open a saved edit or an agent-prepared plan with
`hit studio --project NAME --edit EDIT.json`. Studio stores project media
and exports under `HIT_HOME/out/studio/NAME/`.

Prism, Liquid Glass and Impact Pulse preview in WebGL and render using Metal
on macOS with Swift command-line tools. The still-photo light sweep uses
FFmpeg. See [Studio tests and GitHub projects](STUDIO.md).

## Generate footage from a still

`hit generate status` lists Apple Silicon runtimes and model files.
`hit generate setup --model wan` installs pinned files for local generation.
`hit generate clip IMAGE --model wan --prompt TEXT --out DIRECTORY`
exports a clip and a reproducibility receipt. See the
[model sizes, terms and commands](GENERATE.md).

## Edit a still with Qwen

`hit image status` lists the local ComfyUI and model paths. Run `hit image
setup` on Apple Silicon macOS to prepare Qwen Image Edit 2511. Setup verifies
existing weights and reuses the pinned ComfyUI installation when it matches.
A fresh install uses `uv`, Git and curl. The four model files total 31 GB,
and assembly needs up to 21 GB of additional free space. Repeat an interrupted
setup to resume the transfer. Use `hit image setup --offline` when the
required files and Python packages are already local. Hit stores a fresh
installation under `HIT_HOME/vendor/qwen/`.

```sh
hit image edit --ref PHOTO.jpg --prompt "Shift the light toward warm dusk" \
  --seed 2511 --out NEW_DIRECTORY
```

Editing starts a private localhost ComfyUI for each edit, saves the PNG and
recipe, and stops its worker on success or failure to release model memory.
Use `hit image edit` so the job acquires the shared lock. Wait for jobs on an
older ComfyUI at port 8288 to finish before starting another edit.
The default canvas follows the first reference's displayed aspect ratio,
rounded to multiples of 16 at about one megapixel or less. Set one dimension
to scale along that aspect ratio. Set both dimensions for an exact canvas
and center crop.
Use up to three `--ref` inputs. `--full` switches to the slower
workflow without the four-step LoRA. Keep the source and compare texture
and details with the output. [ComfyUI Qwen template](https://docs.comfy.org/tutorials/image/qwen/qwen-image-edit)
· [Qwen 2511 model card](https://huggingface.co/Qwen/Qwen-Image-Edit-2511)

The pinned Qwen and Lightning weights are Apache-2.0. The local
ComfyUI runtime uses GPL-3.0, and its reference workflow template uses MIT.
[ComfyUI license](https://github.com/Comfy-Org/ComfyUI/blob/e9afbccc2669677076feb08e52658f129cd8c12b/LICENSE)
· [Workflow template repository](https://github.com/Comfy-Org/workflow_templates)
· [Lightning weights](https://huggingface.co/lightx2v/Qwen-Image-Edit-2511-Lightning)

### Shared inference queue

On macOS, Qwen edits, Wan/LTX generation, and SAM 2.1 and RVM matte inference
take turns under a per-user lock at
`~/.local/share/hit/media-heavy-inference.lock`. A queued command prints the
current holder and wait time on stderr where available. After two hours it
returns `media_lock_timeout`. Set `HIT_MEDIA_LOCK_TIMEOUT` to change that wait
in seconds. After acquisition, Hit checks system memory pressure and available
memory. If memory is low, it checks recent swapping. When the check reports
`media_memory_pressure`, the error lists the largest competing processes with
their PIDs, memory footprint where available, and RSS. Let those jobs finish or close the relevant app
before trying again. Existing swap files can remain after pressure recovers.
Status, model downloads, setup, and surrounding FFmpeg work proceed independently.

For a native ACE, VLM or other heavy local worker, place the inference call
inside the same lease. Delegate a single job to a subprocess using the supplied
environment and descriptor options.

```python
import subprocess
from hit import media_lock

with media_lock.hold("ACE inference") as lease:
    subprocess.run(command, check=True, **lease.child_kwargs())
```

For in-process inference, call the model inside `with media_lock.hold("VLM inference"):`.
Nested calls on the same thread or in a delegated subprocess reuse the lease.
The subprocess receives `HIT_MEDIA_LOCK_FD` with the inherited descriptor and
validates it against the lock file. The OS releases the lock when the last
holder exits. Keep the lock file in place. This queue coordinates users of
the same lock, including standalone scripts that use the helper. A separate
app or already-running external ComfyUI server can still hold GPU memory.

## Where data lives

`HIT_HOME` (default `~/personal/social`):

```
accounts/<handle>/posts.jsonl       post identity and caption
accounts/<handle>/snapshots.jsonl   every observation of a post or the account
accounts/<handle>/campaigns.jsonl   boost campaigns and their running totals
accounts/<handle>/queue.jsonl       what is waiting to be published, and its approvals
accounts/<handle>/hooks.jsonl       the first line and format each post used
research/scout/                     other accounts looked at through the API
research/swipe/                     reels and Shorts collected for study
```

Files are append-only text, so they diff and sync through git.

## Commands

| | Command | What it does |
|---|---|---|
| **Eyes** | `hit sync --account H [--check] [--limit N]` | Read the account and every post's numbers through the official API |
| | `hit sync --account H --post CODE` | Record fresh API insights for one previously synced post without refreshing the account |
| | `hit sync --account H --publications CODE [CODE ...]` | Register official publication metadata from the newest page of owned media without fetching insights. Unresolved shortcodes appear in `missing_codes`. |
| | `hit audience --account H` | Who follows (country, city, age), and where recent reach and views came from |
| | `hit comments --account H --post CODE` | A post's comments, replies and slides |
| | `hit ingest [--file F]` | Record numbers captured by hand from the dashboard |
| | `hit insights import --file F --account H --post CODE --kind reel --posted-at ISO --captured-at ISO [--checkpoint 1h] [--write]` | Preview or import one saved en-US web Insights panel |
| | `hit posts --account H` | Every post with latest metrics and derived rates |
| **Brain** | `hit audit --account H` | Rank posts by how non-followers responded; name what the data shows |
| | `hit curve --account H --post CODE` | One post's numbers over time |
| | `hit due --account H` | Posts that passed their 1, 3 or 7 day mark without a reading; use `--hours 1 --marks 1` for 1h and 24h checks |
| | `hit hook set / hook list` | Log the first line and format of each post; rank hooks by sends per reach |
| **Boost** | `hit boost plan --account H --budget N --days D` | Whether and what to boost, with a forecast |
| | `hit boost start / log / result` | Record a campaign and measure cost per visit and per follower |
| **Research** | `hit scout account --account H --target U` | A professional account's recent posts, ranked against its own median |
| | `hit swipe shorts --channel @C [--hooks N]` | A YouTube channel's Shorts ranked the same way, with the spoken hook |
| | `hit swipe add ...` | Record a reel looked at by hand |
| | `hit swipe rank [--near-followers N] [--write]` | One ranked list across all of it; writes `research/swipe.md` |
| **Production** | `hit transcribe MEDIA [--out NEW.json]` | Local speech-to-text with word timings |
| | `hit captions WORDS.json --out F.ass` | Word-by-word captions inside the safe zone |
| | `hit clip scan MEDIA --out DIR [--words WORDS.json]` | Rank motion candidates and inspect source frames at their actual times |
| | `hit clip cut MEDIA --start S --end S --out DIR [--handles SECONDS] [--fit pad\|fill\|source]` | Preview and source-linked Shotcut timeline, with optional extra footage inside the source bounds |
| | `hit render IN --out OUT [--captions F.ass] [--text LINE ...] [--fit fill\|pad]` | 1080x1920, 30 fps, H.264, AAC, faststart; `--text` burns a label that stays on screen |
| | `hit card SHEET.json --out OUT` | A text and terminal Reel drawn from a beat sheet, no footage needed |
| | `hit effect light-sweep IMAGE --out OUT` | A soft reflection loop over the complete still image |
| | `hit check FILE` | Compare a video with Instagram's Reel requirements |
| | `hit review FILE --out DIR` | Make a contact sheet, audio timeline and local review page |
| | `hit pipeline RECIPE.json --out DIR` | Run or resume a saved local media pipeline |
| **Images** | `hit watermark setup / doctor` | Install and check the pinned local watermark backend |
| | `hit watermark inspect FILE --provider gemini` | Inspect provenance metadata and the visible Gemini logo; no hidden detector |
| | `hit watermark clean FILE --provider gemini\|chatgpt --mode visible\|metadata\|hidden\|all --out OUT.png` | Process into a separate image with a quality report; hidden/all regenerate pixels |
| **Hands** | `hit queue add / list / show / approve / revoke / remove` | What is waiting to be published |
| | `hit publish --account H --id q1 [--dry-run]` | Publish an approved item through the official API |

## Reading, not guessing

`hit insights import` reads a saved plain-text copy of one complete en-US web
Insights panel (Views, Interactions, Profile, through Follows). It previews an
ordinary ingest payload; add `--write` to record it. Supply the post shortcode,
publication time and actual capture time explicitly, including timezones.
The importer does not authenticate, browse, or infer identity from the text.
Keep the raw file and screenshot: the payload retains its path and SHA-256.
It preserves unknown `--` values and distinct interaction totals, and rejects
incomplete panels, conflicting counts, rounded counts such as `1.2K`, and
unrecognized retention labels. Missing watch time and skip rate stay null.
For another language or layout, inspect it and use JSON `hit ingest` instead.
Replaying an identical post/capture timestamp uses ingest's existing deduplication.

For a saved Android UIAutomator dump, add `--format android-xml` and `--kind reel`.
Only the observed en-US Overview and Engagement tabs are supported; import each
XML file separately with its own actual capture timestamp. The selected tab and
required labeled fields must agree. Anonymous icon totals are ignored. Overview
keeps Views separate from Viewers and converts an explicit whole-second `8s`
average to milliseconds while retaining the displayed precision; other duration
formats fail rather than guessing units. Engagement retains Reposts separately
from Shares, preserves `--` as unavailable, and leaves absent Profile visits
unknown. Fields not shown in that tab are omitted, so importing Engagement
does not erase an earlier Overview watch-time reading in the latest-value view.
Use the separate snapshots for time-specific comparisons. The XML does not verify the supplied post identity or establish a
completion rate. Keep a screenshot for identity and visual checking.

`hit clip cut` defaults to a padded portrait preview. Use `--fit source` to keep
the source framing and aspect ratio in the preview. The cut receipt gives the
selected `requested_start` and `requested_end` and the exported `start` and
`end` after applying any handles. Saved pipeline recipes use `options.fit`
and `options.handles` on a `clip cut` step.

- A rate whose inputs are missing is `null`.
- Missing or partial metric totals are `null`, not zero. A known zero stays zero.
  UI `Viewers` belongs in `ui_viewers`; legacy `viewers` is kept separate from
  `reach`, so it cannot supply a reach-based rate. A sum of post reach does not
  deduplicate people across posts.
- The API does not split a post's views into followers and non-followers.
  That split comes only from Instagram's dashboard (`hit ingest`), so hit keeps
  the newest value of each metric across sources and reports how old the
  split is (`split_as_of`).
- Posts are ranked by **stranger response** (non-followers' interactions per
  1,000 of their views) and by **outlier multiple** (views over the account's
  own median). Other accounts are ranked by outlier multiple too: 3x is a
  signal, 5x is worth studying, under 1.5x is that account's normal day.
- A boost plan lists the inputs it assumed. `hit boost log` replaces them with
  measured prices.

See [Instagram growth](INSTAGRAM-GROWTH.md) for distribution features worth
testing, measurements to collect, and useful work an agent can take on.

See the [media ledger](MEDIA-LEDGER.md) for local clip and effect recipes,
measurements, and free generation leads.

## Image watermark processing

Works for standalone image work as well as social media. See
[WATERMARKS.md](WATERMARKS.md) for commands, source evidence and limits.
`hit watermark setup` installs a pinned, checksum-verified `wmr` under
`HIT_HOME/vendor/wmr/`. `ffmpeg` and `ffprobe` are required. Hidden processing
needs local models; add `--download-models` on first use, then run offline.
Each image gets a `.watermark.json` report. Existing files are never replaced.
The report distinguishes completed processing from provider verification,
which remains `unverified`. ChatGPT regeneration is experimental.

## Publishing is gated

`hit publish` refuses unless the item was approved with the owner's own words
(`hit queue approve --id q1 --said "..."`), the file and caption are unchanged
since that approval, the video passes `hit check`, its not-before time has
passed, and Instagram reports quota left. A publish that may have gone through
is never retried automatically. `--dry-run` shows the requests and sends
nothing.

## The token

`hit` reads `IG_ACCESS_TOKEN` from the environment or from
`~/.config/kit/IG_ACCESS_TOKEN` (where `kit secret IG_ACCESS_TOKEN` puts it).
It needs a Meta app set up with Unified Login. The token is sent in a header
and never written to a URL, a file or an error message.

## Outside programs

`ffmpeg` and `ffprobe` (the `ffmpeg-full` build for burned captions),
and `yt-dlp` for `swipe shorts`. Use `hit doctor --human` for the setup
commands and installed speech models.

## Local transcription

`hit transcribe clip.mp4 --out clip.words.json` uses English Apple
SpeechAnalyzer on macOS 26 or later when its asset is installed. Otherwise it
uses the offline MLX route. Apple also uses an installed Romanian asset if
available for `--lang ro`. Choose `--lang auto` for MLX language detection.
Use `--backend mlx --lang en` for Parakeet or `--backend mlx --lang ro` for
Romanian Whisper. An explicit Apple locale looks like
`--backend apple --lang en-US`. Add `--install-asset` to that Apple command
to request the locale download on first use.

The command writes to a new path when `--out` is supplied, or returns the
word timings in its JSON output. A mute video without an audio track gets
`no_audio`. A digitally silent track returns an empty Apple transcript.
An existing output gets `output_exists`.

## Not verified against the real service

- `hit publish` has only run against a fake API.
- `hit scout tag` is refused by Meta until the app passes review.

## Tests

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
```
