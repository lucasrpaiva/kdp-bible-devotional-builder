"""Image generation (google-genai) and OpenCV/Pillow 300 DPI KDP line-art processor."""

from __future__ import annotations

import io
import logging
import time
from pathlib import Path

import cv2
import numpy as np
from google import genai
from google.genai import types
from PIL import Image

from config import Settings, get_settings
from schemas.book_schema import BookBilingual, CharacterSheet, DevotionalDayBilingual

logger = logging.getLogger(__name__)

COLORING_BOOK_STYLE_PREFIX = (
    "Bold black and white line art for kids coloring book, thick clean outlines, "
    "pure white background, no shading, no grayscale, cute friendly children book "
    "illustration style, 2D flat vector look."
)

NEGATIVE_CONSTRAINTS = (
    "Strictly NO text, NO letters, NO words, NO numbers, NO speech bubbles, "
    "NO borders or frames, NO cross-hatching, NO gradients, NO gray tones, NO shadows."
)


class ImageProcessorService:
    """Generates consistent coloring-book illustrations and converts them to 300 DPI pure B&W PNGs."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.client = genai.Client(api_key=self.settings.gemini_api_key)

    @staticmethod
    def build_full_prompt(
        day: DevotionalDayBilingual,
        character_sheets: list[CharacterSheet],
    ) -> str:
        """Combine fixed style, character sheets, chronological guardrails, and scene prompt."""
        chars_block = "\n".join(
            f"- {cs.name}: {cs.visual_description_en}" for cs in character_sheets
        )
        return (
            f"{COLORING_BOOK_STYLE_PREFIX}\n\n"
            f"RECURRING CHARACTERS (keep appearance 100% consistent):\n{chars_block}\n\n"
            f"SCENE TO ILLUSTRATE:\n{day.scene_prompt_en}\n\n"
            f"CHRONOLOGICAL ACCURACY RULES:\n{day.audit.visual_accuracy_notes}\n\n"
            f"CONSTRAINTS:\n{NEGATIVE_CONSTRAINTS}"
        )

    def generate_raw_image(self, prompt: str, max_attempts: int = 4) -> bytes:
        """Call Gemini/Imagen API to generate a single 3:4 PNG illustration with retry."""
        model_name = self.settings.gemini_image_model
        delay = 3.0

        for attempt in range(1, max_attempts + 1):
            try:
                if model_name.startswith("gemini-"):
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            response_modalities=["IMAGE"],
                            image_config=types.ImageConfig(aspect_ratio="3:4"),
                        ),
                    )
                    for part in resp.candidates[0].content.parts:
                        if part.inline_data and part.inline_data.data:
                            return part.inline_data.data
                    raise RuntimeError(f"Model {model_name} returned no inline image data.")

                result = self.client.models.generate_images(
                    model=model_name,
                    prompt=prompt,
                    config=types.GenerateImagesConfig(
                        number_of_images=1,
                        aspect_ratio="3:4",
                        output_mime_type="image/png",
                    ),
                )
                if not result.generated_images:
                    raise RuntimeError("Imagen API returned no images.")
                image_bytes = result.generated_images[0].image.image_bytes
                if not image_bytes:
                    raise RuntimeError("Imagen API returned empty image bytes.")
                return image_bytes
            except Exception as exc:
                msg = str(exc)
                is_transient = any(
                    code in msg for code in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED")
                )
                if not is_transient or attempt == max_attempts:
                    raise
                logger.warning(
                    "Transient image API error (attempt %d/%d): %s. Retrying in %.1fs...",
                    attempt,
                    max_attempts,
                    msg[:120],
                    delay,
                )
                time.sleep(delay)
                delay *= 2

        raise RuntimeError("Unreachable")

    def process_to_kdp_lineart(
        self,
        raw_bytes: bytes,
        output_path: Path,
    ) -> Path:
        """
        Convert raw AI image into a KDP-ready 2550x3300px (8.5x11 in @ 300 DPI)
        pure #000000 black-on-#FFFFFF-white PNG with zero grayscale or shading.
        """
        target_w = self.settings.kdp_image_width_px
        target_h = self.settings.kdp_image_height_px
        dpi = self.settings.kdp_dpi
        thresh_val = self.settings.image_threshold

        # Decode image bytes into grayscale numpy array
        np_arr = np.frombuffer(raw_bytes, dtype=np.uint8)
        gray = cv2.imdecode(np_arr, cv2.IMREAD_GRAYSCALE)
        if gray is None:
            raise ValueError("Could not decode image bytes with OpenCV.")

        src_h, src_w = gray.shape[:2]

        # Scale proportionally to fit within target_w x target_h without distortion
        scale = min(target_w / src_w, target_h / src_h)
        new_w = max(1, int(round(src_w * scale)))
        new_h = max(1, int(round(src_h * scale)))

        resized = cv2.resize(gray, (new_w, new_h), interpolation=cv2.INTER_LANCZOS4)

        # Create pure white 2550x3300 canvas and center the resized illustration
        canvas = np.full((target_h, target_w), 255, dtype=np.uint8)
        offset_x = (target_w - new_w) // 2
        offset_y = (target_h - new_h) // 2
        canvas[offset_y : offset_y + new_h, offset_x : offset_x + new_w] = resized

        # Light denoising before thresholding to avoid jagged salt-and-pepper specks
        blurred = cv2.GaussianBlur(canvas, (3, 3), 0)

        # Strict binary threshold: every pixel becomes strictly 0 (#000000) or 255 (#FFFFFF)
        _, binary = cv2.threshold(blurred, thresh_val, 255, cv2.THRESH_BINARY)

        # Remove tiny isolated black noise specks via morphological closing on inverted mask
        kernel = np.ones((2, 2), np.uint8)
        cleaned = cv2.morphologyEx(binary, cv2.MORPH_CLOSE, kernel)

        # Convert to RGB Pillow image containing strictly (0,0,0) and (255,255,255)
        rgb_array = cv2.cvtColor(cleaned, cv2.COLOR_GRAY2RGB)
        pil_img = Image.fromarray(rgb_array, mode="RGB")

        output_path.parent.mkdir(parents=True, exist_ok=True)
        pil_img.save(output_path, format="PNG", dpi=(dpi, dpi), optimize=True)
        logger.info("Saved KDP 300 DPI line-art PNG: %s (%dx%d)", output_path, target_w, target_h)
        return output_path

    def generate_book_images(
        self,
        book: BookBilingual,
        overwrite: bool = False,
    ) -> BookBilingual:
        """Generate and post-process illustrations for every day in the bilingual book."""
        vol_dir = self.settings.images_dir / f"vol_{book.volume_number:02d}"
        vol_dir.mkdir(parents=True, exist_ok=True)

        for day in book.days:
            filename = f"vol_{book.volume_number:02d}_day_{day.day_number:02d}.png"
            out_path = vol_dir / filename

            if out_path.exists() and not overwrite:
                logger.info("Reusing existing image: %s", out_path)
                day.image_filename = str(out_path)
                continue

            prompt = self.build_full_prompt(day, book.character_sheets)
            logger.info(
                "Generating illustration for Volume %d, Day %d...",
                book.volume_number,
                day.day_number,
            )
            raw_bytes = self.generate_raw_image(prompt)
            self.process_to_kdp_lineart(raw_bytes, out_path)
            day.image_filename = str(out_path)

        return book

    @staticmethod
    def verify_kdp_image(image_path: Path) -> dict[str, object]:
        """Utility to inspect dimensions, DPI, and pure B&W pixel compliance."""
        with Image.open(image_path) as img:
            dpi = img.info.get("dpi")
            arr = np.asarray(img)
            unique_vals = np.unique(arr)
            return {
                "width": img.width,
                "height": img.height,
                "dpi": dpi,
                "unique_channel_values": unique_vals.tolist(),
                "is_pure_bw": set(unique_vals.tolist()).issubset({0, 255}),
            }
