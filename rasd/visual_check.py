"""Conservative visual gate for genuine publisher-page screenshots."""
from pathlib import Path
from PIL import Image, ImageStat, UnidentifiedImageError


def assess_image(path: str | Path) -> dict:
    """Distinguish near-blank web render from informative viewport; no OCR."""
    try:
        with Image.open(path) as source:
            if source.width < 400 or source.height < 300:
                return {"accepted": False, "reason": "image_dimensions_too_small"}
            image = source.convert("L").resize((240, 180))
            deviation = float(ImageStat.Stat(image).stddev[0])
            histogram = image.histogram()
            dark = sum(histogram[:180]) / (240 * 180)
            accepted = deviation >= 12.0 and dark >= 0.01
            return {"accepted": accepted, "reason": "ok" if accepted else "near_blank",
                    "luminance_stddev": round(deviation, 2), "dark_fraction": round(dark, 4)}
    except (OSError, ValueError, UnidentifiedImageError):
        return {"accepted": False, "reason": "invalid_image"}
