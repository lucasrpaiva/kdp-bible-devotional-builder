"""WeasyPrint PDF compiler for KDP 8.5x11in bilingual devotional & coloring books."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape
from weasyprint import HTML

from config import Settings, get_settings
from schemas.book_schema import BookBilingual

logger = logging.getLogger(__name__)

LOCALE_LABELS: dict[str, dict[str, str]] = {
    "pt": {
        "volume": "Volume",
        "day": "DIA",
        "days_suffix": "Dias",
        "translation_prefix": "Bíblia",
        "short_translation": "NVI",
        "prayer_title": "Oração do Dia",
        "talk_title": "Converse Sobre Isso",
        "scripture_notice": (
            "Os devocionais apresentam adaptações explicativas das narrativas bíblicas para o público infantil, "
            "acompanhadas de referências às passagens utilizadas. As citações bíblicas são identificadas conforme "
            "a Nova Versão Internacional (NVI®). © 1993, 2000, 2011 por Biblica, Inc.® Todos os direitos reservados."
        ),
        "coloring_tip": (
            "Dica para a família: Cada desenho fica na página da direita com o verso em branco "
            "para que você possa colorir com lápis de cor, giz de cera ou canetinhas sem manchar o texto nem o próximo desenho."
        ),
        "belongs_note": "Leia, converse em família e pinte com alegria!",
        "by_author": "Por Lucas Rodrigues Paiva",
        "copyright_notice": "© 2026 Lucas Rodrigues Paiva. Todos os direitos reservados.",
        "draft_placeholder_title": "RASCUNHO — ESPAÇO DA ILUSTRAÇÃO (2550×3300 px)",
        "bleed_guard_note": "Página em branco para proteger contra manchas de canetinha ao colorir.",
        "closing_badge": "JORNADA CONCLUÍDA!",
        "closing_title": "Parabéns por Completar Este Livro!",
        "closing_message": (
            "Você leu a Palavra de Deus, orou, conversou em família e deu vida a cada história com suas cores. "
            "Mas a grande história de Deus com o seu povo está apenas começando..."
        ),
        "cert_title": "Certificado de Leitura e Pintura",
        "cert_body": "Certificamos que",
        "cert_completed": "concluiu com alegria todos os",
        "cert_date": "Data:",
        "next_vol_label": "CONTINUA NO PRÓXIMO LIVRO",
        "next_vol_title": "Acompanhe os Próximos Capítulos!",
        "next_vol_desc": (
            "No próximo volume da Série Jornada Cronológica Bíblica Infantil, vamos descobrir novas "
            "aventuras de fé, obediência e promessas de Deus. Nos vemos no próximo volume!"
        ),
    },
    "en": {
        "volume": "Volume",
        "day": "DAY",
        "days_suffix": "Days",
        "translation_prefix": "Bible",
        "short_translation": "NIV",
        "prayer_title": "Today's Prayer",
        "talk_title": "Talk About It",
        "scripture_notice": (
            "These devotionals present explanatory adaptations of biblical narratives for children, "
            "accompanied by references to the passages used. Scripture quotations are taken from the Holy Bible, "
            "New International Version®, NIV®. Copyright © 1973, 1978, 1984, 2011 by Biblica, Inc.™ All rights reserved."
        ),
        "coloring_tip": (
            "Family Tip: Every coloring page is placed on the right-hand page with a blank back "
            "so kids can use crayons, colored pencils, or markers without bleeding onto any text or illustration."
        ),
        "belongs_note": "Read together, talk about God's Word, and have fun coloring!",
        "by_author": "By Lucas Rodrigues Paiva",
        "copyright_notice": "© 2026 Lucas Rodrigues Paiva. All rights reserved.",
        "draft_placeholder_title": "DRAFT MODE — ILLUSTRATION PLACEHOLDER (2550×3300 px)",
        "bleed_guard_note": "Blank page to prevent marker bleed-through while coloring.",
        "closing_badge": "JOURNEY COMPLETE!",
        "closing_title": "Congratulations on Finishing This Book!",
        "closing_message": (
            "You read God's Word, prayed, talked together as a family, and brought every story to life with your colors. "
            "And God's amazing story with His people is just getting started..."
        ),
        "cert_title": "Reading & Coloring Certificate",
        "cert_body": "This certifies that",
        "cert_completed": "joyfully completed all",
        "cert_date": "Date:",
        "next_vol_label": "CONTINUES IN THE NEXT BOOK",
        "next_vol_title": "Get Ready for the Next Chapters!",
        "next_vol_desc": (
            "In the next volume of the Children's Chronological Bible Journey series, we will explore new "
            "adventures of faith, obedience, and God's promises. See you in the next volume!"
        ),
    },
}


class PDFBuilderService:
    """Renders localized HTML from Jinja2 and compiles KDP-ready PDFs via WeasyPrint."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        templates_dir = Path(__file__).resolve().parent.parent / "templates"
        self.env = Environment(
            loader=FileSystemLoader(str(templates_dir)),
            autoescape=select_autoescape(["html", "xml"]),
        )

    def _resolve_image_uri(self, image_filename: str | None) -> str | None:
        if not image_filename:
            return None
        path = Path(image_filename)
        if not path.is_absolute():
            path = self.settings.images_dir / path
        if path.exists():
            return path.resolve().as_uri()
        logger.warning("Image file not found for PDF rendering: %s", path)
        return None

    def build_pdf(
        self,
        book: BookBilingual,
        lang: str,
        draft_mode: bool = False,
    ) -> Path:
        """Build a single-language PDF (`vol_XX_PT.pdf` or `vol_XX_EN.pdf`)."""
        lang_norm = lang.lower().strip()
        if lang_norm not in ("pt", "en"):
            raise ValueError(f"Unsupported language '{lang}'. Expected 'pt' or 'en'.")

        meta = book.metadata_pt if lang_norm == "pt" else book.metadata_en
        labels = LOCALE_LABELS[lang_norm]

        days_view: list[dict[str, Any]] = []
        for day in sorted(book.days, key=lambda d: d.day_number):
            content = day.pt if lang_norm == "pt" else day.en
            days_view.append(
                {
                    "day_number": day.day_number,
                    "content": content,
                    "scene_prompt_en": day.scene_prompt_en,
                    "image_uri": None if draft_mode else self._resolve_image_uri(day.image_filename),
                }
            )

        template = self.env.get_template("devotional_book.html")
        html_str = template.render(
            lang=lang_norm,
            book=book,
            meta=meta,
            labels=labels,
            days_view=days_view,
            draft_mode=draft_mode,
        )

        suffix = "_DRAFT" if draft_mode else ""
        filename = f"vol_{book.volume_number:02d}_{lang_norm.upper()}{suffix}.pdf"
        out_path = self.settings.pdfs_dir / filename
        out_path.parent.mkdir(parents=True, exist_ok=True)

        HTML(string=html_str, base_url=str(self.settings.data_dir)).write_pdf(str(out_path))
        logger.info("Compiled KDP PDF: %s (draft_mode=%s)", out_path, draft_mode)
        return out_path

    def build_all(
        self,
        book: BookBilingual,
        languages: list[str] | None = None,
        draft_mode: bool = False,
    ) -> dict[str, str]:
        """Compile PDFs for all requested languages and return a mapping {lang: path}."""
        langs = languages or ["pt", "en"]
        results: dict[str, str] = {}
        for lang in langs:
            pdf_path = self.build_pdf(book=book, lang=lang, draft_mode=draft_mode)
            results[lang.lower()] = str(pdf_path)
        return results
