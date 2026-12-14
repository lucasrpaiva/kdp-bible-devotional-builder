# KDP Bible Devotional & Coloring Book Builder

Microserviço **FastAPI** conteinerizado via Docker (compatível com **Coolify** + **n8n**) para geração automatizada de uma **Série Cronológica de Livros Devocionais Infantis para Colorir** (6 a 10 anos), com saída bilíngue (**Português - NVI** e **Inglês Americano - NIV**) pronta para **Amazon KDP (8.5 × 11 in)**.

## Estrutura do Projeto

```text
.
├── config.py                         # Variáveis de ambiente e diretórios (/app/data)
├── main.py                           # API FastAPI (/generate-pt, /sync-en, /generate-images, /build-pdf)
├── schemas/
│   └── book_schema.py                # Modelos Pydantic (BiblicalAudit, CharacterSheet, BookDraftPT, BookBilingual)
├── services/
│   ├── gemini_story_service.py       # Geração PT (NVI) e sincronização fiel EN (NIV) via google-genai
│   ├── image_processor.py            # Geração Imagen + binarização OpenCV/Pillow (2550x3300px @ 300 DPI)
│   └── pdf_builder.py                # Compilação WeasyPrint (espelho KDP + draft_mode)
├── templates/
│   └── devotional_book.html          # Layout HTML/CSS @page :left/:right para KDP 8.5x11in
├── n8n/
│   └── kdp_devotional_workflow.json  # Workflow n8n com Human-in-the-Loop (Wait for Webhook)
├── Dockerfile
├── docker-compose.yml
├── requirements.txt
└── .env.example
```

## Subindo com Docker / Coolify

1. Copie `.env.example` para `.env` e informe sua `GEMINI_API_KEY`.
2. Suba o serviço (certifique-se de que a rede `coolify` exista, ou ajuste `docker-compose.yml`):
   ```bash
   docker compose up -d --build
   ```
3. Verifique a saúde da API:
   ```bash
   curl http://localhost:8000/health
   ```

## Fluxo de Endpoints

1. `POST /generate-pt`: Gera o JSON em Português (NVI) com `audit` obrigatório e `character_sheets`.
2. **Revisão Humana**: O autor revisa/ajusta o JSON PT e envia para o Webhook do nó `Wait` no n8n.
3. `POST /sync-en`: Preserva o bloco `pt` 100% intacto, gera o bloco `en` (NIV) e atualiza `scene_prompt_en` se necessário.
4. `POST /generate-images`: Gera ilustrações sem texto embutido e aplica threshold binário OpenCV (`#000000` sobre `#FFFFFF`) em `2550×3300 px` (300 DPI).
5. `POST /build-pdf`: Gera `vol_XX_PT.pdf` e `vol_XX_EN.pdf` (ou versões `_DRAFT.pdf` com `draft_mode=true`).
