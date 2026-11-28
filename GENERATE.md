# Generate local video from a still

`hit generate` runs two Apple Silicon image-to-video backends. Setup downloads
public model files. Once installed, the clip command runs with local model paths
and offline model-hub settings. `generate clip` defaults to LTX. Use `--model wan` to select Wan. It accepts a still image and a motion prompt and
writes a silent clip for editing. The MP4 carries AI generation metadata.

| Model | Download | Runtime | Model terms |
| --- | ---: | --- | --- |
| `wan` | 7.93 GB | [stable-diffusion.cpp Metal release](https://github.com/leejet/stable-diffusion.cpp/releases/tag/master-1133-52491bd) | [Wan 2.2 Apache-2.0](https://huggingface.co/Wan-AI/Wan2.2-TI2V-5B), [GGUF transformer and VAE](https://huggingface.co/off-grid-ai/Wan2.2-TI2V-5B-GGUF), [UMT5 companion](https://huggingface.co/off-grid-ai/Video-Companions-GGUF) |
| `ltx` | 26.59 GB | [LTX 2 MLX v0.18.0](https://github.com/dgrauet/ltx-2-mlx/releases/tag/v0.18.0) | [LTX Community License](https://huggingface.co/dgrauet/ltx-2.3-mlx-q4/blob/main/LICENSE), [Gemma Terms](https://gemma.ai/resources/terms/) |

Setup requires `curl`. LTX setup also needs `git` and `uv`. Rendering requires
`ffmpeg` with H.264 encoding and `ffprobe`. The Wan prebuilt runtime targets
macOS 26.7.2 on arm64. Runtime and weight revisions, sizes and SHA-256 values
are pinned in [the generator](src/hit/ext_generate.py) and [the asset manifest](src/hit/local_video_models.json).

```sh
hit generate status --human
hit generate setup --model wan
hit generate status --verify
hit generate clip still.jpg --model wan --out out/bird-motion \
  --width 512 --height 512 --frames 49 --fps 24 --seed 146 \
  --prompt 'A locked-off shot. The bird blinks and turns its head slightly. The statue and building stay still.'
```

Native inference has a two-hour deadline by default. `--timeout SECONDS`
changes the limit, which starts after Hit acquires the heavy inference lock.
Progress and elapsed time go to stderr. JSON stays on stdout. A timeout or
interruption saves a private backend log beside the requested output and
reports its path. The output path remains available for a retry.

Wan's `--vae-mode auto` uses the stock Metal decoder. `--vae-mode tiled`
uses 256×256-pixel spatial tiles and four-latent-frame temporal tiles,
decoding one latent frame per batch to limit peak memory. Try a short
384×384, 13-frame test before running a longer sequence. `--vae-mode cpu`
moves only the VAE to CPU as a slow fallback. Tiled and CPU modes are
diagnostic options. A retry through `generate clip` starts with a new
generation pass. To compare decoders on exactly the same denoised latent,
adapt the pinned upstream DGL graph to save and reload that tensor through
the runtime's `tensor::save` and `tensor::load` operations.
[Pinned Wan VAE options](https://github.com/leejet/stable-diffusion.cpp/blob/52491bd9f1fc15281791723bdff13baab7fd6819/docs/models/wan.md#L653),
[Upstream Wan I2V graph](https://github.com/leejet/stable-diffusion.cpp/blob/52491bd9f1fc15281791723bdff13baab7fd6819/docs/dgl/wan/wan2-2-ti2v-5b-img2video.dgl)

Use `--model ltx` in setup and clip to try the same shot with LTX. Wan
requires width and height divisible by 32 and a frame count of `4n+1`.
LTX uses multiples of 64 and `8n+1` frames. The crop fills the requested
frame with a centered Lanczos resize. Hit writes the conditioned source,
backend log, clip and generation JSON into a new folder after fully decoding
the result and verifying its dimensions and frame count. The JSON includes
the original file hash, prompt, seed, timings and output hash for comparison.
Use the MP4 as a source in `hit studio` or `hit compose`.

The default cache is `$HIT_HOME/vendor/local-video` or
`~/.local/share/hit/vendor/local-video` when `HIT_HOME` is unset. You can give
each command the same `--cache PATH` to use another drive. Setup resumes
interrupted public downloads from validated ranges. Leave extra disk space
for assembling the largest single file (Wan 3.66 GB, LTX 11.32 GB). Setup
uses the pinned Hugging Face sources by default. For slow connections, an
explicit `--hf-endpoint https://HOST` can fetch the same public files through
a mirror with origin fallback and the same final checksum verification.

Both model packs passed `hit generate status --verify` on the M4 Max.
The first Wan Paris shot used 384 × 384 pixels, 25 frames at 12 fps,
seed 146 and ten sampling steps. Its 2.083-second MP4 took 21 min 28 s
to render. Sampling took 307.08 s and VAE decoding took 921.51 s. The last
stage wrote no frames until it finished. In the contact sheet the crow's
position changes slightly and the rooftop, window outlines, statue and leaves
lose texture. Use the original photo for fine detail. The matched LTX 2.3 run used the same photo, prompt, crop, seed, frame count
and playback rate. It took 73.5 s of native inference and 73.8 s wall time.
its VAE decoded in 0.8 s. The crow opens its beak, but the framing drifts
and the building softens. The runtime reported 6.75 GB peak Metal memory in
the decoder. The first square sample did not record whole-process memory. A second
448 × 832, 49-frame LTX attempt on the same 48 GiB Mac stopped when macOS
reported memory pressure during refinement, 50 s after launch. At one-second
intervals the job's process tree peaked at 15.87 GiB physical footprint and
11.42 GiB resident memory. System swap stayed below its starting value.
There is no finished portrait clip from this attempt. The LTX defaults match
the completed 384-square, 25-frame sample.

Play `generation-pro/wan-native-probe/clip.mp4` in the local media bench. The
same directory contains `contact-sheet.jpg`, the conditioned source, the
native log and the measured settings and hashes in `generation.json`.
Play `generation-pro/ltx-native-probe/clip.mp4` and inspect the matching
`contact-sheet.jpg` to judge the action against the still.
Both model packs appear in `generation-pro/verified-model-cache.json`.

## MotionClone research

The original pinned MotionClone I2V script selects CUDA and imports its
xformers attention module before processing `--without-xformers`. Its pinned
xformers release has no macOS wheel. On the M4 Max, Torch reported MPS
available and CUDA unavailable, and the custom attention import failed.
The repo tree at this revision did not provide a license file. A separate
Apple port and rights check would be needed before building on that
implementation. [MotionClone repository at the tested commit](https://github.com/LPengYang/MotionClone/tree/8b3d937f005a90c2950c2ec96332fa5c34190c70), [xformers 0.0.20 files](https://pypi.org/project/xformers/0.0.20/#files)
