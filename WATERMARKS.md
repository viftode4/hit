# Image watermark processing

Use `hit watermark` for standalone image work and social media. It wraps the
native [wmr v1.17.1 release](https://github.com/froggeric/gemini-watermark-and-synthid-remover/releases/tag/v1.17.1)
locally, with pinned SHA-256s for Apple Silicon, Intel macOS, Linux x86-64 and
Windows x86-64. Only Apple Silicon has been exercised here. No API key, paid
service or cloud image upload is required for processing.

```sh
hit watermark setup
hit watermark doctor
hit watermark inspect original.png --provider gemini
hit watermark clean original.png --provider gemini --mode visible --out logo-clean.png
hit watermark clean original.png --provider chatgpt --mode metadata --out metadata-clean.png
hit watermark clean original.png --provider gemini --mode all --download-models --out gemini-processed.png
hit watermark clean original.png --provider chatgpt --mode hidden --out chatgpt-processed.png  # add --download-models on first use
```

Choose a new output name for each run. Pixel processing writes PNG; metadata
processing retains PNG/JPEG format. Inputs must be still PNG/JPEG, up to 25 MP.
Transparent images support metadata mode only. The original remains untouched.
Each output gets `OUTPUT.watermark.json` with hashes, dimensions, backend
version, processing log, sampled quality metrics and verification status.

| Mode | Operation | Limits |
|---|---|---|
| `visible` | Detect and reverse Gemini's visible logo blend | Gemini logo profiles only; not arbitrary text or logos |
| `metadata` | Strip AI provenance from container bytes | Exact decoded pixels preserved; hidden marks remain |
| `hidden` | SDXL image-to-image regeneration | Lossy; does not remove visible logos; ChatGPT experimental |
| `all` | Gemini visible-logo processing, then regeneration | Gemini only; same hidden-mark limits |

`visible`, `hidden` and `all` also discard provenance metadata through the
backend's image re-encode. If visible detection finds no match and wmr produces
no image, hit returns `missing_output` with an inspection hint; no candidate
is published. `doctor` readiness covers the binary and image tools; wmr checks
the required models on use.

The first hidden run needs local models. `--download-models` permits the
backend's pinned downloads: about 4.7 GB CoreML on Apple Silicon, or 7.3 GB for
CPU elsewhere, plus unpacked files and runtime cache. At least 12 GiB free is
required on the model and CoreML runtime-cache volumes before a download.
Models live under `~/.cache/wmr/` (or `WMR_COREML_SD_MODELS_DIR`) and are
reused. Without this flag the backend must use cached models or fail.
Do not run concurrent first-use downloads. CoreML may compile models on the
first run. The CPU path can be very slow.

Hidden processing defaults to strength 0.10 and 50 steps. `--strength` accepts
0.02–0.15; lower strength preserves more pixels but is a weaker intervention.
The backend decides whether to restore source detail based on luminance.
`--no-restore-detail` omits restoration at the cost of more visible changes.
Neither setting guarantees watermark removal. Inspect faces, lettering,
textures, fine lines and color before using the result.

## What the evidence supports

The visible Gemini diamond, C2PA container metadata and hidden SynthID pixel
signals are separate things. Removing one says nothing about the others.

- wmr publishes [Gemini verifier validation](https://github.com/froggeric/gemini-watermark-and-synthid-remover/blob/v1.17.1/docs/research/synthid-regen-validation.md)
  and [detail-restoration evaluation](https://github.com/froggeric/gemini-watermark-and-synthid-remover/blob/v1.17.1/docs/research/bandsplit-restore-evaluation.md).
  These are the author's tests, not guarantees for every image or provider.
  wmr has no hidden-watermark detector. Its older spectral detector was removed.
- [DeSynth](https://github.com/0xROOTPLS/DeSynth) publishes a ChatGPT original
  and processed example with reported provider checks. It uses a different,
  heavier Qwen pipeline and was tested on Windows/NVIDIA. Those results do not
  validate wmr's SDXL pipeline on ChatGPT.
- [remove-ai-watermarks](https://github.com/wiltodelta/remove-ai-watermarks)
  publishes ChatGPT/Gemini examples and extensive research. Its image path is
  CUDA-oriented; its Apple support does not make that image pipeline a native
  Mac replacement.
- [NoAI issue 10](https://github.com/mertizci/noai-watermark/issues/10)
  reports a ChatGPT failure. Its local metadata inspection is not an invisible
  watermark decoder. A promising README is insufficient evidence.

`processing: completed` means a validated output file was produced. Hit
records `verification.status: unverified` in the local report. Record any
external verdict separately with the file hash.

Use the same verifier for the original and final file when possible.

- ChatGPT images have been checked with [OpenAI's public verifier](https://openai.com/research/verify/)
  and with [Google SynthID Detector](https://synthid.com/), which identified
  OpenAI as the source of the detected signal in the gallery test below.
- Gemini: [SynthID Detector](https://synthid.com/) or Gemini's Verify with SynthID.
  [Google's official instructions](https://support.google.com/gemini/answer/16722517?hl=en).

Keep the returned verdict with the output hash and date in your work record.
`Not detected` means that verifier found no supported signal in that file;
it does not prove the absence of every watermark or AI origin. Do not upload
private media to a verifier automatically. Generated still images retain the
Instagram AI label when posted in Instagram; `hit` publishes Reels only, and
Reels made from these images use `--ai-label`.

## Fidelity and verification

- **Define what has to look the same.** In a gallery photo that can mean the
  full canvas, brushwork, perspective, shadows, and details outside the painting.
  Compare the whole image and matching full-size crops. Pixel metrics help
  quantify a change, while a shifted brushstroke and a blurred stroke can
  produce very different impressions even at similar scores.
- **Use another view of the subject when it has tested negative.** Its actual
  texture can be a better source than a stronger model. The gallery result
  reused a high-resolution close-up, fitted it to the canvas and matched the
  local lighting. The room came from the earlier gallery version that passed.
  If the room is where fidelity falls short, a model upgrade would need to
  improve that part specifically.
- **Be careful about bringing detail back from the marked original.** A local
  blend or frequency edit may look almost unchanged while the signal survives.
  A new composite or export needs a verdict for its own bytes. Track the
  appearance and the exact detector outcome as separate facts.

On 2026-11-25, Google SynthID Detector identified OpenAI SynthID in three
WhatsApp gallery JPEGs. It returned “not detected” for a separate close-up of
the same painting. These were the observed outcomes for the gallery versions.

| Change | Detector outcome | Visual outcome |
|---|---|---|
| Default Hit regeneration | Spotlight “not detected” and two brighter views still detected | Spotlight softened brushstrokes and room texture |
| Rebuilt rooms with the full close-up | Two “not detected” and the third unverified due to quota | Changed the look and details of the original rooms too much |
| Narrow frequency blend on the three originals | All three still detected | Kept framing and detail close to the originals |
| Close-up fitted to the previously passing spotlight edit | “Not detected” on the final composite | Restored brushwork while keeping the earlier edit's room, which still had softer wall texture |
| Full room regeneration and close-up fitted to the daylight and sunlit views | Both final composites “not detected” | Kept the gallery layouts and full canvas, with some softer wall and window detail |

The backend log showed that the initial daylight and sunlit runs had blended
in source detail, while the successful spotlight room used full regeneration.
For the two remaining rooms, `--no-restore-detail` matched that behavior. The
separate close-up supplied the brushwork. Google SynthID Detector returned
“not detected” for each of the three final gallery PNGs. This result covers
these rooms, this painting reference, and the exact files checked.

## Local validation

The 2026-11-25 Apple Silicon run used pinned public Gemini and ChatGPT source
fixtures. Their source URLs, commits, hashes and attribution are stored in the
ignored `~/personal/social/vendor/watermark-fixtures/fixtures-sources.json`;
images and model weights are not committed to Kit. Runtime outputs and reports
live in `~/personal/social/out/watermark-validation/`.

Native metadata stripping preserved exact decoded pixels and input hashes.
Gemini's legacy visible diamond was detected at 80% confidence and processed;
about 0.11% of sampled pixels changed. The diamond was visually absent, but
native detection still reported a weak V1 match at 40.2%; that detector alone
does not settle visible absence. The initial local run ended before the browser
challenge on OpenAI Verify and the welcome screen on the Google portal were
cleared. Automated tests check overwrite
refusal, source aliases, failed processing, missing output, dimensions, alpha,
metadata pixel identity, checksum mismatch and unsafe archives. Hidden
processing and independent provider-verifier outcomes must be assessed
separately; do not infer them from these checks.

Real CoreML regeneration completed for both pinned images at strength 0.10,
50 steps, with no detail restoration on these dim inputs:

| Sample | Output | Processing | Sampled RGB PSNR / MAE |
|---|---|---|---|
| Gemini, 2400×1792 | `gemini-all.png` | Six GPU tiles, 77 seconds regeneration; first run including model download/compile took 435 seconds | 31.80 dB / 3.76 |
| ChatGPT, 1460×1078 | `chatgpt-hidden.png` | Four GPU tiles, 48 seconds regeneration; installed command completed in 68 seconds with cached models and downloads disabled | 31.47 dB / 4.21 |

The Gemini result retained the illustration and had no native visible-logo
match after regeneration (V1 confidence 1.2%). The ChatGPT result softened
skin and changed small lettering; it needs visual approval before use.
Both outputs kept their original dimensions and alpha. Their C2PA provenance
was absent on subsequent inspection.

Later that day, both original public fixtures tested positive, and both exact
Hit outputs tested “not detected” on their respective verifiers. The Gemini
pair was checked with Google SynthID Detector and the ChatGPT pair with
OpenAI Verify. The screenshots are in the local validation directory above.
Each fixture establishes one before-and-after result.

The full automated suite passed 117 tests, with one opt-in native hidden test
skipped; the real image runs above exercised that native processing separately.
Kit installed the commands and the updated `hit` skill in both personal
profiles. `hit schema`, `watermark doctor`, output-collision refusal and
inspection of the actual runtime outputs were checked after installation.
