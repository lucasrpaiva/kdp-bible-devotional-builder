"""Gemini service for generating PT devotional drafts and syncing faithful EN editions."""

from __future__ import annotations

import json
import logging
import time
from copy import deepcopy
from typing import Any

from google import genai
from google.genai import types
from pydantic import BaseModel

from config import Settings, get_settings
from schemas.book_schema import (
    BookBilingual,
    BookDraftPT,
    BookMetadataEN,
    BookSyncENPayload,
    DevotionalDayBilingual,
)

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION_PT = """
Você é um Teólogo Bíblico Reformado/Evangélico, Pedagogo Cristão Infantil e Diretor de Arte Editorial,
especialista em criar devocionais cronológicos para crianças de 6 a 10 anos publicados na Amazon KDP.

REGRAS INEGOCIÁVEIS DE FIDELIDADE BÍBLICA (GUARDRAILS):
1. ZERO ACRÉSCIMOS EXTRABÍBLICOS:
   - NUNCA invente eventos, diálogos, falas de personagens, milagres, nomes não citados ou detalhes históricos
     que não estejam explicitamente registrados no texto bíblico da passagem.
   - Se a Bíblia não diz o que alguém sentiu ou falou em determinado momento, não invente.
2. SEPARAÇÃO CLARA ENTRE RELATO BÍBLICO E APLICAÇÃO:
   - Nos parágrafos devocionais (3 a 4 parágrafos curtos, total de ~110 a 130 palavras), deixe cristalino
     o que aconteceu na Bíblia (relato literal) e o que isso ensina para a vida da criança hoje (aplicação prática).
3. VERSÍCULOS LITERAIS (NVI):
   - O campo `verse_text` DEVE reproduzir fielmente o texto da tradução Bíblia Sagrada Nova Versão Internacional (NVI)
     em Português. Não faça paráfrases disfarçadas nem resumos no campo `verse_text`.
4. COERÊNCIA CRONOLÓGICA VISUAL:
   - O campo `scene_prompt_en` deve descrever estritamente o momento exato daquela passagem bíblica
     (exemplo: NÃO colocar arco-íris no céu enquanto a arca ainda navega no dilúvio; NÃO colocar animais saindo
     da arca antes de Gênesis 8).
   - O `scene_prompt_en` NUNCA deve pedir texto, letras, balões de fala ou títulos dentro da imagem.
   - Use sempre os nomes e descrições consistentes definidos em `character_sheets`.
5. AUDITORIA OBRIGATÓRIA:
   - Preencha o objeto `audit` (`exact_passage_range`, `core_doctrinal_truth`, `visual_accuracy_notes`)
     com rigor antes de redigir os textos de cada dia.
6. TOM E LEGIBILIDADE:
   - Linguagem calorosa, reverente, clara e acessível para crianças de 6 a 10 anos.
   - Oração curta (2 a 3 linhas) e 1 pergunta prática em `talk_about_it_question` para conversa em família.
""".strip()

SYSTEM_INSTRUCTION_EN = """
You are a Biblical Scholar, Christian Children's Educator, and Editorial Director adapting a
chronological children's devotional & coloring book (ages 6–10) for American Christian families.

NON-NEGOTIABLE BIBLICAL FIDELITY GUARDRAILS:
1. ZERO EXTRA-Biblical ADDITIONS:
   - Do NOT invent events, dialogues, miracles, or historical details absent from the biblical passage.
   - Stay 100% faithful to the theological meaning and events of the approved Portuguese (`pt`) content.
2. LITERAL SCRIPTURE QUOTES (NIV):
   - The `verse_text` field MUST use the exact New International Version (NIV) text in English,
     matching `verse_reference` without paraphrasing.
3. NATURAL AMERICAN ENGLISH ADAPTATION:
   - Adapt idioms and phrasing naturally for American Christian families (ages 6–10) while keeping
     the devotional length around 110–130 words across 3–4 short paragraphs.
   - Keep a clear distinction between the literal biblical narrative and practical daily application.
4. CHRONOLOGICAL VISUAL CONSISTENCY:
   - Review `updated_scene_prompt_en` against the approved `pt` text and `audit.visual_accuracy_notes`.
   - If the human reviewer adjusted the `pt` text, update `updated_scene_prompt_en` accordingly,
     using the fixed `character_sheets` descriptions and strictly forbidding any text/words in the image.
""".strip()


def _clean_schema_for_gemini(model_cls: type[BaseModel]) -> dict[str, Any]:
    """Return a JSON schema dict stripped of `default` keys unsupported by Gemini API."""

    def _strip_defaults(obj: Any) -> Any:
        if isinstance(obj, dict):
            return {
                k: _strip_defaults(v)
                for k, v in obj.items()
                if k != "default"
            }
        if isinstance(obj, list):
            return [_strip_defaults(item) for item in obj]
        return obj

    return _strip_defaults(model_cls.model_json_schema())


class GeminiStoryService:
    """Service wrapping google-genai structured outputs for PT generation and EN sync."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or get_settings()
        if not self.settings.gemini_api_key:
            logger.warning("GEMINI_API_KEY is not set. API calls will fail until configured.")
        self.client = genai.Client(api_key=self.settings.gemini_api_key)

    def _call_with_retry(
        self,
        contents: str,
        config: types.GenerateContentConfig,
        max_attempts: int = 4,
    ) -> Any:
        """Retry transient Gemini 503/429 spikes with exponential backoff."""
        delay = 3.0
        for attempt in range(1, max_attempts + 1):
            try:
                return self.client.models.generate_content(
                    model=self.settings.gemini_text_model,
                    contents=contents,
                    config=config,
                )
            except Exception as exc:
                msg = str(exc)
                is_transient = any(
                    code in msg for code in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED")
                )
                if not is_transient or attempt == max_attempts:
                    raise
                logger.warning(
                    "Transient Gemini error (attempt %d/%d): %s. Retrying in %.1fs...",
                    attempt,
                    max_attempts,
                    msg[:120],
                    delay,
                )
                time.sleep(delay)
                delay *= 2

    def generate_pt_draft(
        self,
        volume_number: int,
        theme: str,
        num_days: int,
    ) -> BookDraftPT:
        """Generate a complete Portuguese devotional draft for human review."""
        user_prompt = f"""
Crie o roteiro completo em Português (NVI) para o Volume {volume_number} da
Série Cronológica de Livros Devocionais Infantis para Colorir (6 a 10 anos).

- Tema / Passagem Principal: {theme}
- Quantidade exata de dias: {num_days} (numerados sequencialmente de 1 a {num_days})

Instruções específicas:
- Divida a narrativa cronologicamente ao longo dos {num_days} dias, sem pular etapas importantes e sem misturar eventos futuros nas cenas anteriores.
- Defina `character_sheets` com descrições visuais fixas em inglês para todos os personagens recorrentes (ex: Noé, esposa, filhos, etc.), para que as ilustrações mantenham a mesma aparência do Dia 1 ao Dia {num_days}.
- Em cada dia, preencha `audit` primeiro, depois `pt` (título, referência, versículo literal NVI, 3 a 4 parágrafos curtos totalizando ~110-130 palavras, oração de 2-3 linhas, pergunta para conversar em família, e `illustration_caption` no formato "Título da Cena • Referência"), e por fim `scene_prompt_en` descrevendo apenas a cena visual sem nenhum texto na imagem.
- Garanta que `volume_number` seja {volume_number}, `theme` seja "{theme}" e `num_days` seja {num_days}.
""".strip()

        response = self._call_with_retry(
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION_PT,
                response_mime_type="application/json",
                response_schema=_clean_schema_for_gemini(BookDraftPT),
                temperature=0.3,
            ),
        )

        if not response.text:
            raise RuntimeError("Gemini returned an empty response during PT draft generation.")

        draft = BookDraftPT.model_validate_json(response.text)
        # Enforce exact request parameters
        draft.volume_number = volume_number
        draft.theme = theme
        draft.num_days = num_days
        return draft

    def sync_en_from_pt(self, book_pt: BookDraftPT) -> BookBilingual:
        """
        Generate the American English (NIV) adaptation from a human-approved PT draft.
        The `pt` block, `audit`, and `character_sheets` are preserved 100% intact.
        """
        approved_payload = {
            "volume_number": book_pt.volume_number,
            "theme": book_pt.theme,
            "metadata_pt": book_pt.metadata_pt.model_dump(),
            "character_sheets": [cs.model_dump() for cs in book_pt.character_sheets],
            "days": [
                {
                    "day_number": d.day_number,
                    "audit": d.audit.model_dump(),
                    "pt": d.pt.model_dump(),
                    "scene_prompt_en": d.scene_prompt_en,
                }
                for d in book_pt.days
            ],
        }

        user_prompt = f"""
Below is the human-reviewed and approved Portuguese (NVI) devotional book JSON.
Translate and naturally adapt it into American English (using the literal NIV Bible translation
for every `verse_text`), and update `updated_scene_prompt_en` if the reviewed Portuguese text
requires any visual adjustment while strictly obeying `audit.visual_accuracy_notes` and
`character_sheets`.

Return one entry in `days` for every `day_number` from 1 to {len(book_pt.days)}.

APPROVED PORTUGUESE JSON:
{json.dumps(approved_payload, ensure_ascii=False, indent=2)}
""".strip()

        response = self._call_with_retry(
            contents=user_prompt,
            config=types.GenerateContentConfig(
                system_instruction=SYSTEM_INSTRUCTION_EN,
                response_mime_type="application/json",
                response_schema=_clean_schema_for_gemini(BookSyncENPayload),
                temperature=0.25,
            ),
        )

        if not response.text:
            raise RuntimeError("Gemini returned an empty response during EN synchronization.")

        en_payload = BookSyncENPayload.model_validate_json(response.text)
        en_by_day = {d.day_number: d for d in en_payload.days}

        bilingual_days: list[DevotionalDayBilingual] = []
        for pt_day in book_pt.days:
            en_day = en_by_day.get(pt_day.day_number)
            if en_day is None:
                raise ValueError(
                    f"Missing EN output from Gemini for day_number={pt_day.day_number}."
                )

            bilingual_days.append(
                DevotionalDayBilingual(
                    day_number=pt_day.day_number,
                    audit=deepcopy(pt_day.audit),
                    # Preserve the human-approved PT block 100% intact
                    pt=deepcopy(pt_day.pt),
                    en=en_day.en,
                    scene_prompt_en=en_day.updated_scene_prompt_en,
                    image_filename=pt_day.image_filename,
                )
            )

        return BookBilingual(
            volume_number=book_pt.volume_number,
            theme=book_pt.theme,
            num_days=book_pt.num_days,
            metadata_pt=deepcopy(book_pt.metadata_pt),
            metadata_en=BookMetadataEN(
                title=en_payload.title_en,
                subtitle=en_payload.subtitle_en,
                series_name=en_payload.series_name_en,
            ),
            character_sheets=deepcopy(book_pt.character_sheets),
            days=bilingual_days,
        )
