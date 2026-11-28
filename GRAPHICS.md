# HTML motion graphics

`hit graphics` uses HeyGen’s HyperFrames to render authored HTML, CSS and
JavaScript over local video. It works well for animation timed to a real shot,
layered titles, progress meters and vector transitions. Keep the project
directory so another agent can edit the timing and rerender the original media.
[HyperFrames authoring guide](https://github.com/heygen-com/hyperframes)

## Setup

Install Node.js 22.12 or newer, npm, Chrome or Chromium, and FFmpeg with ffprobe.
Then run `hit graphics setup`. It installs HyperFrames 0.9.53 and GSAP 3.13.0
using the bundled npm lock and the public npm registry. Subsequent runs reuse
the installed runtime. `--offline` restricts a fresh installation to packages
already present in the local npm cache.

The JSON response includes `data.gsap_asset`. Copy that file into each GSAP
project and reference it with `<script src="gsap.min.js"></script>`. Keep fonts,
footage, images and other scripts in the project as well so it renders without
internet. Hit uses an installed browser and disables HyperFrames telemetry and
update checks with the environment switches supported by the pinned CLI.
For a custom installation, pass `--browser /path/to/chrome` to
both commands or set `HYPERFRAMES_BROWSER_PATH`.

```sh
mkdir -p motion
hit graphics setup > hyperframes-setup.json
cp "$(jq -er '.data.gsap_asset' hyperframes-setup.json)" motion/gsap.min.js
cp footage.mp4 motion/source.mp4
```

## Example composition

Save this as `motion/index.html` with a source clip at least three seconds long.
The composition and animation share the `intro` ID. HyperFrames seeks the
paused timeline at the render frame timestamps.

```html
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>Footage title</title>
  <style>
    body { margin: 0; background: #111; color: #fff; }
    main { position: relative; width: 1080px; height: 1920px; overflow: hidden; }
    video { width: 100%; height: 100%; object-fit: cover; }
    h1 { position: absolute; left: 96px; bottom: 280px; margin: 0;
         font: bold 92px/1 Arial, sans-serif; text-shadow: 0 4px 12px #0009; }
  </style>
</head>
<body>
  <main data-composition-id="intro" data-start="0" data-duration="3"
        data-width="1080" data-height="1920">
    <video id="footage" class="clip" data-start="0" data-duration="3" data-track-index="0"
           src="source.mp4" muted playsinline></video>
    <h1 id="place-title" class="clip" data-start=".25" data-duration="2.75" data-track-index="1">
      Paris
    </h1>
  </main>
  <script src="gsap.min.js"></script>
  <script>
    window.__timelines = window.__timelines || {};
    window.__timelines.intro = gsap.timeline({ paused: true })
      .fromTo("#place-title", { y: 32, opacity: 0 },
              { y: 0, opacity: 1, duration: .55, ease: "power3.out" }, .25);
  </script>
</body>
</html>
```

```sh
hit graphics render motion --out preview.mp4 --fps 30 --quality draft
hit graphics render motion --out delivery.mp4 --fps 30 --quality delivery
```

The command runs HyperFrames with `--strict` to stop on lint errors. It
requires a new MP4 filename and reports the actual dimensions, frame rate,
frame count, duration and audio codec (when present). Check a few frames around
the animation and listen to the output, especially after changing the media
start or audio timing. For a Reel, run `hit check delivery.mp4` as a separate
delivery check. Open a project's HTML through HyperFrames preview when
editing animations interactively.

Keep media paths local and relative. For an audible overlay track, use a local
audio asset as a timed `<audio>` element. HyperFrames' native audio mixing also
reads the source video stream, so decode and listen to confirm the resulting mix.
The browser and system font versions can affect pixels between machines.
[HyperFrames render options](https://github.com/heygen-com/hyperframes/blob/main/docs/guides/rendering.mdx)
