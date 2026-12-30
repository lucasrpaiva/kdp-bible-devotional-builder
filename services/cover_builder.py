"""Amazon KDP wraparound full-color Paperback Cover (Back + Spine + Front) builder."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from weasyprint import HTML

from config import Settings, get_settings
from schemas.book_schema import BookBilingual

logger = logging.getLogger(__name__)

# Official Amazon KDP White Paper (B&W interior) thickness per page in inches
KDP_WHITE_PAPER_THICKNESS_IN = 0.002252
KDP_TRIM_WIDTH_IN = 8.5
KDP_TRIM_HEIGHT_IN = 11.0
KDP_BLEED_IN = 0.125

COVER_LABELS: dict[str, dict[str, str]] = {
    "pt": {
        "back_badge": "Devocional & Livro para Colorir",
        "days_suffix": "Dias",
        "bullet_1": "Fiel às Escrituras (NVI) — sem acréscimos extrabíblicos",
        "bullet_2": "Página dupla com verso em branco: zero manchas de canetinha no texto",
        "bullet_3": "Oração em 1ª pessoa + conversa em família todos os dias",
        "by_author": "Por Lucas Rodrigues Paiva",
    },
    "en": {
        "back_badge": "Devotional & Coloring Book",
        "days_suffix": "Days",
        "bullet_1": "100% faithful to Scripture (NIV) — zero extra-biblical additions",
        "bullet_2": "Single-sided coloring spreads prevent marker bleed-through",
        "bullet_3": "Daily child prayer + practical family conversation prompts",
        "by_author": "By Lucas Rodrigues Paiva",
    },
}


class CoverBuilderService:
    """Calculates KDP wraparound dimensions and compiles PT/EN full-color cover PDFs."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        templates_dir = Path(__file__).resolve().parent.parent / "templates"
        self.env = Environment(
            loader=FileSystemLoader(str(templates_dir)),
            autoescape=select_autoescape(["html", "xml"]),
        )

    @staticmethod
    def calculate_dimensions(num_days: int) -> dict[str, Any]:
        """Compute exact KDP wraparound dimensions based on interior page count.

        Layout: 3 front pages + (num_days * 4: devotional, coloring, 2 anti-bleed blank pages) + 1 closing page.
        """
        total_pages = 4 + (num_days * 4)
        spine_in = round(total_pages * KDP_WHITE_PAPER_THICKNESS_IN, 4)
        total_w_in = round((KDP_TRIM_WIDTH_IN * 2) + (KDP_BLEED_IN * 2) + spine_in, 4)
        total_h_in = round(KDP_TRIM_HEIGHT_IN + (KDP_BLEED_IN * 2), 4)
        return {
            "total_pages": total_pages,
            "spine_width_in": spine_in,
            "total_width_in": total_w_in,
            "total_height_in": total_h_in,
            "allow_spine_text": total_pages >= 79,
        }

    def build_cover_pdf(
        self,
        book: BookBilingual,
        lang: str,
        description_override: str | None = None,
    ) -> Path:
        lang_norm = lang.lower().strip()
        if lang_norm not in ("pt", "en"):
            raise ValueError(f"Unsupported language '{lang}'.")

        dims = self.calculate_dimensions(book.num_days)
        meta = book.metadata_pt if lang_norm == "pt" else book.metadata_en
        labels = COVER_LABELS[lang_norm]

        # Language-specific Cover art (PT / EN) with fallback to legacy shared cover_art.png
        vol_img_dir = self.settings.images_dir / f"vol_{book.volume_number:02d}"
        cover_art_lang_path = vol_img_dir / f"vol_{book.volume_number:02d}_cover_art_{lang_norm}.png"
        cover_art_legacy_path = vol_img_dir / f"vol_{book.volume_number:02d}_cover_art.png"
        if cover_art_lang_path.exists():
            cover_art_uri = cover_art_lang_path.resolve().as_uri()
        elif cover_art_legacy_path.exists():
            cover_art_uri = cover_art_legacy_path.resolve().as_uri()
        else:
            cover_art_uri = None

        back_cover_art_path = vol_img_dir / f"vol_{book.volume_number:02d}_back_cover_art.png"
        back_cover_art_uri = back_cover_art_path.resolve().as_uri() if back_cover_art_path.exists() else None

        # Up to 2 interior coloring sample thumbnails for the back cover
        sample_images: list[str] = []
        if vol_img_dir.exists():
            for p in sorted(vol_img_dir.glob(f"vol_{book.volume_number:02d}_day_*.png"))[:2]:
                sample_images.append(p.resolve().as_uri())

        default_desc = (
            f"{meta.subtitle} — {book.num_days} dias de histórias bíblicas fiéis às Escrituras ({meta.bible_translation}) "
            f"com ilustrações exclusivas para colorir."
            if lang_norm == "pt"
            else f"{meta.subtitle} — {book.num_days} days of Scripture-faithful Bible stories ({meta.bible_translation}) "
            f"paired with large, kid-friendly coloring pages."
        )

        html_str = self.env.get_template("kdp_cover.html").render(
            lang=lang_norm,
            book=book,
            meta=meta,
            labels=labels,
            description=description_override or default_desc,
            cover_art_uri=cover_art_uri,
            back_cover_art_uri=back_cover_art_uri,
            sample_images=sample_images,
            **dims,
        )

        out_path = self.settings.pdfs_dir / f"vol_{book.volume_number:02d}_COVER_{lang_norm.upper()}.pdf"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        HTML(string=html_str, base_url=str(self.settings.data_dir)).write_pdf(str(out_path))
        logger.info("Compiled KDP Cover PDF: %s (%sx%s in)", out_path, dims["total_width_in"], dims["total_height_in"])
        return out_path
