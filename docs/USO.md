# Como usar o JudHub (MVP 1)

Uso interno, só nesta máquina. Instalação: `docs/INSTALAR.md`.

## Abrir e fechar

1. Abrir: `powershell -ExecutionPolicy Bypass -File C:\JudHub\app\scripts\iniciar.ps1`. Ele liga o banco (PostgreSQL), se estiver desligado, e a aplicação.
2. No navegador: http://127.0.0.1:8000 e entrar com seu usuário e senha.
3. Fechar: Ctrl+C na janela do PowerShell. O banco continua ligado até desligar o computador; não atrapalha.

## Primeiro usuário (uma vez)

Cada pessoa cria a própria senha. Na pasta `C:\JudHub\app`:

```
.venv\Scripts\python.exe manage.py criar_usuario SEU_LOGIN "Seu Nome" --perfil Administrador
```

O comando pede a senha duas vezes, sem mostrar. Os outros usuários podem ser criados do mesmo jeito (`--perfil "Analista da Judicialização"` ou `--perfil Gestão`) ou pela tela de Administração.

## O que cada perfil vê

| Tela | Administrador | Analista | Gestão |
| --- | --- | --- | --- |
| Painel gerencial | versão interna (com casos) | versão interna (com casos) | só a versão com totais |
| Baixar o painel em HTML | sim | sim | sim (versão com totais) |
| Busca de processos e ficha | sim, com nomes | sim, com nomes | não |
| Atualizar os dados | sim | sim | não |
| Registro de auditoria e usuários | sim | não | não |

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
- A página não abre: confira se a janela do `iniciar.ps1` está aberta.

Uso interno · Átila Rodrigues Santiago · versão 0.3
