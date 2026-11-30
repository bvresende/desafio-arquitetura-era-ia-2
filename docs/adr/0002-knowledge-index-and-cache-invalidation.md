# 0002. Sincronizar remoção de chunks e invalidar caches do tenant nas mutações da base

- Status: aceita
- Data: 2026-11-30
- Nível: software

## Contexto

No **INC-03**, após o RH da Padaria Estrela revogar o documento `auxilio-academia` via `DELETE /admin/documents/auxilio-academia`, o documento deixava de constar em `GET /admin/documents`, mas o assistente continuava respondendo `"O auxílio academia é de R$ 80,00 por mês..."`:

- Para perguntas repetidas, a resposta vinha do `answer_cache`/`semantic_cache`.
- Para perguntas inéditas (`origin: "model"`), a busca vetorial recuperava 2 linhas órfãs da tabela `chunks` porque `knowledge.reindex(tenant_id)` iterava apenas sobre `documents` e nunca removia `doc_id` ausentes.
- Da mesma forma, ao atualizar um documento existente via `POST /admin/documents` (ex.: `home-office` na Boreal de `R$ 150,00` para `R$ 200,00`), perguntas já cacheadas continuavam retornando `R$ 150,00`.

## Opções consideradas

1. **Foreign key com `ON DELETE CASCADE` entre `documents` e `chunks` sem invalidação de cache**: resolveria remoção de chunks em `DELETE`, mas não invalidaria respostas derivadas já gravadas em `answer_cache` e `semantic_cache` (nem em revogação nem em atualização).
2. **Invalidar cache por `doc_id` usando `sources` armazenados na resposta**: deixaria de invalidar respostas negativas cacheadas (como `"Não encontrei..."` antes da criação de um novo documento) ou respostas sem citação explícita.
3. **Limpeza de `doc_id` órfãos dentro de `reindex(tenant_id)` combinada com `cache.invalidate_tenant(tenant_id)` em toda mutação**: garante que `chunks` reflita exatamente o conjunto de documentos de `documents` e limpa todo estado derivado de respostas daquele tenant em `POST` e `DELETE`.

## Decisão

Adotar a **Opção 3**:

- Em `app/assistant/knowledge.py`, `reindex(tenant_id)` calcula `removed = sorted(set(indexed) - set(docs))` comparando os `doc_id` distintos em `chunks` contra `documents`, remove os chunks órfãos com `DELETE FROM chunks WHERE tenant_id = %s AND doc_id = %s`, reindexa apenas documentos com `content_hash` alterado e retorna `bool(removed) or bool(reindexed)`.
- Em `app/assistant/cache.py`, `invalidate_tenant(tenant_id)` executa `DELETE FROM answer_cache WHERE tenant_id = %s` e `DELETE FROM semantic_cache WHERE tenant_id = %s`.
- Em `app/assistant/main.py`, tanto `publish_document` (`POST /admin/documents`) quanto `revoke_document` (`DELETE /admin/documents/{doc_id}`) invocam `knowledge.reindex(tenant_id)` seguido de `cache.invalidate_tenant(tenant_id)`.

## Consequências

- **Positivas**: revogações e atualizações passam a valer imediatamente para perguntas inéditas e para perguntas já respondidas anteriormente, mantendo a reindexação idempotente e preservando o isolamento entre tenants (apenas o cache da empresa modificada é limpo).
- **Negativas / custos**: qualquer publicação ou remoção de documento pelo RH descarta todo o cache de respostas daquela empresa (não apenas os itens ligados ao `doc_id` alterado), gerando novas chamadas ao modelo na primeira repetição de cada pergunta após a mutação.
- **Operação**: o endpoint `POST/DELETE /admin/documents` passa a retornar `{"doc_id": ..., "reindex": <bool>}` indicando se houve remoção ou reindexação efetiva.

## Evidência

- Itens da suíte `evals/incidents.jsonl`:
  - `inc03-revoked-doc-auxilio-academia` (após `DELETE /admin/documents/auxilio-academia`, nem a pergunta já feita antes nem uma nova formulação retornam `"R$ 80,00"` ou citam `auxilio-academia`).
  - `inc03-updated-doc-home-office` (após `POST /admin/documents` atualizando `home-office` para `R$ 200,00`, a pergunta repetida retorna `"R$ 200,00"` e não retorna `"R$ 150,00"`).
- Conferência em banco após revogação: `SELECT DISTINCT doc_id FROM chunks WHERE tenant_id = 'estrela'` coincide exatamente com `SELECT doc_id FROM documents WHERE tenant_id = 'estrela'`.
