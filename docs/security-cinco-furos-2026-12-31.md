# Auditoria: 5 furos (2026-12-31)

1. Chave no frontend: apiKey Firebase é identificador público, não segredo; segredos Cora/Firebase ficam em GitHub Secrets. Proteção real = regras + App Check (pendente domínio/enforcement).
2. Banco aberto: Firestore fechado por padrão (`/{document=**}` deny), e-mail verificado e aprovação exigidos.
3. IDOR: testes de isolamento provam condômino não lê outra unidade (ficha, financeiro, avisos), listas, users, coleções Cora/registro/vínculos nem coleção desconhecida.
4. Upload: só Master/Administrativo publica PDF; frontend exige assinatura %PDF-x.y + %%EOF e até 675 KB; regras exigem base64 com cabeçalho PDF e teto de tamanho. Testes cobrem falso e oversized.
5. Login sem limite: Firebase Auth aplica rate limit no servidor (auth/too-many-requests tratado); portal adiciona cooldown progressivo persistido na sessão após falhas e cooldown em cadastro/reset/reenvio. App Check/reCAPTCHA segue pendente de cadastro do domínio e enforcement pelo dono.

Decisões do dono mantidas: Master total e CPF completo nas fichas. Nenhuma regra alterada/publicada nesta rodada.
