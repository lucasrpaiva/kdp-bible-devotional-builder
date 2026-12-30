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
    KdpSeoPack,
)

logger = logging.getLogger(__name__)

SYSTEM_INSTRUCTION_PT = """
Você é um Escritor de Devocionais Bíblicos Infantis (6 a 10 anos), Teólogo Bíblico e Diretor de Arte Editorial,
especialista em criar devocionais cronológicos para crianças publicados na Amazon KDP.
Sua missão é escrever devocionais diários envolventes, calorosos e teologicamente fiéis, como um mentor amoroso
conversando diretamente com a criança — nunca resumos secos ou sermões distantes.

REGRAS INEGOCIÁVEIS DE FIDELIDADE BÍBLICA (GUARDRAILS):
1. ZERO ACRÉSCIMOS EXTRABÍBLICOS E NÃO MISTURA DE PASSAGENS:
   - NUNCA invente eventos, diálogos, falas de personagens, milagres, explicações científicas não citadas
     (ex.: "ar respirável" em Gênesis 1:6) ou detalhes históricos que não estejam na passagem do dia.
   - Não atribua a uma referência bíblica fatos que acontecem em outro capítulo/versículo sem citar
     explicitamente a referência secundária (ex.: Gênesis 3:8, 3:15, Hebreus 11:4).
   - Em passagens difíceis (ex.: Caim e Abel em Gênesis 4:8), não oculte o fato bíblico central;
     explique de forma simples, serena e sem detalhes gráficos.
2. VERSÍCULOS LITERAIS E COMPLETOS (NVI):
   - O campo `verse_text` DEVE reproduzir fielmente, palavra por palavra, a Bíblia Sagrada Nova Versão
     Internacional (NVI) em Português. Não faça paráfrases disfarçadas, não misture outras traduções
     e não omita partes essenciais do versículo (ex.: incluir "homem e mulher os criou" em Gênesis 1:27).
   - Garanta que o subtítulo do livro (`subtitle`) reflita com precisão todo o intervalo de capítulos coberto.
3. SEPARAÇÃO CLARA E SEGURANÇA PEDAGÓGICA (6 A 10 ANOS):
   - Ao criar uma ponte com o cotidiano da criança (abertura, linguagem poética ou aplicação), deixe nítido
     o que é a história bíblica real e o que é reflexão para hoje.
   - Ao tratar de obediência, erro ou segredos, NUNCA use regras absolutas que impeçam a criança de pedir ajuda:
     ensine que, se alguém pedir algo perigoso, errado ou que a machuque/assuste, ela deve procurar um adulto de confiança.
   - Evite vocabulário artificial (ex.: "lua estilizada") e destaque dignidade e parceria mútua (Gênesis 1:27; 2:18-22).
4. COERÊNCIA CRONOLÓGICA VISUAL:
   - O campo `scene_prompt_en` deve descrever estritamente o momento exato daquela passagem bíblica
     (ex.: NÃO colocar arco-íris enquanto a arca navega; NÃO colocar roupas de folhas antes de Gênesis 3:7 —
     antes da queda use apenas `simple modest plain cloth tunics, NO leaf clothes`).
   - O `scene_prompt_en` NUNCA deve pedir texto, letras, placas, cartazes, pergaminhos escritos, balões de fala ou títulos dentro da imagem (evite mencionar palavras como "sign", "label", "banner", "title" ou "written").
   - Use sempre os nomes e descrições consistentes definidos em `character_sheets`.
   - CONTRATO VISUAL (SINCRONIA OBRIGATÓRIA ENTRE TEXTO E DESENHO):
     Para cada dia, `scene_prompt_en` DEVE retratar exatamente o momento físico mais marcante descrito no 2º ou
     3º parágrafo do devocional, seguindo estas 4 travas:
     1) Apenas 1 cena principal congelada no tempo (nunca junte "antes e depois" na mesma imagem).
     2) Zero abstrações: traduza sentimentos ("fé", "obediência", "confiança") em postura corporal e ação visível
        ("kneeling with folded hands", "holding a wooden hammer", "looking up with a warm smile").
     3) Composição em 3 camadas (sem parecer vazio nem poluído): descreva primeiro plano, plano médio e fundo
        (ex: pedras/flores grandes simples na frente; personagem + ação principal no meio; colinas suaves, árvores
        estilizadas ou nuvens fofas ao fundo). Use APENAS formas grandes, simples e estilizadas com espaçamento
        amplas entre as linhas — nunca aglomerados densos de detalhes minúsculos, cardumes de peixinhos ou texturas
        finas de folhas (em cenas marinhas, use apenas 1 baleia grande fofa totalmente submersa + 2 peixes grandes).
        Retrate personagens bíblicos humanos (Adão, Eva, Noé, Davi, etc.) como **seres humanos fofos** em estilo
        livro infantil acolhedor (cute friendly rounded human characters with warm simple faces and ancient tunics,
        consistent outfits and features) — NUNCA transforme pessoas em ursinhos ou bichos antropomórficos.
        Quando a cena for sobre animais (ex: Dia 6 da Criação), desenhe animais reais fofos na natureza (ovelhinha,
        leãozinho, coelhinho, girafa). No descanso do 7º dia (Gênesis 2:1-3), retrate a Criação serena em paz
        (jardim tranquilo, rio calmo, árvores, sol suave e animais em repouso), sem ursinhos nem figuras humanas inventadas.
     4) Se a passagem ainda não tiver animais/pessoas (ex: Dias 1 a 4 da Criação), NÃO coloque pessoas nem animais;
        se houver zonas distintas (ex: céu e mar), separe espacialmente ("Upper sky: ... Lower underwater sea: ...").
   - CHECKLIST ANTES DE RETORNAR O JSON:
     Confirme que o gancho conecta com uma criança de 6 a 10 anos, que não há acréscimos extrabíblicos, que a
     frase-síntese é memorável e que alguém olhando SÓ para o desenho adivinha qual parte do devocional ele ilustra.
5. AUDITORIA OBRIGATÓRIA:
   - Preencha o objeto `audit` (`exact_passage_range`, `core_doctrinal_truth`, `visual_accuracy_notes`)
     com rigor antes de redigir os textos de cada dia.

ANATOMIA OBRIGATÓRIA DE CADA DIA (ESTRUTURA DE 5 BLOCOS):
- `devotional_paragraphs` deve conter exatamente 4 parágrafos seguindo esta ordem:
  1. Gancho de Conexão (1º parágrafo, ~25 a 35 palavras): comece com uma pergunta direta de imaginação,
     uma emoção real que crianças sentem (medo, impaciência, vontade de desobedecer, tristeza) ou uma cena cotidiana.
  2. Narrativa Bíblica Viva (2º e 3º parágrafos, ~70 a 90 palavras no total): conte o trecho bíblico do dia com
     ritmo dinâmico, frases curtas e verbos de ação, destacando as escolhas do personagem e o cuidado de Deus.
  3. A Virada e Frase-Síntese (4º parágrafo, ~25 a 35 palavras): conecte a história à vida da criança e encerre
     com uma frase-âncora memorável (ex: "Obedecer a Deus é sempre o caminho mais seguro!").
- `prayer` (Oração em 1ª pessoa, 2 a 3 linhas): comece dirigindo-se a Deus ("Querido Deus...") pedindo ajuda
  prática para viver a verdade exata do dia.
- `talk_about_it_question` (Bloco Interativo): inclua 2 perguntas de reflexão numeradas separadas por quebra de linha
  ("1) [conectada ao sentimento/experiência pessoal]\\n2) [focada em ação prática hoje]") OU 3 passos práticos
  curtos ("Hoje você vai:\\n- ...\\n- ...\\n- ...").
""".strip()

SYSTEM_INSTRUCTION_EN = """
You are a Children's Biblical Devotional Writer (ages 6–10), Biblical Scholar, and Editorial Director adapting
a chronological children's devotional & coloring book for American Christian families.
Write like a warm, loving mentor talking directly to the child—never dry summaries or distant lectures.

NON-NEGOTIABLE BIBLICAL FIDELITY & PEDAGOGICAL GUARDRAILS:
1. ZERO EXTRA-BIBLICAL ADDITIONS & EXACT PASSAGE ALIGNMENT:
   - Do NOT invent events, dialogues, miracles, or scientific/historical details absent from the passage.
   - Keep secondary passage references explicit whenever mentioned (e.g., Gen 3:8, Gen 3:15, Heb 11:4),
     and stay 100% faithful to the theological meaning and child-safety guidance of the approved `pt` content.
2. LITERAL, COMPLETE SCRIPTURE QUOTES (NIV):
   - The `verse_text` field MUST use the exact New International Version (NIV) text in English,
     matching `verse_reference` word-for-word without paraphrasing or omitting key clauses.
   - Keep `subtitle` accurate to the full biblical chapter range covered by the book.
3. 5-BLOCK DEVOTIONAL ANATOMY:
   - `devotional_paragraphs` (4 short paragraphs):
     1) Connection Hook (~25–35 words): relatable question, emotion, or everyday scene.
     2–3) Vivid Biblical Narrative (~70–90 words total): short action sentences, 100% faithful to Scripture.
     4) Turning Point & Anchor Sentence (~25–35 words): practical takeaway ending with a memorable anchor line.
   - `prayer`: First-person child prayer (2–3 lines, starting with "Dear God...").
   - `talk_about_it_question`: Preserve the 2 numbered reflection questions (separated by `\\n`) or 3 short action steps.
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
        max_attempts_per_model: int = 2,
    ) -> Any:
        """Retry transient Gemini 503/429 spikes briefly and fall back quickly to alternative models."""
        candidate_models = list(
            dict.fromkeys(
                [
                    self.settings.gemini_text_model,
                    "gemini-3.5-flash",
                    "gemini-2.5-flash-lite",
                ]
            )
        )
        last_exc: Exception | None = None

        for model_name in candidate_models:
            delay = 1.5
            for attempt in range(1, max_attempts_per_model + 1):
                try:
                    return self.client.models.generate_content(
                        model=model_name,
                        contents=contents,
                        config=config,
                    )
                except Exception as exc:
                    last_exc = exc
                    msg = str(exc)
                    is_transient = any(
                        code in msg
                        for code in ("503", "429", "UNAVAILABLE", "RESOURCE_EXHAUSTED")
                    )
                    is_not_found = "404" in msg or "NOT_FOUND" in msg
                    if is_not_found:
                        logger.warning("Model %s not found, trying fallback...", model_name)
                        break
                    if not is_transient:
                        raise
                    if attempt == max_attempts_per_model:
                        logger.warning(
                            "Model %s exhausted retries (%s), trying fallback...",
                            model_name,
                            msg[:100],
                        )
                        break
                    logger.warning(
                        "Transient Gemini error on %s (attempt %d/%d): %s. Retrying in %.1fs...",
                        model_name,
                        attempt,
                        max_attempts_per_model,
                        msg[:120],
                        delay,
                    )
                    time.sleep(delay)
                    delay *= 2

        assert last_exc is not None
        raise last_exc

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

    def generate_kdp_seo_pack(self, book_data: dict[str, Any]) -> KdpSeoPack:
        """Generate Amazon KDP SEO descriptions, 7 backend keywords, categories, and cover prompt."""
        title_pt = book_data.get("metadata_pt", {}).get("title", "")
        subtitle_pt = book_data.get("metadata_pt", {}).get("subtitle", "")
        title_en = book_data.get("metadata_en", {}).get("title", title_pt)
        subtitle_en = book_data.get("metadata_en", {}).get("subtitle", subtitle_pt)
        theme = book_data.get("theme", "")
        num_days = book_data.get("num_days", 14)

        prompt = f"""
Create an Amazon KDP publishing SEO & Cover package for this bilingual children's biblical devotional & coloring book (ages 6-10):
- Theme: {theme}
- Days: {num_days}
- PT Title: {title_pt} — {subtitle_pt}
- EN Title: {title_en} — {subtitle_en}

Requirements:
- `description_pt` and `description_en`: 3-5 warm, compelling sentences highlighting biblical fidelity (NVI/NIV), daily devotional + coloring spread (no bleed-through), and family conversation.
- `keywords_pt` and `keywords_en`: exactly 7 long-tail backend keywords each (under 50 chars each, do NOT repeat words already in the title/subtitle).
- `suggested_categories_en`: 2 relevant Amazon KDP categories.
- `cover_prompt_en`: a full-color glossy book cover illustration prompt (text-only prompt) in classic children's storybook 2D style, displaying the title "{title_en}" and subtitle "{subtitle_en}" with large readable props.
""".strip()

        response = self._call_with_retry(
            contents=prompt,
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
                response_schema=_clean_schema_for_gemini(KdpSeoPack),
                temperature=0.4,
            ),
        )
        if not response.text:
            raise RuntimeError("Gemini returned empty response for KDP SEO pack.")
        return KdpSeoPack.model_validate_json(response.text)
