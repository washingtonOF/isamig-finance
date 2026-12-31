# Prova de aceite — ativado em 31/12/2026

Aceite de Termos de Uso + Política de Privacidade (versão 1.0-2026-12-31) exigido no primeiro acesso de todos os perfis, inclusive Master. Modal com links para leitura e caixinha de aceite; aceitar/recusar grava em `terms_acceptances/{uid}` (estado atual) e `terms_acceptance_events` (histórico imutável) com uid, e-mail, versões, decisão e data/hora do servidor. Recusa bloqueia o conteúdo e permite reconsiderar ou sair; aceite não repete, salvo nova versão. Regras: leitura do próprio usuário ou Master, escrita validada só do próprio uid com e-mail verificado, histórico sem edição/exclusão. Consentimento opcional (WhatsApp) segue separado.

Rollout: o portal só exige o aceite depois que as regras novas forem publicadas no Firebase; antes disso a leitura é negada e o acesso segue como antes, sem travar ninguém.
