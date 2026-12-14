"""FastAPI microservice for KDP Bilingual Children's Devotional & Coloring Book automation."""

from __future__ import annotations

import json
import logging
import urllib.request
from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from jinja2 import Environment, FileSystemLoader, select_autoescape
from pydantic import BaseModel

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


@app.get("/", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    """Painel simples para acompanhar JSONs, imagens e PDFs gerados."""
    settings = get_settings()
    books = sorted(settings.books_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
    pdfs = sorted(settings.pdfs_dir.glob("*.pdf"), key=lambda p: p.stat().st_mtime, reverse=True)
    vol_dirs = sorted([d for d in settings.images_dir.iterdir() if d.is_dir()])

    books_html = "".join(
        f'<li><a href="/download-book/{b.name}" target="_blank">{b.name}</a> '
        f'<small>({b.stat().st_size // 1024} KB)</small>'
        + (f' — <a href="/review/{b.name}"><strong>Revisar e Aprovar</strong></a>' if b.name.endswith("_pt_draft.json") else "")
        + "</li>"
        for b in books
    ) or "<li><em>Nenhum roteiro gerado ainda.</em></li>"

    pdfs_html = "".join(
        f'<li><a href="/download-pdf/{p.name}" target="_blank">{p.name}</a> '
        f'<small>({p.stat().st_size // 1024} KB)</small></li>'
        for p in pdfs
    ) or "<li><em>Nenhum PDF compilado ainda.</em></li>"

    imgs_items = []
    for d in vol_dirs:
        for img in sorted(d.glob("*.png")):
            imgs_items.append(
                f'<li><a href="/view-image/{d.name}/{img.name}" target="_blank">'
                f"{d.name}/{img.name}</a> <small>({img.stat().st_size // 1024} KB)</small></li>"
            )
    imgs_html = "".join(imgs_items) or "<li><em>Nenhuma imagem gerada ainda.</em></li>"

    html = f"""<!DOCTYPE html>
<html lang="pt-BR">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <title>KDP Devotional Builder — Painel</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; max-width: 900px; margin: 32px auto; padding: 0 16px; color: #111; background: #f8fafc; }}
    .card {{ background: #fff; border: 1px solid #e2e8f0; border-radius: 12px; padding: 20px; margin-bottom: 18px; }}
    h1 {{ font-size: 1.5rem; margin-bottom: 6px; }}
    h2 {{ font-size: 1.1rem; margin-top: 0; }}
    .badge {{ display: inline-block; background: #dcfce7; color: #166534; padding: 3px 10px; border-radius: 999px; font-size: 0.85rem; font-weight: 600; }}
    a {{ color: #2563eb; text-decoration: none; }}
    a:hover {{ text-decoration: underline; }}
    ul {{ line-height: 1.8; }}
  </style>
</head>
<body>
  <div class="card">
    <h1>KDP Bible Devotional &amp; Coloring Book Builder</h1>
    <span class="badge">Online</span>
    <p>Texto: <code>{settings.gemini_text_model}</code> | Imagem: <code>{settings.gemini_image_model}</code></p>
    <p><a href="/docs">Abrir Swagger UI (/docs)</a> &bull; <a href="/health">Health JSON (/health)</a> &bull; <a href="/">Atualizar</a></p>
  </div>
  <div class="card">
    <h2>PDFs Compilados (/app/data/pdfs)</h2>
    <ul>{pdfs_html}</ul>
  </div>
  <div class="card">
    <h2>Roteiros JSON (/app/data/books)</h2>
    <ul>{books_html}</ul>
  </div>
  <div class="card">
    <h2>Ilustrações 300 DPI (/app/data/images)</h2>
    <ul>{imgs_html}</ul>
  </div>
</body>
</html>"""
    return HTMLResponse(content=html)


@app.get("/download-book/{filename}")
def download_book(filename: str) -> FileResponse:
    """Baixa um JSON gerado em /app/data/books."""
    settings = get_settings()
    safe_name = Path(filename).name
    book_path = settings.books_dir / safe_name
    if not book_path.exists():
        raise HTTPException(status_code=404, detail=f"Book JSON '{safe_name}' not found.")
    return FileResponse(path=str(book_path), media_type="application/json", filename=safe_name)


@app.get("/view-image/{volume_dir}/{filename}")
def view_image(volume_dir: str, filename: str) -> FileResponse:
    """Visualiza ou baixa uma imagem 300 DPI gerada em /app/data/images."""
    settings = get_settings()
    safe_dir = Path(volume_dir).name
    safe_name = Path(filename).name
    img_path = settings.images_dir / safe_dir / safe_name
    if not img_path.exists():
        raise HTTPException(status_code=404, detail=f"Image '{safe_dir}/{safe_name}' not found.")
    return FileResponse(path=str(img_path), media_type="image/png", filename=safe_name)


class ApproveN8nRequest(BaseModel):
    resume_url: str
    book_pt: BookDraftPT


@app.get("/review/{filename}", response_class=HTMLResponse)
def review_book_page(filename: str) -> HTMLResponse:
    """Tela visual para revisar/editar um roteiro PT e aprovar no n8n."""
    settings = get_settings()
    safe_name = Path(filename).name
    book_path = settings.books_dir / safe_name
    if not book_path.exists():
        raise HTTPException(status_code=404, detail=f"Book JSON '{safe_name}' not found.")

    book_raw = book_path.read_text(encoding="utf-8")
    book = BookDraftPT.model_validate_json(book_raw)
    templates_dir = Path(__file__).resolve().parent / "templates"
    env = Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )
    html = env.get_template("review_book.html").render(
        filename=safe_name,
        book=book,
        book_json=book.model_dump_json(),
    )
    return HTMLResponse(content=html)


@app.post("/api/books/{filename}")
def save_book_draft(filename: str, book_pt: BookDraftPT) -> dict[str, str]:
    """Salva edições feitas na tela de revisão."""
    settings = get_settings()
    safe_name = Path(filename).name
    book_path = settings.books_dir / safe_name
    book_path.write_text(book_pt.model_dump_json(indent=2), encoding="utf-8")
    return {"status": "saved", "filename": safe_name}


@app.post("/api/approve-n8n/{filename}")
def approve_and_resume_n8n(filename: str, payload: ApproveN8nRequest) -> dict[str, object]:
    """Salva o JSON revisado e dispara o POST para a Resume URL do n8n."""
    if not payload.resume_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="resume_url inválida.")

    settings = get_settings()
    safe_name = Path(filename).name
    book_path = settings.books_dir / safe_name
    book_json_str = payload.book_pt.model_dump_json(indent=2)
    book_path.write_text(book_json_str, encoding="utf-8")

    raw_url = payload.resume_url.strip()
    candidate_urls = [raw_url]
    if raw_url.startswith("https://n8n.elevivecamisetas.com.br/"):
        path_part = raw_url[len("https://n8n.elevivecamisetas.com.br/") :]
        candidate_urls = [
            f"http://n8n-e5ci1drdqxwgjidkkyg2awxs:5678/{path_part}",
            f"http://172.17.0.1:5678/{path_part}",
            raw_url,
        ]

    last_exc: Exception | None = None
    for target_url in candidate_urls:
        req = urllib.request.Request(
            target_url,
            data=book_json_str.encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = resp.read().decode("utf-8")
                try:
                    parsed = json.loads(body)
                except json.JSONDecodeError:
                    parsed = body
                return {"status": "approved", "n8n_response": parsed}
        except Exception as exc:
            last_exc = exc
            logger.warning("Failed calling n8n at %s: %s", target_url, exc)

    raise HTTPException(status_code=502, detail=f"Falha ao chamar n8n: {last_exc}") from last_exc


@app.get("/health")
def health_check() -> dict[str, str]:
    settings = get_settings()
    return {
        "status": "ok",
        "data_dir": str(settings.data_dir),
        "text_model": settings.gemini_text_model,
        "image_provider": settings.image_provider,
        "image_model": settings.gemini_image_model,
    }


@app.get("/models")
def list_available_models() -> dict[str, list[str]]:
    """Lista os modelos disponíveis na GEMINI_API_KEY configurada."""
    from google import genai

    settings = get_settings()
    client = genai.Client(api_key=settings.gemini_api_key)
    models = [m.name for m in client.models.list()]
    image_models = [
        m for m in models if any(k in m.lower() for k in ("imagen", "image"))
    ]
    return {"image_models": image_models, "all_models_count": [str(len(models))]}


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
