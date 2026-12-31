# Checklist de segurança — Vinas (2026-12-30)

Auditoria item a item a pedido do Washington, a partir de checklist externo de
27 itens. Decisões dele preservadas: Master total nos cadastros e CPF completo
nas fichas (28/12/2026) — conflitos sinalizados, não revertidos.

| # | Item | Status |
|---|------|--------|
| 1 | Auth forte / MFA | Já tinha: Firebase Auth Google + e-mail/senha, e-mail verificado nas regras. MFA: pendente dele (console Firebase) |
| 2 | API keys no front | Já tinha: chave web Firebase é pública por desenho; proteção é regras + App Check. Domínio no reCAPTCHA/App Check: pendente dele |
| 3 | Regras do banco | Já tinha: Firestore fechado por padrão (`/{document=**}` nega), validação de campos/limites, testes de isolamento em CI. Ressalva: `residentFinanceScope` fail-open quando o doc de escopo não existe — fechar pode trancar condômino sem escopo; pendente decisão/teste |
| 4 | HTTPS | Já tinha: Pages/HTTPS, portal bloqueia inicialização insegura/embutida |
| 5 | Hash de senha | Não aplica: senhas ficam no Firebase Auth (hash gerenciado) |
| 6 | Validação no servidor | Já tinha: regras Firestore validam tipo/tamanho/enum; scripts validam CPF/valor |
| 7 | XSS | Já tinha: textContent predominante; único innerHTML passa por sanitizador com allowlist e limite de tamanho. CSP reforçada nesta rodada |
| 8 | Monitoramento/logs | Já tinha: portal_audit (login/navegação/download), logs Actions sem segredo. Alerta de anomalia: pendente |
| 9 | Painel admin | Já tinha: Master/Administrativo por regra; Master total é decisão dele (conflito com menor privilégio, mantido) |
| 10 | Queries/injeção | Não aplica SQL; Firestore com queries limitadas (`limit <= 100/25`) onde lista |
| 11 | Variáveis de ambiente | Já tinha: segredos só em GitHub Secrets; nada sensível no repo |
| 12 | Rate limit | Parcial: quota de extrato do condômino (7 dias), gate de atualização. Rate limit de login é do Firebase |
| 13 | CORS | Não aplica: sem API própria exposta; demo FastAPI sem CORS liberado |
| 14 | Headers de segurança | Feito nesta rodada: CSP completa no portal; demo FastAPI com nosniff/frame/referrer/no-store. HSTS/X-Frame-Options reais dependem do host (Pages não permite header custom) |
| 15 | Cookies | Não aplica: sessão Firebase via token, sem cookie próprio |
| 16 | CSRF | Não aplica: sem cookie de sessão; escrita exige token Auth nas regras |
| 17 | Reset de senha | Já tinha: fluxo Firebase; não vaza existência de conta na UI |
| 18 | Upload | Já tinha: PDF validado por tamanho (≤900 KB) e assinatura base64 nas regras |
| 19 | Pagamentos | Já tinha: boleto/Pix via Cora, baixa interna idempotente, sem cartão no portal. Pix EMV persistido na projeção: risco aceito/pendente revisão |
| 20 | Debug em produção | Feito nesta rodada: docs/OpenAPI do demo FastAPI desligados |
| 21 | Dependências | Feito nesta rodada: Dependabot semanal (pip + Actions) nos dois repos |
| 22 | Pacotes maliciosos | Parcial: versões fixadas nos workflows de teste; Dependabot ajuda. Pin por SHA das actions: pendente |
| 23 | Arquivos expostos | Já tinha: sem .env/credencial/chave rastreado nos dois repos |
| 24 | Segredos no histórico git | Verificado nesta rodada: 0 padrões de chave privada/token no histórico dos dois repos (contagem, sem expor valores) |
| 25 | Chaves comprometidas | Sem evidência; rotação de segredos Cora/Firebase só se houver suspeita — pendente dele |
| 26 | Revisão de código | Já tinha: PRs com checks; branch protection: pendente dele (config do GitHub) |
| 27 | Testes | Já tinha: pytest (107+) + isolamento Firestore em emulador + checks do portal |

## Conflitos com decisões do Washington (mantidos)
- Master total sem restrição nos cadastros (menor privilégio pediria limitar).
- CPF completo nas fichas, legível por Master/Administrativo (checklist pediria mascarar/hash).
- E-mail do Master hardcoded nas regras (funciona, mas troca exige publicar regra nova).

## Pendentes dele / decisão
1. Cadastrar grupoisamig.com.br no reCAPTCHA/App Check e ativar enforcement.
2. MFA na conta Google do Master.
3. Branch protection na main dos dois repos.
4. Decidir fechar `residentFinanceScope` (fail-closed) após conferir escopos de todas as unidades.
5. Deploy automático das regras (PERMISSION_DENIED) — publicação segue manual com validação verde e releitura.
