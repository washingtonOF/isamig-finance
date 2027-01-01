# Backup do Firestore — Vinas

Religado a pedido do Washington em 01/01/2027. Antes: backup JSON puro
gerado uma vez em 12/12/2026 como artifact (257 KB) e pausado; o script
ficou só na branch antiga `chore/migration-dry-run`, fora da main.

## Como funciona agora

- **Frequência:** semanal, segunda-feira 06:23 (Fortaleza), mais disparo
  manual. Horário escolhido depois do reset da cota diária do Spark
  (meia-noite no Pacífico) e antes do pico de uso.
- **Cota:** antes de ler, o script conta os documentos por agregação e
  aborta sem ler nada se a estimativa passar de 12.000 leituras
  (~24% das 50 mil/dia do Spark). A base atual tem poucos milhares de
  documentos, então uma rodada semanal fica bem abaixo disso.
- **Cópia:** um único arquivo `backup.enc` (AES-256-GCM), artifact do
  GitHub Actions com retenção de 35 dias (~5 cópias semanais). O repo é
  público e artifact é baixável por qualquer conta GitHub — por isso só
  sobe texto cifrado; o JSON puro nunca toca o disco do runner.
- **Chave:** `BACKUP_PASSPHRASE` (segredo dedicado, >= 32 caracteres) se
  existir; enquanto não existir, a chave é derivada da chave privada da
  service account já usada pelos workflows. Criar o segredo dedicado e
  guardá-lo no gerenciador de senhas é o passo recomendado: se a chave
  da service account for rotacionada, cópias antigas só abrem com a
  chave antiga. Sem a chave, a cópia não abre — esse é o preço da
  proteção, e é intencional.
- **Verificação:** toda rodada descriptografa a cópia gerada e confere
  manifesto, SHA-256 e contagens antes de subir o artifact. Log só traz
  nomes de coleção e contagens.
- **Fila:** mesmo grupo de concorrência dos escritores financeiros, para
  não atropelar sincronizações.

## Restauração

1. Baixe o artifact `firestore-backup-criptografado-<run>` e guarde o
   `backup.enc` onde quiser (ele é cifrado).
2. Teste seco, sem escrever nada:
   `python scripts/firestore_json_backup.py verify --input backup.enc`
   com `BACKUP_PASSPHRASE` ou `FIREBASE_SERVICE_ACCOUNT` no ambiente.
3. Restauração de verdade é manual e assistida: descriptografar,
   conferir contagens contra o manifesto e regravar coleção a coleção
   com dry-run antes. Nunca restaurar por cima de produção sem conferir
   o que mudou desde a cópia.

## Retenção

35 dias no GitHub. Para guardar mais tempo, baixe o `.enc` mensal para
o Drive/computador do Washington — cifrado, pode ficar em qualquer
lugar. Exclusão de dado pessoal (LGPD) some da cópia no ciclo seguinte
à retenção, conforme docs/lgpd/06-retencao-descarte.md.
