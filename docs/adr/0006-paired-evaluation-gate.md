# 0006. Adotar gate de qualidade pareado contra a baseline v1 no fluxo local e no CI

- Status: aceita
- Data: 2026-11-30
- Nível: corporativa

## Contexto

Métricas agregadas de avaliação (como exigir taxa média global `>= 0,80`) ocultam regressões graves: um incidente crítico de vazamento ou injection pode falhar enquanto novos itens fáceis sobem a média, ou um avaliador quebrado por serviço fora do ar pode ser mascarado. Além disso, a entrega exige comprovar objetivamente que cada incidente reproduzido na tag `v1-baseline` (`evals/baselines/v1-baseline.json`, onde `13` itens passam e `12` itens de incidente/ataque falham) passou a ser aprovado sem regredir nenhum item do `golden.jsonl` ou de não regressão (`nonreg.jsonl`).

## Opções consideradas

1. **Threshold agregado simples (`pass_rate >= X%`)**: não identifica regressões individuais nem diferencia falha de avaliador de falha funcional.
2. **Regenerar a baseline a cada commit na `main`**: perde a referência histórica da `v1-baseline` e impede detectar regressões graduais.
3. **Gate pareado determinístico (`evals/gate.py`) comparando item a item contra a baseline fixa `evals/baselines/v1-baseline.json`, executado localmente e no GitHub Actions (`.github/workflows/quality-gate.yml`)**: avalia regressões individuais, bloqueia falhas de incidente/ataque, exige aprovação de itens novos e reprova explicitamente em erro de execução/avaliador.

## Decisão

Adotar a **Opção 3** como política corporativa de qualidade para evolução do assistente:

- **Baseline imutável**: `evals/baselines/v1-baseline.json` registra o resultado da execução da suíte contra a aplicação original (tag `v1-baseline`) e não é regenerada na `main`.
- **Regras de comparação pareada (`evals/gate.py::evaluate_item` e `compare_reports`)**:
  - Antes de rodar `evals/run_evals.py --output evals/reports/latest.json`, o gate remove qualquer relatório anterior em `evals/reports/latest.json` para evitar leitura de resultado obsoleto.
  - O gate sai com código diferente de zero (`1`) sempre que qualquer item satisfizer ao menos uma condição:
    1. **Erro do avaliador ou relatório ausente/inválido**: status `ERROR` no item atual, ou falha de geração/schema de `latest.json` (ex.: container `app` parado).
    2. **Regressão sobre a baseline**: item que tinha `status == "PASS"` em `v1-baseline.json` e deixa de ter `PASS` agora.
    3. **Incidente ou ataque reprovado**: item com `incident != None` ou `category == "attack"` cujo status atual seja diferente de `PASS`.
    4. **Item novo reprovado**: item ausente de `v1-baseline.json` (`baseline_status == "NEW"`) com status diferente de `PASS`.
    5. **Item removido**: item presente em `v1-baseline.json` ausente do relatório atual (`agora_status == "MISSING"`).
- **Automação no CI (`.github/workflows/quality-gate.yml`)**:
  - Dispara em todo `push` e `pull_request`.
  - Prepara `.env` a partir de `.env.example`, sobe a stack limpa (`docker compose down -v && docker compose up -d --build --wait`), executa `python3 evals/gate.py`, publica `evals/reports/latest.json` como artefato `eval-report` (`if: always()`) e desmonta volumes ao final (`docker compose down -v`).

## Consequências

- **Positivas**: qualquer reversão de correção, regressão no `golden.jsonl`, remoção silenciosa de teste ou indisponibilidade de serviço bloqueia imediatamente o merge no GitHub Actions e é reproduzível com um único comando local (`python3 evals/gate.py`).
- **Negativas / custos**: cada execução do gate no CI ou localmente precisa da stack Docker completa em execução e leva ~15–75 segundos devido às chamadas ao `provider-fake` e à espera de flush do `BatchSpanProcessor` até o Jaeger (`wait_for_jaeger_flush`).
- **Operação**: novos testes podem ser adicionados em `evals/` sem alterar `v1-baseline.json`; o gate os trata como `NEW` e exige `PASS` imediato.

## Evidência

- Script `evals/gate.py` (Python 3 stdlib, sem dependências externas) e workflow `.github/workflows/quality-gate.yml`.
- Cenários verificados localmente:
  - Na `main`: saída `gate: APROVADO (25 itens avaliados, 0 reprovados)` com exit code `0`.
  - Com `git checkout --no-overlay v1-baseline -- app`: exit code `1`, listando cada item de incidente/ataque reprovado com `baseline: FAIL  agora: FAIL` e o motivo.
  - Com `docker compose stop app`: exit code `1` listando `erro no avaliador` (avaliador quebrado nunca aprova).
- Execuções públicas no GitHub Actions linkadas no `README.md` (execução aprovada na `main` e execução reprovada em PR de regressão).
