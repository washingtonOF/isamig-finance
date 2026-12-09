# IsaMig Finance
Protótipo local exclusivamente com dados fictícios. Não conecta ao banco. Não inserir dados reais nem expor à internet.

Execute `pip install -r requirements.txt` e `uvicorn main:app --host 127.0.0.1` e abra http://127.0.0.1:8000. Testes: `pytest -q`.

### Pepper de documentos (CPF/CNPJ)

Identificadores de documento são HMAC-SHA-256 com pepper
(`document_hash.py`). Para rodar os syncs localmente ou em workflow,
configure `CPF_PEPPER` com um valor longo e aleatório vindo do cofre de
segredos — nunca commite esse valor. Sem ele, o código falha
explicitamente em vez de gravar chaves sem pepper.

Os testes usam um pepper de teste definido em `conftest.py`; ele não é
um segredo e nunca deve ser usado fora dos testes. Para rodar a migração
de dados existentes, veja `scripts/migrate_remove_plaintext_cpf.py`
(dry-run por padrão, exige backup verificado).

Próximas etapas: validar documentação Cora, implementar adaptador sandbox mTLS, autenticação, persistência e conciliação. Nunca armazenar credenciais no Git.

### Execução de workflows com credenciais

As rotinas que usam credenciais da Cora ou do Firebase executam apenas na branch `main`. Rotinas recorrentes mantêm seus agendamentos. Consultas manuais usam `workflow_dispatch` na branch padrão. Testes de conta exigem `FIREBASE_TEST_PROJECT_ID` e `FIREBASE_TEST_SERVICE_ACCOUNT` de um projeto separado. Os workflows de teste recusam explicitamente o projeto financeiro de produção.
