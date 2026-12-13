# Media production ledger

For the combined browser editor, actual GPU shaders, and tested external
editor handoff, see [Hit Studio](STUDIO.md).

Checked November 25, 2026. Local tests used FFmpeg 9.0.2 on an M4 Max with
48 GiB unified memory. The tests used existing footage and stills. They
required zero paid credits and zero media uploads.

The source audit in
`~/personal/social/research/media-tools-independent-sweep-2026-11/REPORT.md`
and `TEN-REPOS.md` checked upstream repositories, documentation and terms.
Its performance figures are mostly upstream reports. The local trials
below identify the component exercised and its output. The independent
installed-tool acceptance run is recorded separately.

## Local recipes and evidence

| Task | Use | What the test established |
|---|---|---|
| Find action in a silent shot | `hit clip scan RAW --out REVIEW` | The Paris dessert fall ranked first at 3.939 s in 7.443 s of footage. The review showed it upright at 3.672 s and tipping at 3.772 s. A still video returned no candidates. |
| Keep the setup and payoff | `hit clip cut RAW --start 1.25 --end 5.48 --out CUT` | The portrait export kept the full source framing with padding and passed all nine Hit checks. It runs 4.23 s at 1080 × 1920, 30 fps, H.264/AAC. |
| Move the opening closer to the action | `hit clip cut RAW --start 3.2 --end 6.3 --out ACTION` | The 3.10 s variant also passed all nine checks. It opens about 0.57 s before the tip and leaves about 2.36 s after the landing. Both versions use the same framing. |
| Take the cut into an editor | Open `CUT/timeline.mlt` in Shotcut with the original in place | Shotcut's MLT renderer exported the dessert selection and a separate Paris selection with audio. A rotated, fractional-frame-rate fixture also rendered and could be extended to both ends of its original. The timeline uses the source's aspect ratio and frame-rounded boundaries. [Shotcut user guide](https://shotcut.org/howtos/Shotcut%20User%20Guide.pdf) |
| Animate a complete photo without synthesizing detail | `hit effect light-sweep PHOTO --out EFFECT.mp4 --seconds 4 --strength 0.16` | The Paris statue photo retained the complete composition, with black padding. The 4 s export passed all nine checks. The source hash matched before and after. The sweep left the image by the loop seam. H.264 re-encodes the pixels. [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html) |
| Put text behind a subject | Run `swift tools/lift_subject.swift PHOTO SUBJECT.png` from the local social workspace. Layer the photo, title, and transparent subject in that order. | Apple Vision lifted the bird and statue. The local browser demo toggles all three views. A separate 4 s square MP4 shows the title entrance. [Apple Vision](https://developer.apple.com/documentation/vision/applying-visual-effects-to-foreground-subjects) |

The local research report is
`~/personal/social/research/agent-media-tools-2026-11.md`. Previews and frame
evidence are under `~/personal/social/out/agent-media-lab/`. The code and this
ledger travel through Kit. Local media paths require the actual assets.

## Agent-callable production benchmarks

The new fixtures, receipts, previews, and rerun commands live under
`~/personal/social/out/media-tools-bench/`. Use the named subdirectory
to review the source range and locally measured output.

| Task | Agent command | Observed result |
|---|---|---|
| Find action in mixed footage | `hit clip scan VIDEO --strategy mixed --limit 10 --out REVIEW` | All 3 labeled events occupied the top 3 on a 48 s fixture, versus 0 of 3 for the original ranker. The drop, sustained audio, and small moving object peaked at 17.458, 42.150, and 7.000 s. The flash and three cuts fell out of the top 10. The pan still ranked 8–10. The original silent drop stayed first. Both strategies returned zero on a static fixture. See `action/`. |
| Find complete spoken ideas | `hit transcribe VIDEO --backend apple --lang en-US --out WORDS.json` then `hit clip speech VIDEO --words WORDS.json --out REVIEW` | Apple processed a 147.44 s two-voice fixture in 13.37 s warm. The pause-aware ranker put the 3 substantive blocks first and kept their complete known spoken ranges. Motion-only ranking picked five decoys. Three selected previews and source-linked MLTs were rendered. See `speech/` for the synthetic fixture and `speech-boundary-repair/` for the separate conference test. [Apple SpeechAnalyzer](https://developer.apple.com/documentation/speech/speechanalyzer) |
| Put a title behind a moving person | `hit effect matte VIDEO --start 1.8 --end 6 --x .58 --y .51 --title PARIS --out MASK` | The seeded singer held across all 101 frames, with median consecutive-mask IoU .962. Thin microphone details flicker. The same gate withheld the title on the dessert clip when much of the table entered the matte. It still saved a matte and diagnostics for review. See `masks/`. [Apple foreground masks](https://developer.apple.com/documentation/vision/applying-visual-effects-to-foreground-subjects) |
| Add camera motion to a complete still | `hit effect setup parallax` once, then `hit effect parallax PHOTO --motion visible --out PARALLAX.mp4` | On the same statue, near/far disparity was 8.64 px by default, 25.92 px at visible and 43.2 px at strong. The 51.84 px stress test visibly bent the crow edge. The installed visible preset produced 120 frames and passed all nine export checks using the durable Core ML cache. See `parallax-ready/`. [Apple Core ML models](https://developer.apple.com/machine-learning/models/) |
| Retime an action or audible shot | `hit effect speed-ramp VIDEO --point 1.4:1.65 --point 3.9:.65 --point 6.3:1.35 --out RAMP` | Paris dessert ran 4.73 s using the five points in its saved recipe. A separate audible ramp ran 5.40 s and passed all nine checks. Rubber Band handles variable-rate audio. Slow sections reuse source frames at 30 fps. See `finishing/`. [Rubber Band](https://www.breakfastquay.com/rubberband/index.html) |
| Add halation, grain, and a color curve | `hit effect film-look VIDEO --start 2 --end 6 --out LOOK.mp4` | The Metal pass produced warm lamp fringes and restrained midtone grain on a 4 s Paris sample. The paired clean clip uses the same framing. The output passed all nine checks and full decode. The `film` effect is also selectable in an agent compose recipe. See `finishing/film-comparison.jpg`. |
| Join two shots with an optical whip | `hit effect transition A B --seconds .65 --out WHIP.mp4` | The measured sample overlaps 20 frames with an audio crossfade and runs 5.40 s. The Metal output passed all nine checks and full decode. Compare the frame strip for the direction, center, and settle. See `transitions/`. [Open-source transition comparisons](https://github.com/gl-transitions/gl-transitions) |
| Mix dialogue, music, and foley | `hit mix MIX.json --out MIX.mp4` | A 1.70 s render mixed a timed impact and music around the dessert action. The H.264 stream hash matched before and after, and the mixed file decoded in full. The input recipe and output are in `finishing/`. [FFmpeg filters](https://ffmpeg.org/ffmpeg-filters.html) |
| Edit a photo with a prompt | `hit image edit --ref PHOTO --prompt TEXT --width 768 --height 768 --seed 93051 --out IMAGE` | Local Qwen 2511 returned a 768-square PNG in 335.5 s during concurrent work. The crow silhouette and overall geometry hold at preview size, and the scene acquired warmer light. Foliage and stone detail were regenerated. Save the source, output, and generated-media recipe together. See `image/qwen-comparison.jpg`. [Qwen model card](https://huggingface.co/Qwen/Qwen-Image-Edit-2511) |

DVR-Scan 2.0 found the small moving object but grouped several unrelated
events. PySceneDetect 0.7.3 found the three cuts and treated the flash as
another cut. MakeMyClip 0.5.2 proposed removing 46.37 of 48 s with
silence removal, dropping both visual events. Its highlight export exceeded
the requested duration. Those tools remain useful as individual signal
generators. Use Hit's mixed review to choose the range and use `clip cut`
for a source-linked timeline. [DVR-Scan](https://github.com/Breakthrough/DVR-Scan) ·
[PySceneDetect](https://github.com/Breakthrough/PySceneDetect) ·
[MakeMyClip](https://github.com/MakeMyClip/editor)

On the same speech fixture, Whisper.cpp tiny.en Q5_1 took 55.77 s and
returned 5 normalized word errors versus Apple's 2 of 408. Its timestamps
also misplaced several words into the opening silence, and only one of the
three substantive blocks reached its top three. Inspect boundary audio even
when transcript text looks right. [Whisper.cpp](https://github.com/ggml-org/whisper.cpp)

### Real footage, clipping and speaker framing

The long-footage comparison used E. Dunham's 45:31 conference talk and
GravitySkateboards' complete 2:01 silent skate video, both CC BY 3.0.
The results and replay commands are in
`~/personal/social/out/media-tools-bench/long-clips/README.md`. The
`review.html` page contains the selected cuts and the framing comparison.
[Talk source](https://commons.wikimedia.org/wiki/File:You_Should_Speak.webm) ·
[Skate source](https://commons.wikimedia.org/wiki/File:Freeride_Skateboarding_%26_Downhill_Slides.webm)

- Hit's scene-bounded scan kept all eight proposed five-second skate excerpts
  inside detected shots. The previous windows crossed edges in eight of eight.
  The same eight motion peaks were selected. The reviewed 98.276–103.276 s
  carve includes the approach and exit (`long-clips/continuity/`).
- In a separate local replay of the 4:30 spoken extract, all 11 final candidate intervals are disjoint.
  The MC handover fell from rank 1 to rank 10. The standalone passage about
  conference speakers moved from rank 5 to rank 1. Listen to the proposal
  and its handles in `speech-boundary-repair/`. Transcript scoring is heuristic.
- **AutoFrame** follows a face in an already selected clip with audio.
  On an 18.32 s HD excerpt, its Apple Vision path produced a 1080 × 1920
  H.264/AAC render. It found one track across 349 sampled frames. The
  fixed crop held at source x=350, and the following crop moved over
  x=272–460. Both native crops clipped the opening slide text for 4.32 s.
  Hit's full-frame portrait export kept the slide. Active-speaker
  switching remains untested. Full analysis plus fixed render took
  154.82 s under concurrent load. Rendering the follow plan with saved
  analysis took 17.97 s. Compare the results in `autoframe/review.html`.
  [Pinned MIT source](https://github.com/shubhdotai/AutoFrame/tree/282be057a8e095915541b7fccfc53e7761f052cf)
- **VideoHighlighter** ran its native motion detector and window selector
  on all 121.45 s of the silent video in 33.03 s. One of its five windows,
  100–105 s, reaches the reviewed slide but starts after the rider enters
  the bend at 98.30 s. Reelsaw's native scene detector marked that setup
  at 98.276 s. Shardreel exported real slides from 23.75–28.75 and
  42.75–47.75, both across edited cuts. VideoHighlighter's optional
  SigLIP2 stage did not run. The reviewed action cut uses 98.30–103.50 s.
  [VideoHighlighter](https://github.com/Aseiel/VideoHighlighter/tree/22dd4b404111a5c0747844f0af92afae05677903) ·
  [Reelsaw](https://github.com/osbytes/reelsaw/tree/3cda97a68d40e0db8c523a2508a127a163c4e74c) ·
  [Shardreel](https://github.com/shardreel/clipforge/tree/99c624b589627092453c8048686c9ce09b82cdae)
- **AutoClip** v1.6.1 cut reviewed speech and skate ranges successfully.
  Its automatic CLI accepted the existing SRT and reached semantic outline
  extraction. There was no reachable local Ollama service, and all three
  outline blocks failed. No automatic selections were generated.
  [Pinned release](https://github.com/zhouxiaoka/autoclip/releases/tag/v1.6.1)
- **TimeLens2** takes a text query and returns ranges in a video. Its
  authors report 44.5 mean IoU over seven temporal grounding datasets for
  the 2B model. The original editorial test did not run it. Subsequent
  local experiments include a 4B MPS reference in
  `vlm-clipping/runs/timelens2-4b-mps-ref/`.
  [Pinned source](https://github.com/MCG-NJU/TimeLens2/tree/615e73251796f6217a2c08daa4195f69d3d3945b) ·
  [Paper](https://arxiv.org/html/2607.17423v1)
- Hit's local **Qwen3-VL candidate reviewer** uses an 8 fps labeled contact
  sheet for one nominated range. In the 81.80–85.20 s skate test it selected
  83.931–84.207 s, the landing and seated position. It missed the beginning
  of the fall. The evidence is in `candidate-review-real/`. Confirm range
  boundaries on the source before cutting. Whole-video semantic search
  remains experimental.

On the Paris dessert clip, the hand-checked tip lasted from 3.77 to 3.94 s.
Asked directly for seconds, Qwen3-VL-4B ended it at 6.0 s. Given a numbered
8 fps sheet, Qwen3-VL-4B, Qwen3.5-9B and LFM3-VL-2B all picked frames 31–32
(3.800–3.933 s). For a brief event, map the selected frames to source times
and check the surrounding frames for the approach and reaction.

For discovery, the experimental shot-ranking script gave Qwen3-VL-4B 39
measured spans from the 121 s skate film. In 68 s it ranked the fall first
and the kick second. All five picks contained action, but two explanations
invented collisions. None of the eight scan windows in that comparison
contained the impact. On the conference talk, ranking existing speech
blocks by ID took about two seconds and skipped both opening greetings.
Shot ranking, transcript reranking and LFM3 as a faster labeler are local
experiments. The runnable script is `scripts/vlm_moments.py` beside
`~/personal/social/out/media-tools-bench/vlm-clipping/README.md`.
The raw picks and timings are in the adjacent `runs/recipe/` directory.

The current Mac has a working launcher at
`~/personal/social/vendor/autoframe-282be057/autoframe`. It passed the
Apple Vision, CoreVideo and model checks with shared local Torch and
OpenCV. On another Apple Silicon Mac with FFmpeg, FFprobe, and `uv`,
install the same source revision in a separate environment. The pinned
Python entry point avoids ambiguity with the unrelated AutoClip CLI.
The clean install may need to fetch Torch and OpenCV in addition to the
3.43 MB LR-ASD asset. The download script verifies the checkpoint's SHA-256.

```sh
af="$HOME/.cache/hit/vendor/autoframe-282be057"
rev=282be057a8e095915541b7fccfc53e7761f052cf
mkdir -p "$af/source"
curl -fL "https://codeload.github.com/shubhdotai/AutoFrame/tar.gz/$rev" -o "$af/source.tar.gz"
tar -xzf "$af/source.tar.gz" --strip-components=1 -C "$af/source"
uv venv --python 3.12 "$af/.venv"
uv pip install --python "$af/.venv/bin/python" "$af/source[mac]"
"$af/.venv/bin/python" "$af/source/scripts/download_models.py" --source upstream --output "$af/source/models"
"$af/.venv/bin/python" -c 'from autoclip.cli import main; main()' doctor --models-dir "$af/source/models"
```

Pass a speech excerpt as `INPUT.mp4` and choose a fresh output directory.
`--verbose` saves the crop plan alongside `NEW_DIR/vertical.mp4`.

```sh
"$af/.venv/bin/python" -c 'from autoclip.cli import main; main()' run INPUT.mp4 \
  --weights "$af/source/models/pretrain_AVA.model" --output NEW_DIR \
  --motion follow --output-height 1920 --native-fps --verbose
```

### Using the ten upstream references

The ten exact revisions and use cases are in
`~/personal/social/TOOLS.md` and
`~/personal/social/out/media-tools-bench/upstream/carousel-repos.json`.
Use absolute script paths from your own project directory. Launch agent
sessions from your project directory and keep upstream skill, plugin and
installer files as references. A local script can still invoke a paid
service or read a key from a checkout's `.env`.

The independent `TEN-REPOS.md` is the repository and license audit. It
identified HyperFrames 0.9.96 as a newer release. This bench and Hit
reproduce on 0.9.53. The audit also describes the hub's remote renderer and
the account and upload paths in upstream workflow examples. The component
trials below used local footage.

| Reference | Tested path and external behavior |
|---|---|
| HyperFrames | Use `hit graphics` with installed HyperFrames 0.9.53, Chrome and local assets. Hit opts out of telemetry and update checks. The first upstream title run fetched Google Fonts. The later local-asset tests rendered with the opt-out verified. The package includes agent templates for initialization. Use the render path for an existing composition. |
| ffmpeg-skill | The pinned checkout's standalone `scripts/probe.py` and `scripts/cut.py` use local media and FFmpeg. Direct probe worked with a clean environment after archiving the checkout's development instructions and plugin settings. |
| Whisper | Use Hit's Apple backend or the measured local Whisper.cpp executable and pinned weights. The OpenAI Python repo is a source reference for these runs. |
| yt-dlp | The installed binary downloaded the openly licensed Wikimedia source. `--ignore-config --no-cookies --no-cookies-from-browser` avoids loading user configuration and cookies. The download itself uses the network. |
| claude-shorts | The tested component was `scripts/snap_boundaries.py` with an existing word transcript and FFmpeg. The source was an extracted copy. The installation and Claude scoring workflow were outside the test. |
| Ghost Editor | The pinned checkout's `scripts/framecheck.py PROJECT --render INPUT.mp4 --flicker-only` worked with local media and a clean environment. The optional `broll_vision.py` sends sampled JPEGs to Gemini, and `reference_study.py` uploads the complete reference video. Keep that distinction when choosing the command. [Ghost source](https://github.com/kurbaitaev/ghost-editor/tree/d71bdb62d8e8280f05d6271bb72610ca83d38d8a/scripts) |
| motion-skills | Use the inspected `tools/verify/probe-mp4.sh` and `contact-sheet.sh` components with local inputs. The wider pack and hosted renderer were outside the test. |
| awesome-claude-video-skills | Read the pinned checkout as a directory. Evaluate each linked project on its own pin before running a component from it. |
| threejs-skills | The shader and bloom guides were references. The tested composition uses its own shader and a local Three.js bundle. |
| MotionClone | Research reference. Apple Silicon execution and weight terms remained unverified. |

The benchmark archive `upstream/upstream-agent-instructions.tar.gz`
retains 29 files at relative source paths, with a separate hash manifest.
It contains the FFmpeg checkout's `.claude/` and `AGENTS.md` and both
local copies of `claude-shorts/CLAUDE.md`. The Ghost Editor and directory
checkouts had no matching agent configuration. HyperFrames' upstream
source tree lists project settings and Codex hooks. The benchmark used the
packaged CLI, with its nested project templates preserved. Invoke local
QA components from a trusted directory with only the environment they
need, such as `env -i PATH="$PATH" python3 /absolute/path/to/probe.py INPUT.mp4`.

### Local image-to-video comparison

- Drishya Tiny generated 256 × 256, 17 native frames at 8 fps offline in
  85.11 s total on the M4 Max CPU with 668.14 MB of verified weights. It
  added a false tower and shifted the statue within half a second. Keep this
  as a noncommercial lab baseline under the weights license. The local
  `generation/README.md` has an offline runner, checksums, exact pins, and
  a labeled split-screen clip. [Drishya Tiny](https://huggingface.co/udgamlabs/Drishya-Tiny)
- Qwen plus RIFE took 230.05 s to make a moved keyframe and 28.69 s to
  interpolate and export it. The matte anchored pixels outside the crow
  before encoding. The generated bird rotates too far and briefly shows a
  double tail. Choose a conventional parallax or lighting pass for a
  fidelity-sensitive motion insert. Use generative keyframes where the
  transformation belongs in the shot. [RIFE](https://github.com/hzwer/ECCV2022-RIFE)

### Tests on longer, unedited source material

The local `long-clips/review.html` compares tools on a 270.02 s extract of E. Dunham's *You Should Speak* and Gravity Skateboards' complete 121.45 s downhill video. Both carry CC BY 3.0. The review links to their original sources, credits and editable cuts. On the same speech words and three proposed ranges, Reelsaw produced two clean starts and three complete endings. The tested claude-shorts boundary script produced zero clean starts and two complete endings. Shardreel's native speech run produced five MP4s in 136.1 s. Each needed an opening or context adjustment. The reviewed Hit excerpt starts with the question at 159.68 s and ends after the payoff at 183.40 s. On the silent downhill ride, a reviewed 98.30–103.50 s cut preserves the approach, carve and ride-away. Motion scoring alone also picked seated riders. These examples led to fixes for mid-sentence starts and overlapping Hit suggestions. Use the transcript and source frames when selecting. [Reelsaw](https://github.com/osbytes/reelsaw) · [Shardreel](https://github.com/shardreel/clipforge/tree/99c624b589627092453c8048686c9ce09b82cdae)

On the full 45:30.94 talk, eight candidates tied on the original score. They all started in the first 5:02. Hit now spreads equal scores across the source. The eight start times span 0:09.50 to 40:14.39. The 4:30 Apple transcript kept its original eleven candidates. Seven of eight picks on the unpunctuated Whisper transcript ended at a measured pause. A pause can occur inside a thought. The finished 17.41 s example at 16:49.93 keeps the speaker's explanation of story flow. Review all four clips in `long-clips/review.html`.

On the same 4:30 excerpt, Apple took 62.78 s, Whisper.cpp tiny.en Q5_1 took 30.75 s, and large-v3-turbo Q5_0 took 44.37 s. Turbo produced 872 timestamped entries and no terminal punctuation in that configuration. Both Whisper models misheard “Rust.” Tiny transcribed the complete talk in 211.64 s. The long-clip review has the source, word files, exact CLI parameters and the selected trim ranges.

### Foreground edges, effects and compositing

| Use | Tested result | Local evidence under `out/media-tools-bench/` |
|---|---|---|
| Vision for a quick subject title | The fill-framed singer held on all 101 frames. The wrong frame fit gave 84/101 and made compose withhold the title. | `composed/review.jpg` |
| SAM 2.1 Tiny to pick an object | A single click on the microphone tracked it steadily. Explicit face and torso inclusion points recovered the intended singer across 101/101 frames. Median adjacent-mask IoU was .979. Check what the tracker follows visually. | `roto/sam2-singer-positive/occlusion.mp4` |
| RVM for moving people and translucent hair | A 4 s, 1280×720 windblown-hair title took about 16 s with 96/96 frames. Wisps survive against the bright test background with a slight dark halo. SAM selected only hair when prompted on it, and Vision produced harder silhouette edges. RVM withheld the dessert title when hands appeared intermittently. | `roto/hair-comparison.jpg`, `roto/rvm-hair-final/occlusion.mp4` |
| One compose recipe | Combined a speed ramp, optical whip, shot grade, singer-occluded title, depth still, global grade and timed audio. Full decode measured 322 frames at 30 fps and 10.733333 s of AAC. The installed export passed nine encoding checks. A fresh working-cache render reproduced the same SHA-256. RVM and SAM each passed their standalone and compose tests. | `composed/README.md`, `composed/verified/preview.mp4` |
| Creative Metal FX | Fourteen source treatments and six transitions. On local footage, Fold produces angled facets, Mosh carries moving blocks from earlier frames, and Luma reveals the incoming shot by brightness. Morph can look psychedelic when subjects have unrelated silhouettes. All eight broader creative samples decoded completely and passed nine checks. Afterimage uses actual previous frames and suppresses scene-cut trails. | `fx-library/creative/index.html`, `fx-library/afterimage-comparison.mp4` |
| Smooth a shaky clip | `hit effect stabilize VIDEO --out NEW.mp4` uses Gyroflow 1.7 optical tracking. In the dessert excerpt, background motion RMS fell from 3.647 px to 2.510 px, a 31% reduction, with a visible dynamic crop. Both copies had 104 frames and ran for 3.471295 seconds. On a separate clip, AAC packets matched byte for byte. Check the crop against the original before keeping the shot. | `repair-leads/gyroflow-strip.jpg`, `repair-leads/README.md` |
| Reveal a cut by flipping a grid | `hit effect transition A B --style gridflip --out NEW.mp4` turns over 20 perspective tiles. The 111-frame Paris portrait render passed all nine export checks and full decode. The Metal adaptation and direct WebGL reference use TimDonselaar’s MIT shader at [GL Transitions pin 550b99a](https://github.com/gl-transitions/gl-transitions/blob/550b99a7964118e4579f87be3c87e79ec085b29d/transitions/GridFlip.glsl). | `repair-leads/hit-gridflip-strip.jpg`, `repair-leads/gridflip-strip.jpg` |
| Compare 2× upscaling | Apple VideoToolbox’s low-latency model ran on M4 Max. On a controlled downsample, Apple scored 0.99120 SSIM and 46.22 dB PSNR, and Lanczos scored 0.99657 and 51.81 dB. Apple sharpened halos and made 240p lettering jagged. Hit kept Lanczos and the comparison assets. The separate Apple high-quality model remains untested. | `repair-leads/compare.jpg`, `repair-leads/compare-240p.jpg` |
| Keyed graphics on footage | A local GSAP timeline animated a title on moving footage. Strict HyperFrames render produced 90 frames. Three.js produced a time-seekable ribbon orbiting a manually tracked microphone using the same HTML renderer. A change in composition requires a fresh track. | `upstream/hyperframes-project/`, `fx-library/threejs-input/`, `fx-library/stage-orbit.mp4` |
| Catch an accidental image flash | `hit clip flashes VIDEO --out DIR` found exactly two frames starting at 31 s in the 48 s fixture, and gave no flags on the 322-frame composed export or the whip. Ghost Editor's one-frame QA returned zero flags on the same two-frame defect. Source return is a heuristic: review intentional flashing cuts and fast camera motion. | `frame-qa/verified-mixed/review.html`, `upstream/ghost-frame-mixed/` |

The local copies of the ten GitHub leads, exact repository revisions and the audited scope of each test are indexed in the social workspace's `TOOLS.md`. The FFmpeg skill's smart cut landed within 0.009 s of the requested trim and re-encoded all 127 frames because no full keyframe group fit inside that cut. Its stream-copy edit-list variant retained preroll and overshot by about 0.094 s. Ghost Editor's YuNet face test found the singer in 18/20 sampled frames. Pireel exported two editable XML dialects, captions and a transparent 24-frame graphic through its local engine. Claude's independent sweep in the social workspace, `research/media-tools-independent-sweep-2026-11/REPORT.md`, compares alternatives for clipping, editing, generation, shaders and sound. The accompanying `TEN-REPOS.md` records the scope of the ten repository checks. Both timeline dialects were independently parsed. Opening them in commercial editors is unverified. See `upstream/` and `upstream-followups/README.md`. [FFmpeg skill](https://github.com/kajisho5/ffmpeg-skill) · [Ghost Editor](https://github.com/kurbaitaev/ghost-editor)

### Revising a saved edit

The example in [Pipeline recipes](PIPELINE.md) finds material, composes two shots, mixes a bed, checks the export, and writes a visual and audio review. A 40.77 s first run followed by a music-only change took 5.91 s. Discovery and picture were reused. Encoded video hashes matched and the audio hashes changed. From a different working directory the same saved recipe found its relative input files. The dry run leaves the output directory untouched. See `pipeline/portable/` and `pipeline/verification.json`. A saved Gyroflow stage produced an 87-frame repair that decoded fully and preserved the source AAC packets. A second run reused the saved render. See `repair-leads/saved-pipeline/verification.json`.

Use the same project directory across revisions, or pass `hit compose --cache-dir DIR` for standalone composition. A two-shot edit took 82.89 s cold and 44.39 s after a transition and music change under concurrent load. Both cached shots were reused, including the singer matte. Trimming the second shot rebuilt that shot alone. Changing the singer matte from RVM to Vision rebuilt the singer alone. All four outputs decoded. The receipt records which source bytes and settings were reused. See `compose-shot-cache/final/`.

The delayed-audio regression uses a three-second cut and a separately trimmed sound scheduled 0.5 s in. The original filter graph hung. Standalone mix and compose now finish at the picture duration, insert the effect at the requested time, and retain all original picture packets when doing an audio-only edit. The reproduction produced 90 video frames and 144,000 decoded 48 kHz audio samples. Listen to `finishing/claude-delay-root.mp4`.

The standalone mix keeps the source audio by default. A 10-second bed under a three-second picture faded across the last 0.5 s of its audible duration. The final 50 ms fell from −13.58 to −38.32 dBFS. All 90 picture packets kept their bytes and timestamps. See `mix-audible/fade-verification.json`.

The six-second Paris dessert test uses a locally generated ACE-Step music bed and a Stable Audio effect. The effect's peak arrives at 3.778 seconds, on the shot where the dessert lands. The mix reached −21.43 LUFS integrated and −3.27 dBTP. All 180 video packets kept their content and timestamps. Moving the recipe and its three inputs to a new directory reproduced the complete MP4 byte for byte. Play `sound-picture-demo/paris-sound-demo.mp4` and compare `sound-picture-demo/impact-frames.jpg` with the timestamps in `sound-picture-demo/verification.json`.

A whip cut between two original Paris videos produced 100 frames and 3.333 seconds of H.264 and AAC. The denser motion-blur sampling removed the visibly repeated outlines in the three inspected overlap frames. Compare `effect-preflight/whip-seam-old-top-new-bottom.jpg` and play `effect-preflight/raw-video-whip.mp4`. The standard film look is gentle, with a mean luma change of 1.29 on the 0–255 scale in one sampled frame. Slow ramps on 30 fps material can repeat frames. Inspect the movement at playback speed before choosing the ramp.

Standalone matte now reports a failed selection or withheld title through a nonzero exit with a path to the selection preview and diagnostics. A real singer trim tracked 101 frames, while the dessert example withheld the requested title for excessive foreground coverage. A misspelled shot key such as `speedramp` fails at dry-run and suggests `speed_ramp`.

### Independent cold acceptance

The tester used the installed Hit 0.1.0 build
`2673d918560bca31b03bd7be35704e3b55d7b510` and started from the skill,
`hit schema`, and command help. The nine-step skate recipe scanned for a
candidate, checked its visual evidence, generated and processed sound,
composed three shots, and ran file and visual QA. The recorded timings and
recipes are in `coldstart-evidence/acceptance/acceptance-notes.txt` and
`coldstart-evidence/acceptance/recipes/`.

| Change | Measured on that build |
|---|---|
| Initial and corrected recipe | Find-only took 8 s. The first full run failed after 130 s on an absent `mix_track.start`. The corrected recipe took 17 s with six steps reused. A subsequent edit correction took 92 s with two shot-cache hits and one miss. Commit `ceca78e` subsequently made SFX source-trim fields consistently numeric. |
| Ramp, transition, sound | Ramp revision took 16 s with two shot-cache hits and one miss. Transition revision took 12 s with all three shots reused. Moving the whoosh took 323 s, of which 310 s went to regenerating the effect. The picture MD5 stayed the same. |
| Reproduction and cleanup | An unchanged replay took 1 s. A clean-directory replay took 103 s and reproduced `final.mp4` byte for byte. Prune removed 14 inactive revisions totaling 27.9 MB. The local output played and a subsequent rerun reused all steps. |
| Sound on the completed edit | The raw generated bed reached +2.0 dBTP and contained 1 s of trailing silence. Hit reported both. The final mix measured −17.14 LUFS and −3.39 dBTP in `final-review-report.json`. The recipe finished the bed upstream and checked the result after composition. |

The cold pass exercised saved edits and review. Film and halation and the
talk-ranking changes have their own local benches above.

**Open findings from acceptance and follow-up**

- A failed revision leaves the last-good manifest and video available. A
  persisted summary of the failed attempt is still missing.
- Changing an SFX placement still invalidates synthesis. Generation needs
  a cache independent of its timeline placement to avoid repeating the
  measured 310 s model call.
- The skate nominee at 41.78–45.28 s crossed two flash cuts missed by the
  scan's scene-boundary signal. Export review found them at 0.90 and 2.03 s.
  Inspect source frames even for a high-ranked nominee.
- Speed-ramp bounds for a shot trimmed by earlier-stage references still
  require those values at render time. Dry-run validation remains partial.
- `sound view --out` requires a PNG path. This is absent from help. Review
  reported an effective 0.294 s sample interval after a 0.25 s request.
  The default review view gave no notice of the adjustment. Individual
  frames are available separately, and the fixed-size contact-sheet
  thumbnails remain a limitation for judging small or brief detail.
- Moving an existing output directory can leave cached paths pointing to
  the prior location and give `pipeline_artifact`. Replay the recipe into a
  fresh directory. The observed clean-directory replay was byte-identical.

### Audio finishing

`hit sound check` measures level, true peak and silence. `hit sound finish`
can master a mixed MP4 to another MP4, copy the picture stream, and measure
the encoded audio again. The saved `sound finish` step returns WAV for audio
input and retains the picture when given video. Place it after composition
to master the entire mix. In `acceptance-master/`, the recipe raised the
test mix from −16.8 to −14.1 LUFS, reached −1.5 dBTP and preserved all
265 encoded video packets and their timing. Reducing gain after a generated
signal clipped cannot restore its lost peaks.

The local sound trials verified ACE-Step music, Stable Audio 3 sound
effects, and Kokoro stock narration with decoded samples. `hit sound status`
shows readiness on the current machine. The beat-based Paris recipe and
replay evidence are in `sound-pipeline/`. HTDemucs produced local vocal,
drum, bass, other and instrumental files in `sound-production/stems/`.
Cue-based foley produced a mixed MP4 in `sound-production/foley/13-cued/`.
This acceptance did not exercise video-conditioned model synthesis or
alternate speech-enhancement models.

The private Qwen worker passed lifecycle unit tests. A separate real startup
and shutdown check was deferred while a head-swap held the inference lock.
macOS reported memory pressure and the running ComfyUI process occupied
37 GiB. See `image/qwen-private-startup-preflight.json`.

Independent sound work on speech cleanup, a CC0 effects pack, finishing
changes and expanded tests is parked on private HQ branch
`hit-sound-followup-20261125` at
`e3a79ec3cc0bfdd2e4b0cf301c0786910e0354b7`. It remains a separate follow-up
outside the acceptance build and this rollout.

## Hosted and heavier local options

| Option | Cost and agent control | Evidence and first useful test |
|---|---|---|
| Higgsfield | The public camera presets are free to study. Free web access has no repeating credit allowance. MCP and CLI generations consume credits. | Docs reviewed. Reproduce camera paths with Blender or a crop, and compare actual perspective change when it matters. Higgsfield's pricing table and ownership help page give different signals about free-plan commercial use. Check the applicable terms before relying on free outputs for a campaign. [Camera controls](https://higgsfield.ai/camera-controls) · [Free plan](https://higgsfield.ai/creator-hub/help-center/plans/what-does-the-free-plan-include) · [Credit rules](https://higgsfield.ai/creator-hub/help-center/credits/how-credits-work) · [Pricing](https://higgsfield.ai/pricing) · [Ownership](https://higgsfield.ai/creator-hub/help-center/account/who-owns-my-generations-and-can-i-use-them-commercially) |
| LTX or Wan | The complete Wan 2.2 TI2V 5B Q4 install needs 7.93 GB, including the VAE and text encoder. The LTX 2.3 MLX install needs 26.59 GB, including the distilled transformer, VAE and Gemma. | Hit has pinned resumable setup, native Metal runtimes and a local offline clip/export command. Both packs passed SHA verification. The Wan Paris sample generated 25 native frames at 384 × 384, decoded to 2.083 seconds at 12 fps, in 21 min 28 s. The bird barely moved, and stone and rooftop detail softened. Inspect `generation-pro/wan-native-probe/contact-sheet.jpg` before choosing it for a shot. On the identical shot, LTX took 73.8 seconds wall time. The crow opens its beak, the frame drifts, and the background softens. The clip, source crop and five sampled frames are in `generation-pro/ltx-native-probe/`. See [Generate local video](GENERATE.md). [LTX MLX](https://github.com/dgrauet/ltx-2-mlx) · [Wan weights](https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B) |
| Local image edits | `hit image status`, `hit image setup`, and `hit image edit` wrap pinned Qwen 2511 and ComfyUI. Each edit starts an offline worker on its own loopback port and work directories, disables custom nodes, and stops the worker after success or failure. | The separate portable-path probe saved a 320-square PNG and receipt in `image/hit-qwen-portable-proof/` (one step, 1,140.458 s). The shared Hit lease serializes participating jobs and checks memory pressure before admitting them. A separate app can still occupy unified memory. For preservation of pixels outside an edit area, use a deterministic composite and verify decoded pixels in a lossless master. [Qwen model card](https://huggingface.co/Qwen/Qwen-Image-Edit-2511) · [GIMP command line](https://www.gimp.org/man/gimp.html) |
| Model-based speech scoring | Reelsaw provides a CLI and MCP with self-hosted transcription and scoring options. | Reviewed as an alternative for a semantic pass after Hit finds spoken ranges. Use full-sentence starts and ends to evaluate it on real dialogue. [Reelsaw](https://github.com/osbytes/reelsaw) |
| Planar tracking and complex composites | Blender's tracker and compositor use local footage and assets. | Use it when anchoring a graphic to a surface or when the shot needs manual mask correction. The Vision matte benchmark addressed foreground isolation. [Blender tracking](https://docs.blender.org/manual/en/latest/movie_clip/tracking/clip/editing/clip.html) |

### Other routes considered

| Need | Evidence and decision |
|---|---|
| Fast still generation or editing | mflux supports FLUX.2 klein 4B and Z-Image-Turbo on Apple Silicon. Separate weights and different edit controls make upstream speed figures an unsuitable substitute for timing the Paris fidelity test. The local Qwen comparison above remains the measured result. [mflux](https://github.com/filipstrand/mflux) |
| Larger video models and controlled moves | MLX LTX 2.5 and its control adapters require another large install. FastVideo FastMetal's released Wan 5B benchmark is text-to-video. Its published latency does not measure a reference-image edit. Reported MPS failures include Union Control's unsupported float type and black frames in ComfyUI with one attention implementation. [LTX MLX](https://github.com/dgrauet/ltx-2-mlx) · [FastVideo](https://github.com/hao-ai-lab/FastVideo) · [LTX Desktop issue 197](https://github.com/Lightricks/LTX-Desktop/issues/197) · [ComfyUI issue 15818](https://github.com/Comfy-Org/ComfyUI/issues/15818) |
| Research models for matting, repair and depth | MatAnyone 2 and ProPainter grant noncommercial use. Apple SHARP and Depth Pro 2 publish separate research model terms. Video Depth Anything Large uses CC BY-NC 4.0. The Small weights use Apache-2.0. These have not been benchmarked here. [MatAnyone 2](https://github.com/pq-yang/MatAnyone2) · [ProPainter](https://github.com/sczhou/ProPainter) · [SHARP](https://github.com/apple-aiml-research/ml-sharp) · [Depth Pro 2](https://github.com/apple-aiml-research/ml-depth-pro-2) · [Video Depth Anything](https://github.com/DepthAnything/Video-Depth-Anything) |
| Prompted subject tracking | The source survey found SAM 3.1 in MLX-VLM and MatAnyone 2 as an alpha-refinement lead. Neither has a calibrated Hit production acceptance result. The point-seeded SAM 2.1, Vision and RVM runs above are the local compositing evidence. |
| Other image and video weight licences | Qwen-Image-2.1 has a separate research licence. Hit's installed still editor uses the 2511 model. The published MiniMax H3 and H3-Image weight licences exclude the Netherlands as part of the EU. These three alternatives were left out of the installation. [Qwen 2.1 licence](https://huggingface.co/Qwen/Qwen-Image-2.1/blob/main/LICENSE) · [H3 licence](https://huggingface.co/MiniMaxAI/MiniMax-H3/blob/main/LICENSE) · [H3-Image licence](https://huggingface.co/MiniMaxAI/MiniMax-H3-Image/blob/main/LICENSE) |
| Specialized glitch, blur and colour tools | The tested Metal effects include halation, grain and a block-carry effect. For a project that specifically needs analog NTSC signal processing, motion-vector bitstream edits, subframe motion blur, a standalone GLSL runner, or film colour lookup tables, the corresponding leads are still unbenchmarked here. [ntsc-rs](https://github.com/ntsc-rs/ntsc-rs) · [FFglitch](https://ffglitch.org/) · [blur](https://github.com/f0e/blur) · [glslViewer](https://github.com/patriciogonzalezvivo/glslViewer) · [G'MIC](https://gmic.eu/) |
| External effects catalogue | The independent audit identified Remotion effects and the larger GL Transitions catalogue as useful sources. The GridFlip reference and Hit Metal port are replayable above. General Remotion effects integration remains open. |
| CapCut or Resolve project delivery | capcut-cli targets CapCut draft files. Direct edits require checking compatibility with the recipient's CapCut version. Shotcut was actually tested locally. Blackmagic's 21.1 feature chart puts the scripting API in Studio. The editable Pireel exports have been parsed, and opening them in commercial NLEs remains unverified. [capcut-cli](https://github.com/renezander030/capcut-cli) · [Resolve 21.1 feature chart](https://documents.blackmagicdesign.com/SupportNotes/DaVinci_Resolve_Studio_21_Features.pdf) |

On the tested Mac, both user-bin and Homebrew-prefix `ffmpeg` and `ffprobe` entry points resolve to FFmpeg Full 9.0.2. The original prefix targets belonged to FFmpeg 8.1.1 and required an older x265 ABI. Retargeting the two user-owned executable links fixed third-party subprocesses from a fresh shell, Python and Node. A Homebrew relink can change these targets. Check the PATH and selected paths with `hit doctor --human`.

## Testing an edit

- Treat a motion spike as a place to look. A pan, cut, or exposure change can
  also score high. Read the source frames in order. Include time to understand
  what starts the motion and what changes afterwards.
- The Shotcut file keeps the source handles. The MP4 is the review
  deliverable. Keep the raw media accessible when handing off the timeline.
- For a Paris comparison, make a cut with the setup then a tighter
  action-first opening. Test a title occlusion or an audio lead separately
  if it improves the transition. Watch on a phone and decide which cut reads
  faster before examining numbers.
- Export checks measure the encoded file. Trial Reels put the edit in front
  of non-followers first. Test one opening change at a time and log watch
  time, sends per reach, and non-follower reach where those metrics are
  available. Use `hit ingest` for dashboard readings and `hit curve` to
  revisit observations. Keep the edit and source range with the readings.
  Trials reach different samples of viewers. Repeat across several stories
  before attributing a difference to the edit. No reach was measured from
  these local renders. [Meta's Trial Reels guide](https://about.fb.com/news/2024/12/trial-reels-try-content-non-followers-first-see-what-perfoms-best/)
- Reposts can surface the credited original to the reposter's followers. A
  useful candidate is a specific shot a real participant recognizes and
  wants to share, such as the reveal from a trip they took with you.
  [Meta's repost explanation](https://about.fb.com/news/2025/08/new-instagram-features-help-you-connect/)
