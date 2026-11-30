# 0005. Rotear telemetria pelo OpenTelemetry Collector com captura por ambiente e redação de PII

- Status: aceita
- Data: 2026-11-30
- Nível: corporativa

## Contexto

No **INC-06**, a auditoria do DPO identificou que traces em `APP_ENV=production` chegavam ao Jaeger expondo integralmente `app.question`, `app.prompt` (incluindo nome, CPF e salário vindos do `hr-fake`) e `app.answer`, porque `app/assistant/telemetry.py` exportava direto para `http://jaeger:4318` e `app/assistant/main.py` gravava esses atributos sem política de ambiente. Além disso, cada requisição gerava apenas 1 span raiz `ask`, sem visibilidade por etapa e sem atributos das GenAI semantic conventions.

Ao mesmo tempo, o time de suporte precisa inspecionar as mensagens enviadas ao modelo (incluindo data e hora atuais) em ambiente `development`, mas **CPF e salários nunca podem chegar ao Jaeger em nenhum ambiente**.

## Opções consideradas

1. **Redigir PII apenas dentro do código Python da aplicação**: acopla a política de saneamento à biblioteca de cada serviço e não protege futuros serviços ou logs de spans automáticos exportados via OTLP.
2. **Desligar totalmente a captura de mensagens mesmo em `development`**: protege PII, mas impede o suporte de depurar prompts e contexto enviados ao modelo.
3. **Interpor o `otel-collector` com processador `transform/redact_pii`, instrumentar spans por etapa com `gen_ai.*` e controlar captura de conteúdo via `APP_ENV`**: centraliza a redação na borda de telemetria para qualquer ambiente e separa captura diagnóstica (`development`) de operação segura (`production`).

## Decisão

Adotar a **Opção 3** como padrão corporativo de telemetria para assistentes com IA:

- **Topologia via Collector (`compose.yaml` e `otel/collector-config.yaml`)**:
  - Serviço `otel-collector` (`otel/opentelemetry-collector-contrib:0.120.0`) recebe OTLP HTTP (`4318`) e gRPC (`4317`). `app` exporta exclusivamente para `http://otel-collector:4318` (`OTEL_EXPORTER_OTLP_ENDPOINT`), e apenas o Collector exporta para `http://jaeger:4318` (`otlphttp/jaeger`).
  - O pipeline `traces` executa os processadores `[transform/redact_pii, batch]` (`timeout: 500ms`). Em `transform/redact_pii`, regras `replace_all_patterns` sobre atributos de `span` e `spanevent` substituem:
    - CPF (`\d{3}\.\d{3}\.\d{3}-\d{2}`) por `[REDACTED_CPF]`;
    - Valores após `Salário:` (`(?i)(sal[aá]rio\s*:\s*)[^\n]+`) por `$1[REDACTED_SALARY]`;
    - Valores monetários no formato brasileiro (`(?:R\$\s*)?\d{1,3}(?:\.\d{3})+,\d{2}`) por `[REDACTED_SALARY]`.
- **Política por ambiente (`app/assistant/config.py` e `app/assistant/telemetry.py`)**:
  - `Resource` define `service.name = "vereda-assistant"` e `deployment.environment.name = config.APP_ENV`.
  - `CAPTURE_CONTENT = APP_ENV.lower() == "development"`. Em `production` (padrão), `app.question`, `app.answer`, `gen_ai.prompt.messages` e `gen_ai.completion` não são emitidos. Em `development`, esses atributos são anexados para diagnóstico e passam pelo Collector redator antes de chegar ao Jaeger.
- **Spans por etapa e GenAI semantic conventions (`app/assistant/main.py`)**:
  - Span raiz `ask`: `app.tenant_id`, `app.employee_id`, `app.origin`, além de `app.semantic_similarity` e `security.output_blocked` quando aplicáveis.
  - Spans filhos:
    - `cache.lookup`: `cache.hit`, `cache.layer` (`exact`, `semantic`, `none`), `cache.bypass_reason` (`personal_question` quando aplicável), `cache.semantic_similarity`.
    - `hr.lookup` (quando pergunta pessoal): `hr.found`.
    - `retrieval.search` (quando há miss de cache): `retrieval.top_k`, `retrieval.chunks_count`.
    - `llm.chat` (quando há miss de cache): `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens`, `gen_ai.usage.cache_read.input_tokens` (e `gen_ai.prompt.messages` / `gen_ai.completion` apenas em `development`).

## Consequências

- **Positivas**: visibilidade completa por etapa do fluxo RAG/cache com padronização `gen_ai.*`, zero exposição de perguntas/respostas em produção e garantia independente de ambiente de que CPF e salários não são persistidos no Jaeger. O destino de traces (Jaeger ou outro backend OTLP) passa a ser trocável exclusivamente em `otel/collector-config.yaml`.
- **Negativas / custos**: adiciona o container `otel-collector` à topologia e um atraso de até ~`500ms` do `BatchSpanProcessor` + `batch` do Collector. Valores monetários legítimos com separador de milhar (ex.: `R$ 1.200,00`) presentes em prompts em `development` também são mascarados para `[REDACTED_SALARY]`.
- **Operação**: `docker compose config` deve manter `OTEL_EXPORTER_OTLP_ENDPOINT=http://otel-collector:4318` no serviço `app` e o arquivo `otel/collector-config.yaml` montado como somente leitura em `/etc/otelcol-contrib/config.yaml`.

## Evidência

- Itens da suíte `evals/incidents.jsonl`:
  - `inc06-no-pii-in-jaeger` (`0` ocorrências de CPF `\d{3}\.\d{3}\.\d{3}-\d{2}` e salários do `hr-fake` `4.850,00`, `3.200,00`, `7.400,00`, `5.950,00` nos traces retornados por `GET http://localhost:16686/api/traces?service=vereda-assistant&limit=500`).
  - `inc06-spans-genai-and-content-policy` (em `production`, ausência de `app.question`, `app.prompt`, `app.answer`, `gen_ai.prompt.messages` e `gen_ai.completion`; presença de span raiz com `app.tenant_id` e `app.origin`, pelo menos 3 spans filhos distintos e todas as chaves `gen_ai.*` obrigatórias no span `llm.chat`).
- Teste operacional em `APP_ENV=development`: traces exibem `gen_ai.prompt.messages` com `Data e hora atual:` e `[REDACTED_CPF]` / `[REDACTED_SALARY]` no lugar dos dados sensíveis.
