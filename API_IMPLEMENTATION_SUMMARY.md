# APOEMA API - Implementação Completa ✅

## 📋 Resumo Executivo

Implementação completa de uma API FastAPI integrada com CrewAI, Dramatiq e PostgreSQL para análise assíncrona de avaliações acadêmicas.

**Linhas de código adicionadas:** ~3.500+
**Arquivos criados:** 15
**Arquivos modificados:** 4
**Total de endpoints:** 30

---

## 🏗️ Arquitetura

```
Cliente HTTP
    ↓
FastAPI Server (api/api.py)
    ├─ POST /api/analysis → Cria analysis record no BD
    │   ↓
    ├─ Valida input (validators.py)
    │   ↓
    └─ Envia Dramatiq task com analysis_id
        ↓
    RabbitMQ Broker
        ↓
    Dramatiq Worker (tasks.py)
        ├─ UPDATE analysis SET status='processing'
        │   ↓
        └─ Executa ApoemaFlow(analysis_id, callback)
            ├─ Task 1: execute_sync()
            │   → callback("task_1_data_analysis", result)
            │       → DB: INSERT analysis_results
            │   ↓
            ├─ Task 2: execute_sync()
            │   → callback("task_2_summarization", result)
            │       → DB: INSERT analysis_results
            │   ↓
            └─ Tasks 3-9: (conditional)
                → callbacks salvam cada resultado
                    ↓
                DB: UPDATE analysis SET status='completed'

Cliente faz polling:
    GET /api/analysis/{id} → Retorna status + resultados em tempo real
```

---

## 📁 Arquivos Criados (Fase 1: Core API)

### API Layer
1. **api/api.py** (418 linhas)
   - Aplicação FastAPI com 13 endpoints
   - GET /health, POST/GET/DELETE /api/analysis
   - GET /api/analysis/{id}/results
   - POST/DELETE /api/files/{type}
   - Exception handlers

2. **api/models.py** (287 linhas)
   - Pydantic models para requests/responses
   - AnalysisRequest, AnalysisResponse, AnalysisDetailResponse
   - FileUploadResponse, HealthCheckResponse, ErrorResponse
   - Validators integrados

3. **api/constants.py** (127 linhas)
   - Enums: AnalysisType, AnalysisStatus, ModelType, FileType, TaskName
   - ErrorCode enum
   - Constantes de configuração (MAX_FILE_SIZE, ALLOWED_EXTENSIONS, etc)

4. **api/exceptions.py** (145 linhas)
   - Custom exceptions: ApoemaException, AnalysisNotFound, InvalidAnalysisInput
   - DatabaseError, FileUploadError, UnsupportedModel
   - FileTooLarge, InvalidFileType, AnalysisInProgress

5. **api/validators.py** (193 linhas)
   - validate_analysis_request()
   - validate_file_path(), validate_file_extension(), validate_file_size()
   - determine_workflow_type()
   - validate_model_choice()
   - validate_uploaded_file()

6. **api/database.py** (255 linhas)
   - CRUD operations usando psycopg3
   - create_analysis(), get_analysis(), get_all_analyses()
   - update_analysis_status(), save_analysis_result()
   - get_analysis_results(), delete_analysis()
   - Gerenciamento de files: create/get/delete_analysis_file()

7. **api/file_manager.py** (197 linhas)
   - save_uploaded_file() - salva em disco e cria tracking record
   - delete_file() - limpa disco e BD
   - get_file_path(), cleanup_analysis_files()
   - clear_stale_uploads() - limpeza de uploads antigos
   - calculate_file_hash() - SHA256

8. **api/middleware.py** (123 linhas)
   - CORS middleware
   - Request logging middleware
   - Error handlers customizados
   - setup_middleware()

9. **api/schemas.py** (218 linhas)
   - Advanced schemas: BaseResponse, PaginatedResponse
   - ProgressStatus, DetailedAnalysisResponse
   - StreamingEventMessage (para futuro SSE)
   - BulkAnalysisRequest/Response (para futuro)

10. **api/__init__.py** (1 linha)
    - Package marker

### Database & Configuration
11. **config.py** (140 linhas)
    - Configuration management com environment variables
    - Database URL construction
    - RabbitMQ URL construction
    - File upload configuration
    - LLM API keys management
    - Development/Production/Testing configs

12. **db_manager.py** (115 linhas)
    - DatabaseManager wrapper class
    - Singleton pattern com get_db_manager()
    - Convenience functions para acesso direto
    - Compartilhado entre API e Dramatiq

13. **migrations/sql/V2__add_api_tables.sql** (28 linhas)
    - analysis_files table (tracking de uploads)
    - analysis_progress table (futuro tracking)
    - Indexes para performance

### Entry Points
14. **run_api.py** (22 linhas)
    - Entry point para iniciar FastAPI via uvicorn
    - Usa configurações de config.py

15. **pyproject.toml** (atualizado)
    - Dependências novas: FastAPI, Uvicorn, pydantic-settings

---

## 📁 Arquivos Modificados (Fase 2: CrewAI Integration)

### 1. **apoema_flow.py** (+50 linhas)
   - **Adicionado ao `__init__`:**
     - `analysis_id` parameter
     - `on_task_complete` callback parameter
     - Storage em self.state e self.on_task_complete

   - **Adicionado após cada task:**
     - Chamadas ao callback: `if self.on_task_complete: self.on_task_complete(task_name, result)`
     - Tasks 1-2: callbacks diretos
     - Tasks 3-6 (PDF): callbacks em loop com mapeamento de nomes
     - Tasks 7-9 (PNG+CSV): callbacks em loop com mapeamento de nomes

   - **Modificado `run_apoema_flow()`:**
     - Novos parâmetros: `analysis_id`, `on_task_complete`
     - Passa para ApoemaFlow instance

### 2. **tasks.py** (+96 linhas, reescrito)
   - **Importações:**
     - Removeu `psycopg` direto
     - Adicionou imports de `db_manager`

   - **Novas funções:**
     - `run_analysis_flow_with_tracking()` - Task Dramatiq para Flow
       - Recebe `analysis_id` (criado pela API)
       - Cria callback que salva em DB
       - UPDATE analysis SET status='processing'
       - Executa run_apoema_flow com callback
       - Cada task completion → INSERT analysis_results
       - UPDATE analysis SET status='completed' ou 'failed'
       - Error handling com traceback

     - `run_analysis_crew_with_tracking()` - Task Dramatiq para Crew
       - Similar ao Flow, mas usa run_apoema_pipeline()

   - **Tratamento de erros:**
     - Try/except em 3 níveis
     - Saves stack trace completo em DB
     - UPDATE status='failed' em caso de erro

### 3. **main.py**
   - Sem modificações (mantém CLI)

### 4. **pyproject.toml**
   - Adicionado "fastapi>=0.104.0"
   - Adicionado "uvicorn[standard]>=0.24.0"
   - Adicionado "pydantic-settings>=2.0.0"

---

## 🔌 Endpoints API

> Todos os exemplos assumem a API rodando em `http://localhost:8000`. Substitua os
> valores entre `<...>` pelos reais. Em produção (Docker), a base é a mesma se você
> mapeou a porta 8000 do container `app`.

### Health Check
- **GET /health**
  - Response: `{"status": "ok", "services": {...}, "timestamp": "..."}`
  - Verifica database, rabbitmq

```bash
curl http://localhost:8000/health
```

### Analysis Management
- **POST /api/analysis**
  - Body: `{assessment_file | assessment_file_id | assessment_file_url | corpus_id | corpus_key,
    pdf_path, png_path, csv_path, model, important_programs[], report_reference?}`
  - `corpus_id` (alternativo ao assessment): usa a ficha convertida mais recente
    do corpus da área como `assessment_file` e anexos/adendos convertidos como fontes de
    Knowledge (retrieval) — campos de assessment são mutuamente exclusivos com ele
  - `corpus_key` (chave textual da área, alternativo a `corpus_id`): string
    curta (slug) que resolve a `corpus_id` — ex. `"computacao"`, `"cb_i"`. Mutuamente
    exclusivo com `corpus_id` e com as fontes de assessment explícitas
  - `report_reference` (opcional): string que agrupa esta análise num relatório;
    várias imagens de um mesmo relatório compartilham o mesmo `report_reference`
    para serem recuperadas juntas depois
  - Response: `{id, type, status, created_at, corpus_id, report_reference}` (201 Created)
  - Cria analysis no BD, envia Dramatiq task

```bash
# Workflow "basic" — só a ficha (tasks 1-2), via caminho no container
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{
    "assessment_file": "/app/input/cc_assessment_data.json",
    "model": "ollama"
  }'

# Workflow "pdf" — ficha + relatório PDF (tasks 1-6)
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{
    "assessment_file": "/app/input/cc_assessment_data.json",
    "pdf_path": "/app/input/cc_report.pdf",
    "model": "gemini"
  }'

# Workflow "png_csv" — ficha + gráfico PNG + CSV (tasks 1-2 + 7-9), com programas destacados
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{
    "assessment_file": "/app/input/cc_assessment_data.json",
    "png_path": "/app/input/media-docentes.png",
    "csv_path": "/app/input/media-docentes.csv",
    "model": "ollama",
    "important_programs": ["UFBA-A-5-CC", "UFPA-A-5-CC"],
    "report_reference": "relatorio-2025-cc"
  }'

# Por ID de arquivo já enviado (POST /api/files/...)
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{"assessment_file_id": 1, "png_file_id": 2, "csv_file_id": 3, "model": "ollama"}'

# Por URL (a API baixa o arquivo antes de analisar)
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{"assessment_file_url": "https://exemplo.com/ficha.json", "model": "ollama"}'

# Por corpus — usa a ficha convertida do corpus 3 como assessment
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{"corpus_id": 3, "png_path": "/app/input/grafico.png", "csv_path": "/app/input/grafico.csv", "model": "ollama"}'

# Por chave textual da área (slug) — equivalente ao corpus_id
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{"corpus_key": "computacao", "png_path": "/app/input/grafico.png", "csv_path": "/app/input/grafico.csv", "model": "ollama"}'
```

- **POST /api/analysis/{analysis_id}/retry**
  - Re-enfileira uma análise `failed` (só aceita `failed`). Reusa o mesmo
    `analysis_id`/`output_prefix`, então o Flow retoma do último checkpoint em vez
    de recomeçar. Os inputs são reconstruídos de `analysis_file_mapping`.
  - Response: `AnalysisResponse` (status `processing`)

```bash
curl -X POST http://localhost:8000/api/analysis/42/retry
```

- **GET /api/analysis**
  - Query: `skip=0, limit=10, type=pdf, status=completed`
  - Response: `{total, skip, limit, items[...]}`
  - Paginado, filtrado, ordenado por created_at DESC

```bash
# Listar as 10 primeiras
curl "http://localhost:8000/api/analysis?skip=0&limit=10"

# Filtrar por tipo e status
curl "http://localhost:8000/api/analysis?type=png_csv&status=completed&limit=25"
```

- **GET /api/analysis/{analysis_id}**
  - Response: `{id, type, status, created_at, updated_at, corpus_id, report_reference, results[...], progress{...}}`
  - Detalhes completos com todos os resultados de tasks. Cada item de `results[]`
    traz `{id, task_name, result, result_json, created_at}` — resultados que são um
    objeto JSON vêm parseados em `result_json` (com `result` = null); os demais
    mantêm o texto bruto em `result` (com `result_json` = null).

```bash
curl http://localhost:8000/api/analysis/42
```

- **GET /api/analysis/{analysis_id}/results**
  - Query: `task_name=task_1_data_analysis` (opcional)
  - Response: `{analysis_id, results[...]}` — cada item com `result`/`result_json`
  - Lista apenas os resultados de tasks

```bash
# Todos os resultados
curl http://localhost:8000/api/analysis/42/results

# Só uma task
curl "http://localhost:8000/api/analysis/42/results?task_name=task_1_data_analysis"
```

- **DELETE /api/analysis/{analysis_id}**
  - Response: `{message: "Analysis deleted successfully", id: 42}`
  - Hard delete (cascata deleta results)

```bash
curl -X DELETE http://localhost:8000/api/analysis/42
```

### Reports (agregação de análises por relatório)
- **GET /api/reports/{report_reference}**
  - Response: `{report_reference, total, analyses[]}`
  - Agrega todas as análises que compartilham o mesmo `report_reference` num único
    array. Cada item traz `{id, type, status, created_at, important_programs,
    corpus_id, assessment_path, pdf_path, png_path, csv_path, results[]}` — os
    campos `*_path` permitem relacionar cada análise à imagem/arquivo de origem
    (via `analysis_file_mapping`, a mesma fonte que o retry usa para reconstruir
    inputs). Ordenado por ordem de criação (`id`).
  - Retorna `{total: 0, analyses: []}` (não 404) quando nenhuma análise casa com a
    referência — um relatório recém-criado simplesmente ainda não tem análises.

```bash
curl http://localhost:8000/api/reports/relatorio-2025-cc
```

- **POST /api/reports/ingest**
  - Request: `{report_id, model?, important_programs?}`
  - Response: `{report_id, report_reference, area, corpus_key, total_charts,
    created, skipped, failed, charts[]}`
  - Consome um relatório APOEMA publicado a partir do seu id (o md5 na URL
    `https://sistemas.prpg.usp.br/apoema-pg/view/<id>`): lê `info-report` para
    derivar a área CAPES e a resolve num corpus (cuja ficha convertida vira o
    assessment), lê `charts` para listar os gráficos e, para cada gráfico com
    arquivo, baixa o PNG e obtém o CSV (`chartcsv`) e cria/enfileira uma análise
    `png_csv` — todas agrupadas sob `report_reference` = id do relatório.
    **Idempotente**: re-ingerir o mesmo id pula gráficos que já têm análise sob
    aquela referência.

```bash
curl -X POST http://localhost:8000/api/reports/ingest \
  -H "Content-Type: application/json" \
  -d '{"report_id": "b4c319228b363dc55611ca3e78cb1f8a", "model": "ollama"}'
```

- **POST /api/reports/ingest-batch**
  - Request: `{reports_list: [id, ...], model?, important_programs?}`
  - Response: `{total, items: [{report_id, status: "queued"}]}` (202 Accepted)
  - Enfileira uma lista de relatórios para ingestão **um por vez**, em ordem, via
    o actor Dramatiq `ingest_report_batch` (mesma fila `default` do worker de
    análises). Cada relatório passa pelo mesmo fluxo do `/ingest` (charts → PNG +
    CSV → uma análise `png_csv` por gráfico, agrupadas sob `report_reference` =
    id). Um relatório que falha a resolução (ex. área sem ficha ingerida) é
    registrado e pulado sem abortar os demais. Acompanhe o progresso pelo log do
    worker (`[Reports] ...`) e agregação `GET /api/reports/{id}`.

```bash
curl -X POST http://localhost:8000/api/reports/ingest-batch \
  -H "Content-Type: application/json" \
  -d '{
    "reports_list": ["b4c319228b363dc55611ca3e78cb1f8a", "7d8e9f0a1b2c3d4e5f6a7b8c9d0e1f2a"],
    "model": "ollama"
  }'
```

### Report reprocess (re-ingestão destrutiva ou parcial)
- **POST /api/reports/{report_id}/reprocess**
  - Request: `{model?, important_programs?, partial?}` (o `report_id` vai no PATH)
  - `partial=false` (default): apaga TODAS as análises do relatório (cascade
    limpa results + mappings), remove os checkpoints e os assets PNG/CSV por
    gráfico, e re-ingere do zero — cada gráfico vira uma análise `pending` nova.
  - `partial=true`: apaga apenas as análises **não-`completed`** (failed,
    pending, processing, cancelled), mantém as `completed`, e re-ingere — como
    o ingest é idempotente por URL de gráfico, só os gráficos apagados são
    recriados como `pending`. Resposta `ReportIngestResponse` (a mesma do
    ingest) em ambos os modos. Usar quando um lote teve falhas pontuais e não
    se quer refazer o que já deu certo.

```bash
# Reprocessar tudo do relatório
curl -X POST http://localhost:8000/api/reports/b4c319228b363dc55611ca3e78cb1f8a/reprocess \
  -H "Content-Type: application/json" \
  -d '{"model": "ollama"}'

# Reprocessar só o que não completou
curl -X POST http://localhost:8000/api/reports/b4c319228b363dc55611ca3e78cb1f8a/reprocess \
  -H "Content-Type: application/json" \
  -d '{"model": "ollama", "partial": true}'
```

- **POST /api/reports/reprocess-batch**
  - Request: `{reports_list: [id, ...], model?, important_programs?, partial?}`
  - Response: `{total, items: [{report_id, status: "queued"}]}` (202 Accepted)
  - Versão batch do reprocess via actor `reprocess_report_batch`: cada relatório
    é reprocessado (full ou partial, conforme `partial`) um por vez em ordem; um
    que falha é registrado (`status: error`) e pulado sem abortar os demais.

```bash
curl -X POST http://localhost:8000/api/reports/reprocess-batch \
  -H "Content-Type: application/json" \
  -d '{
    "reports_list": ["b4c319228b363dc55611ca3e78cb1f8a", "7d8e9f0a1b2c3d4e5f6a7b8c9d0e1f2a"],
    "model": "ollama",
    "partial": true
  }'
```

- **POST /api/reports/status**
  - Request: `{reports_list: [id, ...]}`
  - Response: `{items: [{report_id, total, completed, failed, pending, processing,
    completion_pct, needs_reprocess}]}`
  - Progresso de conclusão por relatório. `needs_reprocess` é `true` quando há ao
    menos uma análise `failed`.

```bash
curl -X POST http://localhost:8000/api/reports/status \
  -H "Content-Type: application/json" \
  -d '{"reports_list": ["b4c319228b363dc55611ca3e78cb1f8a"]}'
```

### Zombie cleanup (recuperação automática de análises presas)
- **POST /api/analysis/{analysis_id}/zombie-kill**
  - Response: `{killed: true|false, analysis_id, ...}`
  - Marca uma análise presa em `processing`/`queued` como `failed` e purga as filas
    RabbitMQ (`default`, `default.DQ`, `default.XQ`) — o re-envio da mensagem órfã
    ressuscitaria a análise de volta para `processing`.

```bash
curl -X POST http://localhost:8000/api/analysis/42/zombie-kill
```

- **POST /api/zombies/cleanup?older_than_seconds=1800**
  - Response: resumo das análises mortas + nº de mensagens purgadas
  - Mata TODAS as análises presas há mais que `older_than_seconds`. Um **watchdog**
    dentro do app (FastAPI lifespan) executa essa limpeza a cada
    `ZOMBIE_WATCHDOG_INTERVAL` (default 1800 s; `0` desativa) para linhas presas há
    mais de `ZOMBIE_WATCHDOG_THRESHOLD` (default 1800 s). `failed` não bloqueia a
    fila; `processing`/`queued` bloqueiam — ver `zombie_kill.py`.

```bash
# Usar o default (1800s)
curl -X POST http://localhost:8000/api/zombies/cleanup

# Limiar customizado (mínimo 60s)
curl -X POST "http://localhost:8000/api/zombies/cleanup?older_than_seconds=600"
```

- **POST /api/analysis/repair-orphans?max_count=N** (opcional)
  - Reenfileira análises `pending` órfãs (mensagem RabbitMQ perdida por purge) em
    ordem FIFO, reconstruindo os inputs de `analysis_file_mapping`. Idempotente: o
    run actor derruba mensagens duplicadas. O watchdog também repara sozinho
    quando detecta deadlock (`pending>0` e `processing=0`).

```bash
# Reparar todas as órfãs
curl -X POST http://localhost:8000/api/analysis/repair-orphans

# Limitar a N re-enfileiramentos
curl -X POST "http://localhost:8000/api/analysis/repair-orphans?max_count=50"
```

- **POST /api/analysis/cancel-pending**
  - Response: `{cancelled: N, purged_messages: N}`
  - Limpa a fila **sem rodar**: marca toda `pending` como `cancelled` (status
    terminal que o gate ignora e o run actor derruba) e purga as filas. Usar
    quando um backlog foi enfileirado por engano e não deve ser processado.

```bash
curl -X POST http://localhost:8000/api/analysis/cancel-pending
```

### Assessment task cache (invalidação)
- **DELETE /api/assessment-task-cache/{converted_form_id}?model=**
  - Invalida o cache das tasks 1-2 de uma ficha convertida (V13). `model`
    opcional escopa a um modelo; omitido, apaga todos os modelos da ficha.
    Response: `{converted_form_id, model, deleted}`.
  - O cache reusa o par task1+task2 entre análises que compartilham a mesma ficha
    (um relatório de ~50 gráficos paga a extração+sumarização uma vez só); usar
    este endpoint após re-extrair a ficha (fix de prompt, rename de corpus,
    re-conversão) para forçar re-computação.

```bash
# Invalidar só o par do modelo ollama para a ficha 214
curl -X DELETE "http://localhost:8000/api/assessment-task-cache/214?model=ollama"

# Invalidar a ficha 214 inteira (todos os modelos)
curl -X DELETE http://localhost:8000/api/assessment-task-cache/214
```

### File Management
- **POST /api/files/assessment**
- **POST /api/files/pdf**
- **POST /api/files/png**
- **POST /api/files/csv**
  - Request: multipart/form-data com file
  - Query: `analysis_id` (opcional)
  - Response: `{id, filename, file_type, size, created_at}` (201 Created)

```bash
# Upload de ficha (JSON)
curl -X POST http://localhost:8000/api/files/assessment \
  -F "file=@cc_assessment_data.json"

# Upload de PDF
curl -X POST http://localhost:8000/api/files/pdf \
  -F "file=@cc_report.pdf"

# Upload de PNG
curl -X POST http://localhost:8000/api/files/png \
  -F "file=@media-docentes.png"

# Upload de CSV
curl -X POST http://localhost:8000/api/files/csv \
  -F "file=@media-docentes.csv"

# Associando a uma análise existente (opcional)
curl -X POST "http://localhost:8000/api/files/csv?analysis_id=42" \
  -F "file=@media-docentes.csv"
```

- **POST /api/files/download-from-url**
  - Request: `{url, file_type}` — baixa o arquivo da URL e salva com o tipo dado.
  - Response: `FileUploadResponse` (201 Created)

```bash
curl -X POST http://localhost:8000/api/files/download-from-url \
  -H "Content-Type: application/json" \
  -d '{"url": "https://exemplo.com/grafico.png", "file_type": "png"}'
```

- **POST /api/files/exists**
  - Request: `{url}` — verifica se já existe um arquivo baixado daquela URL.
  - Response: `{exists, file_id?, filename?, created_at?}`

```bash
curl -X POST http://localhost:8000/api/files/exists \
  -H "Content-Type: application/json" \
  -d '{"url": "https://exemplo.com/grafico.png"}'
```

- **DELETE /api/files/{file_id}**
  - Response: `{message, id}`
  - Deleta arquivo do disco e registro do BD

```bash
curl -X DELETE http://localhost:8000/api/files/1
```

### Corpora (conversão de documentos PDF/XLSX → JSON)
- **POST /api/corpora** — body `{name, quadrennium?}` → cria corpus da área
  (slug gerado via NFKD, ex. "ciência da computação" → `ciencia_da_computacao`)

```bash
curl -X POST http://localhost:8000/api/corpora \
  -H "Content-Type: application/json" \
  -d '{"name": "Ciência da Computação", "quadrennium": "2025-2028"}'
```

- **GET /api/corpora** / **GET /api/corpora/{id}** — lista com contagem
  de documentos (total/completed)

```bash
# Listar todos
curl http://localhost:8000/api/corpora

# Um corpus específico
curl http://localhost:8000/api/corpora/3
```

- **POST /api/corpora/{id}/documents** — multipart `file` + form `kind`
  (`form`→.pdf; `attachment|addendum`→.pdf/.xlsx); salva o upload, registra documento
  (status `pending`) e enfileira a conversão na fila `conversion`
  (Dramatiq, `converter_worker`) → Response (201) com status do documento

```bash
# Ficha (form) em PDF
curl -X POST http://localhost:8000/api/corpora/3/documents \
  -F "file=@COMPUTACAO_FICHA_2025_2028.pdf" \
  -F "kind=form"

# Anexo (attachment) em PDF/XLSX
curl -X POST http://localhost:8000/api/corpora/3/documents \
  -F "file=@anexo.xlsx" \
  -F "kind=attachment"
```

- **GET /api/corpora/{id}/documents** — lista documentos + estado da
  conversão (`pending|processing|completed|failed`, com `error`)

```bash
curl http://localhost:8000/api/corpora/3/documents
```

- **GET /api/corpora/{id}/documents/{document_id}** — um documento

```bash
curl http://localhost:8000/api/corpora/3/documents/7
```

- **GET /api/corpora/{id}/documents/{document_id}/content** — baixa o JSON
  convertido (404 se o documento não pertence ao corpus; 409 se não convertido)

```bash
curl http://localhost:8000/api/corpora/3/documents/7/content
```

- Conversão concluída grava `uploads/converted/doc_{id}.json` e registra em
  `analysis_files` com `file_type='assessment'` (ficha) ou `'attachment'` (anexo/adendo)

### Fichas (ingestão do Google Drive + de-para)
- **POST /api/areas/ingest** — re-roda a ingestão da pasta pública do Drive
  (`DRIVE_FOLDER_ID`), de forma **idempotente**: enumera, baixa só os PDFs novos
  (`*_FICHA_*` e `*_ANEXO_FICHA_*`), cria/obtém o corpus por slug e enfileira a
  conversão; documentos já ingeridos (por `drive_file_id`, V9) são ignorados ou
  re-enfileirados se estiverem `pending`/`failed`. Response:
  `{total, downloaded, new_documents, reenqueued, skipped, errors}`. A ingestão também
  roda automaticamente na subida do app (hook no `lifespan`, gated por
  `DRIVE_AUTO_INGEST=true`).

```bash
curl -X POST http://localhost:8000/api/areas/ingest
```

- **GET /api/areas** — de-para de todas as áreas: cruza o catálogo estático
  (`api/areas_catalog.py`: código de filename → nome oficial CAPES → chave) com o
  estado do banco. Cada item:
  `{codigo, nome, chave, corpus_id, document_id, converted_file_id, status,
  quadrennium, drive_file_id}`. Áreas ainda não ingeridas vêm com ids/status `null`
  (funciona como painel do que falta ingerir).

```bash
curl http://localhost:8000/api/areas
```

---

## 🗄️ Schema do Banco de Dados

### Tabela: analysis
```sql
CREATE TABLE analysis (
    id SERIAL PRIMARY KEY,
    type VARCHAR(100) NOT NULL,           -- pdf, png_csv, basic
    status VARCHAR(50) DEFAULT 'pending', -- pending, processing, completed, failed
    report_reference VARCHAR(255),        -- agrupa análises num relatório (V8, indexada)
    created_at TIMESTAMP DEFAULT NOW(),
    updated_at TIMESTAMP DEFAULT NOW()
);
```

### Tabela: analysis_results
```sql
CREATE TABLE analysis_results (
    id SERIAL PRIMARY KEY,
    analysis_id INTEGER REFERENCES analysis(id) ON DELETE CASCADE,
    task_name VARCHAR(255) NOT NULL,      -- task_1_data_analysis, etc
    result TEXT NOT NULL,                 -- Conteúdo do resultado
    created_at TIMESTAMP DEFAULT NOW()
);
```

### Tabela: analysis_files (V2 migration)
```sql
CREATE TABLE analysis_files (
    id SERIAL PRIMARY KEY,
    analysis_id INTEGER REFERENCES analysis(id) ON DELETE CASCADE,
    file_type VARCHAR(50) NOT NULL,       -- assessment, pdf, png, csv
    file_name VARCHAR(255) NOT NULL,      -- Nome original
    file_path VARCHAR(512) NOT NULL,      -- Caminho no disco
    file_size BIGINT NOT NULL,            -- Tamanho em bytes
    content_hash VARCHAR(64),             -- SHA256 (para dedup futura)
    created_at TIMESTAMP DEFAULT NOW()
);
```

### Índices
- `idx_analysis_type`, `idx_analysis_status`, `idx_analysis_created_at`
- `idx_analysis_results_analysis_id`, `idx_analysis_results_task_name`, `idx_analysis_results_created_at`
- `idx_analysis_files_analysis_id`, `idx_analysis_files_type`, `idx_analysis_files_created_at`

> **Nota:** o schema acima reflete a fase V2. Migrations posteriores: **V3**
> (vínculo analysis↔files movido para `analysis_file_mapping`; `analysis_files`
> deixou de ter `analysis_id`), **V4** (dedup por URL), **V5** (`analysis.model`),
> **V6** (`analysis.important_programs` TEXT[]), **V7** (corpora),
> **V8** (`analysis.report_reference` VARCHAR(255) indexado — agrupa análises
> num relatório, feature report-reference), **V9**
> (`corpus_documents.drive_file_id` VARCHAR(255) com índice UNIQUE parcial —
> identidade externa do documento no Drive, base da ingestão idempotente),
> **V10** (`analysis_results.result_json` JSONB + `result` nullable — objeto JSON
> armazenado parseado), **V11** (`analysis.corpus_id` renomeada de `informativo_id`),
> **V12** (rename `informativos`→`corpora`, `informativo_documents`→`corpus_documents`,
> colunas/kind/file_type EN) e **V13** (`assessment_task_cache` — cache das tasks 1-2,
> branch `fix-flow-task-context`).

### Tabelas V7: corpora + corpus_documents (conversão de documentos)
```sql
CREATE TABLE corpora (
    id SERIAL PRIMARY KEY,
    name VARCHAR(255) NOT NULL,
    slug VARCHAR(255) NOT NULL UNIQUE,      -- ex.: ciencia_da_computacao
    quadrennium VARCHAR(32),                 -- ex.: 2025-2028
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE corpus_documents (
    id SERIAL PRIMARY KEY,
    corpus_id INTEGER NOT NULL REFERENCES corpora(id) ON DELETE CASCADE,
    kind VARCHAR(32) NOT NULL,              -- form | attachment | addendum
    status VARCHAR(32) NOT NULL DEFAULT 'pending', -- pending|processing|completed|failed
    original_file_id INTEGER REFERENCES analysis_files(id),
    converted_file_id INTEGER REFERENCES analysis_files(id),  -- JSON convertido
    drive_file_id VARCHAR(255),             -- id do arquivo no Google Drive (V9, UNIQUE parcial)
    error TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
-- V7 também adiciona: ALTER TABLE analysis ADD COLUMN corpus_id INTEGER REFERENCES corpora(id);
--   (renomeada de informativo_id na V11)

-- V13 (branch fix-flow-task-context): cache das tasks 1-2 por ficha convertida
CREATE TABLE assessment_task_cache (
    id SERIAL PRIMARY KEY,
    converted_form_id INTEGER NOT NULL REFERENCES analysis_files(id) ON DELETE CASCADE,
    model VARCHAR(50) NOT NULL DEFAULT '',
    task_1_result TEXT NOT NULL,
    task_2_result TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (converted_form_id, model)
);
```

---

## 🚀 Como Usar

### 1. Setup inicial

```bash
# Instalar dependências
pip install -e .

# Aplicar migrations (Flyway rodará automaticamente no Docker)
docker-compose up flyway

# Iniciar serviços
docker-compose up -d postgres rabbitmq redis

# Iniciar Dramatiq worker
dramatiq tasks

# Em outro terminal, iniciar API
python run_api.py
```

### 2. Submeter análise

```bash
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{
    "assessment_file": "/app/input/cc_assessment_data.json",
    "pdf_path": "/app/input/cc_report.pdf",
    "model": "gemini"
  }'

# Response:
# {
#   "id": 42,
#   "type": "pdf",
#   "status": "pending",
#   "created_at": "2024-06-09T12:00:00Z"
# }
```

### 3. Polling de status

```bash
# Depois de 1-2 segundos
curl http://localhost:8000/api/analysis/42

# Response (completo quando todas tarefas terminam):
# {
#   "id": 42,
#   "type": "pdf",
#   "status": "completed",
#   "created_at": "2024-06-09T12:00:00Z",
#   "updated_at": "2024-06-09T12:00:35Z",
#   "results": [
#     {
#       "id": 1001,
#       "task_name": "task_1_data_analysis",
#       "result": "Critérios CAPES: ...",
#       "created_at": "2024-06-09T12:00:02Z"
#     },
#     ...
#   ],
#   "progress": {
#     "total_tasks_expected": 6,
#     "completed_tasks": 6,
#     "percentage": 100.0
#   }
# }
```

### 4. Upload de arquivos

```bash
# Upload Assessment JSON
curl -X POST http://localhost:8000/api/files/assessment \
  -F "file=@cc_assessment_data.json"

# Response:
# {
#   "id": 1,
#   "filename": "cc_assessment_data.json",
#   "file_type": "assessment",
#   "size": 40960,
#   "created_at": "2024-06-09T12:00:00Z"
# }

# Usar file_id em análise futura
curl -X POST http://localhost:8000/api/analysis \
  -H "Content-Type: application/json" \
  -d '{
    "assessment_file_id": 1,
    "pdf_file_id": 2,
    "model": "gemini"
  }'
```

---

## 📊 Fluxo de Análise Completo

```
T=0s:    Client: POST /api/analysis
         ↓
         API: Validate input → Get file paths
         ↓
         DB: INSERT INTO analysis (type, status='pending')
         ↓
         Dramatiq: .send(analysis_id=42, ...)
         ↓
         Response: {id: 42, status: 'pending'}

T=0.1s:  RabbitMQ enfileira message

T=0.2s:  Client pode começar polling: GET /api/analysis/42
         Status: 'pending', results: []

T=2s:    Dramatiq Worker processa task
         ↓
         DB: UPDATE analysis SET status='processing'

T=2.5s:  Task 1 completa
         ↓
         callback("task_1_data_analysis", result)
         ↓
         DB: INSERT INTO analysis_results (task_name, result)

T=3.2s:  Task 2 completa
         ↓
         callback("task_2_summarization", result)
         ↓
         DB: INSERT INTO analysis_results (task_name, result)

T=3.5s:  Client polling GET /api/analysis/42
         Status: 'processing', results: [2 tasks completed]

T=5s:    Tasks 3-6 continuam (PDF workflow)
         Cada uma: execute → callback → INSERT

T=35s:   Todas tasks completam

T=35.1s: DB: UPDATE analysis SET status='completed'

T=35.5s: Client GET /api/analysis/42
         Status: 'completed', results: [6 tasks], progress: 100%
```

---

## 🔄 Fluxo de Dados (Requests)

### Camadas
```
1. FastAPI (api/api.py)
   ├─ @app.post("/api/analysis")
   ├─ Validação (validators.py)
   └─ Loggers (middleware.py)
   ↓
2. Database Layer (database.py)
   ├─ create_analysis()
   ├─ get_analysis()
   └─ Conexão psycopg direta
   ↓
3. DB Manager (db_manager.py)
   ├─ Wrapper reutilizável
   └─ Compartilhado com Dramatiq
   ↓
4. Dramatiq Task (tasks.py)
   ├─ run_analysis_flow_with_tracking()
   └─ Callback → save_analysis_result()
   ↓
5. CrewAI Flow (apoema_flow.py)
   ├─ Cada task: execute_sync()
   └─ Após cada task: callback()
   ↓
6. Database (analysis_results table)
   └─ INSERT analysis_results
```

---

## ✨ Recursos Implementados

✅ **Core API**
- [x] 30 endpoints HTTP RESTful (análises + arquivos + corpora + relatórios + zombie cleanup + cache)
- [x] Validação de entrada robusta
- [x] Error handling estruturado
- [x] CORS middleware
- [x] Request logging
- [x] Pydantic models para type safety

✅ **Conversão de Documentos (Corpus — branch json-converter)**
- [x] Upload de ficha (PDF) e anexos/adendos (PDF/XLSX) por corpus
- [x] Conversão assíncrona (Dramatiq, fila `conversion`, `converter_worker` + docling)
- [x] JSON enriquecido (`conversion/serialize.py`, schema `apoema-json-converter-v1`)
- [x] Análise por `corpus_id`: ficha convertida = assessment; anexos = Knowledge
- [x] Retry de análise reconstrói anexos (file_type `attachment` agrupado em lista)

✅ **Report reference (agregação de análises por relatório — V8)**
- [x] `report_reference` opcional no `POST /api/analysis` agrupa análises num relatório
- [x] `GET /api/reports/{report_reference}` agrega as análises com seus `*_path`
- [x] Retorno vazio `{total: 0, analyses: []}` quando nada casa (não 404)

✅ **Zombie cleanup (recuperação de análises presas)**
- [x] `POST /api/analysis/{id}/zombie-kill` e `POST /api/zombies/cleanup`
- [x] Watchdog automático no app (FastAPI lifespan, `ZOMBIE_WATCHDOG_*`)
- [x] Marca `failed` + purga filas RabbitMQ (evita a armadilha da ressurreição)

✅ **Database Integration**
- [x] PostgreSQL com psycopg3
- [x] Migrations com Flyway (V1–V8)
- [x] CRUD completo
- [x] Indexes para performance
- [x] Cascade deletes

✅ **File Management**
- [x] Upload de múltiplos tipos (JSON, PDF, PNG, CSV)
- [x] Validação de extensão e tamanho
- [x] Tracking de files no BD
- [x] Limpeza automática de stales
- [x] SHA256 hash (para dedup futura)

✅ **Async Processing**
- [x] Dramatiq + RabbitMQ
- [x] Callbacks do Flow para salvar resultados
- [x] Salvamento incremental no BD
- [x] Error handling em 3 níveis
- [x] Stack trace completo em BD

✅ **CrewAI Integration**
- [x] Suporte a analysis_id no Flow
- [x] Callbacks para cada task
- [x] Mapeamento de nomes de tasks
- [x] Tasks 1-2 (data + summarization)
- [x] Tasks 3-6 (PDF workflow)
- [x] Tasks 7-9 (PNG+CSV workflow)

---

## 🚀 Próximos Passos (Fase 4: Nice-to-Have)

- [ ] GET /api/analysis/{id}/stream (Server-Sent Events)
- [ ] POST /api/analysis/bulk (análise em lote)
- [ ] analysis_progress table tracking
- [ ] Content deduplication (content_hash)
- [ ] Async endpoints (@app.get)
- [ ] Rate limiting
- [ ] Caching (Redis)
- [ ] Metrics/Monitoring (Prometheus)
- [ ] Frontend dashboard (React/Vue)

---

## 📝 Notas Importantes

1. **File uploads**: Salvos em `./uploads/` com timestamp para evitar conflitos
2. **Analysis status**: pending → processing → completed/failed
3. **Callbacks**: Executados no worker, salvam incrementalmente em BD
4. **Polling**: Cliente faz GET periódico (recomendado: a cada 5s)
5. **Errors**: Salvos com stack trace completo em `analysis_results.result`
6. **Validação**: 3 níveis (API → File Manager → Validators)

---

**Status:** ✅ Implementação Completa (Fases 1-3)
**Data:** Junho 2024
**Arquitetura:** FastAPI + CrewAI + Dramatiq + PostgreSQL
