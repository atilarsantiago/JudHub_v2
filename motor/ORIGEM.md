# Origem do motor (motor/nucleo)

As regras e o motor gerencial são **cópias** dos arquivos que geram o painel gerencial v20/v21, na pasta
`C:\00_DADOS_JUDICIALIZACAO\codigo` do notebook. As regras não foram reescritas. Toda mudança futura nas regras é feita por PR,
com teste de ouro e explicação de qualquer número que mudar.

Copiados em 15/12/2026. `gerencial_dados.py` e `gerencial_template.html` foram trocados em 16/12/2026 pela versão com
histórico desde 2022 e, no mesmo dia, junto com `regras.py`, pela versão com os conceitos do jurídico e a nova leitura do número
do processo; à noite, pela versão com o "ainda preso" em dois números (veja as atualizações de 16/12/2026 no fim).

| Arquivo | md5 do original | md5 da cópia | Situação |
| --- | --- | --- | --- |
| `regras.py` | `ac2e6819301a7c77404aa7edb126bc4e` | `ac2e6819301a7c77404aa7edb126bc4e` | cópia exata |
| `areas.py` | `8c1335638cab78934914361a08fe768a` | `8c1335638cab78934914361a08fe768a` | cópia exata |
| `gerencial_dados.py` | `06d3cfdccbe5938611facea3b85fee2e` | `451bbcf545de62b835b97c7d40a8eee6` | 4 mudanças de encaixe (abaixo) e o corte dos bloqueios pela data das garantias (seção de 18/12/2026) |
| `pbl_diarios.py` | `7ae261cfa7d1988c437dd3116733e793` | `33faaf40b08d1e01e4d99c7f96660652` | 1 mudança de encaixe: a pasta `prontas/` vem do comando (variável `JUDHUB_MOTOR_PRONTAS`); veja a seção de 17/12/2026 (madrugada) |
| `gerencial_template.html` | `0be88f4fd61458c8af97bf11502eea59` | `c517404e00686290336a22c9bbd2bfc6` | 1 texto de exemplo trocado (abaixo), em `motor/templates/motor/` |
| `gerencial_xlsx.js` | `4fd040333df90b074c4c5466fbd899aa` | `4fd040333df90b074c4c5466fbd899aa` | cópia exata, em `motor/static/motor/` |
| `externo_estatico.py` | `c9be1df841a0d76c3d2789fbef938f3f` | `c9be1df841a0d76c3d2789fbef938f3f` | cópia exata, em `motor/` |
| `ia_processos.py` | `f333ac577953bb70ae0a548677407438` | `f333ac577953bb70ae0a548677407438` | cópia exata (17/12/2026, versão com os prazos) |
| `processos_por_base.py` | `dc2398b0409287c7b8dafa18c062a854` | `5355960593be22345ca77a7a9a50ca4f` | `montar.py` adaptado (encaixe), em `motor/`; md5 da origem = texto recebido (o original `0b520e13…` sem as 4 linhas finais de `print`); veja a seção de 17/12/2026 |

`gerencial_dados.py` só importa, além das bibliotecas (duckdb, pandas, numpy), `areas` e `regras`. O modelo do painel
(`gerencial_template.html`) e o gerador de Excel (`gerencial_xlsx.js`), copiados em 15/12/2026 (à noite), são usados por
`motor/painel.py`, que monta o HTML do mesmo jeito que o `gerencial.py` original (veja abaixo). Os outros arquivos da pasta
`codigo` (conversão das bases, versão externa só com totais) não fazem parte do JudHub.
`motor/nucleo/__init__.py` é novo e vazio.

O md5 da cópia é conferido pelo teste `motor.tests.CopiasTest`. Se um arquivo mudar sem atualizar esta tabela, o teste falha.

## Mudanças de encaixe em gerencial_dados.py

As mudanças tratam só de onde ler e gravar. Nenhuma linha de cálculo mudou.

```diff
@@ linha 21: caminho de bibliotecas do ambiente antigo (não existe no JudHub; as bibliotecas vêm do .venv)
-sys.path.insert(0, os.path.expanduser('~/py'))
@@ linha 24: pasta das bases prontas vem do comando (antes: pasta vizinha à do script)
-... PR = os.path.join(PASTA, 'prontas')
+... PR = os.environ['JUDHUB_MOTOR_PRONTAS']   # JudHub: pasta prontas/ vem do comando (era PASTA/prontas)
@@ linha 27: histórico do painel de auditoria passa a ser obrigatório (antes: padrão em ~/mnt/Downloads/...)
-HIST = sys.argv[2] if len(sys.argv) > 2 else os.path.expanduser('~/mnt/Downloads/Painel Judicializacao/historico.csv.gz')
+HIST = sys.argv[2]   # JudHub: histórico do painel de auditoria é obrigatório (era padrão em ~/mnt/Downloads)
@@ linha 42 do original: pasta temporária do DuckDB vem do comando (antes: ~/conv_tmp)
-c.execute(f"SET temp_directory='{os.path.expanduser('~/conv_tmp')}'")
+c.execute(f"SET temp_directory='{os.environ['JUDHUB_MOTOR_TMP']}'")   # JudHub: temporários na pasta do comando (era ~/conv_tmp)
```

- **Saída:** continua sendo o 1º argumento. O motor grava `SAIDA.parcial` e troca pelo nome final, sem nenhum outro arquivo.
  Ele não grava pickle nem cópia extra, então não houve nada a tirar.
- **Variáveis:** `JUDHUB_MOTOR_PRONTAS` e `JUDHUB_MOTOR_TMP` são preenchidas por `motor/execucao.py`, a partir de
  `JUDHUB_PASTA_BASES\prontas` e `JUDHUB_PASTA_DADOS\tmp\...`.

## Como o original roda no teste de ouro

O `teste_de_ouro` roda o script original sem mudar nada nele.

- **Bases:** o original lê `prontas` ao lado da sua própria pasta, que é a mesma pasta das bases que a cópia lê.
- **Temporários:** a "casa" do usuário (`USERPROFILE`/`HOME`) aponta para a pasta temporária do JudHub, então o `~/conv_tmp`
  do original fica dentro de `C:\JudHub\dados\tmp`.
- **Pasta das bases:** o Python roda com `-B`, para não criar `__pycache__` na pasta das bases.

## Ordem fixa em toda rodada (motor/determinista.py)

O motor pede ao DuckDB 4 núcleos e `preserve_insertion_order=false`. Com isso, uma consulta sem ORDER BY (por exemplo
`SELECT DISTINCT evento`) devolve as linhas em ordem diferente a cada rodada. Os totais conferidos não mudaram, mas mudam a ordem das
listas e os códigos dos dicionários. Na primeira tentativa, o original comparado com a cópia acusou 446 mil diferenças, todas
de posição, com os totais iguais.

Por isso o teste de ouro roda **os dois lados** pelo mesmo invólucro, `motor/determinista.py`:
- logo depois do SET do motor, o invólucro troca para 1 núcleo e `preserve_insertion_order=true`;
- `PYTHONHASHSEED=0` fixa a ordem dos conjuntos do Python.

Nem o script nem as regras mudam: só a execução fica determinística. Com isso, os dois JSON saem idênticos, fora o horário de
geração.

**O `rodar_motor` do dia a dia roda SEMPRE pelo mesmo invólucro** (decisão do dono, 15/12/2026: consistência dos números
antes da velocidade). Com vários núcleos, além da ordem, valores escolhidos por `any_value` e somas com casas decimais podem
variar levemente entre rodadas. Com 1 núcleo, duas rodadas sobre as mesmas bases dão o mesmo JSON, e esse JSON é o mesmo que o
teste de ouro conferiu com o original. Não há opção, na tela ou na linha de comando, para rodar de outro jeito.

## Montagem do painel (motor/painel.py)

Igual ao `gerencial.py` original, sem mudar o modelo:
- os dados da rodada (`dados.json`) vão comprimidos (gzip) e em base64 no marcador `__DADOS__`; o gerador de Excel vai no
  marcador `__XLSX__`;
- versão externa, em dois passos como no original: (1) o motor roda com `--externo` (gera `dados_externo.json`, sem número de
  processo, pasta ou textos livres) e o modelo perde os blocos marcados `<!--INT-->...<!--/INT-->` e `/*INT*/.../*/INT*/`
  (casos, busca, exportação de casos), sem o gerador de Excel. Essa base interativa (`externo_interativo.html`) ainda tem uma
  linha por caso e NUNCA é servida; (2) `externo_estatico.py` (cópia exata do original) abre a base num navegador sem tela
  (Playwright + Chromium) e grava só o que está desenhado com os filtros padrão: totais, barras e gráficos, sem dados por caso
  e sem scripts. Essa é a versão SÓ COM TOTAIS aprovada pelo Atila em 12/12/2026, a única que o perfil Gestão vê e baixa;
- diferenças da montagem:
  - o gzip dos dados sai com a hora zerada no cabeçalho (o original usa a hora atual). Os dados embutidos são os mesmos; só o
    arquivo fica igual de uma montagem para outra;
  - filtro "Decisão de (mês)" (pedido do Atila, 16/12/2026): o modelo abre em "Desde jan/22"; o JudHub troca, na montagem, o
    valor inicial do filtro (`de:-1` em `const F = {...}`) pelo 1º mês do ano corrente, calculado no navegador pela data do
    dia (em jan/2027 vira jan/2027 sozinho), sem passar do ano da decisão mais recente dos dados (nos primeiros dias de
    janeiro, sem decisão do ano novo ainda, abre em janeiro do ano anterior). A pessoa muda no filtro; "Limpar tudo" e o ✕ do
    período voltam para "Desde jan/22", como no modelo. Vale para a interna, para a versão só com totais da Gestão (que é
    desenhada com os filtros padrão na hora da rodada, então mostra o ano corrente da data da rodada) e para o "Baixar HTML"
    (o mesmo arquivo). Como os títulos do modelo dizem "desde 2022", a montagem põe logo abaixo do cabeçalho um aviso do período
    padrão (fora da barra de filtros, então fica também na versão da Gestão). A cópia do modelo não muda; se um dos trechos
    trocados sumir do modelo, a montagem para (`PainelInvalido`). Vale a partir da primeira rodada montada com esta versão;
    rodadas já gravadas continuam abrindo em "Desde jan/22";
- as mesmas travas do original: o modelo não pode citar pasta local nem rotina, e a versão externa não cita o painel de
  auditoria.

O `rodar_motor` grava as duas versões a cada rodada (interna e externa, uma depois da outra) e falha se as bases prontas mudarem
no meio. Quem tem a permissão de ver dados pessoais (Administrador e Analista) vê a interna; Gestão vê a externa só com totais. O botão "Baixar HTML" entrega o mesmo arquivo da versão
que a pessoa vê e fica no registro de auditoria como exportação.

Travas da versão externa na hora de servir: o arquivo é conferido a cada pedido (sem scripts, sem dados embutidos, com a data da
situação e os totais desenhados); se falhar, a Gestão recebe "acesso negado" e não o arquivo. Uma rodada só conta se tiver a
marca `montagem.json` desta montagem. O navegador sem tela grava seus temporários em `C:\JudHub\dados\tmp`. O painel roda isolado
(`sandbox` no quadro e no cabeçalho da resposta), sem acesso à sessão do JudHub, também se aberto direto no navegador.
No Windows, o `externo_estatico.py` grava a versão só com totais com fim de linha CRLF (o original roda no Linux, com LF);
sem efeito no que aparece.

Limite conhecido: quem vê a versão interna (Administrador e Analista) recebe o HTML completo, com o botão de Excel de casos do
próprio painel. Salvar a página ou baixar o Excel por dentro do painel não passa pelo registro de auditoria; só o botão "Baixar
HTML" do JudHub registra. Hoje esses perfis têm também as permissões de exportar, então ninguém ganha acesso a mais.

## Atualização de 16/12/2026: histórico desde 2022

A consolidação passou a contar desde 01/01/2022 (antes, desde 2024). As cópias foram trocadas pelas versões atuais, com as
mesmas 4 mudanças de encaixe acima; `regras.py`, `areas.py`, `gerencial_xlsx.js` e `externo_estatico.py` não mudaram.

O que mudou no original (resumo da própria consolidação):
- corte do período pela variável `CORTE` (padrão `2022-01-01`, ano inicial `Y0`=2022). O JudHub nunca repassa `CORTE` nem
  `DUMP_PROC` ao motor, mesmo que existam no ambiente de quem rodou (`execucao.VARIAVEIS_DO_MOTOR`): vale sempre o padrão;
- Kanban/Acervo da planilha V7;
- movimentação judicial: `coalesce(valor_bloqueio, valor)`;
- número de liminar ou bloqueio da PBL que aparece dentro de outro processo (tabela `pbln`);
- data de cumprimento da 1ª decisão;
- prazo final da PBL aceito como data/hora ou como número de série do Excel.

Montagem (`motor/painel.py`): o `gerencial.py` original ganhou a opção `--processos` (lista única de processos x bases), que
liga tabelas por processo para IA (`ia_processos.py`). O JudHub não usa essa opção; sem ela o original põe os marcadores
`__IA_A__`, `__IA_B__`, `__IA_BASES__` vazios e `__IA_NA__`, `__IA_NB__` = `0`, e o JudHub faz o mesmo. A variável `DUMP_PROC`
do motor fica sem uso (só existe com `--processos`).
Sem essas tabelas, a seção 7b "Consultar processos" do modelo não funciona; a montagem a retira do painel (seção `s9` e o
link do menu). O script dela não faz nada sem a seção (`if (!$('b9')) return`). Segunda diferença de montagem, além do gzip.

Única mudança na cópia de `gerencial_template.html`: o texto de exemplo (placeholder) da caixa de consulta por processo trazia
dois números de processo; números de processo não vão para o GitHub, então o exemplo virou "um número de processo por linha
(com ou sem pontuação)". É só o texto cinza dentro da caixa vazia; nada do cálculo nem da tela muda.

## Rotinas de conversão (motor/conversao), para as fontes de dados

Cópias exatas da pasta `codigo` da consolidação, usadas pelo agendador para converter a planilha da Judicialização com as
mesmas regras (layout V7 incluído). Rodam numa área de trabalho em `C:\JudHub\dados\consolidacao`, com a mesma estrutura da
consolidação (`codigo`, `brutas`, `prontas`, `catalogo`), sem mudar nada nelas; a "casa" do usuário aponta para a pasta
temporária do JudHub (o `~/conv_tmp` delas fica em `C:\JudHub\dados\tmp`). Copiadas em 16/12/2026.

| Arquivo | md5 do original e da cópia |
| --- | --- |
| `conversao/converter.py` | `056693cd9e0ec7417b0c3d57dfc384ff` |
| `conversao/atualizar.py` | `c99572f62b2306b7a6be9d16075ec887` |
| `conversao/catalogo.py` | `af97db94fbf7d20daae6a3a428f990f6` |
| `conversao/juntar_projuris.py` | `558a0195a3bdbe1964bd08406daa7a9c` |

O md5 é conferido pelo teste `motor.tests_fontes.ConversaoCopiasTest`; o `ConversaoRealTest` converte a planilha V7 da
consolidação e confere a esteira geral com a que a consolidação gerou.

## Atualização de 16/12/2026 (tarde): conceitos do jurídico e leitura do número do processo

A consolidação mudou duas vezes depois da cópia da manhã (versões anteriores guardadas por ela em
`codigo\versoes_antes_conceitos_juridico` e `codigo\versoes_antes_leitura_numero`). As cópias foram trocadas pelas atuais, com as
mesmas 4 mudanças de encaixe em `gerencial_dados.py` e o mesmo texto de exemplo trocado no modelo; `areas.py`,
`gerencial_xlsx.js` e `externo_estatico.py` não mudaram. O `ia_processos.py` da consolidação também mudou, mas não faz parte do
JudHub.

1. **Conceitos do jurídico** (`regras.py`, `gerencial_dados.py`, modelo):
   - "Resgatado" passa a ser só o que voltou do depósito judicial (resgate judicial, ou desbloqueio lançado numa garantia de
     depósito judicial); "Desbloqueado" é o que voltou direto, sem passar pelo depósito. As duas formas continuam somadas no
     devolvido (`vd`); a parte resgate judicial vai à parte (`vrj`);
   - o bloqueio em excesso desfeito entra no mês do bloqueio que ele desfaz (antes: no mês do desbloqueio);
   - texto do "Como ler" da movimentação ajustado.
2. **Leitura do número do processo na movimentação judicial** (`regras.numero_processo`): o número é achado também com espaço
   invisível, no meio do texto, com separador trocado, colado em outro, com zero a mais na frente, e é escolhido pelo dígito
   verificador. Em toda rodada o motor:
   - chama `regras.confere_leitura()` (21 formatos montados no próprio código, sem número real) e para se algum der errado;
   - para se a leitura nova perder algum número que a leitura antiga (só no começo do texto) lia;
   - imprime quantos lançamentos têm 18 ou mais dígitos, mas nenhum número de processo legível.

No JudHub, se a conferência parar o motor, a rodada fica registrada como falha ("O motor parou na conferência da leitura do
número do processo"), nada é publicado e o painel continua na rodada anterior; o detalhe (que pode ter texto das bases) fica
só em `C:\JudHub\dados\motor\erros`. O teste `motor.tests.LeituraNumeroTest` roda a conferência também no GitHub, sem dados.

## Atualização de 16/12/2026 (noite): "ainda preso" com dois números

A consolidação publicou o "ainda preso" também pela movimentação judicial (versão anterior guardada por ela em
`codigo\versoes_antes_preso_movimentacao`, igual à cópia anterior do JudHub). Trocadas as cópias de `gerencial_dados.py` e de
`gerencial_template.html`, com as mesmas 4 mudanças de encaixe e o mesmo texto de exemplo trocado; `regras.py`, `areas.py`,
`gerencial_xlsx.js` e `externo_estatico.py` não mudaram. Os trechos que o `painel.py` troca na montagem (filtro "Decisão de")
continuam no modelo, uma vez cada.

- `gerencial_dados.py`: grava `TOT.mov.desp` (despesamento ligado a processo, por mês e natureza) e `TOT.mov.bx` (baixa
  contábil mensal do depósito judicial cível, título BX DEP, de ago/26 em diante, e quanto ela passa do ligado a processo);
  imprime esse excedente por mês. A baixa contábil ainda está a confirmar com a área (comentário do original);
- modelo: o quadro 1 e o cartão "Ainda preso (pelas garantias)" mostram também o número pela movimentação ("ainda fora da
  empresa" = bloqueado sem excesso + depósito sem bloqueio antes − desbloqueado − resgatado − despesamento); cartão novo "Ainda
  fora da empresa" na seção 4; "não calculável" quando dá zero ou menos, ou na natureza Outras.

## Atualização de 17/12/2026: tabelas por processo para IA no painel interno (pedido ao escritório)

A consolidação passou a gerar o painel interno com as tabelas por processo para IA (`ia_proc_A` e `ia_proc_B`, seção 7b
"Consultar processos" e instruções para IA), agora com as colunas `escritorio_*`: requisições da Judicialização ao escritório
no ProJuris (data da solicitação, situação, conclusão, dias corridos e qual conta foi feita). O FarolJud passa a fazer o mesmo
que o `gerencial.py` original com `--processos` (md5 do original `59f91f7b2165a3d99fe8a5bbd7642e70`).

- **Cópias trocadas:** `gerencial_template.html` (2 parágrafos novos nas instruções para IA e a coluna de dias na consulta;
  continua só com o texto de exemplo da caixa de consulta trocado), `externo_estatico.py` (tira da versão só com totais o aviso
  "Os filtros funcionam", que não vale nela) e `ia_processos.py` (nova cópia exata, em `motor/nucleo`). Versões anteriores da
  consolidação: `codigo\versoes_antes_peticao_escritorio`.
- **`motor/processos_por_base.py`:** cópia adaptada do `montar.py` da consolidação (`relatorios/src/processos_por_base`,
  md5 `0b520e13…`; o texto recebido, sem as 4 linhas finais de `print` de conferência, tem md5
  `dc2398b0409287c7b8dafa18c062a854`). Monta a lista única de processos x bases (`X.pkl` e `meta.pkl`). Mudanças, só de
  encaixe e marcadas "FarolJud" no arquivo: caminhos pela linha de comando (bases da rodada, pasta do Pulso, `_H` da rodada,
  `gerencial_dados.py` copiado para ler o `SETN`, pasta de saída), memória do DuckDB de 1.200 MB (era 6 GB) e 1 núcleo (como o motor: os `any_value` saem sempre iguais) com
  temporários na pasta da rodada, data do Pulso pela exportação mais nova com o nome padrão (`base-obrigacoes-AAAA-MM-DD-hhmm.csv`; era fixa em 15/12) e, sem exportação do
  Pulso, a lista sai sem ele. Nenhuma regra mudou.
- **Rodada (`rodar_motor`):** só a rodada interna recebe `DUMP_PROC` (definido pelo JudHub, nunca vindo do ambiente) e grava
  também a tabela `_H` (o invólucro `determinista.py` a guarda depois que o script termina; nada no motor muda). Depois,
  `motor/ia_tabelas.py` roda `processos_por_base.py` e a cópia exata do `ia_processos.py` (que procura as requisições em
  `../prontas` a partir da própria pasta: roda de uma pasta temporária com a requisição mais nova da rodada copiada lá) e preenche
  os marcadores `__IA_*__` como o original. Se algo falhar, o painel interno sai sem as tabelas (como antes) e a rodada vale:
  se a 1ª rodada interna (a que grava a situação por processo) falhar por qualquer motivo que não seja a conferência da leitura
  do número do processo ou o tempo-limite, ela roda de novo sem gravar; se o painel com as tabelas não puder ser gravado, sai
  sem elas. O motivo fica no registro,
  no `resumo.json` (`tabelas_ia`) e na tela Atualizar.
- **Teste de ouro (17/12/2026):** bases da consolidação de 15/12 e as mesmas exportações do Pulso, comparado com o painel interno
  publicado pela consolidação: tabela A com 76.255 linhas (7.728 com `escritorio_*`) e B com 237.203, mesmas colunas e mesmas
  bases. Diferem só 176 linhas da A e 352 da B, quase todas nas colunas de cadastro (natureza, tema, motivo, causa, UF,
  operação), de processos com mais de uma pasta no ProJuris (ou herdados deles): o motor pega o cadastro de uma das pastas com
  `any_value` (`gerencial_dados.py`, tabela `_pj`), e qual pasta sai depende da ordem de leitura; 3 linhas diferem no processo
  principal da PBL pelo mesmo motivo na lista (`any_value` do `PBLN`). O FarolJud roda os dois com 1 núcleo (sempre a mesma
  escolha), a consolidação com vários. Todas as colunas `escritorio_*`, datas e situações batem.
- **Limites conhecidos:** a data do Pulso é a do nome da exportação de obrigações (o `casos-abertos-completo.csv` não tem data
  no nome; a tela Atualizar mostra quando foi gravado, para conferir que são da mesma exportação); os CSV do Pulso não entram na
  conferência "as bases mudaram durante a rodada" (troque-os fora do horário das rodadas).
- **Perfis:** as tabelas (com número de processo) só vão no painel interno, de quem pode ver dados pessoais (Administrador e
  Analista). A versão da Gestão continua só com totais.
- **Pulso:** exportações manuais do Pulso (`casos-abertos-completo.csv` e `base-obrigacoes-AAAA-MM-DD-hhmm.csv`) na pasta
  `JUDHUB_PASTA_PULSO` (padrão `C:\JudHub\dados\pulso`). A tela Atualizar mostra a data da exportação em uso.

## Atualização de 17/12/2026 (noite): prazos da liminar mais recente nas tabelas para IA

A consolidação acrescentou às tabelas por processo para IA os prazos da liminar mais recente (pedido do responsável pela Judicialização): `liminar_recebida_em`,
`prazo_juiz_horas`, `data_fatal`, `primeiro_cumprimento_em`, `dias_uteis_decisao_ate_cumprimento`, `cumprimento_no_prazo` (mesma
regra do card "Cumprimento lançado até a data fatal", só para decisões desde 18/09/2026) e `dias_corridos_apos_data_fatal`.

- **`gerencial_dados.py`** (original `a71e2e1f…`): só o bloco `DUMP_PROC` mudou (a tabela `_hu` grava também `dint`, `p_prazo`,
  `pfim`, `cump1`, `d_cump` e `foto`); os números do painel não mudam. A cópia é o original novo com as mesmas 4 mudanças de
  encaixe de sempre (diff entre cópia e original: só essas linhas).
- **`ia_processos.py`** (`f333ac57…`): cópia exata; lê só o `pp.pkl` (nada novo a ligar).
- **`gerencial_template.html`** (`c8e8d439…`): instruções para IA e a consulta com "Data fatal" e "Cumprido no prazo?"; o mesmo
  texto de exemplo da caixa de consulta trocado. `gerencial.py` (`59f91f7b…`), `regras.py` e `areas.py` não mudaram;
  `processos_por_base.py` também não.

## Atualização de 17/12/2026 (noite e madrugada): ligação pelo número do documento e relatórios diários da PBL

Duas decisões do responsável pela Judicialização, que já estão no original atual da consolidação: `gerencial_dados.py`
`c50e5f38…` e `gerencial_template.html` `fbd82943…`. As versões anteriores estão guardadas lá: `codigo/versoes_antes_chave_documento`
(`a71e2e1f…`, a que estava copiada aqui, já com os prazos) e `codigo/versoes_antes_pbl_diarios` (`57456f3c…`). `regras.py` não mudou.

**1. Ligação banco x ProJuris pelo número do documento** (capacitação com a gestão de garantias do jurídico):
- Cada bloqueio (B) e cada transferência judicial (DJO, J) da movimentação passa a ser ligado ao processo principal da pasta
  da garantia do ProJuris que tem o mesmo número de documento e o mesmo valor, com até 1% de diferença. Só vale quando esse
  documento leva a um processo só. Ficam nas colunas `kp`/`kdoc`, e a contagem em `TOT.mov.kdoc`.
- Lançamento sem essa ligação (desbloqueio, resgate, ou bloqueio/DJO cujo documento não casou) herda o processo pelo número
  lido no texto, quando esse número leva a um único processo principal.
- Os pareamentos continuam pelo número lido, e os totais do painel não mudam. Muda a atribuição do dinheiro a um processo nas
  tabelas por processo (`DUMP_PROC`): elas passam a incluir também lançamentos sem número lido que o documento ligou a um processo.
- No template:
  - rótulo "Transferências judiciais (DJO)";
  - Data Efetiva = data do banco;
  - nota "Datas da movimentação judicial".

**2. Relatórios diários da PBL somados ao painel:**
- **`pbl_diarios.py` (novo, cópia com 1 encaixe):** grava `pbl/{liminares,bloqueios,processos}/DATA.parquet`, com:
  - a extração completa mais recente;
  - os IDs acima do maior ID dela, uma linha por ID, valendo o relatório mais recente pela data gravada na planilha;
  - processo novo com id `D` + 20 dígitos;
  - nenhum dado pessoal.

  Registra DATA em `pbl/diarios.json`.
- **`gerencial_dados.py`:** uma data registrada em `diarios.json` não é foto completa (traz os novos, não as baixas). Fica fora
  do estoque por área e da escolha da foto da PBL nos prazos (PF/RC). `TOT.pbl.diarios` e `meta.pbl_diarios` contam o que
  foi somado.
- **Template:** "PBL <data da extração> + relatórios diários até <DATA>" no cabeçalho.
- **No FarolJud** (`motor/pbl_no_motor.py`): a cada rodada, numa cópia por links das bases da rodada, roda a cópia de
  `pbl_diarios.py` com a caixa de entrada da fonte "PBL – relatórios diários". DATA é o dia do relatório mais novo dela.
  - Antes, apaga na cópia o link de DATA, se houver, para o script nunca gravar por cima de um arquivo da área.
  - Sem relatório mais novo que a extração, ou se algo falhar, a rodada segue com as bases como estão e o motivo vai para o
    detalhe da rodada.
  - A fonte "PBL" (bases prontas da consolidação) não copia as datas que a consolidação montou com os relatórios diários
    (listadas no `diarios.json` dela). O FarolJud monta a sua com a mesma regra e a sua caixa de entrada.
    Se esse `diarios.json` existe mas não se lê (no meio da gravação), a fonte fica aguardando e nada é copiado.
  - Entrada do script: só as planilhas de relatório que abrem (aba "Base Completa" e data interna); estragada, arquivo de
    trava "~$" ou arquivo mexido há menos de 2 minutos ficam para a próxima rodada (`relatorios_fora` no detalhe).
  - Diferença de propósito em relação à consolidação: o FarolJud também lê o .xlsm de relatório salvo solto na caixa
    (cada um embrulhado num zip próprio antes de rodar o script), como a tela "Novas na PBL" já mostrava. O original só
    lê .xlsm dentro de zip.

## Atualização de 18/12/2026: bloqueio em excesso em até 5 dias úteis

Decisão do Átila (18/12/2026), depois de medir na movimentação judicial em quantos dias o banco desfaz o bloqueio: o
desbloqueio sem depósito judicial que vem até **5 dias úteis** (com feriados, `regras.dias_uteis`) depois de um bloqueio no
mesmo processo e na mesma natureza (conta contábil) é bloqueio em excesso (`e`) e fica fora de tudo. Antes eram 10 dias corridos.

- **Por que 5 dias úteis:** na esfera cível, bloqueios de jan/24 a out/26 (15.250 desbloqueios, R$ 1,2 bilhão), a parte do
  valor desbloqueado por dia útil depois do bloqueio é 15% no mesmo dia e de 5% a 18% por dia até o 5º dia útil (68% do total).
  Do 6º dia útil em diante cai para 1% a 3% por dia (cauda longa de devoluções por ordens posteriores). O padrão é o mesmo
  em 2024, 2025 e 2026.
- **Mudança igual nos dois lados:** a mesma troca foi feita no original da consolidação (`codigo\gerencial_dados.py` e
  `codigo\gerencial_template.html`; cópia de antes em `codigo\versoes_antes_corte_5_dias_uteis`) e nesta cópia. As mudanças
  de encaixe continuam as mesmas; o teste de ouro segue comparando os dois.
- **Linha de cálculo que mudou** (`gerencial_dados.py`):
  `_ee = _ee[(_ee.d >= _ee.db) & (dias_uteis(_ee.db..., _ee.d...) <= 5)]` (era `0 <= (d − db).dias <= 10`). Os textos do
  painel, de `banco_dinheiro_montar.py` e de `docs/DADOS.md` passam a dizer "5 dias úteis".
- **Números que mudam** (movimentação judicial de 15/12/2026, com dados até 11/12):
  - Cível 2026: bloqueio em excesso 370,9 → 357,7 milhões; bloqueado líquido 1.205,5 → 1.218,7; desbloqueado 163,9 → 177,2.
  - Todas as naturezas 2026: excesso 392,1 → 378,6; bloqueado líquido 1.269,7 → 1.283,2; desbloqueado 174,8 → 188,3.
  - Cível desde jan/22: excesso 979,1 → 927,2; desbloqueado 535,9 → 587,9.
  - O "ainda preso pela movimentação" quase não muda: o mesmo desbloqueio sai do excesso e entra no desbloqueado.
  - Não mudam: bloqueios pelas garantias do ProJuris, depósito judicial, resgatado, despesamento, liminares.
- **Teste com o banco do dinheiro real** (`motor/tests_banco_dinheiro.py`, só na máquina com `JUDHUB_TESTE_BANCO_REAL`):
  Cível 2026 passa a esperar desbloqueado 177,2 e excesso 357,7 (eram 163,9 e 370,9). Rodar depois de montar de novo o banco
  do dinheiro com a regra nova.

## Acréscimos do FarolJud na montagem do painel (18/12/2026): Tema, Petição pelo escritório e Jurídico por perfil

A cópia do modelo (`gerencial_template.html`) não muda: `motor/painel_farol.py` troca trechos dela na montagem
(`painel.montar_html`), cada um conferido para aparecer uma vez só; se o original mudar e um trecho sumir, o painel não monta
(`PainelInvalido`) em vez de sair pela metade. Pedido do responsável pela Judicialização:

- **Filtro "Tema"**: TEA ("TERAPIA TEA / NEURODESENVOLVIMENTO" + "TERAPIA MULTIDISCIPLINAR (OUTROS)") ou Home care
  ("HOME CARE / INTERNAÇÃO DOMICILIAR"), a mesma regra do filtro "Tipo de demanda" com o grupo.
- **Filtro "Petição pelo escritório"** (só na versão interna com as tabelas por processo): situação da requisição mais recente
  ao escritório, a mesma regra das colunas `escritorio_*` da tabela `ia_proc_A`: aguardando execução; concluída (finalizada
  ou executada); outra situação; sem pedido.
  O caso vale pelo número do processo; sem requisição por ele, pela pasta (linhas "Só na requisição"; mais de uma: a mais pendente). Bloqueio sem caso
  na foto (sem liminar ou antes do corte) vale pela pasta: a situação mais pendente entre os processos dela. As quatro
  somam o total. Limite conhecido: requisição com um número que não é o da pasta, mas que já está em outra base, vem sem
  pasta na `ia_proc_A` e não chega ao caso da pasta (medido na rodada de 18/12 11:57: 3 de 7.728 números com requisição;
  1 pasta fica como "sem pedido").
- **"Onde está na PBL (área)"**: o grupo Jurídico separado pelo perfil "PBL - Com quem está" em Jurídico - Gestão, Jurídico -
  Cadastro e Jurídico (outros), com a mesma soma. O estoque da PBL por área (contado no motor) não separa: com um desses
  perfis no filtro, ele mostra o Jurídico inteiro e avisa.
- Os dois filtros entram nos mesmos pontos do filtro de setor; os quadros que não os seguem (a lista `NSF` do modelo) avisam
  "Não segue o filtro ...".

Conferido no navegador com o painel da rodada de 18/12 (05:01):
- sem filtro, todos os quadros iguais aos do modelo (na tabela de casos, só a coluna "Com quem na PBL" separa o Jurídico);
- Tema "Home care" igual, em todos os quadros, ao Tipo de demanda HOME CARE;
- TEA igual à soma dos dois tipos;
- as quatro situações de petição somam o total, e os três perfis do Jurídico somam o Jurídico.

## Corte dos bloqueios e data de cada base (18/12/2026)

Com garantias e liberações da API, a base delas pode ser mais nova que a dos andamentos. O mesmo bloqueio total saía com três
valores no painel interno (rodada de 18/12 12:58, bloqueios de 2026): 12.232 no passo a passo, 12.219 em "Quanto custa" e
12.164 na Visão total.

- **Causa:** em `gerencial_dados.py`, a Visão total, os bloqueios sem liminar de "Quanto custa", as condenações por ano e o
  bloqueado por processo eram cortados na data dos andamentos (`_B`, 15/12), e o resto na data das garantias (17/12).
  Faltavam os 68 bloqueios com data de 16 e 17/12; em "Quanto custa", os 13 deles sem liminar lançada.
- **Troca (só nesta cópia):** `_BG = data_de(F['projuris/garantias'])`, no lugar de `_B` nesses 6 cortes. Com as duas bases na
  mesma data, como nos relatórios, nada muda: o original da consolidação não precisa da troca, e o teste de ouro segue valendo.
- **Conferência em toda rodada:** `execucao.bloqueios_diferentes` compara os três quadros. Se diferirem, a rodada registra
  `bloqueios_diferentes` e avisa.
  "Quanto custa" conta até o mês da última decisão: na virada do mês, o bloqueio do mês novo vira aviso.
- **Data gravada:** `TOT.blq_data` (só nesta cópia) diz até que dia vão os bloqueios. O teste de ouro aceita só essa chave a mais
  (`execucao.SO_NO_FAROLJUD`). `_BG` vai também no `dinheiro.pkl`, para a conferência do banco do dinheiro usar a mesma data.
- **Datas no painel** (`painel_farol.py`, na montagem): o cabeçalho traz a data de cada base do ProJuris; "como chegamos ao
  valor" e a Visão total passam a citar a data das garantias; a versão externa separa a situação das liminares, as datas de
  comparação e as datas das bases.

## Foto caso a caso feita no FarolJud (18/12/2026)

O painel lia a foto caso a caso (etapa de cada liminar, PBL, planilha e o que falta) do `historico.csv.gz` do painel de auditoria,
refeito à mão fora do FarolJud: ela ficava parada na última data em que alguém a refez. A rotina que a faz foi copiada de
`Downloads\Painel Judicializacao\codigo` para `motor/nucleo`, e `motor/foto.py` a roda em cada rodada, com as bases da rodada.

| Arquivo | md5 do original | md5 da cópia | Situação |
| --- | --- | --- | --- |
| `comum.py` | `acf7edb69e44b863ac34bdf9e2a2d2f0` | `acf7edb69e44b863ac34bdf9e2a2d2f0` | cópia exata |
| `e1c_consolidado.py` | `e91c853650787a81f2ad518ee79d199b` | `341560ae8c6bb4680ad5c6dc5109dd8d` | mudanças de encaixe (abaixo) |
| `e2b_pbl_caminhos.py` | `89d6974a5e35634f46d23c845fa577f3` | `89d6974a5e35634f46d23c845fa577f3` | cópia exata |
| `e3_planilha.py` | `52fc1c4c64552b8ac9f17c311ca10f8f` | `52fc1c4c64552b8ac9f17c311ca10f8f` | cópia exata |
| `e4_casos.py` | `91378cb4f97df535eae4299ac49b81ef` | `615da07bdbd88d15143d2e36b1421768` | mudanças de encaixe (abaixo) |

- `listas_foto.py` traz `eventos.txt` (`f2687199720b17e5110fbec07a504ccb`) e `req_tipos.txt` (`3f43468829a1fb46847d7f0a47d563fd`), linha a linha.
- `regras.py` e `areas.py` são os do motor; o que a foto usa deles é igual no painel de auditoria.
- As conferências (e5) e a limpeza da pendência (e5b) estão em `motor/foto.py`. Os passos que publicam o painel de auditoria (o log
  de mudanças, o HTML e o e6) não vieram.
- **Prova:** com as bases de 15/12/2026, as 122.037 linhas e 49 colunas do histórico saem iguais às do original, sem nenhuma diferença.
- **Encaixe:** de onde ler e gravar; ordem fixa (1 núcleo); cada tabela do ProJuris com a sua data (com a API, as garantias podem
  ter data diferente); os dias que só têm relatório diário da PBL ficam fora (não trazem passagens entre áreas).
- **Uma diferença de cálculo:** "parado com a área" e a pendência "Cadastrar na PBL/Pulso" (mais de 5 dias úteis) contam até o dia da
  última passagem da PBL, não até o dia da foto. Sem isso, uma PBL de 3 dias atrás faria todo caso parecer 3 dias mais parado e
  acusaria falta de cadastro que a PBL ainda não pôde mostrar. Com as bases do mesmo dia, nada muda.
- **Se a foto de um dia falhar:** vale a última foto boa, guardada em `C:\JudHub\dados\foto`. No "comparar com" ficam as fotos do
  histórico original e a última do FarolJud de um dia anterior.
- **Limite:** liminar que só está no relatório diário da PBL continua em "1 Ainda não chegou à PBL" até a próxima extração completa.

```diff
--- e1c_consolidado.py (original)
+++ e1c_consolidado.py (FarolJud)
@@ -8,2 +8,3 @@
-sys.path.insert(0, os.path.expanduser('~/py')); sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
-import pandas as pd, numpy as np, duckdb
+sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
+import glob, pandas as pd, numpy as np, duckdb
+from listas_foto import EVENTOS, REQ_TIPOS   # JudHub: eram eventos.txt e req_tipos.txt
@@ -13 +14 @@
-for k in ['pbl', 'projuris', 'planilha']: ap.add_argument('--' + k)
+for k in ['pbl', 'projuris', 'planilha']: ap.add_argument('--' + k)   # JudHub: D = pasta prontas/ da rodada; --planilha = o arquivo .xlsx (sem ele, usa o planilha.pkl que já estiver em W)
@@ -15,3 +16,7 @@
-cat = pd.read_csv(os.path.join(D, 'catalogo', 'catalogo.csv'), sep=';', dtype=str, encoding='utf-8-sig')
-colmap = pd.read_csv(os.path.join(D, 'catalogo', 'colunas.csv'), sep=';', dtype=str, encoding='utf-8-sig')
-db = duckdb.connect(); db.execute("SET memory_limit='1200MB'"); db.execute('SET threads=2')
+# JudHub: o catálogo é a própria pasta (era catalogo.csv e colunas.csv). Os dias que só têm relatório diário da PBL ficam fora: não têm passagens entre áreas
+_dj = os.path.join(D, 'pbl', 'diarios.json'); DIARIOS = json.load(open(_dj, encoding='utf-8')) if os.path.exists(_dj) else {}
+cat = pd.DataFrame([{'fonte': f_, 'tabela': t_, 'data_base': os.path.basename(p_)[:10], 'arquivo_pronto': os.path.relpath(p_, D).replace(os.sep, '/')}
+                    for f_ in ('projuris', 'pbl') for t_ in os.listdir(os.path.join(D, f_)) if os.path.isdir(os.path.join(D, f_, t_))
+                    for p_ in glob.glob(os.path.join(D, f_, t_, '????-??-??.parquet')) if not (f_ == 'pbl' and os.path.basename(p_)[:10] in DIARIOS)])
+db = duckdb.connect(); db.execute("SET memory_limit='1200MB'"); db.execute('SET threads=1; SET preserve_insertion_order=true')   # JudHub: ordem fixa (era 2 núcleos)
+db.execute(f"SET temp_directory='{os.environ['JUDHUB_MOTOR_TMP']}'")   # JudHub: temporários na pasta do comando
@@ -23 +28,4 @@
-    assert ok, f'{fonte}: catálogo sem {tabelas}'
+    assert ok or fonte == 'projuris', f'{fonte}: catálogo sem {tabelas}'
+    if fonte == 'projuris' and not data:   # JudHub: com a API, cada tabela do ProJuris tem a sua data (garantias vão só até a última leitura inteira)
+        u = c.sort_values('data_base').drop_duplicates('tabela', keep='last'); assert len(u) == len(set(tabelas)), f'{fonte}: faltam tabelas {tabelas}'
+        return u.data_base.max(), {r.tabela: r for r in u.itertuples()}
@@ -31,2 +39 @@
-def origem(r): return {'arquivo': r.arquivo_origem, 'mb': float(r.mb_origem), 'modificado': r.origem_modificado_em,
-                       'pasta_consolidada': r.arquivo_pronto, 'data_base': r.data_base}
+def origem(r): return {'pasta_consolidada': r.arquivo_pronto, 'data_base': r.data_base}   # JudHub: sem os dados do catálogo
@@ -36,2 +43,2 @@
-EVS = [e for e in open(os.path.join(AQUI, 'eventos.txt'), encoding='utf-8').read().split('\n')]
-TPS = [e for e in open(os.path.join(AQUI, 'req_tipos.txt'), encoding='utf-8').read().split('\n')]
+EVS = list(EVENTOS)
+TPS = list(REQ_TIPOS)
@@ -84,2 +91,2 @@
-    cm = colmap[(colmap.fonte == 'pbl') & (colmap.tabela == k) & (colmap.data_base == dpbl)]
-    de = dict(zip(cm.nome_original, cm.coluna)); falta = [c for c in cols if c not in de]
+    tem = {x[0] for x in db.execute(f"DESCRIBE SELECT * FROM '{arq(R[k])}'").fetchall()}   # JudHub: a coluna é o nome original em minúsculas (era colunas.csv)
+    de = {c: c.lower() for c in cols}; falta = [c for c in cols if de[c] not in tem]
@@ -96 +103 @@
-pd.to_pickle({'T': T, 'info': {**origem(R['transacoes']), 'arquivo': R['transacoes'].arquivo_origem}}, os.path.join(W, 'pbl_tabelas.pkl'))
+pd.to_pickle({'T': T, 'info': origem(R['transacoes'])}, os.path.join(W, 'pbl_tabelas.pkl'))
@@ -103,8 +110,4 @@
-# 15/12: planilha operacional V7 (tabela esteira_geral) vale quando é a mais recente; senão a antiga (aba_ongoing)
-_pv = sorted(cat[(cat.fonte == 'planilha_judicializacao') & (cat.tabela.isin(['aba_ongoing', 'esteira_geral']))][['data_base', 'tabela']].itertuples(index=False))
-_pv = [x for x in _pv if not A.planilha or x.data_base == A.planilha]; assert _pv, 'Planilha: nenhuma no catálogo'
-dpl, _tpl = _pv[-1].data_base, ('esteira_geral' if any(x.data_base == _pv[-1].data_base and x.tabela == 'esteira_geral' for x in _pv) else 'aba_ongoing')
-orig = cat[(cat.fonte == 'planilha_judicializacao') & (cat.data_base == dpl) & (cat.tabela == _tpl)].iloc[0].arquivo_origem.split(' > aba ')[0]
-xl = os.path.join(D, 'brutas', dpl, 'planilha_judicializacao', orig); assert os.path.exists(xl), f'Planilha: não achei {xl}'
-subprocess.run([sys.executable, os.path.join(AQUI, 'e3_planilha.py'), xl, W], check=True)
-print('Planilha', dpl, round(time.time() - t0), 's')
+# JudHub: o arquivo vem do comando (a cópia que a fonte "Planilha da Judicialização" guardou); sem ele, vale o planilha.pkl já lido dessa mesma cópia
+if A.planilha: subprocess.run([sys.executable, os.path.join(AQUI, 'e3_planilha.py'), A.planilha, W], check=True)
+assert os.path.exists(os.path.join(W, 'planilha.pkl')) and os.path.exists(os.path.join(W, 'info_planilha.json')), 'Planilha: nenhuma leitura'
+print('Planilha', round(time.time() - t0), 's')
--- e4_casos.py (original)
+++ e4_casos.py (FarolJud)
@@ -10,0 +11 @@
+REF_PBL = pd.Timestamp(sys.argv[4]) if len(sys.argv) > 4 else REF   # JudHub: dia da última passagem da PBL; o "parado com a área" não corre depois do que a PBL conta
@@ -166 +167,2 @@
-M['parado'] = bd(M.last_dt, REFS); M['idade'] = bd(M.dt_def1, REFS)   # 12/12: idade pela 1ª decisão de 2026 (regra do Atila: só o tempo até o cumprimento usa o último deferimento)
+M['parado'] = bd(M.last_dt, pd.Series(min(REF, REF_PBL), index=M.index)); M['idade'] = bd(M.dt_def1, REFS)   # 12/12: idade pela 1ª decisão de 2026 (regra do Atila: só o tempo até o cumprimento usa o último deferimento)
+M['idade_pbl'] = bd(M.dt_def1, pd.Series(min(REF, REF_PBL), index=M.index))   # JudHub: falta de cadastro só até o dia que a PBL conta
@@ -174 +176 @@
-        if r_.etapa.startswith('1') and r_.idade > 5: f.append('R|Cadastrar na PBL/Pulso')
+        if r_.etapa.startswith('1') and r_.idade_pbl > 5: f.append('R|Cadastrar na PBL/Pulso')
```
