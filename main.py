"""FastAPI microservice for KDP Bilingual Children's Devotional & Coloring Book automation."""

from __future__ import annotations

import json
import logging
import re
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, UploadFile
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
from services.cover_builder import CoverBuilderService
from services.gemini_story_service import GeminiStoryService
from services.image_processor import ImageProcessorService
from services.pdf_builder import PDFBuilderService

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("kdp-builder-api")

JOBS: dict[str, dict[str, Any]] = {}

app = FastAPI(
    title="KDP Bible Devotional & Coloring Book Builder",
    description=(
        "Microserviço FastAPI para geração automatizada de série cronológica de "
        "devocionais infantis para colorir (PT-NVI & EN-NIV) prontos para Amazon KDP."
    ),
    version="1.0.0",
)


def _templates_env() -> Environment:
    templates_dir = Path(__file__).resolve().parent / "templates"
    return Environment(
        loader=FileSystemLoader(str(templates_dir)),
        autoescape=select_autoescape(["html", "xml"]),
    )


def _read_json_safe(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _record_activity(
    volume_number: int,
    title: str,
    detail: str = "",
    approval_state: str | None = None,
    increment_edit: bool = False,
) -> None:
    """Persist lightweight volume approval state & activity timeline in /app/data/books."""
    settings = get_settings()
    now_str = datetime.now(timezone.utc).strftime("%d/%m %H:%M UTC")

    activity_file = settings.books_dir / "activity_log.json"
    activity: list[dict[str, Any]] = _read_json_safe(activity_file, [])
    activity.insert(
        0,
        {
            "timestamp": now_str,
            "volume": volume_number,
            "title": f"Vol. {volume_number:02d} — {title}",
            "detail": detail,
        },
    )
    activity_file.write_text(
        json.dumps(activity[:30], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    if approval_state is not None or increment_edit:
        status_file = settings.books_dir / "volume_status.json"
        statuses: dict[str, dict[str, Any]] = _read_json_safe(status_file, {})
        key = f"{volume_number:02d}"
        entry = statuses.get(key, {"state": "pending_review", "edit_count": 0})
        if approval_state is not None:
            entry["state"] = approval_state
        if increment_edit:
            entry["edit_count"] = int(entry.get("edit_count", 0)) + 1
        entry["updated_at"] = now_str
        statuses[key] = entry
        status_file.write_text(
            json.dumps(statuses, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )


def _extract_vol_num(name: str) -> int | None:
    m = re.search(r"vol_(\d+)", name)
    return int(m.group(1)) if m else None


@app.get("/", response_class=HTMLResponse)
def dashboard() -> HTMLResponse:
    """Painel visual para acompanhar volumes, alterações, aprovações, imagens e PDFs."""
    settings = get_settings()
    statuses: dict[str, dict[str, Any]] = _read_json_safe(
        settings.books_dir / "volume_status.json", {}
    )
    activity: list[dict[str, Any]] = _read_json_safe(
        settings.books_dir / "activity_log.json", []
    )

    vol_map: dict[int, dict[str, Any]] = {}

    def _ensure_vol(vnum: int) -> dict[str, Any]:
        if vnum not in vol_map:
            st = statuses.get(f"{vnum:02d}", {})
            vol_map[vnum] = {
                "volume_number": vnum,
                "title": f"Volume {vnum}",
                "theme": "",
                "num_days": 0,
                "has_pt_draft": False,
                "pt_draft_file": None,
                "has_bilingual": False,
                "bilingual_file": None,
                "approval_state": st.get("state", "pending_review"),
                "edit_count": st.get("edit_count", 0),
                "images": [],
                "day_cards": [],
                "cover_art_pt_url": None,
                "cover_art_en_url": None,
                "back_cover_art_url": None,
                "cover_prompt_pt": "",
                "cover_prompt_en": "",
                "back_cover_prompt": "",
                "title_en": "",
                "subtitle_en": "",
                "subtitle_pt": "",
                "cover_dims": CoverBuilderService.calculate_dimensions(0),
                "pdfs": [],
            }
        return vol_map[vnum]

    img_service = ImageProcessorService(settings)

    for b in sorted(settings.books_dir.glob("vol_*.json")):
        vnum = _extract_vol_num(b.name)
        if vnum is None or b.name.endswith("_kdp_seo.json"):
            continue
        vol = _ensure_vol(vnum)
        data = _read_json_safe(b, {})
        if isinstance(data, dict):
            vol["title"] = data.get("metadata_pt", {}).get("title") or vol["title"]
            vol["subtitle_pt"] = data.get("metadata_pt", {}).get("subtitle") or vol["subtitle_pt"]
            vol["title_en"] = data.get("metadata_en", {}).get("title") or vol["title_en"]
            vol["subtitle_en"] = data.get("metadata_en", {}).get("subtitle") or vol["subtitle_en"]
            vol["theme"] = data.get("theme") or vol["theme"]
            vol["num_days"] = data.get("num_days") or vol["num_days"]
        if b.name.endswith("_pt_draft.json"):
            vol["has_pt_draft"] = True
            vol["pt_draft_file"] = b.name
        elif "bilingual" in b.name:
            vol["has_bilingual"] = True
            vol["bilingual_file"] = b.name

    for d in sorted(settings.images_dir.iterdir()):
        if not d.is_dir():
            continue
        vnum = _extract_vol_num(d.name)
        if vnum is None:
            continue
        vol = _ensure_vol(vnum)
        for img in sorted(d.glob("*.png")):
            day_m = re.search(r"day_(\d+)", img.name)
            vol["images"].append(
                {
                    "dir": d.name,
                    "name": img.name,
                    "day_label": day_m.group(1) if day_m else img.name,
                    "mtime": int(img.stat().st_mtime),
                }
            )

    # Build per-day cards (prompt + image status) for hybrid mode
    for vnum, vol in vol_map.items():
        vol["cover_dims"] = CoverBuilderService.calculate_dimensions(vol["num_days"])
        vol_img_dir = settings.images_dir / f"vol_{vnum:02d}"
        cover_pt_path = vol_img_dir / f"vol_{vnum:02d}_cover_art_pt.png"
        if cover_pt_path.exists():
            vol["cover_art_pt_url"] = f"/view-image/vol_{vnum:02d}/{cover_pt_path.name}?v={int(cover_pt_path.stat().st_mtime)}"
        cover_en_path = vol_img_dir / f"vol_{vnum:02d}_cover_art_en.png"
        if cover_en_path.exists():
            vol["cover_art_en_url"] = f"/view-image/vol_{vnum:02d}/{cover_en_path.name}?v={int(cover_en_path.stat().st_mtime)}"
        back_art_path = vol_img_dir / f"vol_{vnum:02d}_back_cover_art.png"
        if back_art_path.exists():
            vol["back_cover_art_url"] = f"/view-image/vol_{vnum:02d}/{back_art_path.name}?v={int(back_art_path.stat().st_mtime)}"

        seo_data = _read_json_safe(settings.books_dir / f"vol_{vnum:02d}_kdp_seo.json", {})
        t_pt = vol["title"]
        s_pt = vol["subtitle_pt"]
        t_en = vol["title_en"] or vol["title"]
        s_en = vol["subtitle_en"] or vol["subtitle_pt"]

        vol["cover_prompt_pt"] = (
            f"Full-color cozy children's storybook cover illustration (Bobbie Goods inspired warmth, NO teddy bears) "
            f"for the biblical theme '{vol['theme']}'. At the top: a colorful ribbon banner with crayons reading "
            f"\"DEVOCIONAL INFANTIL PARA COLORIR\". Below it, bold golden serif title \"{t_pt}\", crisp white "
            f"subtitle \"{s_pt}\", and a small ribbon badge \"VOLUME {vnum}\". Joyful nature scene matching the theme, "
            f"warm golden sunlight, vertical 3:4 portrait."
        )
        vol["cover_prompt_en"] = seo_data.get("cover_prompt_en") or (
            f"Full-color cozy children's storybook cover illustration (Bobbie Goods inspired warmth, NO teddy bears) "
            f"for the biblical theme '{vol['theme']}'. At the top: a colorful ribbon banner with crayons reading "
            f"\"KIDS BIBLE COLORING DEVOTIONAL\". Below it, bold golden serif title \"{t_en}\", crisp white "
            f"subtitle \"{s_en}\", and a small ribbon badge \"VOLUME {vnum}\". Joyful nature scene matching the theme, "
            f"warm golden sunlight, vertical 3:4 portrait."
        )
        vol["back_cover_prompt"] = (
            f"Full-color cozy soft pastel background illustration (completely textless, no words, no characters in the center) "
            f"matching a children's book about '{vol['theme']}'. Gentle clouds, soft hills, subtle decorative border, "
            f"vertical 3:4 portrait composition leaving plenty of calm space in the middle for book synopsis."
        )

        src_name = vol["bilingual_file"] or vol["pt_draft_file"]
        if not src_name:
            continue
        book_json = _read_json_safe(settings.books_dir / src_name, {})
        raw_chars = book_json.get("character_sheets", [])
        from schemas.book_schema import CharacterSheet, DevotionalDayBilingual, LocalizedDayContent, BiblicalAudit

        chars = [CharacterSheet.model_validate(c) for c in raw_chars]
        for day_dict in book_json.get("days", []):
            dnum = int(day_dict["day_number"])
            pt_data = day_dict["pt"]
            # Build temporary DevotionalDayBilingual just to reuse build_full_prompt
            temp_day = DevotionalDayBilingual(
                day_number=dnum,
                audit=BiblicalAudit.model_validate(day_dict["audit"]),
                pt=LocalizedDayContent.model_validate(pt_data),
                en=LocalizedDayContent.model_validate(day_dict.get("en", pt_data)),
                scene_prompt_en=day_dict["scene_prompt_en"],
            )
            full_prompt = img_service.build_full_prompt(temp_day, chars)
            img_name = f"vol_{vnum:02d}_day_{dnum:02d}.png"
            img_path = settings.images_dir / f"vol_{vnum:02d}" / img_name
            vol["day_cards"].append(
                {
                    "day_number": dnum,
                    "day_label": f"{dnum:02d}",
                    "title": pt_data.get("title", f"Dia {dnum}"),
                    "caption": pt_data.get("illustration_caption", ""),
                    "full_prompt": full_prompt,
                    "has_image": img_path.exists(),
                    "image_url": (
                        f"/view-image/vol_{vnum:02d}/{img_name}?v={int(img_path.stat().st_mtime)}"
                        if img_path.exists()
                        else None
                    ),
                }
            )

    for p in sorted(settings.pdfs_dir.glob("vol_*.pdf")):
        vnum = _extract_vol_num(p.name)
        if vnum is None:
            continue
        vol = _ensure_vol(vnum)
        vol["pdfs"].append(
            {
                "name": p.name,
                "size_kb": max(1, p.stat().st_size // 1024),
                "mtime": int(p.stat().st_mtime),
            }
        )

    volumes = [vol_map[k] for k in sorted(vol_map.keys(), reverse=True)]
    html = _templates_env().get_template("dashboard.html").render(
        settings=settings,
        volumes=volumes,
        activity=activity,
    )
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
    _record_activity(
        book_pt.volume_number,
        "Roteiro PT editado manualmente",
        f"Arquivo {safe_name} salvo na tela de revisão",
        approval_state="edited",
        increment_edit=True,
    )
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
                _record_activity(
                    payload.book_pt.volume_number,
                    "Aprovado e enviado ao n8n",
                    f"Roteiro {safe_name} aprovado para sincronização EN",
                    approval_state="approved",
                )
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


@app.get("/api/jobs/{job_id}")
def get_job_status(job_id: str) -> dict[str, Any]:
    """Consulta o status de um job assíncrono iniciado pelo dashboard."""
    job = JOBS.get(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="Job not found.")
    return job


@app.post("/api/jobs/generate-pt")
def start_generate_pt_job(
    request: GeneratePTRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, str]:
    """Inicia /generate-pt em background para evitar timeout de 100s da Cloudflare."""
    job_id = uuid.uuid4().hex
    JOBS[job_id] = {"status": "running", "result": None, "error": None}

    def _run() -> None:
        try:
            res = generate_pt(request)
            JOBS[job_id] = {"status": "done", "result": res.model_dump(), "error": None}
        except HTTPException as exc:
            JOBS[job_id] = {"status": "error", "result": None, "error": str(exc.detail)}
        except Exception as exc:
            JOBS[job_id] = {"status": "error", "result": None, "error": str(exc)}

    background_tasks.add_task(_run)
    return {"job_id": job_id}


@app.post("/api/jobs/sync-en")
def start_sync_en_job(
    request: SyncENRequest,
    background_tasks: BackgroundTasks,
) -> dict[str, str]:
    """Inicia /sync-en em background para evitar timeout de 100s da Cloudflare."""
    job_id = uuid.uuid4().hex
    JOBS[job_id] = {"status": "running", "result": None, "error": None}

    def _run() -> None:
        try:
            res = sync_en(request)
            JOBS[job_id] = {"status": "done", "result": res.model_dump(), "error": None}
        except HTTPException as exc:
            JOBS[job_id] = {"status": "error", "result": None, "error": str(exc.detail)}
        except Exception as exc:
            JOBS[job_id] = {"status": "error", "result": None, "error": str(exc)}

    background_tasks.add_task(_run)
    return {"job_id": job_id}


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
            # Remove stale files from previous themes using the same volume_number
            for old_json in settings.books_dir.glob(f"vol_{request.volume_number:02d}_*.json"):
                old_json.unlink(missing_ok=True)
            for old_pdf in settings.pdfs_dir.glob(f"vol_{request.volume_number:02d}_*.pdf"):
                old_pdf.unlink(missing_ok=True)
            old_img_dir = settings.images_dir / f"vol_{request.volume_number:02d}"
            if old_img_dir.exists():
                for old_png in old_img_dir.glob("*.png"):
                    old_png.unlink(missing_ok=True)

            out_file = settings.books_dir / f"vol_{request.volume_number:02d}_pt_draft.json"
            out_file.write_text(draft.model_dump_json(indent=2), encoding="utf-8")
            logger.info("Saved PT draft JSON: %s", out_file)
        _record_activity(
            request.volume_number,
            "Roteiro PT (NVI) gerado",
            f"{request.num_days} dias — {request.theme}",
            approval_state="pending_review",
        )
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
        _record_activity(
            bilingual.volume_number,
            "Sincronia EN (NIV) concluída",
            bilingual.metadata_en.title,
        )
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
        _record_activity(
            updated_book.volume_number,
            "Ilustrações 300 DPI geradas",
            f"{len(updated_book.days)} imagens processadas ({settings.image_provider})",
        )
        return updated_book
    except Exception as exc:
        logger.exception("Error in /generate-images")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class GenerateImageDayRequest(BaseModel):
    book: BookBilingual
    day_number: int
    overwrite: bool = False


@app.post("/generate-image-day")
def generate_image_day(request: GenerateImageDayRequest) -> dict[str, object]:
    """Gera a imagem 300 DPI de um único dia (evita timeout de 100s da Cloudflare no dashboard)."""
    settings = get_settings()
    try:
        img_service = ImageProcessorService(settings)
        target_day = next(
            (d for d in request.book.days if d.day_number == request.day_number),
            None,
        )
        if target_day is None:
            raise HTTPException(status_code=404, detail=f"Day {request.day_number} not found.")

        vol_dir = settings.images_dir / f"vol_{request.book.volume_number:02d}"
        vol_dir.mkdir(parents=True, exist_ok=True)
        out_path = vol_dir / f"vol_{request.book.volume_number:02d}_day_{target_day.day_number:02d}.png"

        if not out_path.exists() or request.overwrite:
            prompt = img_service.build_full_prompt(target_day, request.book.character_sheets)
            raw_bytes = img_service.generate_raw_image(
                prompt,
                seed=request.book.volume_number * 100 + target_day.day_number,
            )
            img_service.process_to_kdp_lineart(raw_bytes, out_path)

        return {"day_number": target_day.day_number, "image_filename": str(out_path)}
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("Error in /generate-image-day")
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
        _record_activity(
            request.book.volume_number,
            "PDFs KDP compilados" + (" (Rascunho)" if request.draft_mode else ""),
            ", ".join(Path(p).name for p in generated.values()),
        )
        return BuildPDFResponse(
            volume_number=request.book.volume_number,
            draft_mode=request.draft_mode,
            generated_files=generated,
        )
    except Exception as exc:
        logger.exception("Error in /build-pdf")
        raise HTTPException(status_code=500, detail=str(exc)) from exc


class PreviewStyleRequest(BaseModel):
    style: str
    scene_prompt: str
    seed: int = 777


@app.post("/api/preview-style")
def preview_style(request: PreviewStyleRequest) -> FileResponse:
    """Gera uma amostra 300 DPI em um estilo específico para comparação visual."""
    from services.image_processor import NEGATIVE_CONSTRAINTS, STYLE_PRESETS

    settings = get_settings()
    style_prefix = STYLE_PRESETS.get(request.style)
    if not style_prefix:
        raise HTTPException(status_code=400, detail=f"Unknown style: {request.style}")

    img_service = ImageProcessorService(settings)
    full_prompt = f"{style_prefix} Scene: {request.scene_prompt}. {NEGATIVE_CONSTRAINTS}"
    raw_bytes = img_service.generate_raw_image(full_prompt, seed=request.seed)
    out_path = settings.images_dir / f"preview_{request.style}.png"
    img_service.process_to_kdp_lineart(raw_bytes, out_path)
    return FileResponse(path=str(out_path), media_type="image/png", filename=out_path.name)


@app.post("/api/upload-image/{volume_number}/{day_number}")
async def upload_day_image(
    volume_number: int,
    day_number: int,
    file: UploadFile = File(...),
) -> dict[str, object]:
    """Recebe uma imagem (ex: gerada no chat do Gemini), converte para 300 DPI P&B e salva no volume."""
    settings = get_settings()
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Arquivo de imagem vazio.")

    vol_dir = settings.images_dir / f"vol_{volume_number:02d}"
    vol_dir.mkdir(parents=True, exist_ok=True)
    img_name = f"vol_{volume_number:02d}_day_{day_number:02d}.png"
    out_path = vol_dir / img_name

    img_service = ImageProcessorService(settings)
    try:
        img_service.process_to_kdp_lineart(raw_bytes, out_path)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Falha ao processar imagem: {exc}") from exc

    # Update image_filename in saved JSONs if present
    for suffix in ("_pt_draft.json", "_bilingual.json", "_bilingual_with_images.json"):
        jpath = settings.books_dir / f"vol_{volume_number:02d}{suffix}"
        if jpath.exists():
            data = _read_json_safe(jpath, None)
            if isinstance(data, dict):
                for d in data.get("days", []):
                    if d.get("day_number") == day_number:
                        d["image_filename"] = str(out_path)
                jpath.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")

    _record_activity(
        volume_number,
        f"Imagem Dia {day_number:02d} atualizada (Upload)",
        "Convertida para 2550×3300 px @ 300 DPI",
    )
    return {
        "status": "ok",
        "image_url": f"/view-image/vol_{volume_number:02d}/{img_name}?v={int(out_path.stat().st_mtime)}",
    }


@app.post("/api/rebuild-pdf/{volume_number}")
def rebuild_volume_pdfs(volume_number: int) -> dict[str, object]:
    """Recompila os PDFs finais (PT e EN) usando as imagens atuais salvas em disco."""
    settings = get_settings()
    bilingual_path = settings.books_dir / f"vol_{volume_number:02d}_bilingual.json"
    bilingual_img_path = settings.books_dir / f"vol_{volume_number:02d}_bilingual_with_images.json"
    draft_path = settings.books_dir / f"vol_{volume_number:02d}_pt_draft.json"

    if bilingual_img_path.exists():
        book = BookBilingual.model_validate_json(bilingual_img_path.read_text(encoding="utf-8"))
    elif bilingual_path.exists():
        book = BookBilingual.model_validate_json(bilingual_path.read_text(encoding="utf-8"))
    elif draft_path.exists():
        pt_draft = BookDraftPT.model_validate_json(draft_path.read_text(encoding="utf-8"))
        book = GeminiStoryService(settings).sync_en_from_pt(pt_draft)
        bilingual_path.write_text(book.model_dump_json(indent=2), encoding="utf-8")
    else:
        raise HTTPException(status_code=404, detail=f"Volume {volume_number} não encontrado.")

    for day in book.days:
        img_path = settings.images_dir / f"vol_{volume_number:02d}" / f"vol_{volume_number:02d}_day_{day.day_number:02d}.png"
        if img_path.exists():
            day.image_filename = str(img_path)

    pdf_service = PDFBuilderService(settings)
    generated = pdf_service.build_all(book=book, languages=["pt", "en"], draft_mode=False)

    # Also rebuild wraparound KDP Cover PDFs (Front + Spine + Back) with latest cover/back-cover art
    seo_data = _read_json_safe(settings.books_dir / f"vol_{volume_number:02d}_kdp_seo.json", {})
    cover_service = CoverBuilderService(settings)
    pt_cover = cover_service.build_cover_pdf(
        book, "pt", description_override=seo_data.get("description_pt")
    )
    en_cover = cover_service.build_cover_pdf(
        book, "en", description_override=seo_data.get("description_en")
    )
    generated["cover_pt"] = str(pt_cover)
    generated["cover_en"] = str(en_cover)

    _record_activity(
        volume_number,
        "PDFs KDP (Miolo + Capas) recompilados",
        ", ".join(Path(p).name for p in generated.values()),
    )
    return {"status": "ok", "generated_files": generated}


@app.post("/api/upload-cover/{volume_number}")
async def upload_cover_art(
    volume_number: int,
    lang: str = "pt",
    file: UploadFile = File(...),
) -> dict[str, object]:
    """Recebe a arte colorida da capa (PT ou EN) e salva em 300 DPI colorida."""
    import io
    from PIL import Image

    lang_norm = lang.lower().strip()
    if lang_norm not in ("pt", "en"):
        raise HTTPException(status_code=400, detail="lang deve ser 'pt' ou 'en'.")

    settings = get_settings()
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Arquivo vazio.")

    vol_dir = settings.images_dir / f"vol_{volume_number:02d}"
    vol_dir.mkdir(parents=True, exist_ok=True)
    out_path = vol_dir / f"vol_{volume_number:02d}_cover_art_{lang_norm}.png"

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            rgb.save(out_path, format="PNG", dpi=(300, 300), optimize=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Imagem inválida: {exc}") from exc

    _record_activity(volume_number, f"Arte colorida da capa ({lang_norm.upper()}) enviada", out_path.name)
    return {
        "status": "ok",
        "cover_art_url": f"/view-image/vol_{volume_number:02d}/{out_path.name}?v={int(out_path.stat().st_mtime)}",
    }


@app.post("/api/upload-back-cover/{volume_number}")
async def upload_back_cover_art(
    volume_number: int,
    file: UploadFile = File(...),
) -> dict[str, object]:
    """Recebe a arte colorida da contracapa e salva em 300 DPI colorida."""
    import io
    from PIL import Image

    settings = get_settings()
    raw_bytes = await file.read()
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Arquivo vazio.")

    vol_dir = settings.images_dir / f"vol_{volume_number:02d}"
    vol_dir.mkdir(parents=True, exist_ok=True)
    out_path = vol_dir / f"vol_{volume_number:02d}_back_cover_art.png"

    try:
        with Image.open(io.BytesIO(raw_bytes)) as img:
            rgb = img.convert("RGB")
            rgb.save(out_path, format="PNG", dpi=(300, 300), optimize=True)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Imagem inválida: {exc}") from exc

    _record_activity(volume_number, "Arte colorida da contracapa enviada", out_path.name)
    return {
        "status": "ok",
        "back_cover_art_url": f"/view-image/vol_{volume_number:02d}/{out_path.name}?v={int(out_path.stat().st_mtime)}",
    }


@app.post("/api/build-cover/{volume_number}")
def build_volume_covers(volume_number: int) -> dict[str, object]:
    """Compila Capa + Lombada + Contracapa coloridas em PDF KDP (PT e EN)."""
    settings = get_settings()
    bilingual_path = settings.books_dir / f"vol_{volume_number:02d}_bilingual.json"
    bilingual_img_path = settings.books_dir / f"vol_{volume_number:02d}_bilingual_with_images.json"
    draft_path = settings.books_dir / f"vol_{volume_number:02d}_pt_draft.json"
    seo_path = settings.books_dir / f"vol_{volume_number:02d}_kdp_seo.json"

    if bilingual_img_path.exists():
        book = BookBilingual.model_validate_json(bilingual_img_path.read_text(encoding="utf-8"))
    elif bilingual_path.exists():
        book = BookBilingual.model_validate_json(bilingual_path.read_text(encoding="utf-8"))
    elif draft_path.exists():
        pt_draft = BookDraftPT.model_validate_json(draft_path.read_text(encoding="utf-8"))
        book = GeminiStoryService(settings).sync_en_from_pt(pt_draft)
        bilingual_path.write_text(book.model_dump_json(indent=2), encoding="utf-8")
    else:
        raise HTTPException(status_code=404, detail=f"Volume {volume_number} não encontrado.")

    seo_data = _read_json_safe(seo_path, {})
    cover_service = CoverBuilderService(settings)
    pt_cover = cover_service.build_cover_pdf(
        book, "pt", description_override=seo_data.get("description_pt")
    )
    en_cover = cover_service.build_cover_pdf(
        book, "en", description_override=seo_data.get("description_en")
    )
    _record_activity(
        volume_number,
        "Capas KDP (Capa + Lombada + Contracapa) geradas",
        f"{pt_cover.name}, {en_cover.name}",
    )
    return {"status": "ok", "generated_files": {"pt": str(pt_cover), "en": str(en_cover)}}


@app.post("/api/kdp-seo/{volume_number}")
def generate_kdp_seo(volume_number: int) -> dict[str, Any]:
    """Gera pacote de SEO (Descrição, 7 Keywords, Categorias e Prompt de Capa) para Amazon KDP."""
    settings = get_settings()
    bilingual_path = settings.books_dir / f"vol_{volume_number:02d}_bilingual.json"
    draft_path = settings.books_dir / f"vol_{volume_number:02d}_pt_draft.json"
    seo_path = settings.books_dir / f"vol_{volume_number:02d}_kdp_seo.json"

    if seo_path.exists():
        return json.loads(seo_path.read_text(encoding="utf-8"))

    source_path = bilingual_path if bilingual_path.exists() else draft_path
    if not source_path.exists():
        raise HTTPException(status_code=404, detail=f"Volume {volume_number} not found.")

    book_data = json.loads(source_path.read_text(encoding="utf-8"))
    story_service = GeminiStoryService(settings)
    seo_pack = story_service.generate_kdp_seo_pack(book_data)
    seo_dict = seo_pack.model_dump()
    seo_path.write_text(json.dumps(seo_dict, ensure_ascii=False, indent=2), encoding="utf-8")
    _record_activity(volume_number, "Pacote SEO & Capa KDP gerado", "7 keywords + descrições + capa")
    return seo_dict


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
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
        },
    )
