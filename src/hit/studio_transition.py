"""Blend two normalized Studio shots using the existing Metal worker."""

from __future__ import annotations

import math
import tempfile
from pathlib import Path

from . import ext_media as media, store, studio_shader

TRANSITIONS = {"whip", "refract", "iris", "luma", "morph", "gridflip"}
SAMPLE_RATE = 48000
SAMPLES_PER_FRAME = SAMPLE_RATE // media.FPS


def _destination(output: Path, *sources: Path) -> Path:
    output = output.expanduser()
    if output.exists() or output.is_symlink():
        raise store.HitError("output_exists", f"choose a new output file: {output}")
    return media._output(output, *sources)


def _publish(staged: Path, output: Path) -> None:
    try:
        output.hardlink_to(staged)
    except FileExistsError:
        raise store.HitError("output_exists", f"choose a new output file: {output}") from None


def _shot(source: Path) -> tuple[Path, int, bool]:
    source = media._file(source)
    video, audio = media._streams(media._probe(source))
    frames = media._number(video.get("nb_frames"))
    if (video.get("width"), video.get("height"), video.get("avg_frame_rate")) != (media.W, media.H, "30/1"):
        raise store.HitError("invalid_media", "transitions require normalized 1080×1920, 30 fps Hit shots")
    if frames is None or frames < 2:
        raise store.HitError("invalid_media", "each shot needs a known frame count of at least two")
    return source, int(frames), bool(audio)


def _audio_filter(index: int, start: int, frames: int, has_audio: bool, pad: str) -> str:
    end = (start + frames) * SAMPLES_PER_FRAME
    start *= SAMPLES_PER_FRAME
    if has_audio:
        return (f"[{index}:a:0]aresample={SAMPLE_RATE},aformat=channel_layouts=stereo,apad=whole_len={end},"
                f"atrim=start_sample={start}:end_sample={end},asetpts=N/SR/TB[{pad}]")
    return (f"anullsrc=r={SAMPLE_RATE}:cl=stereo,"
            f"atrim=end_sample={end - start},asetpts=N/SR/TB[{pad}]")


def _transition_parameters(seconds, strength, effect):
    seconds = media._number(seconds)
    strength = media._number(strength)
    if not isinstance(effect, str) or effect not in TRANSITIONS:
        raise store.HitError("invalid_payload", f"unknown Studio transition: {effect}")
    if seconds is None or not 0.2 <= seconds <= 2:
        raise store.HitError("invalid_payload", "transition must last between 0.2 and 2 seconds")
    if strength is None or not 0 <= strength <= 1:
        raise store.HitError("invalid_payload", "transition strength must be between 0 and 1")
    return round(seconds * media.FPS), strength


def apply_transition(outgoing: Path, incoming: Path, output: Path, seconds: float = 0.65,
                     strength: float = 0.72, effect: str = "whip", *,
                     lossless: bool = False) -> dict:
    """Render the tail/head overlap. Context outside the overlap stays with the caller."""
    frames, strength = _transition_parameters(seconds, strength, effect)

    outgoing, left_count, left_audio = _shot(outgoing)
    incoming, right_count, right_audio = _shot(incoming)
    if frames > min(left_count, right_count):
        raise store.HitError("invalid_payload", "the overlap must fit inside both shots")
    start = left_count - frames
    output = _destination(output, outgoing, incoming)
    ffmpeg = media._ffmpeg({"trim", "setpts", "format", "hstack", "crop", "scale", "aresample",
                            "aformat", "apad", "atrim", "asetpts", "anullsrc", "acrossfade"})

    # Pack the two textures side by side for the existing single-input Metal worker.
    width, height = 2 * media.W, media.H
    pair = (f"[0:v:0]trim=start_frame={start}:end_frame={left_count},setpts=PTS-STARTPTS,format=bgra[left];"
            f"[1:v:0]trim=end_frame={frames},setpts=PTS-STARTPTS,format=bgra[right];"
            "[left][right]hstack=shortest=1[pair]")
    decode = [ffmpeg, "-v", "error", "-nostdin", "-i", str(outgoing), "-i", str(incoming),
              "-filter_complex", pair, "-map", "[pair]", "-an", "-fps_mode", "passthrough",
              "-c:v", "rawvideo", "-threads:v", "1", "-pix_fmt", "bgra", "-f", "rawvideo", "pipe:1"]
    shader = [str(studio_shader._worker()), str(width), str(height), str(frames), effect, str(strength),
              str(studio_shader.SOURCES / "transitions.metal")]

    audio = ";".join((_audio_filter(1, start, frames, left_audio, "a"),
                      _audio_filter(2, 0, frames, right_audio, "b"),
                      f"[a][b]acrossfade=ns={frames * SAMPLES_PER_FRAME}:c1=tri:c2=tri[audio]"))
    # The shader writes the result on the left side of the packed output texture.
    crop = f"crop={media.W}:{height}:0:0,scale=out_color_matrix=bt709:out_range=tv"
    with tempfile.TemporaryDirectory(prefix=".hit-transition-", dir=output.parent) as temp:
        staged = Path(temp) / ("transition.mov" if lossless else "transition.mp4")
        encode = [ffmpeg, "-v", "error", "-nostdin", "-f", "rawvideo", "-pixel_format", "bgra",
                  "-video_size", f"{width}x{height}", "-framerate", str(media.FPS), "-i", "pipe:0",
                  "-i", str(outgoing), "-i", str(incoming), "-filter_complex", audio,
                  "-map", "0:v:0", "-map", "[audio]", *studio_shader.fx_encoding(lossless),
                  "-vf", crop, "-colorspace", "bt709", "-color_range", "tv", str(staged)]
        studio_shader._pipeline(decode, shader, encode)
        result = media.check_file(staged)
        _publish(staged, output)
    result.update(file=str(output), transition=effect, overlap_frames=frames,
                  outgoing_start_frame=start, incoming_end_frame=frames)
    return result


def _assemble(left: Path, overlap: Path, right: Path, left_end: int,
              overlap_count: int, right_end: int, output: Path) -> dict:
    ffmpeg = media._ffmpeg({"trim", "setpts", "scale", "setsar", "aresample", "aformat", "apad",
                            "atrim", "asetpts", "concat"})
    command = [ffmpeg, "-v", "error", "-nostdin"]
    for path in (left, overlap, right):
        command.extend(["-i", str(path)])
    filters = []
    pads = []
    for index, (start, end) in enumerate(((0, left_end), (0, overlap_count), (overlap_count, right_end))):
        if start == end:
            continue
        filters.append(f"[{index}:v:0]trim=start_frame={start}:end_frame={end},setpts=PTS-STARTPTS,"
                       f"scale=in_color_matrix=auto:out_color_matrix=bt709:out_range=tv,setsar=1[v{index}]")
        filters.append(_audio_filter(index, start, end - start, True, f"a{index}"))
        pads.append(f"[v{index}][a{index}]")
    filters.append(f"{''.join(pads)}concat=n={len(pads)}:v=1:a=1[video][audio]")
    return media._encode(command + ["-filter_complex", ";".join(filters), "-map", "[video]",
                                   "-map", "[audio]", "-colorspace", "bt709", "-color_range", "tv"], output)


def _transition_trim(source: Path, start, end, side: str, frames: int):
    label = f"{side} input {source.name}"
    start = 0 if start is None else media._number(start)
    stop = media._number(end)
    if start is None or start < 0 or (end is not None and (stop is None or stop <= start)):
        raise store.HitError("invalid_payload", f"{label} needs finite trim times with 0 <= start < end.")
    probe = media._probe(source)
    if media._is_still(probe):
        raise store.HitError("invalid_media", f"{label} is a still image. Choose a video file.")
    video, _ = media._streams(probe)
    durations = [seconds for data in (video, probe.get("format", {}))
                 if (seconds := media._number(data.get("duration"))) is not None and seconds > 0]
    if not video or not durations:
        raise store.HitError("invalid_media", f"{label} needs a video stream with a known duration.")
    duration = min(durations)
    if stop is not None and stop > duration + 0.001:
        raise store.HitError("invalid_payload", f"{label} trim exceeds its {duration:.3f}s video duration.")
    stop = duration if stop is None else min(stop, duration)
    if start >= stop:
        raise store.HitError("invalid_payload", f"{label} starts at or after the end of the video.")
    if math.ceil((stop - start) * media.FPS - 1e-6) < frames:
        raise store.HitError("invalid_payload",
                             f"{label} trim cannot fit the {frames}-frame overlap. Use a shorter overlap or longer trim.")
    return start, stop


def join_transition(outgoing: Path, incoming: Path, output: Path, *, seconds: float = 0.65,
                    strength: float = 0.72, effect: str = "whip",
                    outgoing_start: float | None = None, outgoing_end: float | None = None,
                    incoming_start: float | None = None, incoming_end: float | None = None,
                    fit: str = "pad") -> dict:
    """Cut raw local videos and join them around a frame-counted overlap."""
    frames, strength = _transition_parameters(seconds, strength, effect)
    if fit not in ("fill", "pad"):
        raise store.HitError("invalid_payload", "fit must be fill or pad")
    outgoing, incoming = media._file(outgoing), media._file(incoming)
    outgoing_start, outgoing_end = _transition_trim(outgoing, outgoing_start, outgoing_end, "Outgoing", frames)
    incoming_start, incoming_end = _transition_trim(incoming, incoming_start, incoming_end, "Incoming", frames)
    output = _destination(output, outgoing, incoming)
    with tempfile.TemporaryDirectory(prefix=".hit-join-", dir=output.parent) as temp:
        scratch = Path(temp)
        left, right = scratch / "outgoing.mp4", scratch / "incoming.mp4"
        overlap, staged = scratch / "overlap.mov", scratch / "joined.mp4"
        media.render_file(outgoing, left, start=outgoing_start, end=outgoing_end, fit=fit)
        media.render_file(incoming, right, start=incoming_start, end=incoming_end, fit=fit)
        transition = apply_transition(left, right, overlap, seconds, strength, effect, lossless=True)
        _, right_count, _ = _shot(right)
        left_end = transition["outgoing_start_frame"]
        overlap_count = transition["overlap_frames"]
        result = _assemble(left, overlap, right, left_end, overlap_count, right_count, staged)
        _publish(staged, output)
    result.update(file=str(output), transition=effect, overlap_frames=overlap_count,
                  overlap_seconds=overlap_count / media.FPS,
                  outgoing_start_frame=left_end, incoming_end_frame=overlap_count)
    return result
