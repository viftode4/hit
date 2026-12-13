# Cloud image and video generation

`hit cloud` calls paid models through OpenRouter. Use it where the local backends in
[GENERATE.md](GENERATE.md) and `hit image` can't run (they need Apple Silicon).
Every call costs money, so every call is recorded: each output folder has a
`recipe.json` with the model, prompt, references and the measured cost, plus the
usual AI-provenance sidecar, and each call is appended to `HIT_HOME/cloud-ledger.jsonl`.

The key comes from `HIT_OPENROUTER_KEY` (a key for hit alone) or else `OPENROUTER_API_KEY`; either can also be a
line in `HIT_HOME/.env`.

**Credit reserve.** Other things can run on the same OpenRouter credit. On 26 Nov 2026 the iftodo.ai website
agent shared it, and a visitor's chat failed after film generation had spent the credit down. So before every
paid call hit reads `GET /credits` (the account) and `GET /key` (the key's own limit, if it has one). It refuses
with `over_budget` when the call would leave less than `HIT_OPENROUTER_RESERVE` dollars (default **10**). If the
credit can't be read, it refuses with `credit_unknown`. Nothing is spent in either case. A separate key only
helps if it has its own credit or limit; a second key on the same account still draws from the same credit,
and the reserve still applies.

```sh
hit cloud models --human                       # what's available, with advertised prices
hit cloud image --prompt "woodcut of a kettle steaming at dawn" --aspect 9:16 --out out/kettle
hit cloud image --prompt "the next shot: the steam becomes fog" --ref out/kettle/image.png --aspect 9:16 \
  --model google/gemini-3-pro-image --out out/fog
hit cloud clip out/fog/image.png --prompt "slow push-in; nothing morphs; no new objects" \
  --seconds 4 --aspect 9:16 --out out/fog-clip
```

## Images
- Default model `google/gemini-3.1-flash-image` (about $0.07 a still). `google/gemini-3-pro-image`
  (about $0.14) follows reference images and camera directions better; `openai/gpt-5.4-image-2`
  (about $0.24) is the most detailed but may ignore the aspect ratio.
- `--ref` sends up to four reference images (a character to keep, or the previous shot to continue).
  To make the next shot of a sequence, say in the prompt what carries over *and* the new camera
  position, or the model tends to repeat the reference's layout.
- Words like "stunning, 8k, masterpiece, hyperrealistic, cinematic lighting" are removed before
  sending (`prompt_sent` in the recipe shows what was sent). They pull models toward the glossy
  default look. `--keep-boilerplate` sends the prompt as written.

## Clips
- Default model `google/veo-3.1-lite`, 4 s, 720p, no audio: $0.12. `alibaba/wan-3.0` (about $0.30
  per 5 s) moves more and holds a drawn style well. Measured 26 Nov 2026 on illustrated stills.
- The still is the first frame (`--last` adds a last frame). Use the same aspect ratio for the still
  and the clip, or the clip is letterboxed.
- Before submitting, hit reads the model's advertised price for this duration, resolution and audio
  setting and refuses with `over_budget` above `--max-cost` (default $1.00). Nothing is spent then.
- `check.png` shows the first, middle and last frame. Look at it before using the clip: generated
  motion tends to melt faces and hands, and drift after about 3 s. If it does, use a camera move on
  the still in `hit studio` or `hit compose` instead.
- Prompt for motion, not content: name the camera move, what moves, and that nothing else changes.

Label generated media as AI-generated when publishing.
