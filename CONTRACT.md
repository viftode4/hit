# hit contract

What callers can rely on.

## Output

Every command prints exactly one JSON object on stdout.

Success: `{"protocol_version": 1, "ok": true, "command": "<name>", "data": {...}}`

Failure: `{"protocol_version": 1, "ok": false, "command": "<name>", "error": {"code": "...", "message": "..."}}`
with exit status 1.

`--human` prints a readable view instead and is not a stable format.

Errors may include `error.details`. For `effect matte`, `matte_needs_review`
includes the review reasons and paths to the saved matte, metrics and seed
preview when available.

`hit --version` includes the installed build commit and an indication of
uncommitted changes when present. The `data.build` object in `hit schema`
provides the full `commit` and a `dirty` boolean for agent callers. Both are
`null` when build provenance is unavailable, including editable installs.
`data.version` remains the public package version.

Error codes: `unknown_account`, `unknown_campaign`, `invalid_payload`,
`invalid_json`, `corrupt_file`, `file_not_found`, `no_token`, `api_error`,
`network_error`, `account_not_assigned`, `not_professional_account`,
`unknown_post`, `missing_tool`, and the publishing codes listed below. `hit
schema` lists every command.

## Storage

- Files under `HIT_HOME/accounts/<handle>/` are JSON Lines.
- `snapshots.jsonl` and `campaigns.jsonl` are append-only. hit never rewrites
  or deletes a recorded observation.
- `posts.jsonl` holds one line per post and is rewritten atomically when a
  capture adds to what is known about a post. A capture never erases a field
  it does not report.
- The state hit reports is the newest value of each metric across all
  snapshots, because sources report different metrics.
- Ingesting the same capture twice writes nothing the second time. A capture
  is identified by `(scope, id, captured_at)`.

## Numbers

- A rate whose inputs are missing is `null`. hit does not estimate missing
  metrics.
- `profile_activity_sample` counts posts with views that report both profile
  visits and credited follows. In a boost plan, the follower range at the
  current conversion is `[null, null]` until conversion is measured.
- Inputs that were not measured for the account are listed under
  `assumed_inputs` in a boost plan.
- `posted_at` is decoded from the Instagram media id when the capture does
  not supply it.

## Reading other accounts

- `scout account` and `comments` use Instagram's official API only. `swipe
  shorts` reads YouTube view counts and auto-captions and never downloads a
  video.
- hit does not crawl: each command reads one account, one channel or one post.

## Publishing

- Only `hit publish` sends a write to Instagram. No other command posts,
  comments, messages, follows or spends.
- `hit publish` refuses, each with its own error code, unless: the item is
  approved (`approval_required`), the approval carries the owner's words, the
  file and caption hash to what was approved (`file_changed`,
  `caption_changed`), it is not already published (`already_published`), no
  earlier attempt is unresolved (`publish_uncertain`), its not-before time
  has passed (`not_before`), the media check passes (`media_check_failed`,
  `media_check_unavailable`) and quota remains (`publishing_quota_exhausted`,
  `publishing_quota_unknown`).
- Every step is recorded in `queue.jsonl` before the next one is taken. A
  container is created once and never published twice.
- `--dry-run` sends nothing.
- An approval is the owner's decision. `queue approve` records his words; an
  agent runs it only after he has said yes to that exact item.

## Local media production

- `compose EDIT.json --dry-run` validates sources, shot timing, framing,
  optional crop keyframes and fade, and effect settings without rendering.
  Relative sources resolve next to the recipe. `compose EDIT.json --out DIR`
  publishes the same export bundle as Studio in a new directory. It returns
  finished file paths and measured media checks. An advanced recipe can apply
  a speed ramp, a transition overlap, a shot look, an occluded title, parallax,
  a global look and a final mix. Picture and audio intermediates in that path
  stay lossless until delivery encoding. A flagged matte stops the export.
- `studio` serves a local project over loopback until the command stops.
  It prints the browser address on stderr. Source paths belong to the project.
  Browser imports are copied into the project's ignored output directory.
  The session stores import references and completed renders on disk.
- A Studio export includes `preview.mp4`, `edit.json`, and
  `timeline.vedit.json`. The Hit edit holds absolute source references,
  source in/out times in seconds, framing, title, effect, and strength.
  It also preserves optional crop motion, mute, and audio fade-out.
  Open it with `studio --edit EDIT.json`. The vedit file retains the source
  cuts, order, still durations, framing mode and source audio. A one-video
  export also includes the Shotcut source trim.
- `clip scan` writes `scan.json` and `review.html` with local JPEGs. Candidate
  ranges and frame PTS are seconds on the source. The default strategy
  measures sampled luma change. The `mixed` strategy adds compact movement
  and sustained sound, guards against abrupt scene changes, and reports
  the contributing signals. Supplied words are shown alongside results.
- `transcribe` defaults to installed macOS 26+ SpeechAnalyzer for `en-US`,
  then local MLX. Explicit `--lang auto` uses MLX language detection.
  `--backend apple --lang LOCALE` returns timestamped `words` and `segments`.
  Asset downloads require `--install-asset`. Missing MLX dependencies return
  `missing_tool` or `missing_model` with setup instructions. A missing audio
  stream returns `no_audio`. An all-zero Apple track returns empty timestamp
  lists. Supply a new path with `--out`. If a path exists
  or another process creates it during the command, Hit returns `output_exists`.
  `clip speech` combines supplied words and measured
  audio pauses. It writes ranked source ranges, transcript text, and
  review frames to a new directory.
- `clip cut` writes `preview.mp4` and `timeline.mlt` to a new directory. The
  timeline uses the full source via an absolute path and frame-rounded trim
  points. `check` reports the preview's measured export requirements.
- `clip flashes VIDEO --out NEW_DIR` scans every decoded video frame for short
  abrupt inserts that return to the same underlying picture. The default
  maximum is 200 milliseconds. It writes source frame indices (starting at
  zero), half-open timestamp ranges and before/insert/return images for the
  first 40 results. The `flags` array includes every result. A deliberate
  strobe or alternating cut can produce the same pattern. Review the images
  before changing an edit. Fast camera motion and subtle flashes can be missed.
- `effect light-sweep` uses the first decoded image frame and writes a portrait
  MP4 with black padding as needed. `effect parallax` uses a local Depth
  Anything V2 Small F16 Core ML model, keeps the whole frame, and reports
  the measured image displacement. `effect setup parallax` supplies the
  durable model and runtime for the default, visible and strong settings.
  Both effects return the portrait export checks.
- `effect matte` accepts a normalized foreground point and a source time
  range, writes a source-aligned matte MP4 and metrics, and can composite a
  title behind that matte. Review reasons in the reply withhold the title.
  Vision is the default. `effect matte-setup --backend sam2` installs the
  optional point-guided tracker, and `--backend rvm` installs the optional
  human alpha model. SAM accepts inclusion and exclusion points. RVM uses
  the people in the shot. `--lossless` writes a grayscale FFV1 matte.
- `effect speed-ramp` accepts ordered source seconds and playback speeds
  and writes an MP4 and the time map. The audible path uses Rubber Band.
  `effect transition` joins two inputs with a Metal optical whip and an
  aligned audio crossfade. `effect film-look` applies Metal halation and
  grain. Agent compose recipes can use `film` per shot.
- `effect shader --help` and `effect transition --help` list the installed
  Metal styles. An effect strength is between zero and one.
- `mix` takes `video` and `tracks` in a JSON file. Each of 1–12 tracks takes
  `source` and optional `start`, `end`, `at`, `gain_db`, `fade_in`, and
  `fade_out`. Times are in seconds. Relative paths resolve beside the
  recipe. Original audio is included at unity gain unless an explicit track
  uses the video file, or `mute_source` is true. Use `source_gain_db` to adjust
  automatic original audio. Fade-outs end at the earlier of the track trim
  and picture end. The picture packets are copied into the result with mixed
  AAC. See the [mix recipe](STUDIO.md#mix-against-a-finished-picture).
- `image edit` requires the workspace Qwen/ComfyUI runner. It takes one to
  three references, prompt, dimensions, and optional seed. A new output
  directory holds the PNG and JSON with model, inputs, seed, settings,
  timing, and the generated-media marker.
- `generate status [--verify]` lists local image-to-video runtimes and model
  assets. `generate setup --model wan|ltx` fetches the pinned files.
  `generate clip` requires a ready backend. It saves the conditioning image,
  silent MP4 and model, prompt, seed, source and output checksums. See
  [Generate local video](GENERATE.md) for required disk, dimensions and frames.

## Image watermarks

- `watermark setup` installs a fixed wmr release after verifying its archive
  SHA-256. Subsequent commands verify the installed files against the receipt.
- `watermark inspect` reports container metadata and, for Gemini, visible-logo
  detection. It cannot detect hidden SynthID watermarks.
- `watermark clean` preserves the input and refuses existing output/report
  paths, including symlinks. It stages the image and report, validates decoded
  dimensions and alpha, then publishes with exclusive hard links. Failed
  processing does not publish a candidate image. If publishing the report
  fails, the just-created image is removed.
- `metadata` must preserve decoded RGBA exactly. `visible`, `hidden` and `all`
  require PNG output; pixel processing refuses transparent inputs. Only
  Gemini supports `visible`/`all`; the logo profile is not generic inpainting.
- `hidden`/`all` regenerate image pixels, may change content and require
  models. Downloads are disabled unless `--download-models` is passed.
  Apple Silicon explicitly uses CoreML; other platforms use CPU.
- A success envelope means processing completed. The report's
  `verification.status` is always `unverified`: no provider check runs and no
  media is uploaded automatically. ChatGPT regeneration is experimental.
- Reports contain exact file hashes and sampled RGB quality measurements,
  plus the backend log. Missing provider evidence is never inferred from
  metadata stripping, image differences or exit status.
- Additional errors include `output_exists`, `unsupported_platform`,
  `unsupported_mode`, `invalid_option`, `invalid_output`, `invalid_image`,
  `unsupported_alpha`, `checksum_mismatch`, `invalid_archive`, `wrong_version`,
  `setup_failed`, `tool_error`, `tool_timeout`, `disk_space`, `missing_output`,
  `dimension_change`, `alpha_change`, `source_changed`, `pixel_change`,
  `no_pixel_change`, and `output_error`.

## What hit does not do

It does not log in with a password, use a private API, comment, message,
follow or spend money. The token is never printed, logged or placed in a URL.
