"""One picture of every sliced plate: Bambu Studio's own renders with name, time and weight."""

from __future__ import annotations

import io
import os
from typing import Any

from cli_anything.bambustudio.core import slicer
from cli_anything.bambustudio.core.threemf import Project3MF

CELL, CAPTION, PAD = 420, 74, 16


def build(path: str, out_path: str, columns: int = 3) -> dict[str, Any]:
    try:
        from PIL import Image, ImageDraw, ImageFont
    except ImportError as exc:
        raise RuntimeError("the picture sheet needs Pillow: pip install pillow") from exc
    if columns < 1:
        raise ValueError("--columns must be 1 or more")
    proj = Project3MF(path)
    names = {p["id"]: p["name"] for p in proj.model_settings()["plates"]}
    plates = [
        p
        for p in (proj.slice_info() or {}).get("plates", [])
        if proj.has(f"Metadata/plate_{p['index']}.png")
    ]
    if not plates:
        raise ValueError(f"{os.path.basename(path)} has no sliced plate renders; run `slice` first")
    cols = min(columns, len(plates))
    rows = -(-len(plates) // cols)
    sheet = Image.new(
        "RGB", (cols * (CELL + PAD) + PAD, rows * (CELL + CAPTION + PAD) + PAD), "#f4f4f2"
    )
    draw = ImageDraw.Draw(sheet)
    big, small = ImageFont.load_default(size=22), ImageFont.load_default(size=17)
    out = []
    for i, p in enumerate(plates):
        x = PAD + (i % cols) * (CELL + PAD)
        y = PAD + (i // cols) * (CELL + CAPTION + PAD)
        img = Image.open(io.BytesIO(proj.read(f"Metadata/plate_{p['index']}.png"))).convert("RGBA")
        img.thumbnail((CELL, CELL))
        draw.rectangle((x, y, x + CELL, y + CELL + CAPTION), fill="#ffffff", outline="#d0d0cc")
        sheet.paste(img, (x + (CELL - img.width) // 2, y + (CELL - img.height) // 2), img)
        title = f"{p['index']}. {names.get(p['index']) or 'Plate ' + str(p['index'])}"
        while draw.textlength(title, font=big) > CELL - 24 and len(title) > 4:
            title = title[:-4].rstrip() + "..."
        time = slicer.hms(p["prediction_s"])
        draw.text((x + 12, y + CELL + 10), title, fill="#1c1c1a", font=big)
        draw.text(
            (x + 12, y + CELL + 42), f"{time}   {p['weight_g']:g} g", fill="#55554f", font=small
        )
        out.append(
            {
                "plate": p["index"],
                "name": names.get(p["index"]),
                "time": time,
                "weight_g": p["weight_g"],
            }
        )
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    sheet.save(out_path)
    return {"path": os.path.abspath(out_path), "size": list(sheet.size), "plates": out}
