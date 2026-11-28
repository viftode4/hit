"""Runs inside the isolated Apple Silicon candidate environment."""

import json
import sys
import time
from pathlib import Path


def _offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.gethostbyname", "socket.sendto"}:
        raise RuntimeError("Candidate inference is offline.")


def build_sheet(frames: Path, timestamps: Path, output: Path):
    from PIL import Image, ImageDraw, ImageFont

    samples = json.loads(timestamps.read_text())
    paths = sorted(frames.glob("frame-*.png"))
    if len(paths) != len(samples):
        raise ValueError("Decoded frames and labels disagree.")
    with Image.open(paths[0]) as image:
        w, h = image.size
    tile_width, tile_height = 224, min(224, round(224 * h / w))
    gap, cols = 4, min(8, len(paths))
    rows = (len(paths) + cols - 1) // cols
    sheet = Image.new("RGB", (cols * (tile_width + gap) + gap, rows * (tile_height + gap) + gap), (40, 40, 40))
    font = Path("/System/Library/Fonts/Supplemental/Arial Bold.ttf")
    label_font = ImageFont.truetype(str(font), 20) if font.is_file() else ImageFont.load_default(size=20)
    time_font = ImageFont.load_default(size=15)
    for index, (path, data) in enumerate(zip(paths, samples)):
        with Image.open(path) as image:
            image = image.convert("RGB")
            image.thumbnail((tile_width, tile_height), Image.Resampling.LANCZOS)
        tile = Image.new("RGB", (tile_width, tile_height))
        tile.paste(image, ((tile_width - image.width) // 2, (tile_height - image.height) // 2))
        draw = ImageDraw.Draw(tile)
        label = str(data["frame"])
        timestamp = f"{data['seconds']:.3f}s"
        width = max(round(draw.textlength(label, font=label_font)),
                    round(draw.textlength(timestamp, font=time_font))) + 8
        draw.rectangle((0, 0, width, 40), fill="black")
        draw.text((4, 0), label, fill=(255, 255, 0), font=label_font)
        draw.text((4, 21), timestamp, fill="white", font=time_font)
        sheet.paste(tile, (gap + index % cols * (tile_width + gap), gap + index // cols * (tile_height + gap)))
    sheet.save(output, quality=94)


def infer(model_path: Path, sheet: Path, query: str):
    import mlx.core as mx
    from mlx_vlm import generate, load
    from PIL import Image

    tick = time.monotonic()
    model, processor = load(str(model_path), trust_remote_code=False)
    model_load_seconds = time.monotonic() - tick
    question = (
        "This contact sheet shows successive video frames, reading left to right and top to bottom. "
        "The yellow integer at the top left of a tile is its frame ID. "
        "The white time underneath is only for a human reading the sheet. "
        f"Find a single continuous visible event matching this description: {json.dumps(query, ensure_ascii=False)}. "
        "If the event is visibly present, cite the earliest and latest matching frame IDs. "
        "Cite only the printed yellow IDs as integers, never seconds. "
        "If absent, unclear, or only inferable from audio, abstain. "
        'Return one JSON object of the form {"match": true, "start_frame": 1, "end_frame": 2, "note": "visible cue"} '
        'or {"match": false, "start_frame": null, "end_frame": null, "note": "why"} with no surrounding text.'
    )
    prompt = processor.apply_chat_template(
        [{"role": "user", "content": [{"type": "image"}, {"type": "text", "text": question}]}],
        tokenize=False, add_generation_prompt=True,
    )
    mx.reset_peak_memory()
    tick = time.monotonic()
    with Image.open(sheet) as image:
        result = generate(model, processor, prompt, image=[image.convert("RGB")],
                          max_tokens=180, temperature=0.0, verbose=False)
    return {"text": result.text, "model_load_seconds": round(model_load_seconds, 3),
            "generation_seconds": round(time.monotonic() - tick, 3),
            "peak_memory_bytes": mx.get_peak_memory()}


def main():
    sys.addaudithook(_offline)
    action, *args = sys.argv[1:]
    if action == "sheet":
        build_sheet(*map(Path, args))
    else:
        model, sheet, query, output = args
        Path(output).write_text(json.dumps(infer(Path(model), Path(sheet), query), allow_nan=False))


if __name__ == "__main__":
    main()
