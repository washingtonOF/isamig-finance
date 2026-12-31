# Teste dos 30 simultâneos — Vinas (2026-12-31)

Vídeo de referência: SaaS que cai com ~30 usuários simultâneos por pool de
conexões de banco (Postgres). Adaptado ao Vinas, que não tem servidor nem
Postgres: portal estático (GitHub Pages) + Firebase Auth/Firestore +
workflows do GitHub Actions sincronizando a Cora.

## Resultado

Com as 22 unidades online ao mesmo tempo (e até 30 pessoas), o Vinas não cai
por conexão: não existe pool para esgotar. O Firestore é gerenciado pelo
Google e aceita os listeners do portal sem limite prático nessa escala.
Os gargalos reais são outros, abaixo.

## Auditoria

### Portal / listeners
- Só 3 listeners ao vivo por sessão: comunicados da unidade
  (`unit_notices/{unidade}/messages`), documento da própria conta (pendência)
  e, apenas para o Master, a coleção `users` inteira (~22 docs).
- O resto é leitura pontual (`getDocFromServer`/`getDocsFromServer`) ao abrir
  cada aba. Telas administrativas leem coleções inteiras (residents, users,
  cora_import_private, unit_payer_links) — aceitável com 22 unidades, mas é o
  que mais consome leitura se crescer.
- Teste seguro executado: 30 requisições simultâneas à página do portal,
  todas HTTP 200 (mediana ~2,0 s na rede do teste; página de ~22 KB).

### Cota do Firestore (plano gratuito/Spark)
- Cota diária: 50.000 leituras e 20.000 escritas por projeto.
- Modelo: sessão de condômino ≈ 40–150 leituras; 30 simultâneos ≈
  1.200–4.500 leituras (2–9% da cota diária). Tela administrativa cheia
  ≈ 600 leituras por abertura.
- Quem mais consome cota não são os condôminos: são os workflows de
  sincronização rodando o dia todo. Se a cota estourar no Spark, o Firestore
  pausa até o reset diário — esse é o equivalente real ao "caiu com 30
  usuários" aqui. Mitigação já conhecida: Blaze com alerta de orçamento
  (pendente do cadastro do cartão pelo responsável) transforma pausa em
  centavos de uso.

### Workflows / escritores simultâneos (corrigido)
- Cada workflow tinha sua própria fila de concorrência, então saldo/extrato
  (`cora-balance`, cron */5), importação histórica (`cora-history`, :13/:43),
  projeção (`resident-projection-pilot`, :07/:27/:47), espelho
  (`resident-statement-mirror`, :17/:47), Pix 404 e backfill podiam rodar ao
  mesmo tempo escrevendo nas mesmas coleções (`finance_admin`,
  `cora_invoice_private`, `finance_public`). Risco: um sobrescrever o
  trabalho do outro com dado mais velho e contenção no mesmo documento.
- Correção: todos os escritores financeiros compartilham o grupo de
  concorrência `vinas-finance-writers` com `cancel-in-progress: false` —
  um por vez, sem matar quem está rodando; a rodada pendente mais nova
  substitui a anterior (seguro porque cada sincronização é idempotente e
  cobre o estado inteiro). `registration-process` fica em fila própria:
  escreve em coleções de cadastro, sem sobreposição com o financeiro.
- Efeito colateral aceito: se a projeção (~8 min) estiver rodando, o saldo
  espera na fila. É o preço de não atropelar; a atualização continua
  eventual pelo cron, como já era.

## Limites que continuam valendo
- Botão "Atualizar agora" não é instantâneo (cron do GitHub); concorrência
  não muda isso. Solução definitiva segue sendo Cloud Function no Blaze.
- App Check/enforcement e MFA do Master seguem pendentes do responsável.
- Documento único muito escrito (ex.: `finance_admin/current_balance`)
  tem limite prático de ~1 escrita/segundo sustentada no Firestore; com
  sincronizações de minutos em minutos, longe do limite.
