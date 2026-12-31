# Hardening Frente 3 — Vinas (2026-12-31, noite)

Escopo: portal `washingtonOF.github.io/vinas` (main `02cdab9`) e
`isamig-finance` (main `ec30e0e`), depois dos merges do dia
(portal #37–#43, isamig #48–#49). Sem produção, sem deploy, sem
enforcement, sem dado real, sem Cora real, sem segredo lido.
Master integral e isenção de 15 min preservados — nenhuma mudança
desta frente toca nesses dois pontos.

## App Check — estado real (código, não console)

- Inicialização: `initializeAppCheck` com
  `ReCaptchaEnterpriseProvider`, chave de site na meta
  `isamig-app-check-site-key`, **antes** de `getFirestore`/`getAuth`,
  `isTokenAutoRefreshEnabled: true` (portal-security-v1.js).
- Token: `getToken(appCheck, false)` é pedido já na landing, antes do
  login; o SDK anexa o token às requisições Firestore/Auth seguintes.
  Não há espera (await) do token antes da primeira operação: quem
  entra muito rápido pode gerar requisição ainda não verificada nas
  métricas. Com enforcement desligado isso não bloqueia ninguém.
- Falha: não derruba legítimos (proposital), mas era quase silenciosa
  — só `console.warn`, e chave ausente nem isso. Corrigido nesta
  frente: estado observável em `window.__vinasAppCheckState`
  (`ready` / `unavailable:<código>` / `missing-site-key` /
  `init-failed`, nunca o token), aviso no console em todos os casos
  e uma nova tentativa de token após 15 s.
- CSP libera `content-firebaseappcheck.googleapis.com`,
  `google.com/recaptcha` e `gstatic.com/recaptcha`.
- Domínios/métricas/enforcement: **sem evidência no código nem nos
  relatórios** de que `grupoisamig.com.br` esteja cadastrado na chave
  reCAPTCHA Enterprise, de que o app Web esteja registrado no App
  Check, ou de métricas verificadas. Enforcement **não** é afirmado
  e **não** foi ativado. Roteiro manual segue o
  `app-check-runbook.md`: domínio na chave → registrar app →
  monitorar métricas Firestore/Auth por dias → só então enforcement,
  primeiro Firestore. Enforcement com domínio/chave errados bloqueia
  todo mundo, inclusive Master.

## Corrigido nesta frente (rascunho, sem merge/deploy)

Portal:
1. App Check com falha visível e retry único (acima), sem bloquear.
2. PDF ativo com nome hex-escapado (`/J#61vaScript`, `/Open#41ction`,
   `/#4A#53`) passava pelo padrão de conteúdo ativo. Normalização
   `#XX` antes da checagem em prestação de contas (upload+download)
   e regimento (upload+download). Streams comprimidos continuam
   fora do alcance da checagem textual — barreira, não garantia;
   download (não renderização inline) segue sendo o caminho.
3. Testes de regressão dos dois itens + cache de módulos atualizado.

isamig-finance:
4. **Gate de saldo não estava ligado no workflow.** O código do gate
   capturou `request_stamp` para não apagar clique novo durante o
   sync (#49), mas o passo `--mark-done` do `cora-balance.yml` não
   passava `--request-stamp`: caía no legado incondicional e um
   clique durante o sync podia ser apagado. Correção no patch
   `cora-balance-workflow.patch` (stamp via `env:`, evento também
   via `env:` em vez de interpolação `${{ }}` no `run:`). Se o
   conector não puder escrever em `.github/workflows/`, aplicar
   manualmente antes do merge — os testes novos falham de propósito
   até lá.
5. Cliente Cora: resposta com teto de 5 MiB (antes `json.load` sem
   limite) e `expires_in` tolerante a string/float/lixo (antes
   `int()` podia derrubar o sync). Testes novos sem rede/segredo.
6. `test_workflow_security.py`: trava os itens 4 (stamp ligado e
   nenhuma interpolação `${{ }}` dentro de `run:`).

## Revisão geral — já estava correto (verificado na main)

- Auth/Firestore: default-deny final, e-mail verificado, Master =
  e-mail + provedor Google, aprovação com unidade/papel válidos,
  condômino só na própria unidade, financeiro exige
  `authorizedUid` + escopo, escritas financeiras só via service
  account, validações de campos/tamanho nas coleções do navegador,
  testes de isolamento/IDOR em CI. `residentFinanceScope` sem doc
  de escopo ainda aceita (fail-open conhecido), mas combinado com
  `own(u)` + `authorizedUid` não é IDOR; fechar exige inventário
  de escopos (pendência antiga, sem mudança aqui).
- Frontend: zero `innerHTML` fora do sanitizador de comunicados
  (allowlist, reconstrução de nós, limites de tamanho/profundidade),
  sem `eval`/`document.write`, `window.open` com `opener=null` ou
  `noopener`, link de boleto restrito a host oficial, CSP completa
  via meta, frame-busting em JS, sessão 15 min com aviso e Master
  isento, cooldown progressivo de login, aceite sem repetir com
  cache sem e-mail em claro.
- Actions (isamig): 25 workflows com `contents: read`, SHA pinado,
  checkout sem credencial persistida, segredo só em env de passo,
  fila única de escritores, timeouts, sem `pull_request_target`,
  sem upload de artifact, guarda de branch `main` nos segredos.
- Cora (código): hosts fixos, mTLS, sem redirect, timeout 30 s,
  paginação com teto e duplicidade rejeitada, reconciliação
  saldo × fechamento antes de publicar, lote atômico
  saldo+extrato, Pix 404 transacional e idempotente, logs só com
  contagens/tipos/código HTTP.

## Riscos residuais (sem correção segura nesta frente)

- Alto/médio — console/manual: artifact de extrato de 29/12 em repo
  público (apagar se existir), avaliar repo privado, branch
  protection nos dois repos, MFA da conta Google do Master,
  App Check domínio/registro/métricas/enforcement (acima),
  configurações padrão do Actions, PRs Dependabot de majors
  abertos (portal #27–#29; isamig #33–#42) — mergear um a um com CI.
- Médio: workflow do portal ainda usa actions por tag (`@v4`),
  checkout com credencial persistida durante `npx esbuild` e
  artifact público do candidato minificado (só código público).
  Patch pronto para aplicação manual (conector sem permissão de
  workflows); SHA de `upload-artifact@v4` não inventado — resolver
  ou aceitar o PR #28 do Dependabot.
- Médio: Administrativo lista `cora_import_private` e
  `cora_invoice_private` inteiras (usado pelo assistente financeiro
  da área administrativa). É o desenho atual "Adm quase Master";
  reduzir exige redesenhar a consulta, não só a regra.
- Baixo: flood autenticado em `portal_audit` e
  `terms_acceptance_events` (regras não têm rate limit; custo, não
  vazamento), listas sem teto em `unit_notices` (portal consulta
  sem `limit`, teto na regra quebraria a tela — mudança coordenada),
  Master cria/atualiza `balance_refresh_requests` sem validação
  (Master integral, decisão preservada), atividade de sessão
  compartilhada entre abas do mesmo aparelho via `localStorage`,
  dependências pip por faixa sem lockfile/hash, sem retry/backoff
  em 429/5xx da Cora (falha fecha sem publicar; próxima rodada
  tenta de novo).

## Limites

- Nenhum workflow disparado, nenhuma chamada Cora/Firebase, nenhum
  console acessado: métricas de App Check, branch protection e
  artifact antigo são conferências manuais.
- Prova desta frente = CI dos PRs rascunho (portal checks; pytest +
  credential/firestore checks) mais leitura do código da main.
  Workflow agendado/manual só se prova na próxima rodada real.
