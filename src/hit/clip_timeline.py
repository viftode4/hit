"""Write a Shotcut timeline referencing the untrimmed original."""

import xml.etree.ElementTree as ET
from fractions import Fraction
from math import floor
from pathlib import Path


def _ratio(value: object) -> Fraction | None:
    try:
        ratio = Fraction(str(value).replace(":", "/"))
    except (ValueError, ZeroDivisionError):
        return None
    return ratio if ratio > 0 else None


def _properties(node: ET.Element, **properties) -> None:
    for name, value in properties.items():
        ET.SubElement(node, "property", name=name).text = str(value)


def write_timeline(path: Path, source: Path, start: float, end: float, video: dict, audio: dict) -> None:
    """Put the selected half-open time range on a frame-based timeline."""
    fps = _ratio(video.get("avg_frame_rate")) or _ratio(video.get("r_frame_rate")) or Fraction(30)
    source_in = Fraction(str(start)) * fps
    first = round(source_in)
    last = round(Fraction(str(end)) * fps) - 1
    if last < first:
        first = last = floor(source_in)
    duration = last - first + 1

    width, height = int(video["width"]), int(video["height"])
    source_sar = _ratio(video.get("sample_aspect_ratio")) or Fraction(1)
    rotation = next(
        (entry["rotation"] for entry in video.get("side_data_list", []) if "rotation" in entry),
        video.get("tags", {}).get("rotate", 0),
    )
    quarter_turn = round(float(rotation)) % 180 == 90
    sar = source_sar
    if quarter_turn:
        width, height = height, width
        sar = 1 / source_sar
    dar = Fraction(width, height) * sar
    colorspace = {"bt470bg": 601, "smpte170m": 601, "smpte240m": 240, "bt2020nc": 2020}.get(
        video.get("color_space"), 709
    )

    project_out = str(duration - 1)
    root = ET.Element("mlt", producer="tractor", LC_NUMERIC="C")
    ET.SubElement(root, "profile", width=str(width), height=str(height), progressive="1",
                  frame_rate_num=str(fps.numerator), frame_rate_den=str(fps.denominator),
                  sample_aspect_num=str(sar.numerator), sample_aspect_den=str(sar.denominator),
                  display_aspect_num=str(dar.numerator), display_aspect_den=str(dar.denominator),
                  colorspace=str(colorspace))
    black = ET.SubElement(root, "producer", {"id": "black", "in": "0", "out": project_out})
    _properties(black, resource=0, mlt_service="color", length=duration, eof="pause")
    background = ET.SubElement(root, "playlist", id="background")
    ET.SubElement(background, "entry", {"producer": "black", "in": "0", "out": project_out})

    clip = ET.SubElement(root, "chain", id="source")
    _properties(clip, resource=source.resolve(), mlt_service="avformat", video_index=video["index"],
                audio_index=audio.get("index", -1), **{"shotcut:caption": source.name})
    if quarter_turn and source_sar != 1:
        # MLT expects the pre-rotation sample aspect ratio in this override.
        _properties(clip, force_aspect_ratio=float(source_sar))
    source_bin = ET.SubElement(root, "playlist", id="main_bin")
    _properties(source_bin, xml_retain=1)
    ET.SubElement(source_bin, "entry", producer="source")
    track = ET.SubElement(root, "playlist", id="video")
    _properties(track, **{"shotcut:name": "V1"})
    ET.SubElement(track, "entry", {"producer": "source", "in": str(first), "out": str(last)})

    tractor = ET.SubElement(root, "tractor", {"id": "tractor", "shotcut": "1", "in": "0", "out": project_out})
    _properties(tractor, shotcut=1, **{"shotcut:projectAudioChannels": audio.get("channels", 2),
                                     "shotcut:name": source.stem})
    ET.SubElement(tractor, "track", producer="background")
    ET.SubElement(tractor, "track", producer="video")
    mix = ET.SubElement(tractor, "transition", {"in": "0", "out": project_out})
    _properties(mix, a_track=0, b_track=1, mlt_service="mix", always_active=1, sum=1)
    blend = ET.SubElement(tractor, "transition", {"in": "0", "out": project_out})
    _properties(blend, a_track=0, b_track=1, mlt_service="frei0r.cairoblend", disable=0)

    ET.indent(root)
    ET.ElementTree(root).write(path, encoding="utf-8", xml_declaration=True)
