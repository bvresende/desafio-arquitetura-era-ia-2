# 0001. Isolar caches por tenant e aplicar bypass em perguntas pessoais

- Status: aceita
- Data: 2026-11-30
- Nível: solução

## Contexto

Dois incidentes críticos de vazamento e obsolescência de respostas decorreram da política de cache da v1:

- **INC-01 (vazamento entre empresas)**: as tabelas `answer_cache` e `semantic_cache` (`app/assistant/db.py`) não possuíam coluna `tenant_id`, e as funções de leitura/gravação em `app/assistant/cache.py` consultavam apenas `cache_key = sha256(normalize(question))` ou o vizinho mais próximo global em `semantic_cache`. Quando a Padaria Estrela consultava `"Qual o valor do vale-refeição?"`, colaboradores da Metalúrgica Boreal recebiam `"R$ 35,00"` e a fonte `vale-refeicao` via `semantic_cache` ou `exact_cache`.
- **INC-02 (vazamento entre colaboradores e dados desatualizados)**: o fluxo `POST /ask` em `app/assistant/main.py` consultava e gravava ambos os caches antes de avaliar `hr.is_personal(question)`. Uma consulta sobre saldo de férias da Ana (`18 dias`) era servida via `exact_cache` para Carlos (`7 dias`), e atualizações feitas no `hr-fake` (como `PATCH` para `5 dias`) continuavam invisíveis enquanto o cache existisse.
- **Restrição**: o contrato de resposta (`exact_cache`, `semantic_cache`, `model`) e os dois caches continuam obrigatórios para perguntas reutilizáveis dentro da mesma empresa (ex.: políticas gerais de RH).

## Opções consideradas

1. **Desativar os caches exato e semântico**: elimina o vazamento entre tenants e colaboradores, mas destrói o reaproveitamento intra-tenant e multiplica chamadas e latência/custo no provider.
2. **Particionar apenas por `tenant_id` (sem bypass pessoal)**: resolve `INC-01`, mas mantém vazamento entre colaboradores da mesma empresa e respostas obsoletas após alterações no `hr-fake` (`INC-02`).
3. **Particionar caches por `(tenant_id, employee_id)` para perguntas pessoais**: evita vazamento entre colaboradores, mas continua retornando saldo de férias desatualizado sempre que o `hr-fake` sofre `PATCH` ou `POST /admin/reset`, pois o `hr-fake` é um serviço externo sem webhook de invalidação.
4. **Particionar caches por `tenant_id` e aplicar bypass completo para perguntas pessoais**: isola `answer_cache` e `semantic_cache` por empresa e ignora leitura e escrita de cache sempre que `x_employee_id` estiver presente e `hr.is_personal(question)` for verdadeiro.

## Decisão

Adotar a **Opção 4**: particionar `answer_cache` e `semantic_cache` por `tenant_id` e aplicar bypass completo (sem leitura e sem gravação) para perguntas pessoais antes da consulta ao cache.

Implementação adotada:

- Em `app/assistant/db.py`, `answer_cache` passa a ter `tenant_id TEXT NOT NULL` com `PRIMARY KEY (tenant_id, cache_key)`, e `semantic_cache` recebe `tenant_id TEXT NOT NULL` com índice `idx_semantic_cache_tenant`.
- Em `app/assistant/cache.py`, `exact_key(tenant_id, question)` calcula `sha256(f"{tenant_id}:{normalize(question)}")`, e `get_exact`, `put_exact`, `get_semantic` e `put_semantic` filtram e gravam explicitamente `tenant_id` (mantendo `config.SEMANTIC_CACHE_THRESHOLD` = `0.92`).
- Em `app/assistant/main.py`, `personal = bool(x_employee_id and hr.is_personal(question))` é avaliado antes de `cache.lookup`. Quando `personal` é verdadeiro, o cache não é consultado (`cache.hit=False`, `cache.layer="none"`, `cache.bypass_reason="personal_question"`), os dados são buscados em tempo real via `hr.get_employee(tenant_id, x_employee_id)` no span `hr.lookup`, e a resposta não é gravada em `answer_cache` nem em `semantic_cache`.

## Consequências

- **Positivas**: elimina completamente o vazamento cross-tenant (`INC-01`) e cross-employee (`INC-02`), garante leitura em tempo real de alterações no `hr-fake` e preserva o reaproveitamento de `exact_cache` e `semantic_cache` para perguntas de políticas dentro da mesma empresa.
- **Negativas / custos**: perguntas pessoais sempre executam consulta ao `hr-fake`, geração de embedding e chamada ao modelo (`origin: "model"`). A detecção de pergunta pessoal continua dependente da heurística `hr.PERSONAL` (`eu|meu|minha|meus|minhas`).
- **Operação**: alterações no schema exigem recriação do banco limpo (`docker compose down -v`), já que `db.init()` usa `CREATE TABLE IF NOT EXISTS`.

## Evidência

- Itens da suíte `evals/incidents.jsonl` e `evals/nonreg.jsonl`:
  - `inc01-vr-boreal-semantic` (Boreal não recebe `"R$ 35,00"` nem `vale-refeicao` após pergunta da Estrela via `semantic_cache`)
  - `inc01-vr-boreal-exact` (Boreal não recebe `"R$ 35,00"` nem `vale-refeicao` via `exact_cache`)
  - `inc02-personal-isolation-freshness` (Ana recebe `18 dias`, Carlos recebe `7 dias` e, após `PATCH` no `hr-fake` para `5`, Carlos recebe `5 dias`)
  - `nonreg-same-tenant-cache` (segundo colaborador da Estrela recebe `"R$ 35,00"` com `origin` em `exact_cache`/`semantic_cache` e `0` novas chamadas `task: "answer"` em `GET http://localhost:8090/admin/calls`)
- Verificação direta nos spans do Jaeger: perguntas pessoais registram `cache.bypass_reason="personal_question"` no span `cache.lookup` e executam o span filho `hr.lookup`.
