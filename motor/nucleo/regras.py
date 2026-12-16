"""Regras comuns da Judicialização (painel gerencial e painel de auditoria usam as mesmas).

- classe_evento(evento): o que um andamento do ProJuris diz sobre a liminar.
    'INT'  = cumprimento integral registrado pela Judicialização
    'PARC' = cumprimento parcial registrado pela Judicialização
    'CUMP' = cumprimento registrado por evento antigo (antes do evento da Judicialização, que existe desde 18/09/2026); conta como cumprimento
    'ENC'  = encerra a liminar sem cumprimento (revogação, cassação, efeito suspensivo deferido à empresa, reconsideração
             deferida, perda de objeto, sentença improcedente ou de extinção, acordo fechado, arquivamento)
    None   = não encerra (inclui deferimentos, tentativas e negociações de acordo, sentença procedente, que confirma
             a liminar, publicação/conclusão para sentença, cumprimento de sentença, contingenciamento)
- FERIADOS: feriados nacionais + Carnaval (segunda e terça) + Corpus Christi, para contar dias úteis.
- garantias ESTORNADO ficam fora; CONDENAÇÃO vem marcada (cond = 1) para ser mostrada à parte; registros repetidos com a mesma
  pasta, tipo, data, valor e número de documento contam uma vez (possível duplicidade sem a marca), aprovado pelo Atila em 12/12.
- sql_bloqueios(garantias, base): cada bloqueio de dinheiro uma vez só (o depósito judicial que repete um bloqueio
  já lançado não conta de novo), com valor liberado pelo valor informado.
- episodios(con, andamentos, base): LIMINAR = episódio de deferimento numa pasta (aprovado pelo Atila em 12/12). Uma nova
  decisão de liminar na mesma pasta só abre uma liminar NOVA se vier mais de 30 dias depois da decisão anterior E não for
  "no curso do processo (sentença/recurso)". Até 30 dias, ou na sentença/recurso, é a mesma liminar (reiteração/confirmação).
  Deferimentos com realizado = 'Não' contam (a decisão existe). Identificador da liminar (lid) = pasta na 1ª liminar da
  pasta e "pasta-N" a partir da 2ª. Cada evento (desfecho, bloqueio) pertence à liminar cuja janela [dt, prox) o contém.
  Para prazo e tempo até o cumprimento continua valendo o último deferimento antes do cumprimento, dentro da liminar.
"""
import re, datetime as dt
import numpy as np

DEFS = ['Deferimento de Liminar/Tutela Antecipada', 'Deferimento de Liminar/Tutela Antecipada no Curso do Processo (Sentença/Recurso)',
        'Deferimento de liminar - BACKLOG',
        'DESATIVADO - PC1 - Procedimento Comum Concessão de Tutela Antecipada']   # evento antigo da operação NDI (fev/2025 a jan/2026); depois virou "Deferimento..."
# Operação (Hapvida x NDI) pelo grupo de contabilidade da pasta; R1/R2 é só a base de origem no sistema (a R2 foi incorporada à R1 em 2026)
OPERACAO_SQL = "CASE {p}grupo_contabilidade WHEN '31' THEN 'Hapvida' WHEN '1277' THEN 'NDI' ELSE 'Outra' END"
TRATATIVA = 'Judicialização - Obrigação de Fazer/Não Fazer - Tratativa sem Comprovação de Cumprimento'
CUMP_ANT = {'Liminar Cumprida', 'Manifestação - Cumprimento da Liminar', 'Comprovante de Cumprimento de Obrigação', 'Cumprimento de Liminar',
            'Manifestação de Cumprimento', 'Cumprimento - Obrigação de Fazer', 'Cumprimento de Decisão'}   # aprovado pelo Atila em 12/12: contam como cumprimento
_PROC = r'\b(C25|J11|T21|T22|CE17|JE10|CAE4|TE8)PP?\b'          # códigos de sentença procedente / parcialmente procedente
_NAO = re.compile(r'Tentativa|Mutir|Negocia|Minuta|Indicação|Encaminhado|Submetido|Preparação|em Andamento|Andamento de|Infrutífero|Distrato|Descumprido'
                  r'|^Manifestação - (Acordo|Provas)|^Intimação|Procedente|Procedência|Publicação|Concluso|Aguardando|Embargos|Cumprimento de Sentença'
                  r'|Execução de Sentença|Liquidação|Pedido|Contingenciamento|Audiência de Encerramento|Trabalhista|Ofício|Notificação|' + _PROC)
_ENC1 = re.compile(r'Perda d[oe] [Oo]bjeto|Deferimento de Efeito Suspensivo em Agravo de Instrumento - Empresa|Reconsideração Deferido')   # antes da lista do que não encerra
_ENC = re.compile(r'Revoga|Cassa|Perda de objeto|sem objeto|Improced|Extin|\b(C25|J11|T21|T22|CE17|JE10|CAE4|TE8)[EIH]\b|Arquiv|Encerramento Baixa'
                  r'|^Acordo$|Homologação de Acordo|Acordo Protocolado|Pagamento (de|-) Acordo|Acordo Extrajudicial|Termo de Acordo|Resultado Frutífero'
                  r'|Cumprimento de Acordo|Acordo/Homologação|^Acordo - (Cível|Adm|Protocolo de Termo)$|ADME?10 - Acordo|ADM25|T45 - Acordo')

def classe_evento(ev):
    if not isinstance(ev, str) or ev in DEFS: return None
    if ev == TRATATIVA: return 'ENC'   # Atila 12/12: tratativa sem comprovação = outro desfecho, não cumprimento
    if ev.startswith('Judicialização - Cumprimento de obrigação de fazer/não fazer - Integral'): return 'INT'
    if ev.startswith('Judicialização - Cumprimento de obrigação de fazer/não fazer - Parcial'): return 'PARC'
    if ev in CUMP_ANT: return 'CUMP'
    if _ENC1.search(ev): return 'ENC'
    if _NAO.search(ev): return None
    if _ENC.search(ev): return 'ENC'
    return None

def _pascoa(y):
    a = y % 19; b, c = divmod(y, 100); d, e = divmod(b, 4); f = (b + 8) // 25; g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30; i, k = divmod(c, 4); l = (32 + 2 * e + 2 * i - h - k) % 7; m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31; dia = (h + l - 7 * m + 114) % 31 + 1
    return dt.date(y, mes, dia)
def _feriados(y):
    p = _pascoa(y); fx = [(1, 1), (4, 21), (5, 1), (9, 7), (10, 12), (11, 2), (11, 15), (12, 25)] + ([(11, 20)] if y >= 2024 else [])
    return [dt.date(y, m, d) for m, d in fx] + [p - dt.timedelta(days=48), p - dt.timedelta(days=47), p - dt.timedelta(days=2), p + dt.timedelta(days=60)]
FERIADOS = np.array(sorted(d for y in range(2015, 2031) for d in _feriados(y)), dtype='datetime64[D]')

def dias_uteis(a, b):
    """Dias úteis de a até b (conta a, não conta b; mesma convenção de antes), sem fins de semana nem feriados. Aceita arrays datetime64[D]."""
    return np.busday_count(a, b, holidays=FERIADOS)

TIPOS_BLOQ = "('BLOQUEIO JUDICIAL','DJO JUDICIAL','PENHORA ONLINE (SISBAJUD)')"
def sql_bloqueios(garantias, base):
    """SQL com um registro por bloqueio de dinheiro: pasta, dinc (data), v (valor), vl (valor liberado), tipo.
    - tipos: bloqueio judicial, depósito judicial (DJO) e penhora on-line; sem duplicidade marcada; abaixo de R$ 50 milhões
      (acima é digitação errada); data até a data da base.
    - o depósito judicial (DJO) que tem, na mesma pasta, um bloqueio ou penhora de mesmo valor (diferença até 1%) nos
      90 dias anteriores é o mesmo dinheiro transferido para a conta judicial: não conta de novo (o liberado dele vale
      para o bloqueio).
    - liberado = valor liberado informado; se vazio e a garantia está marcada como liberada, o valor inteiro; nunca acima do valor."""
    return f"""WITH g0 AS (SELECT row_number() OVER (ORDER BY pasta, garantia, data_de_inclusao_inicio_da_vigencia, valor_da_garantia, data_de_cadastro, identificador_de_garantias, rn0) rid, pasta, garantia tipo, CAST(data_de_inclusao_inicio_da_vigencia AS DATE) dinc, valor_da_garantia v,
        least(valor_da_garantia, CASE WHEN coalesce(valor_liberado, 0) > 0 THEN valor_liberado WHEN liberada = 'Sim' THEN valor_da_garantia ELSE 0 END) vl
        , CASE WHEN upper(coalesce(bloqueio_classificacao, '')) LIKE 'CONDENA%' THEN 1 ELSE 0 END cond, CASE WHEN upper(coalesce(bloqueio_classificacao, '')) LIKE '%MULTA ADMINISTRATIVA%' THEN 0
          WHEN regexp_replace(upper(coalesce(bloqueio_classificacao, '')), '^(LIMINAR - |CONDENACAO )', '') IN ('ASTREINTES', 'MULTA COERCITIVA - ART. 139 DO CPC') THEN 2
          WHEN upper(coalesce(bloqueio_classificacao, '')) LIKE '%ASTREINT%' OR upper(coalesce(bloqueio_classificacao, '')) LIKE '%MULTA%' THEN 1 ELSE 0 END mul, coalesce(trim(numero_do_documento), '') doc
      FROM (SELECT *, row_number() OVER (PARTITION BY pasta, garantia, CAST(data_de_inclusao_inicio_da_vigencia AS DATE), valor_da_garantia,
                    coalesce(nullif(trim(numero_do_documento), ''), '#' || rn0) ORDER BY CASE WHEN coalesce(bloqueio_classificacao, '') LIKE '%DUPLICIDADE%' OR upper(coalesce(bloqueio_classificacao, '')) = 'ESTORNADO' THEN 1 ELSE 0 END, data_de_cadastro, rn0) rep
            FROM (SELECT *, row_number() OVER (ORDER BY pasta, garantia, data_de_inclusao_inicio_da_vigencia, valor_da_garantia, data_de_cadastro, identificador_de_garantias, numero_do_documento, bloqueio_classificacao) rn0 FROM '{garantias}'))
      WHERE garantia IN {TIPOS_BLOQ} AND coalesce(bloqueio_classificacao, '') NOT LIKE '%DUPLICIDADE%' AND upper(coalesce(bloqueio_classificacao, '')) <> 'ESTORNADO' AND rep = 1
        AND valor_da_garantia > 0 AND valor_da_garantia < 5e7 AND CAST(data_de_inclusao_inicio_da_vigencia AS DATE) <= DATE '{base}'),
    par AS (SELECT j.rid jid, b.rid bid FROM g0 j JOIN g0 b ON b.pasta = j.pasta AND b.tipo <> 'DJO JUDICIAL' AND j.tipo = 'DJO JUDICIAL'
        AND abs(b.v - j.v) <= 0.01 * j.v AND b.dinc BETWEEN j.dinc - 90 AND j.dinc),
    lj AS (SELECT p.bid, max(j.vl) vlj FROM par p JOIN g0 j ON j.rid = p.jid GROUP BY 1)
    SELECT g0.pasta, g0.dinc, g0.v, greatest(g0.vl, least(g0.v, coalesce(lj.vlj, 0))) vl, g0.tipo, g0.cond, g0.mul FROM g0 LEFT JOIN lj ON lj.bid = g0.rid
    WHERE g0.rid NOT IN (SELECT jid FROM par)"""


# motivo da liberação (relatório "Liberações (Garantias)" do ProJuris) -> destino do dinheiro (Atila 12/12: separar em 3 grupos)
# 14/12 (reunião com a área de bloqueios e depósitos judiciais): despesamento = dinheiro que foi para o adverso = Relatório Despesamento,
# Alvará, Conversão em Renda e Levantamento pelo Adverso; Resgate Judicial = saiu da conta judicial e voltou para a empresa (não é despesa).
# Acordo e Quitação passam para "outro motivo". O campo "valor resgatado" = valor retirado da conta judicial (para qualquer destino).
LIB_DEV = ('Desbloqueio', 'Resgate Judicial')                               # voltou para a empresa (as duas formas)
# Atila 16/12/2026 (conceitos do jurídico): "Resgatado" = só o que voltou do depósito judicial (resgate judicial);
# "Desbloqueado" = voltou direto, sem ir para depósito judicial. As duas formas seguem somadas em vd; vrj = parte resgate judicial.
LIB_RES = ('Resgate Judicial',)
# Desbloqueio lançado numa garantia de depósito judicial (DJO) também é dinheiro que voltou do depósito: conta como resgatado.
TIPOS_DIRETO = ('BLOQUEIO JUDICIAL', 'PENHORA ONLINE (SISBAJUD)')
def sql_e_resgate(mot='motivo_da_liberacao', tipo='garantia'):
    q = lambda t: ', '.join("'" + x.replace("'", "''") + "'" for x in t)
    return f"({mot} IN ({q(LIB_RES)}) OR ({mot} IN ({q(LIB_DEV)}) AND coalesce({tipo}, '') NOT IN ({q(TIPOS_DIRETO)})))"
LIB_PAG = ('Relatório Despesamento', 'Alvara', 'Conversão em Renda', 'Levantamento pelo Adverso')   # despesamento (foi para o adverso)
LIB_TRF = ('Transferência - DJO', 'Transferência entre Contas Judiciais')  # foi para depósito judicial: continua preso
# o resto (estornado, encerramento de pasta, decisão judicial...) = liberado por outro motivo

def sql_liberacoes_validas(liberacoes):
    """Liberações que valem (regra da área responsável pelos depósitos judiciais, reunião de 14/12/2026): só a liberação com a
    marca "Liberada" = "Sim"; sem a marca, não está liberada, mesmo com motivo e valor lançados (decisão Atila 14/12: regra
    literal da área). A transferência para depósito judicial (LIB_TRF) não é liberação, o dinheiro segue em conta judicial:
    ela continua valendo com qualquer marca, para ligar o bloqueio ao depósito que o repete (o mesmo dinheiro)."""
    q = ', '.join("'" + x.replace("'", "''") + "'" for x in LIB_TRF)
    return f"""SELECT * FROM (SELECT DISTINCT * FROM '{liberacoes}') WHERE liberada = 'Sim' OR motivo_da_liberacao IN ({q})"""

def _lib_por_garantia(con, liberacoes):
    """Soma das liberações por garantia (pasta, tipo, data de inclusão, valor, número do documento), separada por destino.
    Sem as garantias marcadas como duplicidade/estornado (têm a mesma chave da garantia válida); cada liberação limitada ao
    valor da garantia (valor maior é digitação); valores acima de R$ 50 mi = digitação."""
    q = lambda t: ', '.join("'" + x.replace("'", "''") + "'" for x in t)
    return con.execute(f"""WITH l AS (SELECT pasta, garantia, data_de_inclusao_inicio_da_vigencia, valor_da_garantia, numero_do_documento, motivo_da_liberacao,
          least(valor_resgatado, valor_da_garantia) valor_resgatado FROM ({sql_liberacoes_validas(liberacoes)})
        WHERE coalesce(bloqueio_classificacao, '') NOT LIKE '%DUPLICIDADE%' AND upper(coalesce(bloqueio_classificacao, '')) <> 'ESTORNADO'
          AND coalesce(valor_resgatado, 0) < 5e7 AND coalesce(valor_da_garantia, 0) < 5e7)
      SELECT pasta, garantia tipo, CAST(data_de_inclusao_inicio_da_vigencia AS DATE) dinc, valor_da_garantia v, coalesce(trim(numero_do_documento), '') doc,
        sum(CASE WHEN motivo_da_liberacao IN ({q(LIB_DEV)}) THEN valor_resgatado ELSE 0 END) ldev,
        sum(CASE WHEN {sql_e_resgate()} THEN valor_resgatado ELSE 0 END) lres,
        sum(CASE WHEN motivo_da_liberacao IN ({q(LIB_PAG)}) THEN valor_resgatado ELSE 0 END) lpag,
        sum(CASE WHEN motivo_da_liberacao IN ({q(LIB_TRF)}) THEN valor_resgatado ELSE 0 END) ltrf,
        sum(CASE WHEN motivo_da_liberacao NOT IN ({q(LIB_DEV + LIB_PAG + LIB_TRF)}) OR motivo_da_liberacao IS NULL THEN valor_resgatado ELSE 0 END) lout
      FROM l GROUP BY ALL""").df()


import pandas as pd
REP_FORA = []   # [(dinc, v, cond)] tirados por _sem_repeticao na última chamada de bloqueios() (para a nota do "i")

def _sem_repeticao(out):
    """Atila 13/12/2026: tira repetições que sobram depois das regras de duplicidade e do pareamento com o depósito judicial.
    (1) mesma pasta, tipo, data e valor, com número de documento diferente: fica um registro (o de maior valor liberado);
    (2) depósito judicial (DJO) que ainda repete, na mesma pasta, o valor de um bloqueio/penhora (diferença até 1%) lançado
        nos 90 dias anteriores, mas que não pareou porque o bloqueio já tinha outro depósito: é o mesmo dinheiro lançado de
        novo; sai, e o que ele liberou passa para o bloqueio se for maior."""
    global REP_FORA
    cols = [c for c in ('vl', 'vd', 'vrj', 'vp', 'vt') if c in out.columns]
    o = out.reset_index(drop=True).copy()
    o['_k'] = range(len(o))
    o = o.sort_values(['pasta', 'tipo', 'dinc', 'v', 'vl', '_k'], ascending=[True, True, True, True, False, True])
    rep = o.duplicated(['pasta', 'tipo', 'dinc', 'v'], keep='first')
    fora = o[rep]; o = o[~rep].sort_values('_k')
    dj = o[o.tipo == 'DJO JUDICIAL']; bl = o[o.tipo != 'DJO JUDICIAL']
    tira = []
    if len(dj) and len(bl):
        cand = dj[['_k', 'pasta', 'dinc', 'v']].merge(bl[['_k', 'pasta', 'dinc', 'v']], on='pasta', suffixes=('', '_b'))
        cand = cand[(abs(cand.v_b - cand.v) <= .01 * cand.v) & (cand.dinc_b <= cand.dinc) & ((cand.dinc - cand.dinc_b).map(lambda d: d.days) <= 90)]
        cand = cand.assign(dv=abs(cand.v_b - cand.v)).sort_values(['_k', 'dv', 'dinc_b'], ascending=[True, True, False]).drop_duplicates('_k')
        o = o.set_index('_k', drop=False)
        for j, b in zip(cand['_k'], cand['_k_b']):
            if o.at[j, 'vl'] > o.at[b, 'vl']:
                for c in cols:
                    if c in ('vl', 'vd', 'vrj', 'vp'): o.at[b, c] = min(o.at[b, 'v'], o.at[j, c])
            if 'vt' in cols: o.at[b, 'vt'] = 1   # marca: o dinheiro foi para depósito judicial (recalculado abaixo)
            tira.append(j)
        fora = pd.concat([fora, o.loc[tira]]) if tira else fora
        o = o.drop(index=tira)
        if 'vt' in o.columns: o['vt'] = np.where(o.vt > 0, o.v - o.vl, o.vt)
    REP_FORA = list(zip(fora.dinc, fora.v, fora.cond))
    return o.drop(columns='_k').reset_index(drop=True)

def bloqueios(con, garantias, base, liberacoes=None):
    """Mesma regra de sql_bloqueios, com pareamento um para um: cada depósito judicial (DJO) só anula UM bloqueio/penhora
    (o mais próximo em valor e, no empate, o mais recente antes dele), e cada bloqueio só anula um depósito.
    Devolve DataFrame pasta, dinc, v, vl, tipo."""
    q = sql_bloqueios(garantias, base); base_sql = q.split('par AS')[0].rstrip().rstrip(',')
    con.execute("CREATE OR REPLACE TEMP TABLE g0_bloq AS " + base_sql + " SELECT * FROM g0")   # materializa: mesmos ids nas duas consultas
    g = con.execute("SELECT * FROM g0_bloq").df()
    cand = con.execute("""WITH g0 AS (SELECT * FROM g0_bloq) SELECT j.rid jid, b.rid bid, j.dinc jd, b.dinc bd, abs(b.v - j.v) dv FROM g0 j JOIN g0 b ON b.pasta = j.pasta
        AND b.tipo <> 'DJO JUDICIAL' AND j.tipo = 'DJO JUDICIAL' AND abs(b.v - j.v) <= 0.01 * j.v AND b.dinc BETWEEN j.dinc - 90 AND j.dinc""").df()
    cand = cand.sort_values(['jd', 'jid', 'dv', 'bd', 'bid'], ascending=[True, True, True, False, True])
    usado, par = set(), {}
    for r in cand.itertuples(index=False):
        if r.jid in par or r.bid in usado: continue
        par[r.jid] = r.bid; usado.add(r.bid)
    g = g.set_index('rid')
    if liberacoes is None:
        vlj = {b: g.at[j, 'vl'] for j, b in par.items()}
        out = g.drop(index=list(par)).copy()
        out['vl'] = [max(vl, min(v, vlj.get(i, 0))) for i, v, vl in zip(out.index, out.v, out.vl)]
        return _sem_repeticao(out.reset_index(drop=True)[['pasta', 'dinc', 'v', 'vl', 'tipo', 'cond', 'mul']])
    # com o relatório de liberações: vl = só o que saiu de fato (devolvido + pago + outro motivo); transferência para
    # depósito judicial não é liberação. vd = devolvido à empresa, vp = pago ao autor, vt = parte ainda presa que está
    # em depósito judicial. Garantia sem nenhuma liberação no relatório mantém o valor liberado da garantia (como "outro").
    import pandas as pd
    L = _lib_por_garantia(con, liberacoes)
    gg = g.reset_index()
    gg['dinc'] = pd.to_datetime(gg.dinc); L['dinc'] = pd.to_datetime(L.dinc)
    k = ['pasta', 'tipo', 'dinc', 'v', 'doc']
    gg['nk'] = gg.groupby(k).rid.transform('count')
    gg = gg.merge(L, on=k, how='left')
    tem = gg.ldev.notna()
    for c in ['ldev', 'lres', 'lpag', 'ltrf', 'lout']: gg[c] = gg[c].fillna(0) / gg.nk
    sai = gg.ldev + gg.lpag + gg.lout
    vl_novo = np.minimum(gg.v, sai); f = np.where(sai > 0, vl_novo / sai.where(sai > 0, 1), 0)
    gg['vd'] = np.where(tem, gg.ldev * f, 0); gg['vrj'] = np.where(tem, gg.lres * f, 0); gg['vp'] = np.where(tem, gg.lpag * f, 0)
    gg['vl'] = np.where(tem, vl_novo, gg.vl)
    gg['trf'] = np.where(tem, gg.ltrf, 0)
    gg = gg.set_index('rid')
    # bloqueio que o relatório diz ter sido transferido para depósito judicial (DJO), mas que não pareou pela regra de 1%/90 dias:
    # procura na mesma pasta um depósito judicial ainda sem par, lançado no mesmo dia ou depois, com o valor transferido (ou o valor
    # do bloqueio) com diferença de até 1%; um para um, o mais próximo em data. Sem isso o mesmo dinheiro contaria duas vezes como preso.
    usados = set(par) | set(par.values())
    bl = gg[(gg.tipo != 'DJO JUDICIAL') & (gg.ltrf > 0) & ~gg.index.isin(usados)]
    dj = gg[(gg.tipo == 'DJO JUDICIAL') & ~gg.index.isin(usados)]
    if len(bl) and len(dj):
        cand = bl.reset_index()[['rid', 'pasta', 'dinc', 'v', 'ltrf']].merge(dj.reset_index()[['rid', 'pasta', 'dinc', 'v']], on='pasta', suffixes=('', '_j'))
        cand = cand[(cand.dinc_j >= cand.dinc) & ((abs(cand.v_j - cand.ltrf) <= .01 * cand.v_j) | (abs(cand.v_j - cand.v) <= .01 * cand.v_j))]
        cand = cand.assign(dd=(cand.dinc_j - cand.dinc).dt.days).sort_values(['dd', 'rid', 'rid_j'])
        for r in cand.itertuples(index=False):
            if r.rid_j in usados or r.rid in usados: continue
            par[r.rid_j] = r.rid; usados.add(r.rid_j); usados.add(r.rid)
    gg['dinc'] = gg.dinc.dt.date
    out = gg.drop(index=list(par)).copy()
    for j, b in par.items():          # bloqueio que virou depósito judicial: vale o que aconteceu com o depósito, se liberou mais
        if gg.at[j, 'vl'] > out.at[b, 'vl']:
            for c in ['vl', 'vd', 'vrj', 'vp']: out.at[b, c] = min(out.at[b, 'v'], gg.at[j, c])
        out.at[b, 'trf'] = max(out.at[b, 'trf'], 1)   # marca: o dinheiro foi para depósito judicial
    preso = out.v - out.vl
    out['vt'] = np.where((out.tipo == 'DJO JUDICIAL') | (out.trf > 0), preso, 0)
    return _sem_repeticao(out.reset_index(drop=True)[['pasta', 'dinc', 'v', 'vl', 'tipo', 'cond', 'mul', 'vd', 'vrj', 'vp', 'vt']])

def fora_por_duplicidade(con, garantias, base):
    """Valor e quantidade deixados fora por possível duplicidade: mesma pasta, tipo, data, valor e número de documento (sem a marca DUPLICIDADE)."""
    return con.execute(f"""SELECT count(*) n, coalesce(sum(valor_da_garantia), 0) v FROM (SELECT *, row_number() OVER (PARTITION BY pasta, garantia,
        CAST(data_de_inclusao_inicio_da_vigencia AS DATE), valor_da_garantia, coalesce(nullif(trim(numero_do_documento), ''), '#' || rn0) ORDER BY CASE WHEN coalesce(bloqueio_classificacao, '') LIKE '%DUPLICIDADE%' OR upper(coalesce(bloqueio_classificacao, '')) = 'ESTORNADO' THEN 1 ELSE 0 END, data_de_cadastro, rn0) rep
        FROM (SELECT *, row_number() OVER (ORDER BY pasta, garantia, data_de_inclusao_inicio_da_vigencia, valor_da_garantia, data_de_cadastro, identificador_de_garantias, numero_do_documento, bloqueio_classificacao) rn0 FROM '{garantias}'))
      WHERE rep > 1 AND garantia IN {TIPOS_BLOQ} AND coalesce(bloqueio_classificacao, '') NOT LIKE '%DUPLICIDADE%' AND upper(coalesce(bloqueio_classificacao, '')) <> 'ESTORNADO'
        AND valor_da_garantia > 0 AND valor_da_garantia < 5e7 AND CAST(data_de_inclusao_inicio_da_vigencia AS DATE) <= DATE '{base}'""").fetchone()


CURSO = 'Deferimento de Liminar/Tutela Antecipada no Curso do Processo (Sentença/Recurso)'
GAP_NOVA = 30   # dias corridos


def sql_episodios(andamentos, base):
    """Liminares (episódios) por pasta: pasta, ep, lid, dt (decisão que abre), cad (cadastro mais antigo dessa data),
    prox (data em que abre a liminar seguinte da pasta; NULL = última), ndec (decisões dentro da liminar)."""
    defs = ', '.join("'" + d.replace("'", "''") + "'" for d in DEFS)
    return f"""WITH a AS (SELECT CAST(pasta AS VARCHAR) pasta, CAST(data AS DATE) dt, CAST(data_de_cadastro AS DATE) cad, evento FROM '{andamentos}'
        WHERE evento IN ({defs}) AND data IS NOT NULL AND CAST(data AS DATE) <= DATE '{base}'),
      dd AS (SELECT pasta, dt, min(cad) cad, bool_and(evento = '{CURSO}') so_curso FROM a GROUP BY 1, 2),
      s AS (SELECT *, lag(dt) OVER (PARTITION BY pasta ORDER BY dt) ant FROM dd),
      n AS (SELECT *, CASE WHEN ant IS NULL OR (dt - ant > {GAP_NOVA} AND NOT so_curso) THEN 1 ELSE 0 END nova FROM s),
      k AS (SELECT *, sum(nova) OVER (PARTITION BY pasta ORDER BY dt ROWS UNBOUNDED PRECEDING) ep FROM n),
      e AS (SELECT pasta, ep, min(dt) dt, arg_min(cad, dt) cad, count(*) ndec FROM k GROUP BY 1, 2)
    SELECT pasta, CAST(ep AS INT) ep, CASE WHEN ep = 1 THEN pasta ELSE pasta || '-' || CAST(ep AS INT) END lid, dt, cad,
      lead(dt) OVER (PARTITION BY pasta ORDER BY ep) prox, ndec FROM e"""


def episodios(con, andamentos, base):
    return con.execute(sql_episodios(andamentos, base)).df()


# ---------------------------------------------------------------------------------------------------------------------------------
# 16/12 (Atila: "garanta que sempre rode direito"): leitura do número do processo digitado em texto livre (campo "Texto descritivo da
# conta" = detalhes da movimentação judicial). O texto vem digitado à mão: espaço invisível (NBSP, espaço fino, largura zero, BOM),
# traço diferente, ponto/barra/espaço no lugar do separador, número no meio do texto ("REG RESGATE JUDICIAL 0000000-00..."), zero a
# mais na frente do sequencial. A leitura troca todo caractere invisível por espaço comum, aceita qualquer separador e procura o número
# em qualquer ponto do texto. Vale o 1º número com dígito verificador certo; sem nenhum certo, vale o 1º escrito com a máscara oficial.
import unicodedata as _ud
_TRACOS = dict.fromkeys(map(ord, '‐‑‒–—―−﹘﹣－'), '-')
_SEPN = r'[\s.\-/_,;:]*'
_CNJ_RX = re.compile(r'(?<!\d)0?(\d{7})' + _SEPN + r'(\d{2})' + _SEPN + r'(\d{4})' + _SEPN + r'(\d)' + _SEPN + r'(\d{2})' + _SEPN + r'(\d{4})(?!\d)', re.ASCII)
_MASCARA = re.compile(r'^0?\d{7}-\d{2}\.\d{4}\.\d\.\d{2}\.\d{4}$', re.ASCII)
def limpa_texto(t):
    """Texto com todo espaço/caractere invisível trocado por espaço comum e traços unificados."""
    if t is None or (isinstance(t, float) and t != t): return ''
    t = _ud.normalize('NFKC', str(t)).translate(_TRACOS)
    return re.sub(r'\s+', ' ', ''.join(' ' if _ud.category(ch) in ('Zs', 'Zl', 'Zp', 'Cc', 'Cf') else ch for ch in t)).strip()
def dv_cnj(n):
    """Dígito verificador do número único do processo (módulo 97, Resolução 65/2008 do CNJ)."""
    return len(n) == 20 and n.isascii() and n.isdigit() and int(n[:7] + n[9:] + n[7:9]) % 97 == 1
def numeros_processo(t):
    """Todos os números de processo (20 dígitos) achados no texto, na ordem; o zero a mais na frente é tirado."""
    t = limpa_texto(t); out = []
    for m in _CNJ_RX.finditer(t):
        n = ''.join(m.groups())
        if n not in [x for x, _ in out]: out.append((n, bool(_MASCARA.match(re.sub(r'\s', '', m.group(0))))))
    return out
def _janela(t):
    """Número colado em outro (digitado duas vezes, dígito a mais no fim, zeros na frente): a 1ª janela de 20 dígitos seguidos, dentro de
    um trecho de dígitos e separadores, com dígito verificador certo, ano entre 1990 e o ano seguinte e segmento da justiça de 1 a 9."""
    for m in re.finditer(r'\d[\d.\-/ ]{18,}\d', t, re.ASCII):
        d = re.sub(r'\D', '', m.group(0), flags=re.ASCII)
        for i in range(0, len(d) - 19):
            n = d[i:i + 20]
            if dv_cnj(n) and 1990 <= int(n[9:13]) <= dt.date.today().year + 1 and n[13] != '0': return n
    return ''
def numero_processo(t):
    """O número do processo do texto ('' se não houver): o 1º com dígito verificador certo; senão o 1º com a máscara oficial; senão um
    número colado em outro (ver _janela)."""
    ns = numeros_processo(t)
    for n, _ in ns:
        if dv_cnj(n): return n
    for n, masc in ns:
        if masc: return n
    t = limpa_texto(t); n = _janela(t)
    if n: return n
    m = re.match(r'(\d{7})-?(\d{2})\.?(\d{4})\.?(\d)\.?(\d{2})\.?(\d{4})', t, re.ASCII)   # leitura antiga (número no começo do texto), mantida
    return ''.join(m.groups()) if m else ''
def parece_ter_numero(t):
    """Texto com 18 ou mais dígitos (sinal de número de processo digitado), para a conferência de cada rodada."""
    return sum('0' <= ch <= '9' for ch in limpa_texto(t)) >= 18

# Conferência automática da leitura (roda em toda rodada do motor e no teste do JudHub). Formatos com números montados aqui (não são de
# processo real): se algum der errado, a rodada para.
def _num_teste(seq, ano, j, tr, orig):
    for dv in range(100):
        n = f'{seq:07d}{dv:02d}{ano}{j}{tr:02d}{orig:04d}'
        if dv_cnj(n): return n
_N1 = _num_teste(1234567, 2025, 8, 6, 1)
_M1 = f'{_N1[:7]}-{_N1[7:9]}.{_N1[9:13]}.{_N1[13]}.{_N1[14:16]}.{_N1[16:]}'
_CASOS = [(_M1, _N1), (' ' + _M1, _N1), ('​' + _M1 + '﻿', _N1), (_M1.replace('-', '–'), _N1), (_M1.replace('.', ' '), _N1),
          (_M1.replace('.', '/'), _N1), (_N1, _N1), ('0' + _M1, _N1), ('REG RESGATE JUDICIAL ' + _M1 + ' REF X', _N1), ('PROC. ' + _M1, _N1),
          ('\uff11' + _M1[1:], _N1), ('RESGATE JUDICIAL', ''), ('APLICAÇÃO - FECHAMENTO', ''), (_M1[:-3], ''), ('', ''), (None, ''),
          ('REF ' + _N1[:-1] + str((int(_N1[-1]) + 1) % 10), ''), ('\u0661\u0662\u0663\u0664\u0665\u0666\u0667-40.2025.8.06.0001', ''), (_M1 + _M1, _N1), (_M1 + '4', _N1), ('0000000000' + _N1, _N1)]
def confere_leitura():
    erros = [(t, numero_processo(t), n) for t, n in _CASOS if numero_processo(t) != n]
    if erros: raise AssertionError(f'leitura do número do processo com erro: {erros}')
    return len(_CASOS)
