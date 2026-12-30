"""Image generation (google-genai) and OpenCV/Pillow 300 DPI KDP line-art processor."""

from __future__ import annotations

import io
import json
import logging
import time
import urllib.parse
import urllib.request
from pathlib import Path

import cv2
import numpy as np
from google import genai
from google.genai import types
from PIL import Image

from config import Settings, get_settings
from schemas.book_schema import BookBilingual, CharacterSheet, DevotionalDayBilingual

logger = logging.getLogger(__name__)

STYLE_PRESETS: dict[str, str] = {
    "bobbie_goods": (
        "Cozy cute children's coloring book page in bold marker style, thick uniform "
        "hand-drawn black monoline outlines, friendly rounded storybook proportions "
        "(cute rounded human characters for people, and cute natural animals for animals), "
        "complete layered cozy scene spanning foreground, midground, and background so it never feels empty, "
        "all plants, trees, leaves, and nature elements drawn with large simple stylized shapes and wide line spacing, "
        "zero micro-veins, zero fine-line textures, no dense clusters of tiny shapes, hollow white shapes easy to color, "
        "pure white background, clean empty sky, no shading, no solid black fills, no gradients, no grayscale."
    ),
    "storybook_classic": (
        "Classic children's storybook coloring book page, friendly expressive 2D cartoon "
        "illustration, thick clean black outlines, complete layered scene spanning foreground, "
        "midground, and background so it never feels empty, all plants, trees, leaves, and nature "
        "elements drawn with large simple stylized shapes and wide line spacing, zero micro-veins, "
        "zero fine-line textures, no dense clusters of tiny shapes, hollow white shapes easy to color, "
        "pure white background, no shading, no solid black fills, no gradients, no grayscale."
    ),
    "cute_chibi": (
        "Cute chibi cartoon children's coloring book page, cheerful rounded characters with big "
        "expressive eyes and warm smiles, thick clean black outlines, full-frame lively scenery with "
        "simple chunky elements, hollow white shapes, pure white background, no shading, no solid black fills, "
        "no gradients, no grayscale."
    ),
    "bold_vector": (
        "Bold flat vector kids coloring book page, extra thick clean black monoline outlines, "
        "large simple closed shapes easy for markers and crayons, full-page balanced composition "
        "filling the entire frame, pure white background, zero tiny clutter, no shading, "
        "no solid black fills, no gradients, no grayscale."
    ),
    "bible_classic": (
        "Traditional illustrated children's Bible coloring book page, timeless storybook line art "
        "with natural proportions, clear biblical scenery with trees, hills, and soft clouds filling "
        "the page, crisp clean black outlines, pure white background, no cross-hatching, no shading, "
        "no solid black fills, no gradients, no grayscale."
    ),
}

COLORING_BOOK_STYLE_PREFIX = STYLE_PRESETS["bobbie_goods"]

NEGATIVE_CONSTRAINTS = (
    "No words, no letters, no title, no signature, no watermark, no speech bubbles, "
    "no cross-hatching, no gradients, no gray tones, no shadows, no solid black areas."
)


def json_dumps_bytes(obj: dict[str, object]) -> bytes:
    return json.dumps(obj).encode("utf-8")


class ImageProcessorService:
    """Generates consistent coloring-book illustrations and converts them to 300 DPI pure B&W PNGs."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        self.client = genai.Client(api_key=self.settings.gemini_api_key)

    def build_full_prompt(
        self,
        day: DevotionalDayBilingual,
        character_sheets: list[CharacterSheet],
        style_override: str | None = None,
    ) -> str:
        """Build a purely positive, spatially clear prompt using the selected style preset."""
        style_key = (style_override or self.settings.image_style).lower().strip()
        style_prefix = STYLE_PRESETS.get(style_key, COLORING_BOOK_STYLE_PREFIX)

        scene_lower = day.scene_prompt_en.lower()
        relevant_chars = [
            cs for cs in character_sheets if cs.name.lower() in scene_lower
        ]
        chars_part = ""
        if relevant_chars:
            chars_inline = "; ".join(
                f"{cs.name}: {cs.visual_description_en}" for cs in relevant_chars
            )
            chars_part = f" Character style: {chars_inline}."

        return (
            f"{style_prefix} "
            f"Scene: {day.scene_prompt_en}.{chars_part} "
            f"{NEGATIVE_CONSTRAINTS}"
        )

    def generate_raw_image(self, prompt: str, max_attempts: int = 4, seed: int = 42) -> bytes:
        """Generate a 3:4 illustration using the configured provider (pollinations, huggingface, or gemini)."""
        provider = self.settings.image_provider.lower().strip()
        if provider == "pollinations":
            return self._generate_pollinations(prompt, seed=seed, max_attempts=max_attempts)
        if provider == "huggingface":
            return self._generate_huggingface(prompt, max_attempts=max_attempts)
        if provider == "cloudflare":
            return self._generate_cloudflare(prompt, max_attempts=max_attempts)
        return self._generate_gemini_or_imagen(prompt, max_attempts=max_attempts)

    def _generate_pollinations(self, prompt: str, seed: int = 42, max_attempts: int = 4) -> bytes:
        """Free image generation via Pollinations.ai (no API key required)."""
        compact_prompt = " ".join(prompt.split())[:900]
        encoded = urllib.parse.quote(compact_prompt, safe="")
        url = (
            f"https://image.pollinations.ai/prompt/{encoded}"
            f"?width=768&height=1024&nologo=true&model={self.settings.pollinations_model}&seed={seed}"
        )
        delay = 3.0
        for attempt in range(1, max_attempts + 1):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "KDP-Devotional-Builder/1.0"})
                with urllib.request.urlopen(req, timeout=60) as resp:
                    data = resp.read()
                if not data:
                    raise RuntimeError("Pollinations returned empty image bytes.")
                return data
            except Exception as exc:
                if attempt == max_attempts:
                    raise
                logger.warning(
                    "Pollinations error (attempt %d/%d): %s. Retrying in %.1fs...",
                    attempt,
                    max_attempts,
                    str(exc)[:120],
                    delay,
                )
                time.sleep(delay)
                delay *= 2
        raise RuntimeError("Unreachable")

    def _generate_huggingface(self, prompt: str, max_attempts: int = 3) -> bytes:
        """Free-tier image generation via Hugging Face InferenceClient (requires HF_TOKEN)."""
        if not self.settings.hf_token:
            raise RuntimeError("HF_TOKEN is required when IMAGE_PROVIDER=huggingface.")
        from huggingface_hub import InferenceClient

        client = InferenceClient(provider="auto", api_key=self.settings.hf_token)
        delay = 5.0
        for attempt in range(1, max_attempts + 1):
            try:
                pil_img = client.text_to_image(
                    prompt=prompt,
                    model=self.settings.hf_image_model,
                )
                buf = io.BytesIO()
                pil_img.save(buf, format="PNG")
                return buf.getvalue()
            except Exception as exc:
                if attempt == max_attempts:
                    raise
                logger.warning("HuggingFace error (attempt %d/%d): %s", attempt, max_attempts, str(exc)[:120])
                time.sleep(delay)
                delay *= 2
        raise RuntimeError("Unreachable")

    def _generate_cloudflare(self, prompt: str, max_attempts: int = 3) -> bytes:
        """Free-tier image generation via Cloudflare Workers AI (10,000 Neurons/day free)."""
        import base64

        if not self.settings.cloudflare_account_id or not self.settings.cloudflare_api_token:
            raise RuntimeError(
                "CLOUDFLARE_ACCOUNT_ID and CLOUDFLARE_API_TOKEN are required when IMAGE_PROVIDER=cloudflare."
            )
        url = (
            f"https://api.cloudflare.com/client/v4/accounts/"
            f"{self.settings.cloudflare_account_id}/ai/run/{self.settings.cloudflare_image_model}"
        )
        payload = json_dumps_bytes({"prompt": prompt, "steps": 6})
        delay = 4.0
        for attempt in range(1, max_attempts + 1):
            try:
                req = urllib.request.Request(
                    url,
                    data=payload,
                    headers={
                        "Authorization": f"Bearer {self.settings.cloudflare_api_token}",
                        "Content-Type": "application/json",
                    },
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=90) as resp:
                    raw = resp.read()
                parsed = json.loads(raw.decode("utf-8"))
                b64_img = parsed.get("result", {}).get("image")
                if not b64_img:
                    raise RuntimeError(f"Unexpected Cloudflare AI response: {raw[:200]!r}")
                return base64.b64decode(b64_img)
            except Exception as exc:
                if attempt == max_attempts:
                    raise
                logger.warning("Cloudflare AI error (attempt %d/%d): %s", attempt, max_attempts, str(exc)[:120])
                time.sleep(delay)
                delay *= 2
        raise RuntimeError("Unreachable")

    def _generate_gemini_or_imagen(self, prompt: str, max_attempts: int = 4) -> bytes:
        """Call Gemini/Imagen API to generate a single 3:4 PNG illustration with retry."""
        model_name = self.settings.gemini_image_model
        delay = 3.0

        for attempt in range(1, max_attempts + 1):
            try:
                if model_name.startswith("gemini-"):
                    resp = self.client.models.generate_content(
                        model=model_name,
                        contents=f"{prompt}\n\nAspect ratio: vertical 3:4 portrait orientation.",
                        config=types.GenerateContentConfig(
                            response_modalities=["IMAGE"],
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

        # Light denoising before edge-preserving thresholding
        blurred = cv2.GaussianBlur(canvas, (3, 3), 0)

        # Always use adaptive thresholding so any dark-filled areas (tree canopies,
        # bushes, small fish, lakes) stay hollow white inside and only crisp outlines
        # become black (#000000) on pure white (#FFFFFF).
        binary = cv2.adaptiveThreshold(
            blurred,
            255,
            cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
            cv2.THRESH_BINARY,
            19,
            9,
        )

        # Clean tiny isolated noise specks without bloating small shapes into black blobs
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
            raw_bytes = self.generate_raw_image(
                prompt,
                seed=book.volume_number * 100 + day.day_number,
            )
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
