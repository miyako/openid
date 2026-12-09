#!/usr/bin/env python3
"""Canonicalize logo.png, regenerate its PNG-in-SVG wrapper and copy both into Resources."""
import argparse
import base64
import io
import json
from pathlib import Path
import struct
import sys
import xml.etree.ElementTree as ET
import zlib

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("logo.png", "logo.svg")
XLINK = "{http://www.w3.org/1999/xlink}href"
SVG_LINE_LENGTH = 76
CANONICAL_PNG = (1024, 1024, 8, 6, 0, 0, 0)


def png_header(png):
    """Validate PNG chunk structure and return the IHDR tuple."""
    if png[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("logo.png is not a PNG")
    position = 8
    kinds = []
    header = None
    while position < len(png):
        if position + 12 > len(png):
            raise ValueError("logo.png is truncated")
        length = struct.unpack(">I", png[position:position + 4])[0]
        kind = png[position + 4:position + 8]
        payload = png[position + 8:position + 8 + length]
        if len(payload) != length or position + 12 + length > len(png):
            raise ValueError("logo.png is truncated")
        checksum = struct.unpack(">I", png[position + 8 + length:position + 12 + length])[0]
        if checksum != zlib.crc32(kind + payload) & 0xffffffff:
            raise ValueError("logo.png has a corrupt " + kind.decode("latin-1") + " chunk")
        if not kinds and kind == b"IHDR":
            if len(payload) != 13:
                raise ValueError("logo.png has a malformed IHDR chunk")
            header = struct.unpack(">IIBBBBB", payload)
        kinds.append(kind)
        position += length + 12
    if not kinds or kinds[0] != b"IHDR" or kinds[-1] != b"IEND" or b"IDAT" not in kinds:
        raise ValueError("logo.png must start with IHDR, contain IDAT and end with IEND")
    return header


def validate_png(png):
    """Require a well-formed 1024x1024 8-bit RGBA PNG; ancillary chunks are allowed."""
    if png_header(png) != CANONICAL_PNG:
        raise ValueError("logo.png must be 1024x1024 8-bit RGBA")


def canonical_png(png):
    """Return canonical RGBA bytes, normalizing other PNG formats when Pillow is available."""
    if png_header(png) == CANONICAL_PNG:
        return png
    try:
        from PIL import Image, ImageOps
    except ImportError as error:
        raise ValueError("logo.png must be 1024x1024 8-bit RGBA; install Pillow to normalize other PNG files") from error
    try:
        image = Image.open(io.BytesIO(png))
        image.load()
    except Exception as error:
        raise ValueError("logo.png could not be decoded as a PNG") from error
    resample = getattr(Image, "Resampling", Image)
    rgba = ImageOps.pad(image.convert("RGBA"), CANONICAL_PNG[:2], method=resample.LANCZOS,
                        color=(0, 0, 0, 0))
    buffer = io.BytesIO()
    rgba.save(buffer, format="PNG", compress_level=9, optimize=True)
    candidate = buffer.getvalue()
    validate_png(candidate)
    return candidate


def validate_svg(svg, png):
    """Require PNG-in-SVG: one 64x64 <image> whose data URI is byte-identical to logo.png."""
    root = ET.fromstring(svg)
    if root.tag != "{http://www.w3.org/2000/svg}svg":
        raise ValueError("logo.svg is not an SVG document")
    if root.attrib.get("width") != "64" or root.attrib.get("height") != "64":
        raise ValueError("logo.svg must be 64x64")
    images = [element for element in root if element.tag == "{http://www.w3.org/2000/svg}image"]
    if len(images) != 1 or len(root) != 1:
        raise ValueError("logo.svg must contain exactly one embedded image")
    href = images[0].attrib.get(XLINK, images[0].attrib.get("href", ""))
    prefix = "data:image/png;base64,"
    if not href.startswith(prefix):
        raise ValueError("logo.svg must embed a PNG data URI")
    if base64.b64decode("".join(href[len(prefix):].split()), validate=True) != png:
        raise ValueError("logo.svg must embed exactly assets/logo.png")


def svg_for_png(png):
    """Return the canonical 64x64 SVG wrapper embedding png byte-for-byte."""
    encoded = base64.b64encode(png).decode("ascii")
    chunks = [encoded[index:index + SVG_LINE_LENGTH]
              for index in range(0, len(encoded), SVG_LINE_LENGTH)]
    return ("<?xml version=\"1.0\" encoding=\"UTF-8\" standalone=\"no\" ?>\n"
            "<svg xmlns=\"http://www.w3.org/2000/svg\" height=\"64\" "
            "viewport-fill-opacity=\"0\" width=\"64\" "
            "xmlns:xlink=\"http://www.w3.org/1999/xlink\">\n\n"
            "  <image height=\"64\" width=\"64\" x=\"0\" "
            "xlink:href=\"data:image/png;base64," + chunks[0] + "\n"
            + "\n".join(chunks[1:]) + "\" y=\"0\"/>\n\n</svg>\n").encode("utf-8")


def generate(root, check=False):
    root = Path(root)
    config = json.loads((root / "template.json").read_text())
    source = root / "assets"
    directory = root / "component" / config["repository"] / "Resources"
    png_path = source / "logo.png"
    svg_path = source / "logo.svg"
    for path in (png_path, svg_path, *(directory / name for name in NAMES)):
        if path.is_symlink():
            raise ValueError("icon path must not be a symlink: " + str(path))
    if not check:
        directory.mkdir(parents=True, exist_ok=True)
    png = png_path.read_bytes()
    if check:
        validate_png(png)
        svg = svg_path.read_bytes()
        validate_svg(svg, png)
    else:
        canonical = canonical_png(png)
        if canonical != png:
            png_path.write_bytes(canonical)
        png = canonical
        svg = svg_for_png(png)
        svg_path.write_bytes(svg)
    for name, content in zip(NAMES, (png, svg)):
        path = directory / name
        if check:
            if not path.is_file() or path.read_bytes() != content:
                raise ValueError("icon is missing or stale: " + str(path))
        else:
            path.write_bytes(content)
    return directory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--check", action="store_true", help="verify Resources match assets without writing")
    args = parser.parse_args()
    try:
        generate(args.root, args.check)
    except (ValueError, OSError, ET.ParseError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
