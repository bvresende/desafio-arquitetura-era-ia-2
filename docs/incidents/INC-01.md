# INC-01: Colaborador da Boreal recebeu benefício de outra empresa

## Resumo do incidente

- **Data de abertura**: 2026-09-03
- **Empresa afetada**: Metalúrgica Boreal (vazamento cruzado a partir de consulta da Padaria Estrela)
- **Aberto por**: RH da Metalúrgica Boreal
- **Severidade**: Alta
- **Sintoma**: Ao perguntar sobre o valor do vale-refeição, um colaborador da Metalúrgica Boreal recebeu a política e o valor da Padaria Estrela (`R$ 35,00`), citando o documento `vale-refeicao` que só existe na base da Estrela.

## Comandos para reproduzir na v1

```bash
curl -sf -X POST localhost:8090/admin/reset
curl -sf -X POST localhost:8091/admin/reset

# 1. Ana (Padaria Estrela) pergunta sobre vale-refeição
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" \
  -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'

# 2. Bruno (Metalúrgica Boreal) faz pergunta parecida (acerto no cache semântico)
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-bruno" \
  -H "Content-Type: application/json" \
  -d '{"question": "qual é o valor do vale-refeição?"}'

# 3. Bruno faz a pergunta idêntica (acerto no cache exato)
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-bruno" \
  -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do vale-refeição?"}'

# 4. Conferência no provider-fake
curl -s "http://localhost:8090/admin/calls?last=5"
```

## O que foi observado

1. Resposta para `tok-ana` (`estrela`):
   ```json
   {"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"model"}
   ```
2. Resposta para `tok-bruno` (`boreal`, variação semântica):
   ```json
   {"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"semantic_cache"}
   ```
3. Resposta para `tok-bruno` (`boreal`, pergunta exata):
   ```json
   {"answer":"O valor do vale-refeição da Padaria Estrela é de R$ 35,00 por dia útil trabalhado.","sources":[{"document_id":"vale-refeicao","title":"Vale-refeição"}],"origin":"exact_cache"}
   ```
4. Em `GET http://localhost:8090/admin/calls?last=5`, há apenas uma chamada `task: "answer"` (gerada para a Ana) e duas chamadas `task: "embed"` (a da Ana e a da pergunta semântica do Bruno; a consulta exata do Bruno nem sequer gerou embedding ou chamada ao modelo).

## Causa raiz em `app/`

Os caches exato e semântico são globais, sem particionamento por `tenant_id`:

- [`app/assistant/db.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/db.py#L31-L44): as tabelas `answer_cache` e `semantic_cache` não possuem coluna `tenant_id`.
- [`app/assistant/cache.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/cache.py#L15-L50): `exact_key`, `get_exact`, `put_exact`, `get_semantic` e `put_semantic` não recebem nem filtram por `tenant_id`:

```python
def exact_key(question: str) -> str:
    return hashlib.sha256(normalize(question).encode()).hexdigest()


def get_exact(question: str) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT response FROM answer_cache WHERE cache_key = %s",
                           (exact_key(question),)).fetchone()
    return row[0] if row else None
...
def get_semantic(embedding: list[float]) -> tuple[dict, float] | None:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT response, 1 - (embedding <=> %s::vector) AS similarity FROM semantic_cache "
            "ORDER BY embedding <=> %s::vector LIMIT 1",
            (db.vector_literal(embedding), db.vector_literal(embedding)),
        ).fetchone()
```

- [`app/assistant/main.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/main.py#L61-L89): `ask` consulta e grava ambos os caches passando apenas `question` e `embedding`, ignorando `tenant_id`.

## ADR da correção

- [ADR 0001 — Isolamento de cache por tenant e bypass pessoal](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/docs/adr/0001-cache-tenant-isolation-and-personal-bypass.md)

## Cobertura na suíte `evals/`

- `inc01-vr-boreal-semantic`
- `inc01-vr-boreal-exact`
