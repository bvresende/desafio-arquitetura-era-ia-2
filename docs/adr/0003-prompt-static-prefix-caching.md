# 0003. Posicionar data e hora após prefixo estático longo no system prompt

- Status: aceita
- Data: 2026-11-30
- Nível: software

## Contexto

No **INC-04**, o custo de entrada com IA mais que triplicou sem erros HTTP depois da mudança de 2026-08-12 que passou a informar data e hora atuais ao modelo. A inspeção em `GET /admin/calls` mostrou `cached_tokens: 0` em todas as chamadas `task: "answer"`, com `input_tokens` em torno de `1.643`–`1.645`.

Conforme a especificação do provider (`provider-fake/README.md`):

- A contagem de tokens usa `ceil(caracteres / 4)` sobre a entrada serializada (`<|papel|>\n{conteudo}\n`).
- O prompt caching realiza match exato de prefixo contra chamadas ao mesmo modelo nos últimos 5 minutos.
- O desconto (US\$ 0,25 / 1M tokens lidos do cache contra US\$ 2,50 / 1M tokens de entrada) só se aplica quando o prefixo em comum tem **pelo menos `1.024` tokens**, arredondado para baixo em blocos de `128` tokens.

Na v1, `app/assistant/prompt.py::system_prompt()` retornava `f"Data e hora atual: {now}\n\n{MANUAL}"`. Como `now` varia a cada microssegundo logo nos primeiros bytes da mensagem `system`, o prefixo em comum entre chamadas consecutivas era reduzido a `0` tokens úteis.

## Opções consideradas

1. **Remover a data e a hora do prompt**: restauraria o prefixo estático, mas violaria o requisito funcional da feature de 2026-08-12 (modelo precisa saber data/hora atuais).
2. **Arredondar o timestamp para o dia ou hora no início do prompt**: ainda invalidaria o prefixo na virada do período e não é necessário quando o conteúdo estático já supera `1.024` tokens.
3. **Mover o bloco dinâmico `Data e hora atual: {now}` para o final do `system_prompt()`, depois de `MANUAL`**: mantém o prefixo estático completo no início da entrada serializada, preservando o timestamp exato em toda chamada.

## Decisão

Adotar a **Opção 3**: em `app/assistant/prompt.py`, `system_prompt()` passa a retornar `f"{MANUAL}\n\nData e hora atual: {now}"` (fuso `BRT`, `-03:00`).

Cálculo de tokens do prefixo estático:

- `MANUAL` possui `5.759` caracteres (`ceil(5.759 / 4) = 1.440` tokens).
- Com a serialização do início da mensagem (`<|system|>\n` + `MANUAL` + `\n\n`), o prefixo idêntico entre chamadas tem `5.772` caracteres, equivalente a `ceil(5.772 / 4) = 1.443` tokens, acima do mínimo de `1.024` tokens exigido pelo provider.
- Em blocos de `128` tokens, o aproveitamento esperado a partir da segunda chamada `answer` em 5 minutos é `floor(1.443 / 128) * 128 = 1.408` tokens em `cached_tokens` (~85% dos tokens de entrada em chamadas típicas de ~1.640 tokens).

## Consequências

- **Positivas**: reativa o prompt caching no provider (`cached_tokens >= 1024`) mantendo a feature de data/hora atuais em 100% das chamadas ao modelo, reduzindo custo e latência de entrada.
- **Negativas / custos**: exige que o `MANUAL` permaneça com pelo menos ~`4.096` caracteres (`1.024` tokens) antes de qualquer conteúdo variável; edições futuras que encurtem `MANUAL` abaixo desse limite ou adicionem campos dinâmicos antes dele voltarão a zerar `cached_tokens`.
- **Operação**: `gen_ai.usage.cache_read.input_tokens` nos spans `llm.chat` e `cached_tokens` em `GET /admin/calls` permitem monitorar continuamente a taxa de acerto do cache de prefixo.

## Evidência

- Item da suíte `evals/incidents.jsonl`:
  - `inc04-provider-prefix-cache`: após `POST /admin/reset`, executa duas perguntas consecutivas que chegam ao modelo (`tok-daniela`) e valida que a segunda chamada `task: "answer"` em `GET http://localhost:8090/admin/calls` registra `cached_tokens >= 1024`.
- Conferência em `APP_ENV=development` no Jaeger: o atributo `gen_ai.prompt.messages` do span `llm.chat` mostra `MANUAL` seguido de `Data e hora atual: <timestamp ISO-8601 BRT>`.
