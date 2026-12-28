from __future__ import annotations

from pathlib import Path


PREPROCESSING_VERSION = "image-v1"


def generate_preprocessed_copy(source: str | Path, destination: str | Path) -> dict:
    source = Path(source)
    destination = Path(destination)
    if not source.is_file():
        raise FileNotFoundError(str(source))
    destination.parent.mkdir(parents=True, exist_ok=True)

    try:
        from PIL import Image, ImageOps
    except ImportError:
        destination.write_bytes(source.read_bytes())
        return {
            "path": str(destination),
            "preprocessing_version": "original-fallback",
            "width": None,
            "height": None,
            "pil_available": False,
        }

    try:
        with Image.open(source) as image:
            image = ImageOps.exif_transpose(image)
            width, height = image.size
            if width > 2600:
                ratio = 2600 / float(width)
                image = image.resize((2600, max(1, int(height * ratio))), Image.Resampling.LANCZOS)
            if image.mode not in {"RGB", "L"}:
                image = image.convert("RGB")
            image.save(destination, quality=92)
            preprocessed_width, preprocessed_height = image.size
    except (OSError, ValueError):
        destination.write_bytes(source.read_bytes())
        return {
            "path": str(destination),
            "preprocessing_version": "original-fallback",
            "width": None,
            "height": None,
            "pil_available": True,
            "invalid_image": True,
        }

    return {
        "path": str(destination),
        "preprocessing_version": PREPROCESSING_VERSION,
        "width": preprocessed_width,
        "height": preprocessed_height,
        "pil_available": True,
    }
