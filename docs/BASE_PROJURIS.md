# Base relacional do ProJuris (tabelas `pj_*`)

Fica no banco do FarolJud, ao lado das tabelas do banco do dinheiro (`docs/DADOS.md`), que não mudam. A **pasta** é o
centro: todo número, garantia, liberação, quitação e custa aponta para ela pelo id do ProJuris, e o próprio banco impede
um valor de apontar para uma pasta que não existe.

**Quando atualiza:** só com o comando abaixo, enquanto esta base está em conferência. Não faz parte da rodada do motor
nem da rotina das 05:00. A data de cada base está em `pj_carga`.

```
python manage.py carregar_base_projuris
```

O comando refaz tudo numa transação. Se a conferência não passar, fica a carga anterior.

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
| `pj_custa` | lançamento de custas e outras despesas | `id_custa` |
| `pj_banco` | aviso do banco (bloqueio, DJO, desbloqueio, resgate, baixa contábil), copiado do banco do dinheiro | `id_lancamento` |
| `pj_banco_pasta` | ligação do aviso do banco a cada pasta; `fracao` divide o valor quando há mais de uma | aviso e pasta |
| `pj_carga` | tabela carregada: data da base, linhas e observação | |

### Papel do número

- `atual`: o número atual do processo no ProJuris.
- `origem`: número de desdobramento da fase Inicial ou Conhecimento, diferente do atual. É uma leitura pela fase: o ProJuris
  não tem um campo "número de origem".
- `desdobramento`: número dos outros desdobramentos (recurso, cumprimento...).
- `PBL` e `planilha`: o número aparece nessa base. Liga à pasta pelo mesmo número ou, se não achar, pelo universo da
  judicialização. Número com menos de 8 dígitos não é ligado, porque casaria por acaso.

**Desdobramentos incompletos:** a extração que traz o número dos desdobramentos ainda não terminou no ProJuris. Pasta sem
número de desdobramento aqui pode ter um lá. `pj_carga` diz quantas pastas já têm.

## Dinheiro: o que entra em soma

Todo valor fica registrado. A coluna `soma` diz se ele conta e `motivo_fora` explica por que não. Filtre sempre por `soma`.

| Motivo | Onde |
|---|---|
| valor de R$ 50 milhões ou mais, a conferir (o mesmo limite do motor) | todas |
| sem valor | todas |
| duplicidade ou estorno marcado no ProJuris | garantias e as liberações delas |
| sem a marca de liberada (a transferência para depósito judicial conta com qualquer marca) | liberações |
| estornada; não paga | quitações |
| não paga | custas |
| repete um desbloqueio | avisos do banco |

Na liberação, `valor` é limitado ao valor da garantia, como no motor, e `valor_lancado` guarda o que está no ProJuris.

`como_ligou` diz como cada valor chegou à pasta: pelo id do ProJuris, pela garantia liberada ou, nos avisos do banco, pela
camada de ligação (`docs/DADOS.md`).

**Não some tipos diferentes juntos.** Banco e ProJuris são duas visões do mesmo dinheiro, e há entradas e saídas. A garantia
aqui inclui seguro, fiança e condenação, e não tira o mesmo dinheiro lançado duas vezes sem marca de duplicidade. Para os
números do painel, use o banco do dinheiro.

**Quitações desde 2024:** os pagamentos passaram a ser registrados nas requisições financeiras, que ainda não estão aqui.

## Visões

| Visão | O que tem |
|---|---|
| `pj_dinheiro` | todo o dinheiro, uma linha por valor e pasta, com origem, tipo, data, `soma` e `como_ligou` |
| `pj_dinheiro_por_pasta` | soma por pasta, origem e tipo (só o que entra em soma) |
| `pj_numeros_em_varias_pastas` | números que aparecem em mais de uma pasta |

```sql
-- todo o dinheiro de uma pasta, em ordem de data
SELECT d.* FROM pj_dinheiro d WHERE d.id_processo = (SELECT id_processo FROM pj_pasta WHERE pasta = '<pasta>') ORDER BY d.data;
-- todos os números de uma pasta
SELECT x.numero, x.papel, x.como_ligou FROM pj_pasta_numero x JOIN pj_pasta p USING (id_processo) WHERE p.pasta = '<pasta>';
```

## Conferência de cada carga

- Linhas e centavos gravados iguais aos das bases lidas.
- Avisos do banco iguais aos do banco do dinheiro, por tipo.
- Cada garantia e liberação do banco do dinheiro existe aqui, na mesma pasta e com o mesmo valor (aceita até 0,5% de diferença,
  porque a base da API muda entre uma rodada e outra).
