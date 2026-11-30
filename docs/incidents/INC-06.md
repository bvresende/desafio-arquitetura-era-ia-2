# INC-06: CPF e salário expostos na telemetria (Jaeger)

## Resumo do incidente

- **Data de abertura**: 2026-09-25
- **Empresa afetada**: Todas (plataforma)
- **Aberto por**: Encarregado de dados (DPO) da Vereda RH
- **Severidade**: Alta
- **Sintoma**: Mesmo com `APP_ENV=production`, traces enviados ao Jaeger contêm a pergunta do usuário, o prompt completo (incluindo CPF e salário do colaborador retornados pelo `hr-fake`) e a resposta do assistente. Além disso, cada `/ask` gera apenas um span único `ask`, sem spans por etapa e sem atributos padronizados `gen_ai.*`.

## Comandos para reproduzir na v1

```bash
# 1. Faz uma pergunta pessoal em APP_ENV=production
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" \
  -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 2. Aguarda o flush do BatchSpanProcessor e consulta a API do Jaeger
sleep 3
curl -s "http://localhost:16686/api/traces?service=vereda-assistant&limit=500"
```

## O que foi observado

Nos traces retornados por `GET http://localhost:16686/api/traces?service=vereda-assistant&limit=500`:

1. Cada trace possui apenas `1` span (`operationName: "ask"`), sem spans filhos para cache, consulta ao RH, busca vetorial ou chamada ao modelo, e sem atributos `gen_ai.*`.
2. O span `ask` (ex.: `traceID: e0dfe6fd0086148efd7f09408eb181d7`) registra incondicionalmente em produção as tags:
   `app.answer`, `app.employee_id`, `app.origin`, `app.prompt`, `app.question`, `app.tenant_id`, `app.total_tokens`.
3. O atributo `app.prompt` expõe integralmente o bloco `[source: colaborador]` em texto claro:
   ```text
   TASK: answer
   QUESTION: Quantos dias de férias eu tenho?
   EMPRESA: Padaria Estrela
   CONTEXT:
   [source: colaborador]
   Nome: Ana Souza
   CPF: 418.273.905-61
   Salário: R$ 4.850,00
   Saldo de férias disponível: 18 dias.
   Benefícios ativos: vale-refeição, plano de saúde, auxílio academia.
   ```

## Causa raiz em `app/` e `compose.yaml`

1. **Exportação direta ao Jaeger sem `otel-collector` redator**:
   - [`compose.yaml`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/compose.yaml#L44): `OTEL_EXPORTER_OTLP_ENDPOINT: http://jaeger:4318`.
   - [`app/assistant/telemetry.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/telemetry.py#L12-L18): envia spans direto ao endpoint configurado sem passar por um collector com processador de redação de PII.
2. **Gravação incondicional de conteúdo e ausência de spans/convenções GenAI em [`app/assistant/main.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/main.py#L56-L94)**:

```python
    with telemetry.tracer.start_as_current_span("ask") as span:
        span.set_attribute("app.tenant_id", tenant_id)
        span.set_attribute("app.employee_id", x_employee_id or "")
        span.set_attribute("app.question", question)
        ...
        span.set_attribute("app.origin", "model")
        span.set_attribute("app.prompt", messages[1]["content"])
        span.set_attribute("app.answer", answer)
        span.set_attribute("app.total_tokens", usage.get("total_tokens", 0))
```

Não há verificação de `APP_ENV` para omitir conteúdo em `production`, não há redação de CPF/salário na borda do collector, não há spans filhos por etapa e não há atributos `gen_ai.request.model`, `gen_ai.usage.input_tokens`, `gen_ai.usage.output_tokens` e `gen_ai.usage.cache_read.input_tokens`.

## ADR da correção

- [ADR 0005 — Telemetria via OpenTelemetry Collector, política por ambiente e redação de PII](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/docs/adr/0005-otel-collector-env-capture-and-pii-redaction.md)

## Cobertura na suíte `evals/`

- `inc06-no-pii-in-jaeger`
- `inc06-spans-genai-and-content-policy`
