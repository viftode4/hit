# Saved Hit media pipelines

A pipeline is a JSON file with named steps. Edit the file and run it again against the same output directory. Hit reuses previous results for the steps whose inputs, configuration and dependencies match. The video tools still run through their normal Hit CLI commands.

```sh
hit pipeline episode.json --out out/episode --dry-run
hit pipeline episode.json --out out/episode
```

## Discover, edit and review a cut

Copy this recipe into `episode.json` beside `footage.mov`, `detail.mov` and `bed.wav`, or print the same example with `hit schema`. Use a main clip with at least four seconds for candidate selection, at least three seconds of detail footage, and a local audio bed at least 0.8 seconds long.

```json
{
  "version": 1,
  "steps": [
    {
      "id": "find",
      "command": "clip scan",
      "input": "footage.mov",
      "options": {
        "strategy": "mixed",
        "before": 2.0,
        "after": 2.0
      }
    },
    {
      "id": "edit",
      "command": "compose",
      "input": {
        "version": 1,
        "shots": [
          {
            "source": "footage.mov",
            "fit": "pad",
            "start": {
              "step": "find",
              "field": "candidates.0.start"
            },
            "end": {
              "step": "find",
              "field": "candidates.0.end"
            },
            "transition": {
              "effect": "whip",
              "seconds": 0.4
            }
          },
          {
            "source": "detail.mov",
            "fit": "fill",
            "start": 0,
            "end": 3,
            "title": "After dark",
            "speed_ramp": [
              {
                "at": 0,
                "speed": 0.85
              },
              {
                "at": 3,
                "speed": 1.1
              }
            ]
          }
        ]
      }
    },
    {
      "id": "score",
      "command": "mix",
      "input": {
        "video": {
          "step": "edit",
          "field": "preview"
        },
        "tracks": [
          {
            "source": "bed.wav",
            "gain_db": -18,
            "fade_in": 0.2,
            "fade_out": 0.6
          }
        ]
      }
    },
    {
      "id": "check",
      "command": "check",
      "input": {
        "step": "score",
        "field": "file"
      }
    },
    {
      "id": "review",
      "command": "review",
      "input": {
        "step": "score",
        "field": "file"
      }
    }
  ]
}
```

Run once with only `find` to review suggestions before editing. Open its `review` path from the output manifest, then add the edit steps. Candidate references use zero-based indices. Replace either timestamp with a number of seconds to override the suggested trim. You can also set a step's `input` to the path of a separate compose or mix JSON file. All local paths resolve beside the JSON file that declares them.

To review a single candidate against a visual question, copy `pipeline.candidate_example` from `hit schema`. The `clip candidate` step accepts the scan's `source` and `candidates.0.start` and `candidates.0.end` in `options.start` and `options.end`. It reviews sampled frames from that local window. Set `options.query` to what should be visible in the shot. The input window must be 0.5 to 10 seconds. The result links the candidate record and sampled frames through `file` and `sheet`. Check the installed model with `hit clip candidate-status` and prepare it separately with `hit clip candidate-setup`.

An accepted candidate exposes its proposed source-time `start` and `end` for a later cut or compose shot. Inspect the review evidence before adopting the trim. On abstention, the candidate record is still available and steps consuming its proposed times or their descendants show `skipped` with `blocked_by` in the active manifest. Independent steps and uses of `source`, `file`, `sheet` or the original `input_start` and `input_end` can still run. Pick another candidate or specify an explicit range to proceed.

For dialogue, use a `transcribe` step on the footage, then `clip speech` with `options.words` set to `{"step": "words", "field": "file"}` if the transcript step ID is `words`. Alternatively, use an existing word-timestamp JSON as the `words` option. To run native Apple transcription, use `options` of `{"backend": "apple", "lang": "en-US"}` with a locally installed speech asset. Missing optional runtimes are reported during execution. Prepare parallax or an optional subject matte with the corresponding Hit setup command. [Compose effects and setup](STUDIO.md)

For a generated insert, use `generate clip` with a still file and options such as `{"model": "wan", "prompt": "Slow camera move toward the window.", "seed": 146, "timeout": 7200, "vae-mode": "auto"}`. Hit writes the effective seed even if you omit it. A seed change creates a new generation step. This step uses the model already installed by `hit generate setup`. Native progress goes to stderr. If generation times out, the error gives the saved backend log path and the step has no cached result. [Local generation](GENERATE.md)

To smooth a shaky shot before editing, use the saved step below. Supply `{"step": "stable", "field": "file"}` as the shot source in a later compose step. Stabilization can crop the edges. `hit doctor` reports the local Gyroflow installation without launching it. [Gyroflow releases](https://github.com/gyroflow/gyroflow/releases/tag/v1.7.0)

```json
{"id": "stable", "command": "effect stabilize", "input": "footage.mov", "options": {"tracking": "klt"}}
```

`hit schema` lists the supported local commands, option names and typed result fields. References point to earlier steps. Dry-run checks literal compose sources, effect settings, speed points and known timing bounds without creating the output directory. A shot can pass only the checks supported by its known inputs during planning. For example, a speed ramp must start at zero and use speeds from 0.25 to 4. The last point must match the resolved trim length when the step runs. The candidate list can contain fewer items than the scan limit.

## Let a soundtrack drive the cut

Copy `pipeline.sound_example` from `hit schema` into a JSON file next to `bed.wav` and `footage.mov`. It analyzes the bed, ends a cut on the third bar marker in its plan, mixes the same bed under the new clip and measures the result. Run only `rhythm` first if you need to choose a timestamp that fits your footage. Use its zero-based `cut_plan.points` to choose a marker between 3 seconds and the length of the footage. Set `options.every` to `"beat"` for finer spacing. The points are music-time seconds snapped to the requested frame rate, which defaults to 30 fps. For a compose shot, reference a point in `start` or `end` and account for overlap or speed changes when aligning the rendered cut.

- `sound music` and `sound sfx` take `options.prompt`; `sound voice` takes either a script file as `input` or inline `options.text`. Pass the result's `file` to a mix track, or voice `words_file` to `captions`. Use a stock Kokoro voice such as `af_heart`. A generation step records the effective seed even if the recipe leaves it out.
- To place a generated one-shot effect on a beat, pass a numeric reference such as `{"step":"rhythm","field":"cut_plan.points.2"}` in `sound sfx`'s `options.at`. Reference `mix_track.at` for the mix track's timeline position and `mix_track.start` for the amount to trim from the source. Both are numeric and `mix_track.start` is zero when no trim is needed.
- `sound stems` exposes `stems.vocals.file`, `stems.drums.file`, `stems.bass.file`, `stems.other.file` and `stems.no_vocals.file`. `sound foley` takes a video and `options.cue` as a list, for example `["1.2:soft footsteps","auto:glass clink"]`. It saves an editable `mix` and sends its mixed preview onward via `file`.
- Put `sound finish` after a mix for a loudness or peak target and optional fades. A picture input keeps its picture stream in MP4 or MOV. An audio input produces WAV. Use the finished `file` in review, or `sound check` to measure audio without making a new media file.

Run `hit sound status` for local backend availability and the relevant `hit sound setup --part` outside the pipeline if needed. Dry-run checks generation settings and references without starting a model. Sound receipts record package requirements and runtime or weight signatures for their selected backend.

## Rerun and inspect

`out/episode/pipeline.json` lists active steps and artifact paths. Open `out/episode/final.mp4` to play the latest successful MP4, then reopen the same path after an edit. `final_output` is this playable path and `final_artifact` is the canonical cached revision. The alias uses the selected video's extension. The default is the last completed picture step. Set the recipe's top-level `"final": "score"` to select a specific step. If a successful run produces no selected picture, `final_output` is null and Hit retires the previous alias. Follow `edit` for the replayable compose recipe and `sheet` for review evidence.

If a shot uses a known Hit-generated picture, the finished video receives a
provenance record bound to its exact bytes. `hit queue add` recognizes the
record from the stable final path or the cached artifact and sets the AI label.
When moving a rendered file outside the project, keep its matching
`.hit-provenance.json` alongside it or set `--ai-label` at queue time.

A title edit reruns compose and its dependents while reusing discovery. A change to the source bytes or to an upstream step updates the dependent cache keys. Removing a step removes it from the active manifest. The folder's hidden cache retains earlier results, and source media lives at its original path. The `receipt` for each step records the hashes of its inputs and outputs, the tools, upstream fingerprints and the time it first completed. The runner verifies cached files before reuse.

When compose reruns, it can reuse lossless renders of unchanged shots, including their accepted subject mattes. See `result.cache.hits` and `result.cache.misses` for that render's counts.

```sh
hit pipeline prune --out out/episode
hit pipeline prune --out out/episode --apply
```

The first command lists inactive revisions and their bytes. Applying removes those cached revisions. Hit keeps the latest manifest, its step dependencies and the reusable compose shot cache. Save any inactive revision you still use outside this pipeline before applying.

Replace `bed.wav` in `score` to change the music. The mix copies the video stream and refreshes the downstream check and review. Use `source_gain_db: -9` in the `score` edit to lower the original scene audio. See the [mix recipe](STUDIO.md#mix-against-a-finished-picture).

A raw video can be reviewed before editing. Read `result.export.checks` for delivery format and `result.decode` for full stream decode. A landscape source can decode successfully even if it needs reframing to pass Reel checks.

On a step error Hit reports the failed step and leaves the last successful manifest available. Incomplete attempts are retried when the recipe runs again. A new output directory gives a cold reproduction. The allowed steps operate on local media, and model setup is a separate command.
