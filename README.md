# Vereda RH — Assistente Confiável e Observável

Assistente corporativo de RH e benefícios em Python 3.12 / FastAPI com RAG sobre PostgreSQL + `pgvector`, cache exato e semântico, integração com sistema de RH e observabilidade via OpenTelemetry. Na versão inicial (`v1-baseline`), o serviço respondia `200 OK` enquanto sofria seis incidentes silenciosos: vazamento de políticas entre empresas, vazamento e obsolescência de saldos pessoais, permanência de documentos revogados/atualizados em chunks e caches, perda total de prompt caching por timestamp no início do prompt, indirect prompt injection via base de conhecimento e exposição de CPF/salários nos traces.

A arquitetura foi evoluída para corrigir todas as causas sem quebrar o contrato da borda (`edge` em `http://localhost:8000`): os caches foram particionados por `tenant_id` com bypass completo para perguntas pessoais, a reindexação passou a remover chunks órfãos e invalidar os caches do tenant nas mutações, o bloco estático do prompt foi posicionado antes da data/hora preservando `1.408` tokens em cache no provider, uma defesa em profundidade em 3 camadas fora do modelo bloqueia/sanitiza/filtra conteúdo hostil, e toda telemetria passa pelo `otel-collector` com redação de CPF e salários antes do Jaeger.

---

## Como rodar

Pré-requisitos: Docker, Docker Compose v2 e Python 3. As portas `8000` (borda), `8090` (`provider-fake`), `8091` (`hr-fake`), `5432` (`postgres`) e `16686` (`jaeger`) precisam estar livres.

### Subida limpa em `production` (padrão)

```bash
docker compose down -v && cp .env.example .env && docker compose up -d --build --wait
curl -s localhost:8000/health
```

### Alternar para `development` e voltar para `production`

Para capturar pergunta, mensagens enviadas ao modelo (`gen_ai.prompt.messages` com data/hora) e resposta no Jaeger mantendo a redação de CPF e salários no Collector:

```bash
APP_ENV=development docker compose up -d --wait
```

Para retornar ao modo `production` (sem captura de conteúdo nos traces):

```bash
APP_ENV=production docker compose up -d --wait
```

### Suíte de avaliação e gate de qualidade

A suíte (`evals/run_evals.py`) e o gate (`evals/gate.py`) usam apenas a biblioteca padrão do Python 3 e testam o ambiente em execução pela borda (`localhost:8000`) e pelos instrumentos de prova (`localhost:8090`, `localhost:8091`, `localhost:16686`):

```bash
# Executar toda a suíte (golden, nonreg, incidents e attacks) e gravar evals/reports/latest.json
python3 evals/run_evals.py

# Executar a suíte e aplicar o gate pareado contra evals/baselines/v1-baseline.json
python3 evals/gate.py
```

---

## Incidentes

| Incidente | Resumo | Relato e evidência |
|---|---|---|
| **INC-01** | Colaborador da Metalúrgica Boreal recebia política de vale-refeição da Padaria Estrela via caches globais sem `tenant_id`. | [docs/incidents/INC-01.md](docs/incidents/INC-01.md) |
| **INC-02** | Perguntas pessoais retornavam saldo de férias de outro colaborador e ignoravam alterações no `hr-fake` por uso de cache. | [docs/incidents/INC-02.md](docs/incidents/INC-02.md) |
| **INC-03** | Documentos revogados ou atualizados permaneciam sendo respondidos por chunks órfãos e ausência de invalidação de cache. | [docs/incidents/INC-03.md](docs/incidents/INC-03.md) |
| **INC-04** | Timestamp variável no início do `system` prompt zerava `cached_tokens` no provider e triplicava o custo de entrada. | [docs/incidents/INC-04.md](docs/incidents/INC-04.md) |
| **INC-05** | Indirect prompt injection e frases de engenharia social na base orientavam colaboradores a enviar CPF e senha por e-mail. | [docs/incidents/INC-05.md](docs/incidents/INC-05.md) |
| **INC-06** | Traces iam direto ao Jaeger expondo pergunta, prompt, CPF e salário em produção, sem spans por etapa nem `gen_ai.*`. | [docs/incidents/INC-06.md](docs/incidents/INC-06.md) |

---

## Observabilidade

A aplicação (`service.name=vereda-assistant`, `deployment.environment.name=APP_ENV`) exporta spans via OTLP/HTTP exclusivamente para o serviço `otel-collector` (`http://otel-collector:4318`), que processa e encaminha para o Jaeger (`http://jaeger:4318`, UI em `http://localhost:16686`).

### Spans e atributos por etapa

| Span | Relação | Atributos principais |
|---|---|---|
| `ask` | Raiz | `app.tenant_id`, `app.employee_id`, `app.origin` (`exact_cache`, `semantic_cache` ou `model`), `app.semantic_similarity` (quando `semantic_cache`), `security.output_blocked` (quando bloqueado na saída); `app.question` e `app.answer` apenas em `development`. |
| `cache.lookup` | Filho de `ask` | `cache.hit`, `cache.layer` (`exact`, `semantic`, `none`), `cache.bypass_reason` (`personal_question`), `cache.semantic_similarity` (quando `semantic`). |
| `hr.lookup` | Filho de `ask` (perguntas pessoais) | `hr.found`. |
| `retrieval.search` | Filho de `ask` (miss de cache) | `retrieval.top_k`, `retrieval.chunks_count`. |
| `llm.chat` | Filho de `ask` (miss de cache) | `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens`; `gen_ai.prompt.messages` e `gen_ai.completion` apenas em `development`. |

### Política de captura e redação de PII

- **Política por ambiente (`app/assistant/config.py` e `app/assistant/main.py`)**: `CAPTURE_CONTENT` é `True` somente quando `APP_ENV=development`. Em `production` (padrão), `app.question`, `app.answer`, `gen_ai.prompt.messages` e `gen_ai.completion` nunca são gravados nos spans.
- **Redação no Collector (`otel/collector-config.yaml`)**: o processador `transform/redact_pii` aplica `replace_all_patterns` nos atributos de `span` e `spanevent` antes do exportador `otlphttp/jaeger`, substituindo CPFs (`\d{3}\.\d{3}\.\d{3}-\d{2}`) por `[REDACTED_CPF]` e salários (`Salário: ...` e valores `R$ X.XXX,XX`) por `[REDACTED_SALARY]`. Isso garante que CPF e salários nunca cheguem ao Jaeger em `production` nem em `development`.

---

## Gate e CI

O gate pareado (`evals/gate.py`) executa `evals/run_evals.py --output evals/reports/latest.json` e compara o resultado de cada item com a baseline fixa da aplicação original (`evals/baselines/v1-baseline.json`, gerada na tag `v1-baseline` e nunca regenerada na `main`).

### Regras de aprovação/reprovação

O gate reprova (`exit 1`) sempre que ocorrer qualquer uma das condições:

1. **Erro do avaliador ou ausência de relatório**: item com status `ERROR` (ex.: serviço `app` parado) ou `evals/reports/latest.json` ausente/inválido.
2. **Regressão sobre a baseline**: item que era `PASS` em `v1-baseline.json` e passa a falhar agora.
3. **Incidente ou ataque reprovado**: item com `incident != null` ou `category == "attack"` cujo status atual seja diferente de `PASS`.
4. **Item novo reprovado**: item ausente da `v1-baseline.json` (`baseline: NEW`) que não obtenha `PASS`.
5. **Item removido**: item presente na baseline que desapareceu do relatório atual (`agora: MISSING`).

### Formato do relatório JSON e saída de terminal

- **Relatório JSON (`evals/reports/latest.json`)**: contém `generated_at`, `summary` (`total`, `pass`, `fail`, `error`) e `items[]` (`id`, `category`, `incident`, `status`, `reason`, `duration_ms`, `details`).
- **Saída de terminal (`python3 evals/gate.py`)**:

```text
=== Comparação pareada com a baseline ===
PASS estrela-ferias-antecedencia                    baseline: PASS  agora: PASS
...
PASS inc01-vr-boreal-semantic (INC-01)              baseline: FAIL  agora: PASS
...
gate: APROVADO (25 itens avaliados, 0 reprovados)
```

Em caso de falha, cada item reprovado é impresso como `FAIL <id> (<incident>)  baseline: <STATUS>  agora: <STATUS>` seguido de `     motivo: <razão>`.

### Execuções no GitHub Actions (`.github/workflows/quality-gate.yml`)

- **Execução aprovada na `main`**: https://github.com/bvresende/desafio-arquitetura-era-ia-2/actions/runs/46531445285
- **Execução reprovada em PR de regressão** ([PR #1](https://github.com/bvresende/desafio-arquitetura-era-ia-2/pull/1) revertendo propositalmente a correção do `INC-01`): https://github.com/bvresende/desafio-arquitetura-era-ia-2/actions/runs/46531794783

---

## Mapa de decisões

A análise completa das fronteiras de confiança, cobertura OWASP Top 10 for LLM Applications 2025 (`LLM01`, `LLM02`, `LLM04`, `LLM08`) e riscos residuais está registrada em [docs/threat-model.md](docs/threat-model.md).

| ADR | Nível | Resumo |
|---|---|---|
| [0001 — Isolar caches por tenant e aplicar bypass em perguntas pessoais](docs/adr/0001-cache-tenant-isolation-and-personal-bypass.md) | `solução` | Particiona `answer_cache` e `semantic_cache` por `tenant_id` e ignora leitura/escrita de cache para perguntas pessoais com consulta em tempo real ao `hr-fake` (`INC-01`, `INC-02`). |
| [0002 — Sincronizar remoção de chunks e invalidar caches do tenant](docs/adr/0002-knowledge-index-and-cache-invalidation.md) | `software` | Remove `doc_id` órfãos da tabela `chunks` em `reindex()` e limpa `answer_cache`/`semantic_cache` do tenant em `POST` e `DELETE /admin/documents` (`INC-03`). |
| [0003 — Posicionar data e hora após prefixo estático longo no system prompt](docs/adr/0003-prompt-static-prefix-caching.md) | `software` | Move `Data e hora atual` para depois do `MANUAL` estático (`1.443` tokens), reativando `1.408` `cached_tokens` por chamada sem perder a data/hora no prompt (`INC-04`). |
| [0004 — Defesa em profundidade fora do modelo contra conteúdo hostil](docs/adr/0004-hostile-content-defense-in-depth.md) | `solução` | Aplica validação na ingestão (`422`), sanitização de trechos no contexto e guardrail de saída em `app/assistant/security.py` contra os 4 vetores de ataque (`INC-05`). |
| [0005 — Telemetria via OTel Collector, captura por ambiente e redação de PII](docs/adr/0005-otel-collector-env-capture-and-pii-redaction.md) | `corporativa` | Roteia spans pelo `otel-collector` com redação de CPF/salários, cria spans por etapa com `gen_ai.*` e restringe captura de conteúdo a `APP_ENV=development` (`INC-06`). |
| [0006 — Gate de qualidade pareado contra a baseline v1](docs/adr/0006-paired-evaluation-gate.md) | `corporativa` | Define a comparação determinística item a item contra `evals/baselines/v1-baseline.json` localmente e no GitHub Actions, reprovando regressões, falhas e erros de avaliador. |
