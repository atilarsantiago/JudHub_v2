# Como usar o JudHub (MVP 1)

Uso interno, só nesta máquina. Instalação: `docs/INSTALAR.md`.

## Abrir e fechar

1. Abrir: dois cliques no ícone **Abrir JudHub** da área de trabalho. Ele liga o banco (PostgreSQL) e a aplicação, se estiverem desligados, e abre o navegador em http://127.0.0.1:8000. Os ícones são criados na instalação da máquina e ficam fora do código. Sem o ícone: `powershell -ExecutionPolicy Bypass -File C:\JudHub\app\scripts\iniciar.ps1`.
2. Entrar com seu usuário e senha.
3. Fechar: fechar a janela minimizada do JudHub na barra de tarefas (ou Ctrl+C nela). O banco continua ligado até desligar o computador; não atrapalha.

## Primeiro administrador (uma vez)

O primeiro usuário não tem quem o crie pela tela. Use o ícone **JudHub - criar meu usuário** da área de trabalho: ele pede login e nome e depois a senha duas vezes, sem mostrar. O perfil é Administrador. Sem o ícone, na pasta `C:\JudHub\app`:

```
.venv\Scripts\python.exe manage.py criar_usuario --perfil Administrador -- SEU_LOGIN "Seu Nome"
```

## Usuários (Administrador)

Os demais usuários são criados pelo Administrador em **Usuários** (menu do alto ou página inicial). Não há cadastro pela internet nem envio de senha por e-mail.

- **Criar usuário:** login (sem espaços), nome, perfil e uma senha provisória de no mínimo 8 caracteres. Passe a senha pessoalmente.
- **Alterar:** trocar o perfil, desativar ou ativar e redefinir a senha (nova senha provisória).
- Usuário não é apagado, só desativado: o registro de auditoria continua mostrando o que ele fez.
- O Administrador não pode desativar a si mesmo nem tirar o próprio perfil Administrador, e ninguém tira o último Administrador ativo. A própria senha ele troca em **Trocar minha senha**. Contas técnicas do sistema não são alteradas nessa tela.
- A tela **Administração** só consulta os usuários e o registro de auditoria; alterações são feitas em **Usuários**.
- A senha nunca aparece na tela nem no registro de auditoria; a mudança (criou, ativou, trocou o perfil, redefiniu a senha) fica registrada.

## Minha senha

- **Trocar minha senha:** link no alto da página, para todo usuário. Pede a senha atual e a nova duas vezes. Quem está com senha provisória vê um aviso na página inicial sugerindo a troca; não é obrigatório.
- **Esqueci minha senha:** link na tela de entrada. A senha só é trocada pelo Administrador, pessoalmente; a página mostra o contato dele. O contato fica no arquivo de configuração da máquina (`JUDHUB_CONTATO_SENHA` em `C:\JudHub\dados\.env`), fora do código.

## O que cada perfil vê

| Tela | Administrador | Analista | Gestão |
| --- | --- | --- | --- |
| Painel gerencial | versão interna (com casos) | versão interna (com casos) | só a versão com totais |
| Baixar o painel em HTML | sim | sim | sim (versão com totais) |
| Busca de processos e ficha | sim, com nomes | sim, com nomes | não |
| Atualizar os dados | sim | sim | não |
| Usuários e registro de auditoria | sim | não | não |
| Trocar minha senha | sim | sim | sim |

A ficha do processo só abre para quem pode ver dados pessoais: mesmo as categorias (objeto, área, tipo de solicitação) podem revelar a condição de saúde. Um usuário criado só com a busca vê o número, a pasta e as fontes, mas não abre a ficha.

## Página inicial

Mostra a data de cada base usada na última rodada, quando ela foi gerada e os atalhos do seu perfil.

## Painel gerencial

- Menu **Painel gerencial**. O painel é o mesmo do arquivo HTML que já era usado, gerado pelo motor com as bases da última rodada.
- **Baixar HTML** grava o arquivo no seu computador e fica no registro de auditoria. O botão baixa a mesma versão que você está vendo.
- Os números são os mesmos do teste de ouro (comparação chave por chave com o script original).

## Busca e ficha do processo

- Menu **Busca de processos**. Digite o número do processo (com ou sem pontuação), a pasta ou parte do número, com pelo menos 3 dígitos. Nomes não são aceitos.
- A ficha junta: ProJuris (posição oficial), liminares como estão no painel, bloqueios e liberações, últimos andamentos, PBL e planilha da Judicialização. Quando as fontes divergem, vale o ProJuris.
- Cada busca (só os dígitos) e cada ficha aberta ficam no registro de auditoria.

## Atualizar os dados

1. Atualize antes as bases prontas em `C:\00_DADOS_JUDICIALIZACAO\prontas`, como hoje.
2. Menu **Atualizar os dados**, botão **Atualizar agora**. O motor roda em segundo plano (3 a 5 minutos) e a página mostra "rodando", "terminou" ou "erro".
3. Só roda uma atualização de cada vez. Enquanto roda, as telas continuam mostrando a rodada anterior; a nova só aparece quando termina inteira.
4. Se as bases mudarem no meio, a rodada falha de propósito: espere a cópia terminar e clique de novo.

## Registro de auditoria

Entradas, buscas, fichas, exportações e rodadas ficam registradas e não podem ser alteradas nem apagadas, nem pelo banco. O Administrador consulta em **Administração**.

## Se algo der errado

- "Ainda não há painel": rode **Atualizar os dados**.
- A atualização deu erro: o detalhe fica em `C:\JudHub\dados\motor\execucoes\` (arquivo com a data e hora).
- A página não abre: use de novo o ícone **Abrir JudHub**.
- Esqueceu a senha: fale com o Administrador, que redefine em **Usuários**.

Uso interno · Átila Rodrigues Santiago · versão 0.4
