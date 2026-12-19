# Base relacional do ProJuris (tabelas `pj_*`)

Fica no banco do FarolJud, ao lado das tabelas do banco do dinheiro (`docs/DADOS.md`), que não mudam. A **pasta** é o
centro: todo número, garantia, liberação, quitação e custa aponta para ela pelo id do ProJuris, e o próprio banco impede
um valor de apontar para uma pasta que não existe. As bases da API chegam em horas diferentes: valor cuja pasta ou garantia
ainda não chegou fica registrado sem pasta, fora das somas, com o motivo.

**Quando atualiza:** sozinha, depois de cada atualização do painel (botão, 05:00 ou base nova), em outro processo e em um
ou dois minutos. O painel não espera por ela e não é afetado se ela falhar. A tela Atualizar diz se a última carga deu certo, e
`pj_carga` traz a data de cada base. Também dá para carregar na mão, fora de 01:00 às 06:00:

```
python manage.py carregar_base_projuris
```

A carga monta as tabelas à parte e só no fim, numa transação, põe as novas no lugar das atuais: relatório em andamento não espera a
carga, só o instante da troca. Permissão dada à mão numa tabela se perde na troca, e visão criada por fora sobre elas faz a carga falhar. Se a conferência não passar, ou se outra atualização entrar no meio, fica a carga
anterior.

## Tabelas

| Tabela | Uma linha por | Chave |
|---|---|---|
| `pj_pasta` | pasta do ProJuris | `id_processo` |
| `pj_numero` | número de processo, com quantas pastas ele tem (`qtd_pastas`; zero = está na PBL ou na planilha e não achou pasta) | `numero` |
| `pj_pasta_numero` | número ligado a uma pasta, com o `papel` e `como_ligou` | pasta, número e papel |
| `pj_desdobramento` | desdobramento da pasta (recurso, cumprimento...) | `id_desdobramento` |
| `pj_garantia` | garantia lançada na pasta | `id_garantia` |
| `pj_liberacao` | liberação, ligada à garantia | `id_liberacao` |
| `pj_quitacao` | quitação (condenação, acordo...) | `id_quitacao` |
| `pj_custa` | lançamento de custas e outras despesas (também pensão mensal e apólice; mais da metade vem sem tipo do ProJuris) | `id_custa` |
| `pj_requisicao` | requisição do ProJuris (cadastro, resultado, financeira...) | `id_requisicao` |
| `pj_pagamento` | requisição financeira (pagamento pedido ao SAP): condenação, acordo, custas, multa, outros | `id_requisicao` |
| `pj_evento` | nome de andamento e quantas vezes aparece; nome usado menos de 5 vezes vira "outro evento (raro)", porque pode ter sido digitado | `id_evento` (muda a cada carga) |
| `pj_andamento` | andamento da pasta. O relatório do ProJuris repete linhas inteiras (perto de 9%): `repetido` marca as cópias, e contagem deve usar `NOT repetido` | `id_andamento` (muda a cada carga) |
| `pj_banco` | aviso do banco (bloqueio, DJO, desbloqueio, resgate, baixa contábil), copiado do banco do dinheiro; `mes` é o mês em que o painel conta | `id_lancamento` (muda a cada rodada: não guarde como referência) |
| `pj_banco_pasta` | ligação do aviso do banco a cada pasta; `fracao` divide o valor quando há mais de uma | aviso e pasta |
| `pj_carga` | tabela carregada: data da base, linhas e observação | |

### Papel do número

- `atual`: o número atual do processo no ProJuris.
- `origem`: número de desdobramento da fase Inicial ou Conhecimento, diferente do atual. É uma leitura pela fase: o ProJuris
  não tem um campo "número de origem".
- `desdobramento`: número dos outros desdobramentos (recurso, cumprimento...).
- `PBL` e `planilha`: o número aparece nessa base. Liga à pasta pelo mesmo número ou, se não achar, pelo universo da
  judicialização. Número com menos de 8 dígitos não é ligado, porque casaria por acaso.

**Números dos desdobramentos:** vêm da extração da outra frente (os IDs mais baixos) e do comando `projuris_desdobramentos`, que lê o
resto pela API, do mais novo para baixo, cedendo a vez às outras buscas. Chamado de novo depois de terminar, ele lê só os criados
desde então. A busca de hora em hora não traz o número: desdobramento criado depois da última leitura fica sem ele. `pj_carga` diz até
qual ID os números estão completos e quantas pastas já têm.

## Datas

- Garantia: `data` é a de inclusão (início da vigência), a mesma do motor. `cadastrada_em` é quando entrou no ProJuris: há
  cadastros em massa muito depois.
- Liberação: data da liberação. Quitação: data do pagamento. Custa: data do pagamento ou, sem ela, do lançamento.
- Pagamento: data de lançamento no SAP ou, sem ela, a do cadastro da requisição, como no painel.
- `data_a_conferir`: data futura ou anterior a 1980, erro de digitação no ProJuris (nos avisos do banco, data futura ou vazia). O valor
  continua na soma; a data fica como está.

## Dinheiro: o que entra em soma

Todo valor fica registrado. A coluna `soma` diz se ele conta e `motivo_fora` explica por que não. Filtre sempre por `soma`.

| Motivo | Onde |
|---|---|
| valor de R$ 50 milhões ou mais, a conferir (o mesmo limite do motor) | garantias, liberações, quitações e custas |
| sem valor | garantias, liberações, quitações e custas |
| a pasta ou a garantia ainda não está na base | garantias, liberações, quitações e custas |
| duplicidade ou estorno marcado no ProJuris | garantias e as liberações delas |
| sem a marca de liberada (a transferência para depósito judicial conta com qualquer marca) | liberações |
| estornada; não paga | quitações |
| não paga | custas |
| sem valor; valor de R$ 50 milhões ou mais | pagamentos |
| requisição não executada (em aberto, reprovada, cancelada...) | pagamentos |
| repete um desbloqueio | avisos do banco |

Na liberação, `valor` é limitado ao valor da garantia, como no motor, e `valor_lancado` guarda o que está no ProJuris.

O tipo "baixa contábil além do ligado a processo" (avisos do banco) são totais do mês, sem processo: só o que a baixa do mês
passa do despesamento já ligado. Por isso pode ter mais de R$ 50 milhões e entra em soma. O despesamento ligado a processo está
nas liberações.

`como_ligou` diz como cada valor chegou à pasta: pelo id do ProJuris, pela garantia liberada ou, nos avisos do banco, pela
camada de ligação (`docs/DADOS.md`).

Nas visões, `ligacao` e `camada` separam o certo do provável: `ligado`, `ligado por inferência`, `ligado pelo universo` e
`não ligado`. Para só o seguro, filtre `ligacao = 'ligado'`.

**Não some tipos diferentes juntos.** Banco e ProJuris são duas visões do mesmo dinheiro, e há entradas e saídas.

**Garantias: `soma` não é o número do painel.** Aqui entram também seguro, endosso de seguro e depósito recursal, e o depósito
judicial que repete um bloqueio, que o motor tira. Em 18/12/2026, só bloqueio, depósito judicial e penhora somavam R$ 7,17 bi
aqui e R$ 4,37 bi no motor. `no_motor` marca cada garantia e liberação que o motor conta (também em `pj_dinheiro`). O painel mostra só
as de liminar, de 2022 em diante; a condenação fica à parte. Para chegar ao número do painel:

```sql
SELECT count(*), sum(valor) FROM pj_garantia
 WHERE no_motor AND data >= '2022-01-01' AND upper(coalesce(classificacao, '')) NOT LIKE 'CONDENA%';
```

**Quitações desde 2024:** os pagamentos passaram a ser registrados nas requisições financeiras, que estão em `pj_pagamento`. O mesmo pagamento pode estar também em quitações, custas e garantias:
não some pagamentos com elas. Pagamento sem pasta (raro) entra em soma, como no painel, mas não aparece em `pj_dinheiro_por_pasta`.

## Visões

| Visão | O que tem |
|---|---|
| `pj_dinheiro` | todo o dinheiro, uma linha por valor e pasta, com origem, tipo, data, `soma`, `como_ligou` e `ligacao`. Aviso do banco com mais de uma pasta: `valor` é a parte da pasta e `valor_inteiro` o valor cheio |
| `pj_dinheiro_por_pasta` | soma por pasta, origem, tipo e ligação (só o que entra em soma) |
| `pj_numeros_em_varias_pastas` | números com 8 dígitos ou mais que aparecem em mais de uma pasta |

**Requisições e andamentos** vêm dos relatórios do ProJuris completados com a API, que só existem durante a atualização do painel. Cada
rodada guarda uma cópia enxuta em `base_projuris`, na pasta de dados. Texto livre e nome de pessoa ficam de fora (registro do SAP só
quando é número). Se uma rodada não conseguir guardar, valem as bases da anterior e `pj_carga` avisa. Em `pj_andamento`,
`data_a_conferir` marca data anterior a 1980, realização no futuro ou data a mais de 2 anos. `financeira` em `pj_requisicao` é o tipo
que começa com "FINANCEIRO".

```sql
-- todo o dinheiro de uma pasta, em ordem de data
SELECT d.* FROM pj_dinheiro d WHERE d.id_processo = (SELECT id_processo FROM pj_pasta WHERE pasta = '<pasta>') ORDER BY d.data;
-- todos os números de uma pasta
SELECT x.numero, x.papel, x.como_ligou FROM pj_pasta_numero x JOIN pj_pasta p USING (id_processo) WHERE p.pasta = '<pasta>';
```

## Totais por mês

Para relatório por período, use os totais prontos, que respondem em poucos milésimos de segundo em vez de somar milhões de linhas:

| Tabela | O que tem |
|---|---|
| `pj_resumo_dinheiro` | quantidade e valor por mês, origem, tipo, `ligacao`, `soma` e `no_motor`, somados de `pj_dinheiro` (filtre `soma`) |
| `pj_resumo_andamento` | quantidade de andamentos por mês, evento e se foi realizado |

## Conferência de cada carga

- Linhas e centavos gravados iguais aos dos arquivos da API; linhas da extração dos desdobramentos lidas.
- Pagamentos de 2022 em diante iguais aos do painel da mesma rodada, por grupo, em quantidade e valor.
- Requisições e andamentos: todas as linhas da base da rodada, com a pasta achada.
- Avisos do banco iguais aos do banco do dinheiro, por tipo.
- Cada garantia e liberação do banco do dinheiro existe aqui, na mesma pasta, com o mesmo valor e a mesma data.
- Quase nenhum valor sem pasta.

As duas últimas aceitam até 0,5% de diferença, porque as bases da API mudam entre uma rodada e outra.
