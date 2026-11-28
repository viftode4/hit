"""Render local effects for Reels."""
from __future__ import annotations

import tempfile
from pathlib import Path

from . import ext_media, ext_parallax, store, studio_shader, studio_transition

COMMANDS = {
    "effect light-sweep": "Sweep a soft reflection over a full image in a Reel",
    **ext_parallax.COMMANDS,
    "effect matte": "Track a seeded foreground matte and optionally put a title behind it",
    "effect matte-setup": "Install and verify an optional local matte backend",
    "effect film-look": "Grade a local video with warm halation and moving grain",
    "effect shader": "Apply a Metal look or optical effect to a local video",
    "effect stabilize": "Stabilize local footage using Gyroflow optical motion tracking",
    "effect transition": "Join two original local videos with a Metal transition and audio crossfade",
    "effect speed-ramp": "Retime a clip with continuous speed changes and pitch-preserved sound",
}


def register(sub, common, account) -> None:
    group = sub.add_parser("effect", parents=[common], help="Render a local video effect")
    actions = group.add_subparsers(dest="action", required=True)
    sweep = actions.add_parser("light-sweep", parents=[common], help=COMMANDS["effect light-sweep"])
    sweep.add_argument("input", type=Path, help="still image")
    sweep.add_argument("--out", type=Path, required=True, help="output MP4")
    sweep.add_argument("--seconds", type=int, default=4, help="clip duration in seconds (default 4)")
    sweep.add_argument("--strength", type=float, default=0.16,
                       help="fraction of highlight headroom to add at the brightest spot, 0 to 1 (default 0.16)")

    matte = actions.add_parser("matte", parents=[common], help=COMMANDS["effect matte"])
    matte.add_argument("input", type=Path)
    matte.add_argument("--out", type=Path, required=True, help="new directory for the matte and report")
    matte.add_argument("--start", type=float, default=0)
    matte.add_argument("--end", type=float)
    matte.add_argument("--x", type=float, default=0.5, help="Vision/SAM seed X, left to right from 0 to 1")
    matte.add_argument("--y", type=float, default=0.5, help="Vision/SAM seed Y, top to bottom from 0 to 1")
    matte.add_argument("--title", help="optional text behind the foreground")
    matte.add_argument("--backend", choices=("vision", "sam2", "rvm"), default="vision",
                       help="macOS Vision (default), prompted SAM 2.1 or RVM human alpha")
    matte.add_argument("--positive", action="append", default=[], metavar="X,Y", type=_prompt,
                       help="additional first-frame inclusion point (SAM 2.1 only, repeatable)")
    matte.add_argument("--negative", action="append", default=[], metavar="X,Y", type=_prompt,
                       help="additional first-frame exclusion point (SAM 2.1 only, repeatable)")
    matte.add_argument("--lossless", action="store_true", help="write a grayscale FFV1 matte for compositing")
    setup = actions.add_parser("matte-setup", parents=[common], help=COMMANDS["effect matte-setup"])
    setup.add_argument("--backend", choices=("sam2", "rvm"), default="sam2")

    ext_parallax.register(actions, common)

    film = actions.add_parser("film-look", parents=[common], help=COMMANDS["effect film-look"])
    shader = actions.add_parser("shader", parents=[common], help=COMMANDS["effect shader"])
    shader.add_argument("--style", choices=sorted(studio_shader.SHADERS), required=True)
    for parser in (film, shader):
        parser.add_argument("input", type=Path)
        parser.add_argument("--out", type=Path, required=True, help="new MP4")
        parser.add_argument("--start", type=float)
        parser.add_argument("--end", type=float)
        parser.add_argument("--fit", choices=("fill", "pad"), default="pad")
        parser.add_argument("--strength", type=float, default=0.55, help="effect amount, 0–1 (default 0.55)")

    transition = actions.add_parser("transition", parents=[common], help=COMMANDS["effect transition"],
                                    description="Join two original video files. Hit normalizes their framing and frame rate.")
    transition.add_argument("outgoing", type=Path, help="first local video")
    transition.add_argument("incoming", type=Path, help="second local video")
    transition.add_argument("--out", type=Path, required=True, help="new MP4")
    transition.add_argument("--style", choices=sorted(studio_transition.TRANSITIONS), default="whip")
    transition.add_argument("--seconds", type=float, default=0.65, help="overlap in seconds, 0.2–2 (default 0.65)")
    transition.add_argument("--strength", type=float, default=0.72, help="effect strength, 0–1 (default 0.72)")
    transition.add_argument("--outgoing-start", type=float)
    transition.add_argument("--outgoing-end", type=float)
    transition.add_argument("--incoming-start", type=float)
    transition.add_argument("--incoming-end", type=float)
    transition.add_argument("--fit", choices=("fill", "pad"), default="pad")

    stabilize = actions.add_parser("stabilize", parents=[common], help=COMMANDS["effect stabilize"])
    stabilize.add_argument("input", type=Path)
    stabilize.add_argument("--out", type=Path, required=True, help="new MP4 at the source dimensions")
    stabilize.add_argument("--tracking", choices=("klt", "dis"), default="klt")
    stabilize.add_argument("--gyroflow", type=Path, help="path to the Gyroflow 1.7+ executable")

    speed = actions.add_parser("speed-ramp", parents=[common], help=COMMANDS["effect speed-ramp"],
                               description="Retime to 30 fps. Slow sections reuse source frames.")
    speed.add_argument("input", type=Path)
    speed.add_argument("--out", type=Path, required=True, help="new directory for the MP4 and edit parameters")
    speed.add_argument("--point", action="append", required=True, metavar="SECONDS:SPEED",
                       help="absolute seconds from the start of the input file and speed, repeated in order. Compose speed_ramp times start at the shot trim.")
    speed.add_argument("--fit", choices=("fill", "pad"), default="pad")
    speed.add_argument("--mute", action="store_true", help="discard source sound")


def _prompt(value: str) -> tuple[float, float]:
    x, y = value.split(",")
    return float(x), float(y)


def light_sweep(source: Path, output: Path, seconds: int, strength: float, *,
                lossless: bool = False) -> dict:
    if not 3 <= seconds <= 900:
        raise store.HitError("invalid_payload", "duration must be between 3 and 900 seconds")
    if not 0 <= strength <= 1:
        raise store.HitError("invalid_payload", "strength must be between 0 and 1")

    source = ext_media._file(source)
    output = output.expanduser()
    if output.exists() or output.is_symlink():
        raise store.HitError("output_exists", f"choose a new output file: {output}")
    output = ext_media._output(output, source)
    ffmpeg = ext_media._ffmpeg({
        "anullsrc", "format", "geq", "loop", "pad", "scale", "setsar", "setpts", "settb", "trim",
    })
    width, height, fps = ext_media.W, ext_media.H, ext_media.FPS

    # Move the diagonal band fully off the image at both ends for a clean loop.
    # Shape it with a squared falloff and raise luma towards white without lifting chroma.
    center = f"(-0.28+1.56*T/{seconds})"
    distance = f"abs(X/W-0.22*(Y/H-0.5)-{center})"
    falloff = f"pow(max(0,1-{distance}/0.14),2)"
    luma = f"st(0,lum(X,Y));ld(0)+max(0,235-ld(0))*{strength}*{falloff}"
    graph = (
        "[0:v:0]trim=end_frame=1,"
        f"scale={width}:{height}:force_original_aspect_ratio=decrease:force_divisible_by=2,"
        "setsar=1,format=yuv420p,loop=loop=-1:size=1:start=0,"
        f"settb=1/{fps},setpts=N,"
        f"geq=lum='{luma}':cb='cb(X,Y)':cr='cr(X,Y)',"
        f"pad={width}:{height}:(ow-iw)/2:(oh-ih)/2:color=black[v]"
    )
    config = [ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin",
              "-i", str(source), "-f", "lavfi", "-i", "anullsrc=r=48000:cl=stereo",
              "-filter_complex", graph, "-map", "[v]", "-map", "1:a:0", "-t", str(seconds)]
    with tempfile.TemporaryDirectory(prefix=".hit-effect-", dir=output.parent) as scratch:
        staged = Path(scratch) / ("sweep.mov" if lossless else "sweep.mp4")
        if lossless:
            ext_media._run(config + studio_shader.fx_encoding(True) + [str(staged)])
            result = ext_media.check_file(staged)
        else:
            result = ext_media._encode(config, staged)
        try:
            output.hardlink_to(staged)
        except FileExistsError:
            raise store.HitError("output_exists", f"choose a new output file: {output}") from None
    result["file"] = str(output)
    return result


def shader_effect(source, out, start, end, fit, strength, style):
    if not 0 <= strength <= 1:
        raise store.HitError("invalid_payload", "strength must be between 0 and 1")
    source = ext_media._file(source)
    out = out.expanduser()
    if out.exists() or out.is_symlink():
        raise store.HitError("output_exists", f"choose a new output file: {out}")
    out = ext_media._output(out, source)
    with tempfile.TemporaryDirectory(prefix=".hit-look-", dir=out.parent) as temp:
        base = Path(temp) / "base.mp4"
        ext_media.render_file(source, base, start=start, end=end, fit=fit)
        return studio_shader.apply_shader(base, out, style, strength)


def film_look(source, out, start, end, fit, strength):
    return shader_effect(source, out, start, end, fit, strength, "film")


def run(args):
    if args.command != "effect":
        return None
    if args.action in {"parallax", "setup"}:
        return ext_parallax.run(args)
    try:
        if args.action == "light-sweep":
            data = light_sweep(args.input, args.out, args.seconds, args.strength)
        elif args.action == "matte":
            from . import studio_masks

            data = studio_masks.render_matte(args.input, args.out, start=args.start, end=args.end,
                                            x=args.x, y=args.y, title=args.title, backend=args.backend,
                                            positive=args.positive, negative=args.negative, lossless=args.lossless)
            no_track = not data["summary"]["tracked_frames"]
            withheld_title = bool((args.title or "").strip()) and not data["occlusion"]
            if no_track or withheld_title:
                status = "The matte tracked no frames." if no_track else "The title composite needs review."
                recovery = ("Inspect the saved matte and try different framing or a shorter trim."
                            if args.backend == "rvm" else
                            "Open selection.png and try a different first-frame point, framing or trim.")
                message = " ".join([status, *data["review_reasons"], recovery])
                raise store.HitError("matte_needs_review", message, details=data)
        elif args.action == "matte-setup":
            from . import studio_masks

            data = studio_masks.setup_backend(args.backend)
        elif args.action == "film-look":
            data = film_look(args.input, args.out, args.start, args.end, args.fit, args.strength)
        elif args.action == "shader":
            data = shader_effect(args.input, args.out, args.start, args.end, args.fit, args.strength, args.style)
        elif args.action == "transition":
            data = studio_transition.join_transition(
                args.outgoing, args.incoming, args.out, seconds=args.seconds, strength=args.strength, effect=args.style,
                outgoing_start=args.outgoing_start, outgoing_end=args.outgoing_end,
                incoming_start=args.incoming_start, incoming_end=args.incoming_end, fit=args.fit,
            )
        elif args.action == "stabilize":
            from . import studio_stabilize

            data = studio_stabilize.stabilize(args.input, args.out, tracking=args.tracking, executable=args.gyroflow)
        else:
            from . import speed_ramp

            data = speed_ramp.render(args.input, args.out, args.point, args.fit, args.mute)
    except OSError as exc:
        raise store.HitError("io_error", str(exc)) from None
    return "effect " + args.action, data, ext_media.human
