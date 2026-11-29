# Sincronização financeira — contrato de publicação

- Cora: somente GET para recursos financeiros; POST exclusivamente para token OAuth.
- Firebase: projeto vinnas-del-mar-finance, identidade de serviço dedicada.
- finance_admin/{YYYY-MM}: projeção administrativa validada.
- finance_public/{YYYY-MM}: somente totais consolidados, sem nomes, CPF, identificadores bancários ou descrições livres.
- finance_units/{unit}/months/{YYYY-MM}: somente boletos com vínculo cadastral confirmado; nunca inferir autorização apenas pelo nome do pagador.
- Não publicar resposta bancária bruta, tokens ou dados pessoais em logs, artefatos ou Git.
- Não substituir dados existentes por resultados parciais, paginação incompleta ou falhas.
- Validar moeda, unidade monetária, datas, status, paginação e identificadores antes de gravar.
- Registrar data da última sincronização bem-sucedida; distinguir saldo indisponível de zero.
- Ativar agendamento somente após validação da primeira importação e das regras de acesso.
- Publicar firestore.rules no console e testar perfis Master, administrativo, condômino e usuário revogado.
- Preferir identidade federada sem chave persistente; enquanto não disponível, usar secret rotacionado e permissões IAM mínimas.

## Publicação e atualização

- A validação de conectividade consulta Cora e Firestore. A importação de boletos publica espelho, projeções consolidadas e checkpoint em um lote por competência. Um lote acima da capacidade do Firestore falha antes de gravar.
- O saldo corrente, o saldo diário e o extrato do mês são gravados juntos após a conferência do saldo final. O workflow de boletos revisita os três meses mais recentes. O perfil individual é atualizado em workflow próprio e pode exibir uma versão anterior durante a atualização.
- Em boletos, `total` e `paidNominal` representam valores nominais. `paid` representa o valor efetivamente recebido. O extrato registra separadamente o fechamento de saldo e as contagens de créditos conciliados, ambíguos, sem título ou com unidade ainda não atribuída.
- Um escopo que desabilita uma unidade ou troca seu UID bloqueia a leitura das projeções existentes pelo UID anterior. Documentos legados de unidades sem escopo continuam sujeitos à autorização individual já gravada.

- Acordos compartilhados podem ser registrados pelo serviço autorizado em `statement_attributions`, com chave SHA-256 da entrada bancária e campos `kind: shared_agreement`, `date`, `amountCents` e `units`. A importação só aplica a anotação quando data e valor conferem. Ela mantém o crédito em revisão de rateio.
- O diagnóstico pontual de Pix requer `DIRECT_PIX_PAYER_NAME` como configuração privada do GitHub antes da execução manual. O histórico de acordos precisa ser migrado e revisado pela administração.
