# residentFinanceScope fail-closed — plano gated (não publicar sem inventário)

Estado em 2026-12-31 (main `ec30e0e`, PR #48): escopo existente precisa
`enabled == true` e `authorizedUid` exato (sem defaults permissivos), mas
escopo **ausente** ainda libera a leitura do condômino
(`!exists(path) || ...`), apoiado em `own(u)` + `authorizedUid` do doc de
projeção. O sync de projeção já grava/backfilla o escopo explícito na mesma
transação de cada projeção (`resident_projection_sync.py`), então unidades
projetadas recentemente tendem a ter escopo; unidades projetadas antes disso,
puladas (401/501, pagador compartilhado) ou bloqueadas podem não ter.

## Por que não fechar direto

Fechar (`exists(path) && ...`) nega o condômino cuja unidade tem projeção
legível hoje mas não tem doc de escopo — ele perde os boletos na tela sem
nenhum ganho imediato. Master e Administrativo não usam essa função e não são
afetados. O risco atual do fail-open é limitado: sem escopo, ainda exigem
conta aprovada da própria unidade + `paymentSchema == 1` +
`authorizedUid == uid` no doc do mês.

## Sequência segura (cada passo com autorização própria)

1. **Inventário somente leitura, só contagens** —
   `resident_scope_inventory.py` via workflow manual
   `resident-scope-inventory.yml` (só na main). Lê apenas
   `paymentSchema`/`authorizedUid` dos meses e `enabled`/`authorizedUid` dos
   escopos; imprime unidade + categoria + nº de meses. Categorias:
   `projection_scope_ok`, `projection_scope_missing` (**bloqueador**),
   `projection_scope_partial_or_disabled`, `projection_scope_uid_mismatch`,
   `projection_multiple_uids`, `projection_unreadable_today`,
   `no_projection_no_scope`, `no_projection_scope_present`.
2. **Provisionamento/backfill dos bloqueadores** — para cada unidade
   `projection_scope_missing`, rodar o sync de projeção autorizado daquela
   unidade (ele já grava o escopo na mesma transação após verificar
   identidade), ou, se o sync não puder rodar (ex.: 401/501), decisão
   explícita do Master antes de qualquer escrita manual de escopo. Nunca
   inventar `authorizedUid`: só o UID já vinculado na projeção e confirmado
   pela identidade aprovada da unidade.
3. **Repetir o inventário** até `FAIL_CLOSED_READY` (bloqueadores = 0).
   Categorias `partial_or_disabled`/`uid_mismatch`/`multiple_uids` já negam
   hoje; tratá-las é decisão separada, não bloqueia o fechamento.
4. **Merge da regra fail-closed + testes de isolamento** (este PR em
   rascunho) somente após o passo 3, com CI verde
   (`firestore-security.yml`, `firestore-rules-test.yml`, `test.yml`).
5. **Publicação manual das regras** no console do Firebase com o texto exato
   mergeado, reler o publicado e conferir: Master lê financeiro de qualquer
   unidade, condômino com escopo lê a própria, condômino sem escopo não lê.
   Deploy automático segue quebrado (PERMISSION_DENIED) — não usar.
6. **Rollback**: republicar o texto anterior da função (fail-open) — mudança
   de uma linha, sem tocar dados. Escopos gravados continuam válidos nos dois
   sentidos.

## O que este pacote não faz

Não publica regra, não altera dado, não roda inventário em produção, não
mexe em `master()` (Master integral preservado), não toca Cora nem App Check
enforcement.
