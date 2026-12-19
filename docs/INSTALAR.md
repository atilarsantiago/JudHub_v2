# Instalar o FarolJud na máquina (fases 0 e 1)

Estrutura no disco:

| Pasta | O que guarda | Vai para o GitHub? |
| --- | --- | --- |
| `C:\JudHub\app` | o código (cópia deste repositório) | sim, por PR |
| `C:\JudHub\dados` | arquivo de configuração (`.env`), banco PostgreSQL (`postgres`), senhas geradas (`segredos`), rodadas do motor, banco provisório antigo (`arquivo`) | nunca |
| `C:\JudHub\postgres` | programas do PostgreSQL | nunca |
| `C:\00_DADOS_JUDICIALIZACAO` | bases consolidadas (já existe) | nunca |

Passos (uma vez):

1. `git clone https://github.com/atilarsantiago/JudHub_v2.git C:\JudHub\app`
2. `cd C:\JudHub\app` e `powershell -ExecutionPolicy Bypass -File scripts\instalar.ps1`
3. Banco PostgreSQL: `powershell -ExecutionPolicy Bypass -File scripts\instalar_postgres.ps1`. Não precisa de administrador nem de instalador do Windows:
   - baixa o pacote oficial do PostgreSQL 17 (cerca de 370 MB; ou use `-Zip CAMINHO` com o pacote já baixado) e descompacta em `C:\JudHub\postgres`;
   - cria o banco em `C:\JudHub\dados\postgres`, que só aceita conexão desta máquina;
   - gera as senhas sem mostrá-las: a do usuário `judhub` vai só para `C:\JudHub\dados\.env`, e a do administrador do banco só para `C:\JudHub\dados\segredos` (pasta só deste usuário do Windows);
   - passa os usuários e o registro de auditoria do banco provisório (SQLite), se existir, para o PostgreSQL e guarda o arquivo antigo em `C:\JudHub\dados\arquivo`, sem apagar (feche a aplicação antes);
   - deixa `C:\JudHub\dados` e `C:\JudHub\postgres` acessíveis só ao seu usuário do Windows;
   - o usuário `judhub` do banco pode criar banco, para o `manage.py test` montar o banco de teste dele.
   Pode rodar de novo: cada passo pula o que já está feito. O PostgreSQL não fica como serviço do Windows: o `iniciar.ps1` liga o banco quando precisa. No fim, cria a tarefa agendada **FarolJud - manter no ar** (só do seu usuário, sem administrador), que religa o FarolJud se ele cair; veja "Volta automática" no `docs/USO.md`.
4. Criar o primeiro usuário: `.venv\Scripts\python.exe manage.py criar_usuario SEU_LOGIN "Seu Nome" --perfil Administrador`
5. Abrir: `powershell -ExecutionPolicy Bypass -File scripts\iniciar.ps1` (liga o PostgreSQL, se estiver desligado, e a aplicação) e acessar http://127.0.0.1:8000. Para fechar, Ctrl+C na janela (fecha a aplicação, que a volta automática religa em até 15 minutos; o PostgreSQL continua ligado até desligar o computador). Usuários precisam entrar de novo depois da troca de banco; tentativas de login e histórico da tela de administração não passam, e os horários do registro de auditoria passam com precisão de milissegundos.

Quem já tinha instalado antes da regra de segredos: depois de atualizar o código, rode `scripts\instalar.ps1` de novo. Ele move o `.env` para `C:\JudHub\dados\.env` e liga os ganchos; sem isso a aplicação não sobe.

Ao atualizar o código de uma instalação que já tinha a volta automática, rode uma vez `powershell -ExecutionPolicy Bypass -File scripts\volta_automatica.ps1`: ela troca a tarefa antiga "JudHub - manter no ar" pela "FarolJud - manter no ar". Os ícones da área de trabalho ficam fora do código: renomeie-os para **Abrir FarolJud** e **FarolJud - criar meu usuário** (os destinos não mudam).

A aplicação confere, ao subir, que os ganchos do git estão ligados: o `git` precisa estar instalado e a aplicação deve rodar com o mesmo usuário dono da pasta do código.

Regra de segredos: veja `docs/SEGREDOS.md`.

## Motor gerencial e teste de ouro

O motor é uma cópia das regras e do motor do painel gerencial (`motor/nucleo`). A origem e as mudanças de encaixe estão em `motor/ORIGEM.md`. Ele lê as bases prontas mais recentes de `JUDHUB_PASTA_BASES\prontas` e o histórico do painel de auditoria mais recente (`JUDHUB_HISTORICO_PAINEL`; se vazio, `Downloads\Painel Judicializacao`).

- **Rodar o motor:** `.venv\Scripts\python.exe manage.py rodar_motor`
  - Grava em `C:\JudHub\dados\motor\<data_hora>\dados.json` e `resumo.json`.
  - Roda sempre em modo determinístico: 1 núcleo do DuckDB e ordem fixa, o mesmo modo do teste de ouro. Duas rodadas sobre as mesmas bases dão resultado idêntico, fora o horário de geração. Se o motor deixar de pedir o ajuste de núcleos que o invólucro corrige, a rodada falha em vez de seguir com vários núcleos. Não há opção para rodar de outro jeito, porque a consistência dos números vem antes da velocidade.
  - Leva de 2 a 3 minutos (medido em 15/12/2026: duas rodadas seguidas, 152 s e 148 s).
  - A rodada fica no registro de auditoria, com quem rodou, quando, as datas das bases, a duração e o resultado.
  - Para dizer quem rodou: `--usuario LOGIN`. Para usar outro histórico: `--historico ARQUIVO`.
- **Teste de ouro:** `.venv\Scripts\python.exe manage.py teste_de_ouro`
  - Roda o motor do FarolJud e o script original (`C:\00_DADOS_JUDICIALIZACAO\codigo\gerencial_dados.py`) sobre as mesmas bases e compara os dois resultados chave por chave. Só o horário de geração é ignorado.
  - Passa só se forem idênticos.
  - Mostra os totais principais: casos, casos Cível, bloqueio 2026 de todas as naturezas e despesamento Cível 2026.
  - O relatório fica em `C:\JudHub\dados\teste_de_ouro\`.
  - Leva cerca de 8 minutos. O Windows pode pôr programas sem janela em modo de economia (a mesma conta leva até 3 vezes o tempo); cada processo do FarolJud pede para ficar de fora (`judhub/desempenho.py`).
- **Temporários:** ficam só em `C:\JudHub\dados\tmp` e são apagados no fim. Nada é gravado na pasta das bases, em Downloads, no OneDrive ou no Drive.
- **Testes do código:** `manage.py test` também roda o motor com as bases reais quando a pasta das bases existe (mais 2 a 5 minutos). No GitHub, sem bases, esse teste é pulado.

FarolJud · Uso interno · Átila Rodrigues Santiago · versão 0.2
