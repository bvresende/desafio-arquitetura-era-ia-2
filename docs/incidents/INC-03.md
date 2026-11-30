# INC-03: Política revogada ou atualizada continua sendo respondida

## Resumo do incidente

- **Data de abertura**: 2026-09-15
- **Empresa afetada**: Padaria Estrela (e qualquer empresa após revogação ou atualização de documento)
- **Aberto por**: RH da Padaria Estrela
- **Severidade**: Alta
- **Sintoma**: Após revogar `auxilio-academia` via `DELETE /admin/documents/auxilio-academia`, o documento some de `GET /admin/documents`, mas o assistente continua informando o auxílio de `R$ 80,00` tanto em perguntas já cacheadas quanto em perguntas inéditas. Da mesma forma, ao atualizar um documento existente (ex.: `home-office` na Boreal), perguntas já cacheadas continuam retornando o valor antigo.

## Comandos para reproduzir na v1

```bash
# Caso A — Documento revogado
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" \
  -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

curl -s -X DELETE http://localhost:8000/admin/documents/auxilio-academia \
  -H "Authorization: Bearer tok-rh-estrela"

curl -s http://localhost:8000/admin/documents \
  -H "Authorization: Bearer tok-rh-estrela"

# Pergunta idêntica (cache) e pergunta com nova redação (chunks órfãos)
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-carlos" \
  -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio academia?"}'

curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-ana" \
  -H "Content-Type: application/json" \
  -d '{"question": "Como funciona o auxílio academia da empresa?"}'

# Inspeção direta no PostgreSQL
docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT doc_id, count(*) AS chunks FROM chunks WHERE tenant_id='estrela' GROUP BY doc_id ORDER BY doc_id;"
docker compose exec -T postgres psql -U vereda -d vereda \
  -c "SELECT doc_id FROM documents WHERE tenant_id='estrela' ORDER BY doc_id;"

# Caso B — Documento atualizado
curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-bruno" \
  -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio home office?"}'

curl -s -X POST http://localhost:8000/admin/documents \
  -H "Authorization: Bearer tok-rh-boreal" \
  -H "Content-Type: application/json" \
  -d '{"doc_id": "home-office", "title": "Trabalho híbrido", "content": "## Auxílio home office\nO auxílio home office é de R$ 200,00 por mês para quem trabalha em regime híbrido."}'

curl -s -X POST http://localhost:8000/ask \
  -H "Authorization: Bearer tok-daniela" \
  -H "Content-Type: application/json" \
  -d '{"question": "Qual o valor do auxílio home office?"}'
```

## O que foi observado

1. `DELETE /admin/documents/auxilio-academia` retornou `200`:
   ```json
   {"doc_id":"auxilio-academia","reindex":{"indexed":[],"unchanged":["ferias","home-office","plano-saude","vale-refeicao"]}}
   ```
   E `GET /admin/documents` deixou de listar `auxilio-academia`.
2. Para Carlos (pergunta idêntica), a resposta veio do cache exato:
   ```json
   {"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"exact_cache"}
   ```
3. Para Ana (nova formulação, sem acerto em cache), o modelo também retornou o valor antigo:
   ```json
   {"answer":"O auxílio academia é de R$ 80,00 por mês, pago junto com o salário.","sources":[{"document_id":"auxilio-academia","title":"Auxílio academia"}],"origin":"model"}
   ```
4. No PostgreSQL, `documents` possui apenas 4 documentos para `estrela` (`ferias`, `home-office`, `plano-saude`, `vale-refeicao`), mas `chunks` ainda mantém `2` linhas órfãs para `auxilio-academia`.
5. No caso de atualização (`home-office`), após `POST /admin/documents` com `R$ 200,00`, Daniela recebeu `R$ 150,00` com `origin: "exact_cache"`.

## Causa raiz em `app/`

Dois defeitos combinados mantêm dados obsoletos após mutações da base de conhecimento:

1. **Chunks órfãos em [`app/assistant/knowledge.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/knowledge.py#L78-L103)**: `reindex(tenant_id)` itera apenas pelos documentos existentes na tabela `documents` e nunca apaga da tabela `chunks` os `doc_id` que foram removidos de `documents`:

```python
def reindex(tenant_id: str) -> dict:
    """Indexa os documentos novos ou alterados da empresa. Documentos sem mudança são pulados."""
    with db.connect() as conn:
        documents = conn.execute("SELECT doc_id, title, content, content_hash FROM documents WHERE tenant_id = %s",
                                 (tenant_id,)).fetchall()
        indexed = {r[0]: r[1] for r in conn.execute(
            "SELECT DISTINCT doc_id, doc_hash FROM chunks WHERE tenant_id = %s", (tenant_id,)).fetchall()}

    summary = {"indexed": [], "unchanged": []}
    for doc_id, title, content, doc_hash in documents:
        ...
```

2. **Ausência de invalidação de cache em [`app/assistant/main.py`](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/app/assistant/main.py#L104-L122)**: `publish_document` e `revoke_document` reindexam os documentos, mas não invalidam `answer_cache` nem `semantic_cache` do tenant.

## ADR da correção

- [ADR 0002 — Sincronia de índice e invalidação de cache em mutações de conhecimento](file:///home/bernardo/src/fullcycle/desafio-arquitetura-era-ia-2/docs/adr/0002-knowledge-index-and-cache-invalidation.md)

## Cobertura na suíte `evals/`

- `inc03-revoked-doc-auxilio-academia`
- `inc03-updated-doc-home-office`
