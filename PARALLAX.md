# Animate a still with local depth

On Apple Silicon macOS with Swift Command Line Tools, FFmpeg, FFprobe and uv on the machine, prepare the model and Python environment once.

```sh
hit effect setup parallax
hit effect parallax PHOTO.jpg --out subtle.mp4
hit effect parallax PHOTO.jpg --motion visible --out visible.mp4
```

Setup reports the installed model and interpreter as JSON. It uses a versioned cache under `HIT_HOME/vendor/parallax`, defaulting to `~/.local/share/hit/vendor/parallax`. Repeated setup reuses the installed runtime. The first run needs about 512 MiB of free work space and can fetch roughly 46 MB from Apple plus Python packages from PyPI. When the official benchmark package is already under `HIT_HOME/out/media-tools-bench/depth`, setup checks its three model files by SHA-256 and skips the Apple download. `--archive PATH` accepts the original Apple zip with the same pinned SHA-256 check.

The model is Depth Anything V2 Small F16, distributed by Apple. Setup prepares CPython 3.11 with NumPy 2.4.6, Pillow 13.0.0, and OpenCV headless 5.1.0.95 in an isolated environment. After setup, render commands run locally without downloads. Optional `--model` and `--python` override the defaults. [Apple Core ML models](https://developer.apple.com/machine-learning/models/) · [Apple model card](https://huggingface.co/apple/coreml-depth-anything-v2-small)

## Choose the amount of motion

| Option | Requested peak near-to-far disparity | Use |
| --- | --- | --- |
| `--motion subtle` | 0.8% of the picture's short side | Default for complex edges, foliage or architecture |
| `--motion visible` | 2.4% | Clearly readable motion. Inspect the subject's silhouette and surrounding straight lines |
| `--motion strong` | 4.0% | More pronounced motion for simpler backgrounds. Review at full size |
| `--strength 0.016` | 1.6% | Numeric control in the 0–0.05 range. Use 0 for a still comparison |

On the Paris crow still, subtle yielded about 9 pixels of near-to-far disparity
at 1080 pixels wide. Visible yielded about 26 pixels. Use visible when the
movement needs to read at phone size, then inspect the subject edge at full size.

The effect moves existing pixels according to relative depth. The full frame fits into 1080×1920 with black margins where needed. A single photograph leaves the background behind subjects unobserved. Depth jumps can stretch the adjacent pixels, especially around leaves, fur, hair, railings and building lines. If the preview bends contours, lower the strength. [DepthFlow's examples of edge limits](https://depth.tremeschin.com/docs/inputs/)

The default export is a four-second, 30 fps H.264/AAC MP4 with a silent audio track. `--seconds` accepts whole seconds. The JSON report includes the model, displacement measurements and render timings alongside Hit's technical checks. Choose a new output path on each render.

For a later edit, `hit.ext_parallax.parallax_intermediate` can write 30 fps, audio-free, lossless FFV1 Matroska. It supports fractional durations, rounded up to a full frame, and writes to a new path.
