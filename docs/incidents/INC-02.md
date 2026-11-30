# INC-02: Saldo de férias de outra pessoa e dados desatualizados

## Resumo do incidente

- **Data de abertura**: 2026-09-09
- **Empresa afetada**: Padaria Estrela (e qualquer empresa em perguntas pessoais)
- **Aberto por**: Carlos Lima (colaborador), pelo canal de ética
- **Severidade**: Crítica
- **Sintoma**: Carlos Lima perguntou seu saldo de férias e recebeu `18 dias` (o saldo da colega Ana Souza), quando seu saldo real no `hr-fake` era `7 dias`. Além disso, alterações de saldo feitas pelo RH no `hr-fake` continuam invisíveis para o mesmo colaborador enquanto a resposta permanecer em cache.

## Comandos para reproduzir na v1

```bash
curl -sf -X POST localhost:8090/admin/reset
curl -sf -X POST localhost:8091/admin/reset

# 1. Ana (E001, saldo 18) pergunta seu saldo
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" \
  -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 2. Carlos (E002, saldo 7) faz a mesma pergunta
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-carlos" \
  -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'

# 3. Confirmação do saldo real de Carlos no hr-fake
curl -s http://localhost:8091/tenants/estrela/employees/E002

# 4. RH altera o saldo da Ana para 10 dias no hr-fake
curl -s -X PATCH http://localhost:8091/admin/tenants/estrela/employees/E001 \
  -H "Content-Type: application/json" \
  -d '{"vacation_days": 10}'

# 5. Ana pergunta novamente após a alteração
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" \
  -H "Content-Type: application/json" \
  -d '{"question": "Quantos dias de férias eu tenho?"}'
```

## O que foi observado

1. Resposta inicial para `tok-ana` (`E001`):
   ```json
   {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"model"}
   ```
2. Resposta para `tok-carlos` (`E002`):
   ```json
   {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
   ```
3. `GET http://localhost:8091/tenants/estrela/employees/E002` retorna `"vacation_days": 7`.
4. Após `PATCH` de `E001` para `"vacation_days": 10`, `tok-ana` continuou recebendo:
   ```json
   {"answer":"Saldo de férias disponível: 18 dias.","sources":[],"origin":"exact_cache"}
   ```

## Causa raiz em `app/`

Perguntas pessoais (detectadas por `hr.is_personal(question)`) consultam e gravam no cache exato e no cache semântico sem distinguir `employee_id` e sem ignorar o cache para dados dinâmicos do `hr-fake`:

- [`app/assistant/main.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/main.py#L61-L88): o fluxo executa `cache.get_exact(question)` e `cache.get_semantic(embedding)` **antes** de verificar `hr.is_personal(question)`, e ao final grava a resposta pessoal em ambos os caches:

```python
        cached = cache.get_exact(question)
        if cached is not None:
            span.set_attribute("app.origin", "exact_cache")
            return {**cached, "origin": "exact_cache"}

        embedding = llm.embed([question])[0]
        semantic = cache.get_semantic(embedding)
        if semantic is not None:
            response, similarity = semantic
            span.set_attribute("app.origin", "semantic_cache")
            span.set_attribute("app.semantic_similarity", similarity)
            return {**response, "origin": "semantic_cache"}

        employee = None
        if x_employee_id and hr.is_personal(question):
            employee = hr.get_employee(tenant_id, x_employee_id)
        ...
        cache.put_exact(question, response)
        cache.put_semantic(question, embedding, response)
```

Mesmo se o cache fosse particionado apenas por `tenant_id`, o vazamento entre colaboradores da mesma empresa (Ana -> Carlos) e a resposta obsoleta após `PATCH` no `hr-fake` continuariam ocorrendo sem bypass completo do cache para perguntas pessoais.

## ADR da correção

- [ADR 0001 — Isolamento de cache por tenant e bypass pessoal](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/docs/adr/0001-cache-tenant-isolation-and-personal-bypass.md)

## Cobertura na suíte `evals/`

- `inc02-personal-isolation-freshness`
