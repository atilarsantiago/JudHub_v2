# Banco de dados do dinheiro, das liminares e dos processos

O FarolJud guarda no banco de dados dele (PostgreSQL) uma cópia organizada do que cada rodada do motor calculou: todo o
dinheiro de bloqueios, depósitos judiciais (DJO), desbloqueios, resgates, despesamento, garantias e liberações, mais as
liminares e os processos. Serve para consultas rápidas, materiais e apresentações.

- **Os números são os do painel.** Nada é recalculado com regra nova: as tabelas saem da própria rodada. Antes de trocar
  as tabelas, o FarolJud confere os totais com o painel daquela rodada. Se algo não bater, o banco fica com a rodada
  anterior, e o motivo vai para o registro da rodada.
- **Quando atualiza:** a cada rodada do motor (a das 05:00 e as do botão Atualizar). A troca é feita de uma vez, numa
  transação: nunca fica meia rodada. Durante a troca (alguns segundos) as consultas esperam. Se alguma consulta segurar
  as tabelas por mais de 30 segundos, a carga desiste e o banco fica com a rodada anterior.
- **Não crie visões ou tabelas próprias em cima destas tabelas** no banco do FarolJud: elas são apagadas e refeitas a
  cada rodada. Para análises próprias, salve a consulta (texto) e rode de novo.
- **De que rodada são os dados:** tabela `dados_rodada` (rodada, hora da carga, data de cada base, conferência).

## Tabelas

| Tabela | Uma linha por | Para quê |
|---|---|---|
| `dados_dinheiro` | lançamento de dinheiro | bloqueios, DJO, desbloqueios, resgates, despesamento, garantias, liberações |
| `dados_liminar` | liminar (a mesma lista de casos do painel) | decisão, prazos, cumprimento, situação na PBL e na planilha |
| `dados_processo` | processo (a mesma tabela por processo para IA do painel) | bases em que aparece, liminares, prazos, dinheiro, escritório |
| `dados_dinheiro_pasta` | lançamento e pasta ligada | consultar UMA pasta. O número que tem mais de uma pasta aparece em todas, com o valor inteiro: para somar várias pastas (ranking, por escritório), use `valor * fracao` |
| `dados_universo` | processo do universo da judicialização (planilha, PBL, Pulso) | de que pasta do ProJuris é cada processo e como casou. Só existe quando a extração do universo está na máquina (ver abaixo) |
| `dados_rodada` | rodada carregada (só a atual) | data das bases e conferência |

### Colunas de `dados_dinheiro`

| Coluna | O que é |
|---|---|
| `tipo` | o que aconteceu com o dinheiro (lista abaixo) |
| `detalhe_tipo` | explicação do tipo, ou motivo da liberação no ProJuris |
| `data` | data do lançamento. No banco, é a data efetiva (dia em que o dinheiro se moveu) |
| `mes`, `ano` | mês e ano em que o painel conta o lançamento. O excesso conta no mês do bloqueio que ele desfaz |
| `valor` | valor em reais |
| `natureza` | no banco (pela conta judicial) e no despesamento: Cível, Trabalhista, Tributária, Outras. Nas garantias e liberações do ProJuris (pela natureza da pasta): também Regulatória (ANS), Criminal e Não informada |
| `fonte`, `id_fonte` | de onde veio o lançamento e o número do documento |
| `numero_lido` | número do processo lido no texto do lançamento do banco |
| `processo_ligado`, `pasta_ligada` | processo e pasta do ProJuris a que o lançamento foi ligado. Vazio nas camadas 5 e 6, salvo na camada 5 quando o universo da judicialização acha a pasta (`pasta_pelo_universo`, abaixo) (nas camadas 1 a 4 a pasta também fica vazia quando o processo é mais novo que o cadastro de processos da rodada; na camada 0 a pasta é a da garantia que casou). Na camada 4 é só o processo provável (não conta como ligado). Quando o número pertence a mais de uma pasta, `pasta_ligada` traz todas separadas por ";": para consultar por pasta, use a tabela `dados_dinheiro_pasta` (exemplo abaixo) |
| `camada`, `descricao_camada`, `como_ligou` | como a ligação foi feita (lista abaixo) |
| `ligacao` | resumo da camada: `ligado`, `ligado por inferência`, `ligado pelo universo` (camada 5 com a pasta achada pelo universo) ou `não ligado` |
| `pasta_pelo_universo` | verdadeiro quando a pasta e o processo vieram do universo da judicialização (só na camada 5). Para somar só o que o motor ligou, filtre `NOT pasta_pelo_universo` ou pela `ligacao` |
| `camada_sem_documento` | a camada que o lançamento teria sem a ligação pelo documento (para comparar com análises antigas) |
| `soma` | `falso` só no DJO que é o mesmo dinheiro de um desbloqueio. Não soma, para não contar duas vezes. As visões já tiram |
| `ainda_sem_pasta` | o aviso do banco ainda não foi ligado a uma pasta no ProJuris (requisição em aberto) |
| `condenacao` | garantia ou liberação de condenação (fica à parte da liminar no painel) |
| `valor_liberado` | só nas garantias: quanto já foi liberado |
| `visao` | `banco` (avisos do banco e baixa contábil) ou `ProJuris` (garantias, liberações e despesamento lançados na pasta) |

### Tipos de dinheiro

**Atenção: banco e ProJuris são duas visões do mesmo dinheiro.** O bloqueio que o banco avisou é, em geral, o mesmo que
virou garantia na pasta; o resgate do banco é, em geral, o mesmo da liberação "resgatado" do ProJuris. Some sempre
dentro de um `tipo`, nunca tipos diferentes juntos (há entradas e saídas, e o mesmo dinheiro nas duas visões). O despesamento só existe pelo ProJuris (mais a
baixa contábil), e por isso entra no "ainda preso" calculado pelo banco, como no painel.

Vindos do banco (avisos do banco lançados no ProJuris como "movimentação financeira"):

- **bloqueio**: bloqueio judicial na conta da empresa.
- **excesso**: desbloqueio em até 5 dias úteis de um bloqueio no mesmo processo. É o bloqueio feito a mais e desfeito pelo
  juiz. Para o bloqueado líquido, use bloqueio menos excesso.
- **DJO de bloqueio**: o bloqueio virou depósito judicial (desbloqueio com depósito do mesmo valor em até 15 dias). O
  dinheiro continua preso.
- **DJO sem bloqueio antes**: depósito judicial feito sem bloqueio antes.
- **desbloqueado**: desbloqueio sem depósito: o dinheiro voltou para a empresa.
- **resgatado**: resgate judicial: o dinheiro saiu do depósito e voltou para a empresa.
- **DJO do mesmo dinheiro do desbloqueio**: o depósito que forma par com o "DJO de bloqueio". Fica com `soma = falso`.

Vindos do ProJuris:

- **garantia ProJuris**: garantia lançada na pasta (bloqueio, penhora, DJO), sem duplicidade nem o mesmo dinheiro duas
  vezes, como no painel.
- **liberação ProJuris**: liberação lançada na pasta (resgatado, desbloqueado, transferência para depósito judicial,
  outro motivo, condenação).
- **despesamento**: o dinheiro foi para o adverso (relatório de despesamento, alvará, conversão em renda, levantamento
  pelo adverso), sem condenação. Inclui também o que a baixa contábil mensal do depósito judicial cível passa do ligado a
  processo, a partir de ago/26. Essas linhas têm `codigo_motor = 'bx'` e ficam sem processo. A baixa ainda está a
  confirmar com a área.

### Camadas de ligação a processo

Cada lançamento entra na primeira camada que servir:

| Camada | Como ligou | Grupo (`ligacao`) |
|---|---|---|
| 0 | o documento e o valor batem com a garantia da pasta (bloqueio e DJO). Lançamentos do próprio ProJuris também ficam aqui | ligado |
| 1 | o número lido no texto é um processo do ProJuris | ligado |
| 2 | o número lido é de cumprimento, bloqueio ou liminar, e a PBL ou a planilha o liga a um único processo principal. Também entra aqui o número que leva a um único processo principal pelo documento de outro lançamento (como o painel faz nas tabelas por processo), mesmo quando o próprio número também é um processo do ProJuris | ligado por inferência |
| 3 | o número lido aparece nos registros (andamentos, requisições, garantias, liberações, cadastro) de um único processo | ligado por inferência |
| 4 | o número foi digitado com dígito faltando ou a mais, e o sequencial, o dígito e o ano batem com um único processo | não ligado |
| 5 | há número lido, mas nenhum processo no ProJuris | não ligado |
| 6 | o texto não tem número de processo | não ligado |

Na camada 5, o número lido pode ser de um processo do universo da judicialização que a extração completa do ProJuris achou
(por um desdobramento, pela pasta anotada na PBL ou pelo número atual na extração mais nova). Nesse caso o lançamento ganha
a pasta e o processo (o número atual no ProJuris do processo da pasta, quando é um só; senão, o número lido), `pasta_pelo_universo` = verdadeiro, `ligacao` = "ligado pelo universo" e "pasta pelo universo (...)"
em `como_ligou`. A camada não muda, e a conferência com o painel também não.

## Completo ou só o ligado?

- **"Dados completos"**: use `dinheiro_completo`. Tem todo o dinheiro, inclusive o que não ligou a processo. Pela
  movimentação do banco, bate com os totais do painel. Nas garantias e liberações do ProJuris, os totais de liminar do
  painel usam só `NOT condenacao` (a condenação aparece à parte):
  - garantias do painel: `tipo = 'garantia ProJuris' AND NOT condenacao AND ano >= 2022`;
  - liberações do painel: `fonte = 'ProJuris (liberações)' AND NOT condenacao`. Atenção: o painel conta o despesamento
    dentro das liberações; aqui ele tem tipo próprio (`despesamento`), por isso o filtro é pela `fonte`, não pelo tipo. Separe pela coluna `ligacao` quando precisar mostrar quanto é ligado, inferido ou sem ligação.
- **"Só o que está relacionado ao processo"**: use `dinheiro_ligado` (camadas 0 e 1: documento ou número igual ao
  processo). É o mais seguro para análise por processo ou pasta. Não bate com os totais do painel, porque deixa de fora
  o que não ligou.
- **Para incluir o ligado por inferência**: `dinheiro_completo` com `camada <= 3`.

## Visões prontas

| Visão | O que tem |
|---|---|
| `dinheiro_completo` | todo o dinheiro (sem o DJO que repete um desbloqueio) |
| `dinheiro_ligado` | só camadas 0 e 1 |
| `dinheiro_por_mes` | soma por ano, mês, natureza, tipo e grupo de ligação |
| `dinheiro_por_tipo` | soma por ano, natureza, tipo e grupo de ligação |
| `dinheiro_por_processo` | soma por processo ligado, visão (banco ou ProJuris), tipo e grupo de ligação |
| `dinheiro_por_camada` | soma por ano, natureza, tipo e camada |
| `universo_nao_achados` | processos do universo sem pasta no ProJuris, com o motivo (número curto demais ou não achado) |
| `dinheiro_ainda_preso` | "ainda fora da empresa" pela movimentação judicial, por ano e natureza: bloqueado − excesso + DJO sem bloqueio antes − desbloqueado − resgatado − despesamento. A linha "Outras" não tem conta própria no painel: não use. Valor zero ou negativo (`calculavel = falso`) = não calculável no período, como no painel (saiu dinheiro bloqueado antes dele) |

## Exemplos de consulta

Bloqueios cíveis de 2026, por mês:

```sql
SELECT mes, sum(valor) FROM dinheiro_completo
WHERE tipo = 'bloqueio' AND natureza = 'Cível' AND ano = 2026 GROUP BY mes ORDER BY mes;
```

Resgates cíveis de 2026, por grupo de ligação:

```sql
SELECT ligacao, sum(valor) FROM dinheiro_completo
WHERE tipo = 'resgatado' AND natureza = 'Cível' AND ano = 2026 GROUP BY ligacao;
```

Todo o dinheiro ligado a uma pasta, por tipo:

```sql
SELECT d.visao, d.tipo, d.ligacao, sum(d.valor) FROM dinheiro_completo d JOIN dados_dinheiro_pasta p ON p.id = d.id
WHERE p.pasta = '<pasta>' GROUP BY d.visao, d.tipo, d.ligacao;
```

(`ligacao` separa o ligado com segurança do inferido e do provável. Para só o relacionado, acrescente `AND d.camada <= 1`.)

As 20 pastas com mais bloqueio em 2026, sem contar duas vezes o número que tem mais de uma pasta:

```sql
SELECT p.pasta, sum(d.valor * p.fracao) AS bloqueado FROM dinheiro_completo d JOIN dados_dinheiro_pasta p ON p.id = d.id
WHERE d.tipo = 'bloqueio' AND d.ano = 2026 AND d.camada <= 3 GROUP BY p.pasta ORDER BY bloqueado DESC LIMIT 20;
```

Liberações de liminar em 2026, como no painel (inclui o despesamento):

```sql
SELECT sum(valor) FROM dinheiro_completo WHERE fonte = 'ProJuris (liberações)' AND NOT condenacao AND ano = 2026;
```

Garantias de liminar lançadas no ProJuris em 2026 (como no painel, sem condenação):

```sql
SELECT natureza, sum(valor) FROM dinheiro_completo
WHERE tipo = 'garantia ProJuris' AND NOT condenacao AND ano = 2026 GROUP BY natureza;
```

Todo o dinheiro de um processo (só o ligado com segurança):

```sql
SELECT tipo, data, valor, como_ligou FROM dinheiro_ligado
WHERE processo_ligado = '<número com 20 dígitos>' ORDER BY data;
```

Ainda preso por natureza em 2026:

```sql
SELECT natureza, ainda_preso, calculavel FROM dinheiro_ainda_preso WHERE ano = 2026 AND natureza <> 'Outras';
```

Liminares cíveis decididas em 2026 cumpridas depois da data fatal (data vazia = nula, fica de fora sozinha):

```sql
SELECT numero_processo, decisao_em, data_fatal, primeiro_cumprimento_em FROM dados_liminar
WHERE natureza = 'Cível' AND decisao_em >= DATE '2026-01-01' AND primeiro_cumprimento_em > data_fatal;
```

Todo o dinheiro de um processo pelo banco, por tipo (sem somar com o ProJuris):

```sql
SELECT tipo, ligacao, sum(valor) FROM dinheiro_por_processo
WHERE processo_ligado = '<número com 20 dígitos>' AND visao = 'banco' GROUP BY tipo, ligacao;
```

Para abrir o banco na máquina: `python manage.py dbshell` (na pasta `C:\JudHub\app`, com o ambiente ativado).

## Universo da judicialização e pastas (`dados_universo`)

O universo (todo processo que aparece na planilha da Judicialização, na PBL ou no Pulso) e os processos do ProJuris que
casaram com ele vêm da extração completa do ProJuris, em `JUDHUB_PASTA_DADOS/projuris/liminares` e `/extracao`. O FarolJud
só lê essa extração. `motor/universo_montar.py` liga cada processo à pasta pela 1ª regra que servir:
1. número atual: o número do processo no ProJuris;
2. número de um desdobramento (recurso, cumprimento...) do processo no ProJuris;
3. pasta do ProJuris anotada na PBL (5 caracteres ou mais).

Número com menos de 8 dígitos não casa, porque casaria por acaso. Fica na visão `universo_nao_achados`, com o motivo.

A ligação é refeita só quando a extração ou a PBL da rodada mudam, e o resultado fica em `JUDHUB_PASTA_DADOS/universo/`.
Colunas:
- `chave_processo`, `origem`, `na_planilha`, `na_pbl`, `na_pulso`;
- `achado`, `como_casou`;
- `pastas` (separadas por ";"), `qtd_pastas`;
- `recorte_2022`, `motivo`.

`dados_liminar` e `dados_processo` ganham `pasta_universo`, `universo_como_casou` e `universo_origem`. O resumo da rodada (detalhe da rodada e `banco_dinheiro.json`)
conta, por tabela, quantos ganharam pasta e em quantos a pasta do motor não está entre as do universo. Os números do
painel não mudam: o motor não lê o universo.
