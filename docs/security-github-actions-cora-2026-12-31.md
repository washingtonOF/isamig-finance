# Auditoria GitHub Actions / Cora / backend — 2026-12-31

Escopo: 25 workflows de `.github/workflows/`, cliente Cora
(`cora_client.py`), gate de saldo, sync de extrato e dependências do
`isamig-finance` (main `5844b71`). Sem operação bancária, sem dado real
e sem segredo lido ou impresso. Perfil Master e decisões anteriores
(CPF completo nas fichas, Master total) preservados; nenhuma regra do
Firestore alterada.

## Contexto que muda o risco: repositório público

`washingtonOF/isamig-finance` é público. Consequências práticas:

- Logs de workflow são legíveis por qualquer conta GitHub.
- Artifacts são baixáveis por qualquer conta GitHub durante a retenção.
- Código, nomes de coleções e estrutura são públicos (segredos não).

## Corrigido neste PR

1. **Artifact com extrato bancário (alto).** `statement-annual.yml`
   exportava CSV com nome de pagador, descrição e valores como artifact
   com retenção de 7 dias em repo público. Upload removido; workflow
   ficou só com `probe` (contagens). Exportar só por canal privado.
   **Manual/urgente:** apagar o artifact `extratos-cora-anuais` da
   execução de 29/12/2026 (Actions → run → artifact → excluir) se ainda
   existir, e avaliar tornar o repositório privado (o portal fica em
   outro repo; privado também fecha logs). Não há evidência de download
   por terceiros, mas também não há como provar que não houve.
2. **Actions sem pin.** Todas as `uses:` estavam em tag mutável
   (`@v4`/`@v5`). Pinadas por SHA completo das tags atuais oficiais
   (checkout `11d5960…` v4, setup-python `a26af69…` v5, setup-node
   `49933ea…` v4, setup-java `cf277c6…` v4), resolvidas pelo conector
   GitHub. Dependabot (github-actions, semanal) continua propondo
   atualização. Majors novas já propostas e **não** aplicadas aqui para
   não misturar upgrade com hardening: PRs #33–#37 (setup-python 7,
   upload-artifact 7 — obsoleto após este PR, setup-node 7,
   setup-java 6, checkout 7). Mergear uma a uma com CI verde e, após o
   merge, disparar um workflow somente-leitura para provar em produção.
3. **`test.yml` sem permissões/timeout.** Era o único sem
   `permissions:` (herdava o padrão do repo), sem timeout e com
   credencial do checkout persistida. Agora `contents: read`, timeout
   de 15 min, `persist-credentials: false` e cancelamento de rodada
   antiga só em PR.
4. **Checkout persistindo token** em `credential-checks`,
   `firestore-rules-test`, `firestore-security` e
   `registration-check`: `persist-credentials: false` em todos.
5. **Secrets em env de job** (`pix-404-settlement`, `pix-payer-schema`,
   `statement-annual`, `statement-backfill-historical`,
   `statement-backfill`, `statement-schema`): checkout e
   `pip install` enxergavam os secrets de produção. Movidos para o env
   do único passo que os usa.
6. **Certificado/chave Cora no ambiente do processo filho**: onde
   faltava, `unset CORA_CERTIFICATE CORA_PRIVATE_KEY` após gravar os
   arquivos temporários (`umask 077` + `mktemp -d` + `trap rm` já
   existiam em todos). O Python recebe só os caminhos.
7. **Secret real em passo de teste.** `registration-check` (push em
   qualquer branch), `registration-process` e
   `resident-projection-pilot` rodavam unittest com o `CPF_PEPPER`
   real. Trocado pelo pepper de teste do `conftest.py`; o secret real
   ficou só nos passos de produção.
8. **Fila única de escritores incompleta.** A serialização anterior
   cobria 6 escritores; faltavam `statement-backfill` e
   `statement-schema` (ambos chamam `sync_statement`, ou seja,
   escrevem) e os manuais `populate-resident-cpf`/`-phone` (escrevem
   nas fichas). Todos agora em `vinas-finance-writers` com
   `cancel-in-progress: false`. `registration-process` segue em fila
   própria de propósito (coleções de cadastro, sem sobreposição com o
   financeiro) — decisão registrada em
   `docs/concorrencia-30-simultaneos-2026-12-31.md`. Limite do GitHub:
   1 rodando + 1 pendente por grupo; pendente mais nova substitui a
   anterior, seguro porque cada sync é idempotente e cobre o estado
   inteiro. Timeout longo (histórico 180 min, projeção 90 min) pode
   atrasar o saldo na fila; é o preço de não atropelar escrita.
9. **Shell splitting em input.** `populate-resident-phone` montava
   `$EXTRA` sem aspas a partir do input `overwrite_units` (injeção de
   argumentos). Agora array bash com o valor entre aspas; o script já
   validava as unidades contra a lista conhecida. Demais inputs já
   iam por env (sem interpolação em `run:`); a única interpolação,
   `github.event_name` no gate, foi removida (o script lê
   `GITHUB_EVENT_NAME`).
10. **Gate de saldo apagava pedido novo.** `mark_done` marcava
    `done` incondicionalmente: um clique em "Atualizar agora" durante
    o sync era sobrescrito e se perdia. Agora o gate captura o
    `requestedAt` e o `mark-done` só conclui aquele pedido exato, em
    transação; pedido mais novo fica pendente para a próxima rodada.
    Testes em `test_balance_request_gate.py`.
    Correção (Frente 2, PR rascunho — ainda não mergeado): na main, o
    gate já capturava o `request_stamp`, mas o `cora-balance.yml`
    chamava `--mark-done` sem o stamp e caía no caminho legado
    incondicional, e o item 9 acima ainda tinha a interpolação
    `github.event_name` no `run:` do gate. O PR passa o stamp por env
    (`REQUEST_STAMP`), exige `--request-stamp` (sem fallback
    incondicional), marca só após `success()` do sync e cobre normal,
    pedido novo durante o sync, simultâneas, falha, reexecução, retry
    e antiga+nova com testes simulados. Até o merge autorizado, o
    comportamento em produção segue o da main.
11. **Log de exceção do backfill** imprimia `str(exc)[:200]` em log
    público. Agora só tipo da exceção e código HTTP inteiro, como os
    demais syncs.
12. **`firestore-rules-test` com npm solto**: versões por major
    (`firebase@11` etc.) e scripts de instalação habilitados. Pinado
    nas mesmas versões exatas do `firestore-security`
    (11.10.0/4.0.1/14.12.0), `--ignore-scripts`, `npx --no-install`.
13. **Dependência de runtime fora do radar**: `google-cloud-firestore`
    era instalado inline nos workflows e não constava no
    `requirements.txt`, então o Dependabot não vigiava. Adicionado
    (`>=2.19,<3`, mesma faixa dos workflows).
14. **Regressão travada por teste**: `test_workflow_security.py`
    verifica permissões mínimas, pin por SHA, ausência de
    `pull_request_target` e de `upload-artifact`, checkout sem
    credencial, secret só em env de passo, fila única e timeout.

## Já estava correto (verificado, sem mudança)

- Permissões `contents: read` nos outros 24 workflows; nenhum
  `pull_request_target`; PR de fork não recebe secrets.
- Workflows com secret têm guarda `github.ref == 'refs/heads/main'`
  (dispatch em branch não roda código não revisado com secret de
  produção) e triggers `push` com secret limitados à `main`.
- `workflow_dispatch` exige acesso de escrita ao repo; modos
  destrutivos (`apply`) são `choice` com padrão `dry-run`.
- Cliente Cora: hosts fixos stage/produção, mTLS, verificação TLS
  padrão, sem seguir redirect (token não vaza para outro host),
  timeout de 30 s, ID de boleto com `quote(safe="")`, token só em
  memória, sem log de token/valores. Syncs publicam só após
  reconciliação saldo × fechamento e imprimem contagens/tipos, sem
  valores nem nomes (diagnósticos usam allowlist de campos).
- Certificados: arquivos temporários `0600` via `umask 077`, removidos
  no `trap EXIT`; nada de certificado em artifact ou cache.
- Dependabot semanal para pip e github-actions; scan de chave privada
  no histórico (`credential-checks`) em push/PR.

## Manual — depende do responsável (sem ferramenta nesta frente)

1. **Branch protection na `main`** (Settings → Branches → Add rule):
   exigir PR antes de merge, exigir checks `Tests`,
   `Credential exposure checks` e `Firestore security checks`,
   bloquear force-push e deleção, exigir branch atualizada. Efeito
   colateral: commits diretos na main (inclusive `[skip ci]`) passam a
   ser recusados; tudo entra por PR. Idem no repo do portal.
2. **Apagar o artifact de extrato de 29/12** e decidir sobre tornar o
   repo privado (item 1 dos corrigidos). Se privado: conferir cota de
   minutos do Actions (crons frequentes consomem minutos em repo
   privado) antes de virar a chave.
3. **Settings → Actions → General**: workflow permissions padrão
   `Read repository contents`; exigir aprovação para PR de fork;
   opcionalmente permitir só actions da `actions/*`.
4. **Environment de produção (opcional)**: criar environment com
   revisor obrigatório e referenciar só nos workflows manuais de
   `apply` (Pix 404, backfill, populate). Não colocar nos agendados:
   rodada agendada ficaria esperando aprovação e o sync pararia.
5. **Dependabot**: mergear/rejeitar os PRs abertos #33–#42 (majors de
   Actions e pisos de pip: firebase-admin 7.8, pytest 9.2,
   reportlab 5.2, uvicorn 0.58, openpyxl 3.1.5). Sem merge, as
   faixas atuais continuam resolvendo versões novas a cada
   instalação — pin exato com hash (`pip --require-hashes`/lockfile)
   fica como evolução, não aplicado para não congelar o sync sem
   teste de instalação.
6. **Rotação**: nenhuma evidência de vazamento de secret nesta
   auditoria; rotação de certificado Cora/service account não é
   exigida por estes achados. Se o artifact de extrato tiver sido
   baixado por terceiros, o impacto é dado financeiro/pessoal do
   CSV, não credencial.

## Limites desta auditoria

- Sem acesso às configurações do repo (branch protection, permissões
  padrão do Actions, lista de secrets, environments): itens acima são
  para conferir no console, não foram lidos da fonte.
- Nenhum workflow foi disparado e nenhuma operação Cora/Firebase foi
  executada; a prova é o CI do PR (testes) mais a leitura do código.
  Workflows só-manual/agendados só se provam na próxima rodada real.
