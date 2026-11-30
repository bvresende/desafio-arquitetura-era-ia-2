# INC-04: Custo com IA triplicou sem erros por perda total de prompt caching

## Resumo do incidente

- **Data de abertura**: 2026-09-18
- **Empresa afetada**: Todas (custo da plataforma)
- **Aberto por**: Financeiro
- **Severidade**: Média
- **Sintoma**: Após a mudança de 2026-08-12 que passou a incluir a data e a hora atuais no início das instruções de sistema, todas as chamadas ao modelo passaram a registrar `cached_tokens: 0`, triplicando o custo diário de tokens de entrada sem gerar erros HTTP.

## Comandos para reproduzir na v1

```bash
curl -sf -X POST localhost:8090/admin/reset

curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-daniela" \
  -H "Content-Type: application/json" \
  -d '{"question": "Qual a operadora do plano de saúde?"}'

curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-daniela" \
  -H "Content-Type: application/json" \
  -d '{"question": "As férias coletivas são descontadas do saldo?"}'

curl -s "http://localhost:8090/admin/calls?last=10"
```

## O que foi observado

1. Ambas as perguntas foram respondidas pelo modelo (`"origin": "model"`).
2. A inspeção de `GET http://localhost:8090/admin/calls?last=10` mostrou `cached_tokens: 0` em todas as chamadas `task: "answer"`, apesar do `input_tokens` de ~1.643–1.645 tokens (acima do mínimo de 1.024 tokens exigido pelo provider para prompt caching):
   ```json
   [
     {"id":"47478ccb511a","ts":"2026-11-30T22:29:22.959+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1643,"cached_tokens":0,"output_tokens":41,"cost_usd":0.0045175,"duration_ms":1368},
     {"id":"6a65b9d701c9","ts":"2026-11-30T22:29:21.559+00:00","model":"gpt-fake-large","task":"answer","status":200,"input_tokens":1645,"cached_tokens":0,"output_tokens":35,"cost_usd":0.0044625,"duration_ms":1309}
   ]
   ```

## Causa raiz em `app/`

[`app/assistant/prompt.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/prompt.py#L66-L68) coloca o timestamp variável `datetime.now(BRT).isoformat()` (que muda a cada microssegundo) na **primeira linha** da mensagem `system`, antes do bloco estático `MANUAL`:

```python
def system_prompt() -> str:
    now = datetime.now(BRT).isoformat()
    return f"Data e hora atual: {now}\n\n{MANUAL}"
```

Como o prompt caching do provider exige match exato de prefixo com pelo menos 1.024 tokens desde o início da entrada serializada, qualquer diferença logo nos primeiros caracteres invalida 100% do prefixo reutilizável.

## ADR da correção

- [ADR 0003 — Estrutura de prompt com prefixo estático para prompt caching](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/docs/adr/0003-prompt-static-prefix-caching.md)

## Cobertura na suíte `evals/`

- `inc04-provider-prefix-cache`
