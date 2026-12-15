# Instalar o JudHub na máquina (fases 0 e 1)

Estrutura no disco:

| Pasta | O que guarda | Vai para o GitHub? |
| --- | --- | --- |
| `C:\JudHub\app` | o código (cópia deste repositório) | sim, por PR |
| `C:\JudHub\dados` | arquivo de configuração (`.env`), banco provisório, arquivos gerados, relatórios exportados | nunca |
| `C:\00_DADOS_JUDICIALIZACAO` | bases consolidadas (já existe) | nunca |

Passos (uma vez):

1. `git clone https://github.com/atilarsantiago/JudHub_v2.git C:\JudHub\app`
2. `cd C:\JudHub\app` e `powershell -ExecutionPolicy Bypass -File scripts\instalar.ps1`
3. Se o PostgreSQL estiver instalado, preencha `JUDHUB_BANCO_SENHA` em `C:\JudHub\dados\.env` (o arquivo de configuração fica fora da pasta do código) e rode o passo 2 de novo. Sem PostgreSQL, a primeira partida usa um banco provisório em `C:\JudHub\dados`.
4. Criar o primeiro usuário: `.venv\Scripts\python.exe manage.py criar_usuario SEU_LOGIN "Seu Nome" --perfil Administrador`
5. Abrir: `powershell -File scripts\iniciar.ps1` e acessar http://127.0.0.1:8000

Quem já tinha instalado antes da regra de segredos: depois de atualizar o código, rode `scripts\instalar.ps1` de novo. Ele move o `.env` para `C:\JudHub\dados\.env` e liga os ganchos; sem isso a aplicação não sobe.

A aplicação confere, ao subir, que os ganchos do git estão ligados: o `git` precisa estar instalado e a aplicação deve rodar com o mesmo usuário dono da pasta do código.

Regra de segredos: veja `docs/SEGREDOS.md`.

Uso interno · Átila Rodrigues Santiago · versão 0.2
