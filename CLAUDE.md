# JudHub: regras para quem mexe neste repositório

- Aplicação web da Judicialização (Django 6.1, PostgreSQL; motor gerencial em Python com Parquet/DuckDB). Plano: documento "Plano da aplicação web do motor gerencial da Judicialização".
- Escrever em português, sem siglas sem explicação nos textos que o usuário vê. Rodapé de toda página e relatório: "Uso interno · Átila Rodrigues Santiago · versão".
- NUNCA enviar ao GitHub: dados (bases, CSV, Excel, Parquet, pickles), banco, `.env`, senhas, chaves, relatórios exportados, registros. Dados ficam fora da pasta do código (`C:\JudHub\dados`, `C:\00_DADOS_JUDICIALIZACAO`). Rode `.venv\Scripts\python.exe scripts\verificar_envio.py` antes de todo commit (o gancho `.githooks/pre-commit` faz isso; ligar com `git config core.hooksPath .githooks`).
- Toda mudança: ramo próprio -> PR -> verificação do GitHub -> rotina de auditoria (modelo do PR) -> merge pelo dono. Nada direto no `main`.
- Testes com as BASES REAIS, rodados na máquina (teste de ouro do motor). Não criar dados de processos falsos. Testes que vão ao GitHub não leem dados.
- Perfis (contas/perfis.py) e permissões: conferir sempre no servidor (`permission_required` / `has_perm`), nunca só escondendo botão.
- Registro de auditoria (auditoria/models.py `registrar`): entrada, senha errada, bloqueio, saída, busca, ficha, exportação, carga, rodada do motor, mudança de usuário/perfil. Navegação comum não é registrada. O registro não é alterado nem apagado.
- Senha: mínimo 8 caracteres, sem outras exigências, sem segundo fator (decisão do dono). Bloqueio após 5 erros; sessão expira em 12 h sem uso.
- Regras do motor (regras.py) não são reescritas: só mudam por PR com teste de ouro e explicação de qualquer número que mudar.
