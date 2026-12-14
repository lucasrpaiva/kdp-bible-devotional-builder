"""FastAPI microservice for KDP Bilingual Children's Devotional & Coloring Book automation."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse

from config import get_settings
from schemas.book_schema import (
    BookBilingual,
    BookDraftPT,
    BuildPDFRequest,
    BuildPDFResponse,
    GenerateImagesRequest,
    GeneratePTRequest,
    SyncENRequest,
)
from services.gemini_story_service import GeminiStoryService
from services.image_processor import ImageProcessorService
from services.pdf_builder import PDFBuilderService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("kdp-builder-api")

app = FastAPI(
    title="KDP Bible Devotional & Coloring Book Builder",
    description=(
        "Microserviço FastAPI para geração automatizada de série cronológica de "
        "devocionais infantis para colorir (PT-NVI & EN-NIV) prontos para Amazon KDP."
    ),
    version="1.0.0",
)


@app.get("/health")
def health_check() -> dict[str, str]:
    settings = get_settings()
    return {
        "status": "ok",
        "data_dir": str(settings.data_dir),
        "text_model": settings.gemini_text_model,
        "image_model": settings.gemini_image_model,
    }


@app.post("/generate-pt", response_model=BookDraftPT)
def generate_pt(request: GeneratePTRequest) -> BookDraftPT:
    """
    Etapa 1: Gera o roteiro estruturado em Português (NVI) para revisão humana.
    """
    settings = get_settings()
    try:
        story_service = GeminiStoryService(settings)
        draft = story_service.generate_pt_draft(
            volume_number=request.volume_number,
            theme=request.theme,
            num_days=request.num_days,
        )
        if request.save_to_disk:
            out_file = settings.books_dir / f"vol_{request.volume_number:02d}_pt_draft.json"
            out_file.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
            logger.info("Saved PT draft JSON: %s", out_file)
        return draft
    except Exception as exc:
        logger.exception("Error in /generate-pt")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/sync-en", response_model=BookBilingual)
def sync_en(request: SyncENRequest) -> BookBilingual:
    """
    Etapa 2: Recebe o JSON PT revisado, mantém o bloco `pt` 100% intacto e
    gera a adaptação em Inglês Americano (NIV) + atualização dos prompts visuais.
    """
    settings = get_settings()
    try:
        story_service = GeminiStoryService(settings)
        bilingual = story_service.sync_en_from_pt(request.book_pt)
        if request.save_to_disk:
            out_file = (
                settings.books_dir / f"vol_{bilingual.volume_number:02d}_bilingual.json"
            )
            out_file.write_text(bilingual.model_dump_json(indent=2), encoding="utf-8")
            logger.info("Saved bilingual JSON: %s", out_file)
        return bilingual
    except Exception as exc:
        logger.exception("Error in /sync-en")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/generate-images", response_model=BookBilingual)
def generate_images(request: GenerateImagesRequest) -> BookBilingual:
    """
    Etapa 3: Gera ilustrações consistentes (sem texto embutido) e processa via
    OpenCV/Pillow para 300 DPI reais (2550x3300 px) em preto puro sobre branco puro.
    """
    settings = get_settings()
    try:
        img_service = ImageProcessorService(settings)
        updated_book = img_service.generate_book_images(
            book=request.book,
            overwrite=request.overwrite,
        )
        out_file = (
            settings.books_dir / f"vol_{updated_book.volume_number:02d}_bilingual_with_images.json"
        )
        out_file.write_text(updated_book.model_dump_json(indent=2), encoding="utf-8")
        return updated_book
    except Exception as exc:
        logger.exception("Error in /generate-images")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/build-pdf", response_model=BuildPDFResponse)
def build_pdf(request: BuildPDFRequest) -> BuildPDFResponse:
    """
    Etapa 4: Compila os PDFs KDP (vol_XX_PT.pdf e vol_XX_EN.pdf) via WeasyPrint.
    Suporta `draft_mode=True` para revisão rápida com placeholders.
    """
    settings = get_settings()
    try:
        pdf_service = PDFBuilderService(settings)
        generated = pdf_service.build_all(
            book=request.book,
            languages=request.languages,
            draft_mode=request.draft_mode,
        )
        return BuildPDFResponse(
            volume_number=request.book.volume_number,
            draft_mode=request.draft_mode,
            generated_files=generated,
        )
    except Exception as exc:
        logger.exception("Error in /build-pdf")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/download-pdf/{filename}")
def download_pdf(filename: str) -> FileResponse:
    """Endpoint auxiliar para baixar um PDF gerado pelo nome do arquivo."""
    settings = get_settings()
    safe_name = Path(filename).name
    pdf_path = settings.pdfs_dir / safe_name
    if not pdf_path.exists():
        raise HTTPException(status_code=404, detail=f"PDF '{safe_name}' not found.")
    return FileResponse(
        path=str(pdf_path),
        media_type="application/pdf",
        filename=safe_name,
    )
