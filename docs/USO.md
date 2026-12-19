# Como usar o FarolJud (MVP 1)

O FarolJud se chamava JudHub. Só o nome que aparece mudou: a pasta continua `C:\JudHub` e os nomes técnicos também.

Uso interno, só nesta máquina. Instalação: `docs/INSTALAR.md`.

## Abrir e fechar

1. Abrir: dois cliques no ícone **Abrir FarolJud** da área de trabalho. Ele liga o banco (PostgreSQL) e a aplicação, se estiverem desligados, e abre o navegador em http://127.0.0.1:8000. Os ícones são criados na instalação da máquina e ficam fora do código. Sem o ícone: `powershell -ExecutionPolicy Bypass -File C:\JudHub\app\scripts\iniciar.ps1`.
2. Entrar com seu usuário e senha.
3. Fechar: fechar a janela minimizada do FarolJud na barra de tarefas (ou Ctrl+C nela). O banco continua ligado até desligar o computador; não atrapalha. Com a volta automática (item 4), o FarolJud volta em até 15 minutos.
4. Volta automática: a instalação cria a tarefa agendada do Windows **FarolJud - manter no ar**, só do seu usuário (sem
   administrador). Ao entrar na sessão do Windows, ao desbloquear a tela e a cada 15 minutos, ela confere se o FarolJud, o
   banco e o agendador estão no ar; se algum tiver caído (por exemplo depois de sair da sessão), religa só o que caiu, sem
   abrir um segundo FarolJud (o atalho e a volta automática nunca ligam dois FarolJud ao mesmo tempo). Se o FarolJud não
   conseguir ligar, a janela minimizada mostra o motivo e, enquanto ela estiver aberta, a volta automática não abre outra
   por 1 hora. A tarefa é criada
   no fim do `instalar_postgres.ps1` (ou pelo `instalar.ps1`, quando o PostgreSQL já está em uso). Quando está tudo no ar, não faz nada. O que ela fez fica em `C:\JudHub\dados\motor\manter_no_ar.txt`.
   Por isso, se você fechar o FarolJud de propósito, ele volta em até 15 minutos. Para desligar a volta automática:
   `powershell -ExecutionPolicy Bypass -File C:\JudHub\app\scripts\volta_automatica.ps1 -Remover` (para ligar de novo, o
   mesmo comando sem `-Remover`). Com o computador desligado ou sem ninguém na sessão, nada roda.

## Primeiro administrador (uma vez)

O primeiro usuário não tem quem o crie pela tela. Use o ícone **FarolJud - criar meu usuário** da área de trabalho: ele pede login e nome e depois a senha duas vezes, sem mostrar. O perfil é Administrador. Sem o ícone, na pasta `C:\JudHub\app`:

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
| Acompanhamento da Judicialização | completo (pessoas e processos) | completo (pessoas e processos) | só totais, sem nomes nem números de processo |
| Baixar o acompanhamento em HTML | completo | completo | só totais |
| Busca de processos e ficha | sim, com nomes | sim, com nomes | não |
| Atualizar os dados | sim | sim | não |
| Usuários e registro de auditoria | sim | não | não |
| Trocar minha senha | sim | sim | sim |

A ficha do processo só abre para quem pode ver dados pessoais: mesmo as categorias (objeto, área, tipo de solicitação) podem revelar a condição de saúde. Um usuário criado só com a busca vê o número, a pasta e as fontes, mas não abre a ficha.

## Página inicial

Mostra a data de cada base usada na última rodada, quando ela foi gerada e os atalhos do seu perfil. Para quem vê os
painéis, mostra também os números principais da Judicialização no período escolhido (processos, concluídos, em aberto,
sem distribuição), as mudanças desde a rodada anterior e quando cada fonte mudou pela última vez.

## Filtro de período

Na tela **Acompanhamento** escolha **Desde 2022** (padrão) ou um ano. A escolha fica guardada enquanto você estiver
conectado e vale para a página inicial e para o acompanhamento. O período conta pela data da liminar do processo na
planilha:

- **Desde 2022** inclui os processos sem data da liminar (por exemplo, os que só estão no Kanban ou no Acervo) e deixa de
  fora os com data anterior a 2022 (provável erro de digitação). A tela diz quantos são.
- Um ano mostra só os processos com data da liminar naquele ano.

O que não segue o filtro tem a etiqueta **não segue o filtro de período**: o painel gerencial (que tem os próprios
recortes por ano, desde 2022, e cujo filtro "Decisão de (mês)" abre em janeiro do ano corrente; para ver desde 2022, escolha
"Desde jan/22" no filtro), a busca de processos, a situação das fontes e o histórico das rodadas.

## Acompanhamento da Judicialização

Menu **Acompanhamento**. Montado a cada rodada do motor, com um registro por processo e a mesma regra do painel
(setor da linha mais recente; concluído se alguma linha diz Jurídico/Concluído). A tela confere sozinha os totais por
setor com o painel gerencial da mesma rodada e avisa se não baterem.

- Cartões: processos, concluídos, em aberto, distribuídos, sem distribuição, sem responsável, cadastrados no ProJuris.
- Por esteira (aba da planilha) e em aberto por setor, com o input mais antigo e as pendências mais comuns.
- Pessoas: responsáveis pelo monitoramento e pela distribuição e analistas de qualidade (só com a permissão de ver nomes
  da equipe; a Gestão não vê).
- Onde a planilha, o ProJuris e a PBL não concordam (com a lista de processos para quem pode ver dados de processos).
- Etapas do Kanban, o que mudou desde a rodada anterior (entrou, saiu, concluiu, reabriu, mudou de setor, foi
  distribuído, trocou de responsável, cadastrado no ProJuris) e o histórico das rodadas.
- **Baixar HTML** grava o que você está vendo num arquivo que abre sem o FarolJud e fica no registro de auditoria. Nomes e
  números de processo só vão no arquivo de quem também pode exportar com nomes; o rodapé do arquivo diz o que ficou de
  fora.

## Painel gerencial

- Menu **Painel gerencial**. O painel é o mesmo do arquivo HTML que já era usado, gerado pelo motor com as bases da última rodada.
- **Baixar HTML** grava o arquivo no seu computador e fica no registro de auditoria. O botão baixa a mesma versão que você está vendo.
- Os números são os mesmos do teste de ouro (comparação chave por chave com o script original).
- O filtro "Decisão de (mês)" abre em janeiro do ano corrente (em janeiro, até chegar decisão do ano novo, fica em janeiro do
  ano anterior); um aviso no topo diz o período. Na versão interna dá para mudar o filtro (por exemplo, "Desde jan/22"); a
  versão só com totais da Gestão não tem filtros e mostra o período padrão da data da rodada.

## Busca e ficha do processo

- Menu **Busca de processos**. Digite o número do processo (com ou sem pontuação), a pasta ou parte do número, com pelo menos 3 dígitos. Nomes não são aceitos.
- O número de um desdobramento (recurso, cumprimento de sentença) ou de origem também acha o processo da pasta, e a lista diz por qual número achou. Parte desse número, a partir de 5 dígitos. Enquanto a carga desses números não estiver completa, a tela avisa quando não acha nada.
- A ficha junta: ProJuris (posição oficial), liminares como estão no painel, todo o dinheiro do processo, a linha do tempo (andamentos e valores),
  os números ligados à pasta, requisições, PBL e planilha da Judicialização.
- O dinheiro vem separado em **Ligado**, **Ligável** (ligação provável, a conferir) e **Sem ligação** (aviso do banco com número do processo, sem pasta), e
  mostra quanto das garantias e liberações o painel conta. Vem das tabelas do ProJuris ([BASE_PROJURIS.md](BASE_PROJURIS.md)); se elas não tiverem a pasta ou não
  responderem, a ficha mostra as tabelas de antes.
- Quando as fontes divergem, vale o ProJuris.
- Cada busca (só os dígitos) e cada ficha aberta ficam no registro de auditoria.

## Atualizar os dados

**Automático (agendador).** O ícone **Abrir FarolJud** liga também a atualização automática, que segue sozinha sem
navegador. Ela confere cada fonte de dados no intervalo configurado (a planilha da Judicialização a cada 30 minutos). Quando
uma fonte mudou, copia a versão nova para `C:\JudHub\dados`, converte com as mesmas regras da consolidação e roda o motor.
Sem mudança, nada roda. As fontes só são lidas: nada é gravado nelas.

**Na hora.** Menu **Atualizar os dados**, botão **Atualizar agora**: roda o motor com as bases que já estão no FarolJud
(3 a 5 minutos). Para buscar antes uma fonte, use **Conferir agora** em **Fontes de dados**.

- Só roda uma coisa de cada vez: conferência das fontes ou rodada do motor. Enquanto roda, as telas mostram a rodada anterior;
  a nova só aparece quando termina inteira.
- Se as bases mudarem no meio, a rodada falha de propósito e roda de novo na próxima conferência.

## Fontes de dados (Administrador)

Menu **Fontes de dados**: de onde vem cada base e de quanto em quanto tempo é conferida.

- **Formato planilha:** um arquivo .xlsx, ou a pasta onde ele fica (vale o mais recente que case com o padrão, ex.: `*.xlsx`).
  Para a planilha no SharePoint, sincronize a pasta pelo OneDrive (botão "Sincronizar") e use o caminho dela no computador.
- **Formato bases prontas:** uma pasta de bases já convertidas (as `prontas` da consolidação: ProJuris, PBL, deliberação).
- Intervalo de 5 minutos a 7 dias; fonte inativa não é conferida. A tela mostra a última conferência, a última mudança, erros e
  as últimas rodadas disparadas, e se a atualização automática está ligada.
- Só uma fonte ativa de cada tipo e formato. Toda mudança de fonte fica no registro de auditoria. As cópias de planilha
  ficam 7 dias em `C:\JudHub\dados\fontes`.
- O motor nunca lê um conjunto pela metade: a planilha é convertida à parte e só entra inteira; se a conversão falhar, o
  painel continua com as bases anteriores e a fonte mostra o erro. Se a atualização parar no meio (computador desligado),
  ela é refeita na próxima passada e o motor espera.
- Uma fonte só deixa de "aguardar a rodada do motor" quando uma rodada termina bem. Se a rodada falhar, o agendador tenta
  de novo depois de 1 hora (ou use **Atualizar agora**).
- Base que sai de uma pasta de bases prontas também sai do FarolJud (fica guardada 7 dias em `C:\JudHub\dados\fontes\removidos`),
  mas só se continuar sumida por 5 minutos; a última base de cada tabela nunca sai, e se sumir muita coisa de uma vez a
  conferência dá erro e nada muda (pasta do OneDrive sincronizando pela metade, por exemplo).
- Se faltar algum sistema nas bases do FarolJud (ProJuris, PBL, planilha, deliberação), a tela de fontes avisa: o motor
  continua com as bases da consolidação e não roda sozinho até completar.
- Rodadas antigas do motor (cerca de 200 MB cada) saem sozinhas: ficam as 6 mais recentes e a última de cada dia dos
  últimos 14 dias. Os detalhes de falha do motor (pasta dados\motor\erros, que podem ter texto das bases) saem depois de
  7 dias.

## Registro de auditoria

Entradas, buscas, fichas, exportações e rodadas ficam registradas e não podem ser alteradas nem apagadas, nem pelo banco. O Administrador consulta em **Administração**.

## Se algo der errado

- "Ainda não há painel": rode **Atualizar os dados**.
- A atualização deu erro: o detalhe fica em `C:\JudHub\dados\motor\execucoes\` (arquivo com a data e hora).
- A página não abre: use de novo o ícone **Abrir FarolJud**.
- Esqueceu a senha: fale com o Administrador, que redefine em **Usuários**.

FarolJud · Uso interno · Átila Rodrigues Santiago · versão 0.6
