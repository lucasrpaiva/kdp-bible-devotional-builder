"""Pydantic schemas for the KDP Bilingual Children's Devotional & Coloring Book Builder."""

from __future__ import annotations

from typing import List, Optional
from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Biblical Fidelity Audit & Character Consistency
# ---------------------------------------------------------------------------

class BiblicalAudit(BaseModel):
    """Mandatory theological and visual accuracy audit before any day content."""

    exact_passage_range: str = Field(
        ...,
        description="Referência bíblica exata desta cena/dia (ex: 'Gênesis 6:13-22').",
    )
    core_doctrinal_truth: str = Field(
        ...,
        description="Verdade doutrinária central ensinada pela passagem, fiel ao texto bíblico.",
    )
    visual_accuracy_notes: str = Field(
        ...,
        description=(
            "Notas estritas de coerência cronológica e visual: o que DEVE aparecer e "
            "o que NÃO PODE aparecer na cena (ex: sem arco-íris durante o dilúvio)."
        ),
    )


class CharacterSheet(BaseModel):
    """Fixed visual descriptor for recurring characters to maintain consistency."""

    name: str = Field(..., description="Nome do personagem (ex: 'Noé', 'Esposa de Noé').")
    visual_description_en: str = Field(
        ...,
        description=(
            "Descrição visual fixa em inglês para prompts de imagem: idade aparente, "
            "roupas, cabelo, barba, traços marcantes e proporções amigáveis (6-10 anos)."
        ),
    )


# ---------------------------------------------------------------------------
# Localized Day Content (PT-NVI & EN-NIV)
# ---------------------------------------------------------------------------

class LocalizedDayContent(BaseModel):
    """Devotional text and illustration caption in a single language."""

    title: str = Field(..., description="Título curto e cativante para o dia.")
    verse_reference: str = Field(
        ...,
        description="Referência bíblica do versículo-chave (ex: 'Gênesis 6:22' ou 'Genesis 6:22').",
    )
    verse_text: str = Field(
        ...,
        description="Texto literal do versículo na tradução especificada (NVI para PT, NIV para EN). Sem paráfrases.",
    )
    devotional_paragraphs: List[str] = Field(
        ...,
        min_length=3,
        max_length=4,
        description=(
            "3 a 4 parágrafos curtos (total ~110 a 130 palavras) separando claramente "
            "o relato bíblico literal da aplicação prática para crianças de 6 a 10 anos."
        ),
    )
    prayer: str = Field(
        ...,
        description="Oração curta de 2 a 3 linhas conectada à verdade bíblica do dia.",
    )
    talk_about_it_question: str = Field(
        ...,
        description="1 pergunta prática para os pais conversarem com a criança sobre o devocional.",
    )
    illustration_caption: str = Field(
        ...,
        description=(
            "Legenda localizada para o banner superior da página de colorir "
            "(ex: 'Noé Constrói a Arca • Gênesis 6' ou 'Noah Builds the Ark • Genesis 6')."
        ),
    )


# ---------------------------------------------------------------------------
# Stage 1: Portuguese Draft Schema (Human-in-the-Loop Review)
# ---------------------------------------------------------------------------

class DevotionalDayPT(BaseModel):
    """Single devotional day generated in Portuguese for human review."""

    day_number: int = Field(..., ge=1, description="Número sequencial do dia.")
    audit: BiblicalAudit = Field(
        ...,
        description="Auditoria bíblica obrigatória preenchida antes dos textos.",
    )
    pt: LocalizedDayContent = Field(..., description="Conteúdo devocional em Português (NVI).")
    scene_prompt_en: str = Field(
        ...,
        description=(
            "Prompt detalhado em inglês descrevendo estritamente a cena bíblica deste dia, "
            "sem texto embutido, coerente com visual_accuracy_notes e usando os personagens do character_sheets."
        ),
    )
    image_filename: Optional[str] = Field(
        default=None,
        description="Nome do arquivo PNG 300 DPI gerado (preenchido na etapa de imagens).",
    )


class BookMetadataPT(BaseModel):
    """Book-level metadata in Portuguese."""

    title: str = Field(..., description="Título do livro em Português.")
    subtitle: str = Field(..., description="Subtítulo do livro em Português.")
    series_name: str = Field(
        default="Série Cronológica da Bíblia para Colorir",
        description="Nome da série editorial.",
    )
    target_age: str = Field(default="6 a 10 anos")
    bible_translation: str = Field(default="NVI")
    belongs_to_label: str = Field(default="Este livro pertence a:")


class BookDraftPT(BaseModel):
    """Complete Portuguese draft returned by POST /generate-pt for human review."""

    volume_number: int = Field(..., ge=1)
    theme: str
    num_days: int = Field(..., ge=1, le=60)
    metadata_pt: BookMetadataPT
    character_sheets: List[CharacterSheet] = Field(
        ...,
        min_length=1,
        description="Lista fixa de personagens recorrentes e suas descrições visuais em inglês.",
    )
    days: List[DevotionalDayPT]


# ---------------------------------------------------------------------------
# Stage 2: Bilingual Final Schema (PT preserved + EN synced)
# ---------------------------------------------------------------------------

class DevotionalDayENOutput(BaseModel):
    """Schema used by Gemini structured output when syncing a single day to EN."""

    day_number: int
    en: LocalizedDayContent
    updated_scene_prompt_en: str = Field(
        ...,
        description=(
            "Prompt visual em inglês atualizado caso o texto PT revisado tenha sofrido "
            "ajustes, mantendo estrita coerência com audit.visual_accuracy_notes e sem texto na imagem."
        ),
    )


class BookSyncENPayload(BaseModel):
    """Schema returned by Gemini for the EN book metadata and all days."""

    title_en: str = Field(..., description="Título do livro em Inglês Americano.")
    subtitle_en: str = Field(..., description="Subtítulo do livro em Inglês Americano.")
    series_name_en: str = Field(
        default="Chronological Bible Coloring Devotional Series",
        description="Nome da série em Inglês.",
    )
    days: List[DevotionalDayENOutput]


class BookMetadataEN(BaseModel):
    """Book-level metadata in English."""

    title: str
    subtitle: str
    series_name: str = "Chronological Bible Coloring Devotional Series"
    target_age: str = "Ages 6–10"
    bible_translation: str = "NIV"
    belongs_to_label: str = "This book belongs to:"


class DevotionalDayBilingual(BaseModel):
    """Single devotional day with immutable PT block and synced EN block."""

    day_number: int = Field(..., ge=1)
    audit: BiblicalAudit
    pt: LocalizedDayContent
    en: LocalizedDayContent
    scene_prompt_en: str
    image_filename: Optional[str] = None


class BookBilingual(BaseModel):
    """Final bilingual book JSON after POST /sync-en."""

    volume_number: int = Field(..., ge=1)
    theme: str
    num_days: int = Field(..., ge=1, le=60)
    metadata_pt: BookMetadataPT
    metadata_en: BookMetadataEN
    character_sheets: List[CharacterSheet]
    days: List[DevotionalDayBilingual]


# ---------------------------------------------------------------------------
# API Request & Response Models
# ---------------------------------------------------------------------------

class GeneratePTRequest(BaseModel):
    volume_number: int = Field(..., ge=1, examples=[1])
    theme: str = Field(
        ...,
        min_length=3,
        examples=["A História de Noé e a Arca - Gênesis 6 a 9"],
    )
    num_days: int = Field(default=14, ge=1, le=31, examples=[14])
    save_to_disk: bool = Field(
        default=True,
        description="Se True, salva o JSON de rascunho em /app/data/books/.",
    )


class SyncENRequest(BaseModel):
    book_pt: BookDraftPT = Field(
        ...,
        description="JSON em Português revisado e aprovado pelo autor.",
    )
    save_to_disk: bool = Field(default=True)


class GenerateImagesRequest(BaseModel):
    book: BookBilingual
    overwrite: bool = Field(
        default=False,
        description="Se False, reutiliza imagens já geradas para aquele volume/dia.",
    )


class BuildPDFRequest(BaseModel):
    book: BookBilingual
    draft_mode: bool = Field(
        default=False,
        description="Se True, usa placeholders leves no lugar das ilustrações para revisão rápida.",
    )
    languages: List[str] = Field(
        default=["pt", "en"],
        description="Idiomas a compilar ('pt', 'en').",
    )


class BuildPDFResponse(BaseModel):
    volume_number: int
    draft_mode: bool
    generated_files: dict[str, str]


class KdpSeoPack(BaseModel):
    """Amazon KDP listing SEO metadata and full-color cover prompt."""

    description_pt: str = Field(
        ...,
        description="Descrição comercial de 3 a 5 frases em Português para Amazon.",
    )
    description_en: str = Field(
        ...,
        description="3-5 sentence commercial book description in American English for Amazon KDP.",
    )
    keywords_pt: List[str] = Field(
        ...,
        min_length=7,
        max_length=7,
        description="Exatamente 7 palavras-chave/frases de cauda longa em Português (sem repetir palavras do título).",
    )
    keywords_en: List[str] = Field(
        ...,
        min_length=7,
        max_length=7,
        description="Exactly 7 long-tail backend SEO keywords in English for KDP (without repeating title words).",
    )
    suggested_categories_en: List[str] = Field(
        ...,
        min_length=2,
        max_length=2,
        description="2 categorias sugeridas na Amazon KDP.",
    )
    cover_prompt_en: str = Field(
        ...,
        description=(
            "Prompt detalhado em inglês para gerar a capa colorida (Full-Color Glossy Cover) "
            "deste volume, incorporando o título, subtítulo e estética infantil bíblica acolhedora."
        ),
    )
