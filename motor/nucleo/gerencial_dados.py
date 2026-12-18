"""Monta os dados do painel gerencial da Judicialização a partir das bases prontas.

Uso: python3 gerencial_dados.py SAIDA.json [HISTORICO_PAINEL_AUDITORIA.csv.gz]
  Lê a versão mais recente de cada base em prontas/ (e as fotos anteriores da PBL para comparar).
  HISTORICO = historico.csv.gz do painel de auditoria (casos de 2026 por data da base). Padrão:
  ~/mnt/Downloads/Painel Judicializacao/historico.csv.gz

Universo e regras (iguais ao painel de auditoria e ao deck de SLA, combinadas com o Atila):
- Liminar = episódio de deferimento numa pasta do ProJuris (regras.episodios: nova decisão só abre liminar nova se vier
  mais de 30 dias depois da anterior e não for no curso do processo), decidida a partir de 01/01/2024; data = decisão que
  abre a liminar. Ongoing = cadastro dessa decisão a partir de 01/06/2026; backlog = antes. Desfechos e bloqueios
  pertencem à liminar cuja janela (da decisão até a liminar seguinte da pasta) os contém.
- Desfecho = primeiro evento depois da decisão que registra cumprimento da Judicialização ou encerra a liminar
  (sentença, revogação, arquivamento, perda de objeto, acordo...). O evento de cumprimento só existe desde 18/09/2026.
- Bloqueio = garantia BLOQUEIO JUDICIAL, DJO JUDICIAL ou PENHORA ONLINE depois da decisão, sem duplicidade e abaixo
  de R$ 50 milhões (valores digitados errado). Destino do dinheiro = motivo de cada liberação no relatório de liberações
  (regras.bloqueios com liberacoes): devolvido, pago ao autor, outro; transferência para depósito judicial não é liberação.
- Casos de 2026 com etapa na PBL, planilha e pendências: vêm do histórico do painel de auditoria (uma foto por data).
"""
import sys, os, json, gzip, glob, re, unicodedata, datetime as dt
import duckdb, pandas as pd, numpy as np

AQUI = os.path.dirname(os.path.abspath(__file__)); PASTA = os.path.dirname(AQUI); PR = os.environ['JUDHUB_MOTOR_PRONTAS']   # JudHub: pasta prontas/ vem do comando (era PASTA/prontas)
EXT = '--externo' in sys.argv; sys.argv = [a for a in sys.argv if a != '--externo']
saida = sys.argv[1]
HIST = sys.argv[2]   # JudHub: histórico do painel de auditoria é obrigatório (era padrão em ~/mnt/Downloads)
sys.path.insert(0, AQUI)
from areas import grp, ASSIST, NASSIST, JUR
from regras import OPERACAO_SQL, DEFS, classe_evento, dias_uteis, bloqueios, fora_por_duplicidade, sql_episodios, LIB_DEV, LIB_RES, TIPOS_DIRETO, LIB_PAG, LIB_TRF, TIPOS_BLOQ, sql_liberacoes_validas, numero_processo, parece_ter_numero, confere_leitura

def ult(fonte, tab, n=1):
    a = sorted(glob.glob(os.path.join(PR, fonte, tab, '????-??-??.parquet')))
    assert a, f'falta prontas/{fonte}/{tab}'
    return a[-n:] if n > 1 else a[-1]
def data_de(p): return os.path.basename(p)[:10]

# 15/12 (Atila): histórico completo desde o corte (padrão 01/01/2022, primeiro ano com todas as bases de dinheiro). Antes era 01/01/2024.
CORTE = os.environ.get('CORTE', '2022-01-01'); Y0 = int(CORTE[:4]); assert CORTE.endswith('-01-01')
c = duckdb.connect()
c.execute("SET memory_limit='1200MB'; SET threads=4; SET preserve_insertion_order=false")
c.execute(f"SET temp_directory='{os.environ['JUDHUB_MOTOR_TMP']}'")   # JudHub: temporários na pasta do comando (era ~/conv_tmp)
F = {k: ult(*k.split('/')) for k in ['projuris/andamentos', 'projuris/processos', 'projuris/garantias', 'projuris/requisicoes',
                                      'pbl/liminares', 'pbl/bloqueios', 'pbl/transacoes', 'pbl/processos', 'projuris/liberacoes']}
meta = {'corte': CORTE, 'y0': Y0, 'gerado': (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).strftime('%d/%m/%Y %H:%M'),
        'bases': {k: data_de(v) for k, v in F.items()}}

defs = ', '.join("'" + d.replace("'", "''") + "'" for d in DEFS)
# classificação dos eventos (regras.py): INT/PARC/CUMP = cumprimento; ENC = encerra a liminar sem cumprimento; o resto não encerra
evs = [r[0] for r in c.execute(f"SELECT DISTINCT evento FROM '{F['projuris/andamentos']}' WHERE evento IS NOT NULL").fetchall()]
CL = pd.DataFrame([(e, classe_evento(e)) for e in evs if classe_evento(e)], columns=['evento', 'cl'])
c.register('cl_df', CL); c.execute("CREATE TABLE cl AS SELECT * FROM cl_df")
# evento de desfecho só conta se realizado (realizado <> 'Não') e com data até a data da base
c.execute(f"""CREATE TABLE ev AS SELECT a.pasta, CAST(a.data AS DATE) AS data, CAST(a.data_de_cadastro AS DATE) cad, a.evento,
   CASE WHEN coalesce(a.realizado, '') <> 'Não' AND CAST(a.data AS DATE) <= DATE '{data_de(F['projuris/andamentos'])}' THEN cl.cl END cl FROM '{F['projuris/andamentos']}' a LEFT JOIN cl USING (evento)
  WHERE a.data IS NOT NULL AND (a.evento IN ({defs}) OR cl.cl IS NOT NULL OR a.evento LIKE 'Reiteração de Intimação%')""")
DMAX = f"(SELECT max(data) FROM ev WHERE data <= DATE '{data_de(F['projuris/andamentos'])}')"
# liminares (episódios, regras.py) até a última decisão da base; janela de cada uma = [dt, prox)
c.execute(f"""CREATE TABLE ept AS {sql_episodios(F['projuris/andamentos'], data_de(F['projuris/andamentos']))}""")
c.execute(f"CREATE TABLE d AS SELECT lid, pasta, ep, dt, cad, prox FROM ept WHERE dt >= DATE '{CORTE}'")
# liminares decididas antes de 2024 (só para somar os bloqueios lançados de 2024 em diante na evolução mês a mês)
c.execute(f"CREATE TABLE d0 AS SELECT lid, pasta, ep, dt, prox FROM ept WHERE dt < DATE '{CORTE}'")
c.execute("CREATE TABLE dp AS SELECT pasta, min(dt) dt FROM d GROUP BY 1")   # por pasta (erros de cadastro)
JAN = lambda x, col: f"{x}.{col} >= d.dt AND (d.prox IS NULL OR {x}.{col} < d.prox)"
c.execute(f"""CREATE TABLE fim AS SELECT d.lid, min(e.data) dfim, arg_min(CASE WHEN e.cl = 'ENC' THEN 'O' ELSE 'C' END, (e.data, CASE WHEN e.cl = 'ENC' THEN 1 ELSE 0 END)) tfim
  FROM ev e JOIN d USING (pasta) WHERE {JAN('e', 'data')} AND e.cl IS NOT NULL GROUP BY 1""")
c.execute(f"""CREATE TABLE rei AS SELECT DISTINCT d.lid FROM ev e JOIN d USING (pasta) WHERE {JAN('e', 'data')} AND e.evento LIKE 'Reiteração de Intimação%'""")
# bloqueios (regras.py): cada dinheiro uma vez (depósito judicial que repete o bloqueio não conta de novo), liberado pelo valor informado
gb_df = bloqueios(c, F['projuris/garantias'], data_de(F['projuris/garantias']), F['projuris/liberacoes']); c.register('gb_df', gb_df); c.execute("CREATE TABLE gbt AS SELECT * FROM gb_df")   # liberado pelo motivo (relatório de liberações)
c.execute("CREATE TABLE gb AS SELECT * FROM gbt WHERE cond = 0")   # bloqueio da liminar; condenação fica à parte
c.execute(f"CREATE TABLE gc AS SELECT d.lid, sum(x.v) vcond FROM gbt x JOIN d USING (pasta) WHERE x.cond = 1 AND {JAN('x', 'dinc')} GROUP BY 1")
_n, _v = fora_por_duplicidade(c, F['projuris/garantias'], data_de(F['projuris/garantias'])); meta['dup_fora'] = {'n': int(_n), 'v': float(_v)}
# 13/12 (Atila): repetições que sobravam (mesma pasta, tipo, data e valor com documento diferente; depósito judicial a mais) saem da conta
import regras as _rg
_rf = pd.DataFrame(_rg.REP_FORA, columns=['d', 'v', 'cond']); _rf['d'] = pd.to_datetime(_rf.d)
meta['rep_fora'] = {a: {'n': int(((_rf.cond == 0) & (_rf.d >= a)).sum()), 'v': float(_rf.v[(_rf.cond == 0) & (_rf.d >= a)].sum())} for a in (CORTE, '2026-01-01')}
# 13/12 (Atila): "como chegamos ao valor" — do total lançado nas garantias do ProJuris até o valor do painel, passo a passo
_B0 = data_de(F['projuris/garantias']); FUNIL = {}
for _a in (CORTE, '2026-01-01'):
    _r = c.execute(f'''WITH r AS (SELECT *, row_number() OVER (ORDER BY pasta, garantia, data_de_inclusao_inicio_da_vigencia, valor_da_garantia, data_de_cadastro, identificador_de_garantias, numero_do_documento, bloqueio_classificacao) rn0
        FROM '{F['projuris/garantias']}' WHERE garantia IN ('BLOQUEIO JUDICIAL','DJO JUDICIAL','PENHORA ONLINE (SISBAJUD)') AND valor_da_garantia > 0
          AND CAST(data_de_inclusao_inicio_da_vigencia AS DATE) BETWEEN DATE '{_a}' AND DATE '{_B0}'),
      k AS (SELECT *, CASE WHEN valor_da_garantia >= 5e7 THEN 'big' WHEN coalesce(bloqueio_classificacao, '') LIKE '%DUPLICIDADE%' THEN 'dup'
          WHEN upper(coalesce(bloqueio_classificacao, '')) = 'ESTORNADO' THEN 'est' WHEN upper(coalesce(bloqueio_classificacao, '')) LIKE 'CONDENA%' THEN 'cond' ELSE 'ok' END k FROM r),
      d AS (SELECT *, row_number() OVER (PARTITION BY pasta, garantia, CAST(data_de_inclusao_inicio_da_vigencia AS DATE), valor_da_garantia,
          coalesce(nullif(trim(numero_do_documento), ''), '#' || rn0) ORDER BY data_de_cadastro, rn0) rep FROM k WHERE k = 'ok')
      SELECT 'tot', count(*), sum(valor_da_garantia) FROM r UNION ALL SELECT k, count(*), sum(valor_da_garantia) FROM k WHERE k <> 'ok' GROUP BY 1
      UNION ALL SELECT 'doc', count(*), sum(valor_da_garantia) FROM d WHERE rep > 1 UNION ALL SELECT 'resto', count(*), sum(valor_da_garantia) FROM d WHERE rep = 1''').fetchall()
    _f = {k: [int(n or 0), float(v or 0)] for k, n, v in _r}
    _fin = c.execute(f"SELECT count(*), sum(v) FROM gb WHERE dinc BETWEEN DATE '{_a}' AND DATE '{_B0}'").fetchone(); _f['final'] = [int(_fin[0]), float(_fin[1])]
    _f['rep'] = [meta['rep_fora'][_a]['n'], meta['rep_fora'][_a]['v']]
    _f['djo'] = [_f['resto'][0] - _f['final'][0] - _f['rep'][0], _f['resto'][1] - _f['final'][1] - _f['rep'][1]]
    assert _f['djo'][0] >= 0 and abs(sum(_f.get(k, [0, 0])[1] for k in ('big', 'dup', 'est', 'cond', 'doc', 'djo', 'rep', 'final')) - _f['tot'][1]) < 1, _f
    FUNIL[_a[:4]] = _f
meta['funil_blq'] = FUNIL
c.execute(f"""CREATE TABLE g AS SELECT d.lid, min(x.dinc) dbloq, sum(x.v) vbloq, sum(x.vl) vlib, count(*) nbloq FROM gb x JOIN d USING (pasta) WHERE {JAN('x', 'dinc')} GROUP BY 1""")
GB = c.execute(f"SELECT d.lid, x.dinc, x.v, x.vl, x.vd, x.vp, x.vt, x.mul, x.vrj FROM gb x JOIN d USING (pasta) WHERE {JAN('x', 'dinc')}").df()
# bloqueios de 2024 em diante de liminares anteriores a 2024 que ainda não pertencem a uma liminar de 2024 em diante (sem contar duas vezes)
GB0 = c.execute(f"""SELECT d.lid, x.dinc, x.v, x.vl, x.vd, x.vp, x.vt, x.mul, x.vrj FROM gb x JOIN d0 d USING (pasta) WHERE {JAN('x', 'dinc')} AND x.dinc >= DATE '{CORTE}'""").df()
# deliberação da alta gestão (processos levados à reunião)
dl = [p for p in [ult('deliberacao', 'aba_liminares_a_partir_01062026'), ult('deliberacao', 'aba_bloqueios_a_partir_de_01062026')]]
c.execute("CREATE TABLE delib AS " + ' UNION '.join(f"SELECT DISTINCT chave_processo FROM '{p}' WHERE length(chave_processo) = 20" for p in dl))
meta['bases']['deliberacao'] = data_de(dl[0])
L = c.execute(f"""SELECT d.lid, d.pasta, d.dt, d.cad, p.chave_processo cnj,
   CASE WHEN d.cad >= DATE '2026-06-01' THEN 'Ongoing' ELSE 'Backlog' END coorte,
   coalesce(CASE p.tipo_classificacao_civel WHEN 'ASSISTENCIAL' THEN 'Assistencial' WHEN 'NÃO ASSISTENCIAL' THEN 'Não assistencial' END, 'Sem classificação') tipo_pj,
   coalesce(p.causa_de_pedir_n1, 'NÃO INFORMADO') n1, coalesce(p.motivo_n2, 'NÃO INFORMADO') n2, coalesce(p.tipo_de_demanda_n3, 'NÃO INFORMADO') n3,
   coalesce(p.uf_foro, '?') uf, {OPERACAO_SQL.format(p='p.')} r12,
   CASE WHEN p.natureza IS NULL THEN 'Não informada' WHEN p.natureza ILIKE 'C_vel' THEN 'Cível' WHEN p.natureza ILIKE '%trabalh%' THEN 'Trabalhista'
     WHEN p.natureza ILIKE 'Tribut%' THEN 'Tributária' WHEN p.natureza ILIKE '%ANS%' THEN 'Regulatória (ANS)' WHEN p.natureza = 'Criminal' THEN 'Criminal' ELSE 'Outras' END nat,
   CASE WHEN p.tem_aplicacao_de_multa = 'Sim' THEN 1 WHEN coalesce(p.valor_da_multa, 0) > 0 THEN 2 ELSE 0 END multa, coalesce(p.valor_da_multa, 0) vmulta,
   f.dfim, f.tfim, CASE WHEN r.lid IS NULL THEN 0 ELSE 1 END reit, g.dbloq, g.vbloq, g.vlib, g.nbloq, coalesce(gc.vcond, 0) vcond,
   CASE WHEN x.chave_processo IS NULL THEN 0 ELSE 1 END delib
  FROM d LEFT JOIN '{F['projuris/processos']}' p USING (pasta) LEFT JOIN fim f USING (lid) LEFT JOIN rei r USING (lid)
  LEFT JOIN g USING (lid) LEFT JOIN gc USING (lid) LEFT JOIN delib x ON x.chave_processo = p.chave_processo""").df()
meta['ultima_decisao'] = str(L.dt.max())[:10]

# ---------- erros óbvios de cadastro no ProJuris (só na versão interna) ----------
ERRQ = f"""
WITH pr AS (SELECT p.pasta, p.chave_processo k, p.numero_atual_do_processo num, p.tipo_classificacao_civel tcc, p.causa_de_pedir_n1 n1, p.natureza nat,
                   p.valor_da_multa vm, p.tem_aplicacao_de_multa tm FROM dp d JOIN '{F['projuris/processos']}' p USING (pasta)),
ga AS (SELECT g.pasta, g.valor_da_garantia v, g.valor_liberado vl, g.garantia, strftime(g.data_de_inclusao_inicio_da_vigencia, '%d/%m/%Y') di
       FROM dp d JOIN '{F['projuris/garantias']}' g USING (pasta) WHERE g.garantia IN ('BLOQUEIO JUDICIAL','DJO JUDICIAL','PENHORA ONLINE (SISBAJUD)')),
an AS (SELECT a.pasta, a.evento, CAST(a.data AS DATE) dt, CAST(a.data_de_cadastro AS DATE) cad FROM dp d JOIN '{F['projuris/andamentos']}' a USING (pasta)
       WHERE a.evento IN ({defs}) OR a.evento LIKE 'Judicialização - Cumprimento%')
SELECT pasta, 'Digitação', 'Número do processo com tamanho errado', 'Número do processo', coalesce(num, k) FROM pr WHERE length(coalesce(k,'')) <> 20
UNION ALL SELECT pasta, 'Digitação', 'Número do processo com dígito verificador inválido', 'Número do processo', num FROM pr
  WHERE length(k) = 20 AND regexp_matches(k, '^[0-9]{{20}}$') AND (98 - (CAST(substr(k,1,7) || substr(k,10,11) || '00' AS HUGEINT) % 97)) <> CAST(substr(k,8,2) AS INT)
UNION ALL SELECT pasta, 'Digitação', 'Data do evento impossível ou muito depois do cadastro', 'Data do evento: ' || evento, strftime(dt, '%d/%m/%Y') || ' (cadastrado em ' || strftime(cad, '%d/%m/%Y') || ')' FROM an
  WHERE year(dt) < 2000 OR year(dt) > year(current_date) + 1 OR dt > cad + 30
UNION ALL SELECT a.pasta, 'Data incoerente', 'Cumprimento com data anterior à decisão', 'Data do evento: ' || a.evento, strftime(a.dt, '%d/%m/%Y') || ' (decisão em ' || strftime(d.dt, '%d/%m/%Y') || ')' FROM an a JOIN dp d USING (pasta)
  WHERE a.evento LIKE 'Judicialização - Cumprimento%' AND a.dt < d.dt
UNION ALL SELECT pasta, 'Digitação', 'Garantia de bloqueio com valor de R$ 50 milhões ou mais', 'Valor da garantia (' || garantia || ', ' || coalesce(di,'') || ')', CAST(v AS VARCHAR) FROM ga WHERE v >= 5e7
UNION ALL SELECT pasta, 'Digitação', 'Garantia de bloqueio com valor zero ou vazio', 'Valor da garantia (' || garantia || ', ' || coalesce(di,'') || ')', coalesce(CAST(v AS VARCHAR), 'vazio') FROM ga WHERE coalesce(v, 0) <= 0
UNION ALL SELECT pasta, 'Digitação', 'Valor liberado maior que o valor da garantia', 'Valor liberado (' || garantia || ', ' || coalesce(di,'') || ')', CAST(vl AS VARCHAR) || ' (garantia: ' || CAST(v AS VARCHAR) || ')' FROM ga WHERE vl > v * 1.01 AND v > 0
UNION ALL SELECT pasta, 'Digitação', 'Multa de R$ 10 milhões ou mais', 'Valor da multa', CAST(vm AS VARCHAR) FROM pr WHERE vm >= 1e7
UNION ALL SELECT pasta, 'Preenchimento', 'Multa com valor, mas sem marcação de multa aplicada', 'Tem aplicação de multa', coalesce(tm, 'vazio') || ' (valor: ' || CAST(vm AS VARCHAR) || ')' FROM pr WHERE vm > 0 AND coalesce(tm, '') <> 'Sim'
UNION ALL SELECT pasta, 'Preenchimento', 'Tipo de classificação cível vazio', 'Tipo de classificação cível', 'vazio' FROM pr WHERE tcc IS NULL AND nat ILIKE 'C_vel'
UNION ALL SELECT pasta, 'Preenchimento', 'Causa de pedir vazia', 'Causa de pedir', 'vazio' FROM pr WHERE n1 IS NULL
UNION ALL SELECT pasta, 'Duplicidade', 'Mesmo número de processo em mais de uma pasta', 'Pastas com o mesmo número', (SELECT string_agg(p2.pasta, ', ') FROM pr p2 WHERE p2.k = pr.k) FROM pr
  WHERE length(k) = 20 AND k IN (SELECT k FROM pr WHERE length(k) = 20 GROUP BY k HAVING count(*) > 1)
"""
ERR = [] if EXT else [list(r) for r in c.execute(ERRQ).fetchall()]

# novos processos por natureza (para comparar: cresceu a liminar ou cresceu o processo?)
NP = c.execute(f"""SELECT strftime(data_de_cadastro, '%Y-%m') mes,
   coalesce(CASE tipo_classificacao_civel WHEN 'ASSISTENCIAL' THEN 'Assistencial' WHEN 'NÃO ASSISTENCIAL' THEN 'Não assistencial' END, 'Sem classificação') tipo,
   coalesce(uf_foro, '?') uf, {OPERACAO_SQL.format(p='')} r12, CASE WHEN natureza IS NULL THEN 'Não informada' WHEN natureza ILIKE 'C_vel' THEN 'Cível' WHEN natureza ILIKE '%trabalh%' THEN 'Trabalhista'
     WHEN natureza ILIKE 'Tribut%' THEN 'Tributária' WHEN natureza ILIKE '%ANS%' THEN 'Regulatória (ANS)' WHEN natureza = 'Criminal' THEN 'Criminal' ELSE 'Outras' END nat, count(*) n
  FROM '{F['projuris/processos']}' WHERE data_de_cadastro >= DATE '{CORTE}'
  GROUP BY ALL""").df()

# ---------- PBL: estoque aberto por foto e entradas por mês ----------
# situação no ProJuris de cada caso aberto na PBL (pelo número do processo), na data da foto:
#   r = já fechado no próprio ProJuris: liminar -> todas as liminares do processo têm desfecho registrado;
#       bloqueio -> todos os bloqueios do processo (garantias, regra de bloqueios()) foram liberados por inteiro. SÓ ESTE SAI DA CONTA.
#   e = processo encerrado no ProJuris, mas a liminar/bloqueio não está fechado (encerrar o processo não fecha a liminar: continua na conta)
#   a = processo ativo e ainda aberto;  n = número do processo não encontrado no ProJuris (continua na conta)
# (Atila, 12/12: só desconsiderar o que está fechado no ProJuris; o encerramento do processo sozinho não fecha a liminar nem o bloqueio)
c.register('lcnj_df', L[['cnj', 'dt', 'dfim']]); c.execute("CREATE OR REPLACE TABLE lcnj AS SELECT * FROM lcnj_df WHERE cnj IS NOT NULL")
c.execute(f"CREATE OR REPLACE TABLE gbk AS SELECT p.chave_processo k, g.dinc, g.v, coalesce(g.vl, 0) vl FROM gb g JOIN '{F['projuris/processos']}' p USING (pasta) WHERE p.chave_processo IS NOT NULL")
def pbl_estado(path, kind, dfoto):
    pp = os.path.join(PR, 'pbl', 'processos', dfoto + '.parquet')
    if not os.path.exists(pp): pp = F['pbl/processos']
    return c.execute(f"""WITH pj AS (SELECT chave_processo k, max(CASE WHEN status ILIKE 'Encerr%' AND coalesce(CAST(data_encerramento_no_projuris AS DATE), DATE '1900-01-01') <= DATE '{dfoto}' THEN 0 ELSE 1 END) ativo
              FROM '{F['projuris/processos']}' WHERE chave_processo IS NOT NULL GROUP BY 1),
          lj AS (SELECT cnj k, count(*) nl, count(*) FILTER (WHERE dfim IS NOT NULL AND dfim <= DATE '{dfoto}') nf FROM lcnj WHERE dt <= DATE '{dfoto}' GROUP BY 1),
          bj AS (SELECT k, count(*) nl, count(*) FILTER (WHERE vl >= v * 0.99 AND v > 0) nf FROM gbk WHERE dinc <= DATE '{dfoto}' GROUP BY 1)
          SELECT x.atualmentecom, x.statusoperacional, x.classificacao, x.criadoem,
            CASE WHEN pj.k IS NULL THEN 'n' WHEN '{kind}' = 'Liminar' AND lj.nl > 0 AND lj.nf = lj.nl THEN 'r' WHEN '{kind}' = 'Bloqueio' AND bj.nl > 0 AND bj.nf = bj.nl THEN 'r' WHEN pj.ativo = 0 THEN 'e' ELSE 'a' END s
          FROM '{path}' x LEFT JOIN (SELECT CAST(id AS VARCHAR) id, chave_processo FROM '{pp}') p ON p.id = CAST(x.idprocesso AS VARCHAR)
          LEFT JOIN pj ON pj.k = p.chave_processo LEFT JOIN lj ON lj.k = p.chave_processo LEFT JOIN bj ON bj.k = p.chave_processo
          WHERE regexp_matches(x.id, '^[0-9]+$')""").df()
def pbl_foto(lim, blq, dfoto):
    out = []
    for path, kind in [(lim, 'Liminar'), (blq, 'Bloqueio')]:
        r = pbl_estado(path, kind, dfoto)
        r = r[~r.statusoperacional.isin(['Finalizado', 'Arquivado'])]
        r['area'] = r.atualmentecom.map(grp)
        r['tipo'] = r.classificacao.fillna('').str.upper().str.strip().map({'ASSISTENCIAL': 'Assistencial', 'NÃO ASSISTENCIAL': 'Não assistencial'}).fillna('Sem classificação')
        r['idade'] = dias_uteis(r.criadoem.values.astype('datetime64[D]'), np.datetime64(dfoto))
        for m, rr in [('all', r), ('pj', r[r.s != 'r'])]:
            for (a, t), x in rr.groupby(['area', 'tipo']):
                e = {'foto': dfoto, 'k': kind, 'm': m, 'area': a, 'tipo': t, 'n': len(x), 'p50': float(np.nanmedian(x.idade)) if len(x) else None}
                if m == 'all': e.update({'s' + s_: int((x.s == s_).sum()) for s_ in 'aren'})
                out.append(e)
            for a, x in rr.groupby('area'):   # idade típica da área inteira (todos os tipos)
                e = {'foto': dfoto, 'k': kind, 'm': m, 'area': a, 'tipo': '*', 'n': len(x), 'p50': float(np.nanmedian(x.idade)) if len(x) else None}
                if m == 'all': e.update({'s' + s_: int((x.s == s_).sum()) for s_ in 'aren'})
                out.append(e)
    return out
# 17/12: datas montadas com os relatórios diários (pbl_diarios.py) não são foto completa: só somam registros novos, sem as baixas.
_DJ = os.path.join(PR, 'pbl', 'diarios.json'); PBL_DIARIOS = json.load(open(_DJ)) if os.path.exists(_DJ) else {}
fl = sorted(p for p in glob.glob(os.path.join(PR, 'pbl', 'liminares', '*.parquet')) if data_de(p) not in PBL_DIARIOS)
EST = []
for p in fl:
    d0 = data_de(p); b = os.path.join(PR, 'pbl', 'bloqueios', d0 + '.parquet')
    if os.path.exists(b): EST += pbl_foto(p, b, d0)
# entradas por mês (data de criação na PBL); nr = destas, já fechadas no ProJuris na data da base mais recente (mesma regra do estoque)
_e = []
for path, kind in [(F['pbl/liminares'], 'Liminar'), (F['pbl/bloqueios'], 'Bloqueio')]:
    r = pbl_estado(path, kind, data_de(F['pbl/liminares'])); r = r[r.criadoem >= '2025-01-01']
    r['k'] = kind; r['mes'] = r.criadoem.dt.strftime('%Y-%m'); r['r'] = (r.s == 'r').astype(int)
    r['tipo'] = r.classificacao.fillna('').str.upper().str.strip().map({'ASSISTENCIAL': 'Assistencial', 'NÃO ASSISTENCIAL': 'Não assistencial'}).fillna('Sem classificação')
    _e.append(r.groupby(['k', 'mes', 'tipo']).agg(n=('s', 'size'), nr=('r', 'sum')).reset_index())
ENT = pd.concat(_e); ENT['nr'] = ENT.nr.astype(int)

# ---------- PBL: tempo de cada passagem com a área (2026) e devoluções por motivo ----------
t = c.execute(f"""SELECT coalesce('L' || idliminar, 'B' || idbloqueio) rid, dataenvio dt, perfilorigem po, perfildestino pd, devolvido, motivodevolucao, id, TRY_CAST(id AS BIGINT) idn
  FROM '{F['pbl/transacoes']}' WHERE dataenvio >= TIMESTAMP '2025-07-01' AND (idliminar IS NOT NULL OR idbloqueio IS NOT NULL)""").df()
t['g_dest'] = t.pd.map(grp); t['g_orig'] = t.po.map(grp)
t = t.sort_values(['rid', 'dt', 'idn', 'id']).reset_index(drop=True)   # id é texto: ordenar pelo número
t['prox'] = t.groupby('rid').dt.shift(-1)
ref = np.datetime64(data_de(F['pbl/transacoes']))
EXC = JUR | {'Outros'}
# ciclo com a área (revisão 12/12): envio Judicialização/Jurídico -> área A; as passagens entre perfis da própria área A
# (ex.: triagem -> análise) continuam o mesmo ciclo; o ciclo termina na primeira passagem de A para Judicialização/Jurídico
# (devolveu), para outra área (encaminhou) ou fica aberto. Reenvio: a Judicialização manda de novo em até 10 dias úteis
# depois da devolução; para outro perfil de destino = provável área errada; para o mesmo perfil = provável falta de informação.
R_, DT_, GO_, GD_, PD_ = t.rid.values, t.dt.values, t.g_orig.values, t.g_dest.values, t.pd.values
JS_ = set(JUR); n_ = len(t); CIC = []
for i in range(n_):
    if GO_[i] not in JS_ or GD_[i] in EXC: continue
    A_ = GD_[i]; j = i + 1
    while j < n_ and R_[j] == R_[i] and GO_[j] == A_ and GD_[j] == A_: j += 1
    if j < n_ and R_[j] == R_[i] and GO_[j] == A_ and GD_[j] in JS_:
        k = j + 1; re_, para_ = '', ''
        if k < n_ and R_[k] == R_[i] and GO_[k] in JS_ and GD_[k] not in EXC and dias_uteis(DT_[j].astype('datetime64[D]'), DT_[k].astype('datetime64[D]')) <= 10:
            re_ = 's' if PD_[k] == PD_[i] else 'o'; para_ = GD_[k] if GD_[k] != A_ else str(PD_[k]).title()
        CIC.append((A_, DT_[i], DT_[j], 'v', re_, para_))
    elif j < n_ and R_[j] == R_[i]: CIC.append((A_, DT_[i], DT_[j], 'x', '', ''))
    else: CIC.append((A_, DT_[i], np.datetime64(ref, 'ns'), 'a', '', ''))
cic = pd.DataFrame(CIC, columns=['area', 'd0', 'd1', 'st', 're', 'para'])
cic['d'] = dias_uteis(cic.d0.values.astype('datetime64[D]'), cic.d1.values.astype('datetime64[D]'))
cic['mes'] = cic.d0.dt.strftime('%Y-%m'); cic['mes1'] = cic.d1.dt.strftime('%Y-%m')
c26 = cic[cic.d0 >= '2026-01-01']
# tempo de cada passagem com a área (seção 3): do envio até a área devolver, pelo mês do envio
PAS = []
vv_ = c26[c26.st == 'v']
for (a, m), x in vv_.groupby(['area', 'mes']):
    PAS.append({'area': a, 'mes': m, 'n': len(x), 'p50': float(x.d.median()), 'p75': float(x.d.quantile(.75)), 'p90': float(x.d.quantile(.9))})
for a_, x in vv_.groupby('area'):
    PAS.append({'area': a_, 'mes': 'todos', 'n': len(x), 'p50': float(x.d.median()), 'p75': float(x.d.quantile(.75)), 'p90': float(x.d.quantile(.9))})
# vai e volta (seção 5), pelo mês do envio
VV = c26.assign(v=c26.st == 'v', o=c26.re == 'o', s=c26.re == 's').groupby(['mes', 'area']).agg(n=('st', 'size'), v=('v', 'sum'), o=('o', 'sum'), s=('s', 'sum')).reset_index()
VV = [{k: (int(v) if k in 'nvos' else v) for k, v in r.items()} for r in VV.to_dict('records')]
VVP = c26[c26.re == 'o'].groupby(['mes', 'area', 'para']).size().reset_index(name='n').rename(columns={'area': 'de'}).to_dict('records')
# tempo de retorno (seção 6): (1) área devolve à Judicialização: do envio até a devolução, pelo mês da devolução;
# (2) cadastro na PBL: do recebimento da liminar (intimação) / da data do bloqueio até a criação do registro na PBL, pelo mês do cadastro.
FX = [(0, 1), (2, 3), (4, 5), (6, 10), (11, 20), (21, 10**6)]   # faixas em dias úteis
def _res(d):
    d = np.asarray(d); return {'n': int(len(d)), 'p50': float(np.median(d)), 'p75': float(np.quantile(d, .75)), 'p90': float(np.quantile(d, .9)),
                               'f': [int(((d >= a_) & (d <= b_)).sum()) for a_, b_ in FX]}
rr = cic[(cic.st == 'v') & (cic.d1 >= '2026-01-01')]
RET = []
for (m_, a_), x in rr.groupby(['mes1', 'area']): RET.append(dict(t='area', mes=m_, area=a_, **_res(x.d)))
for m_, x in rr.groupby('mes1'): RET.append(dict(t='area', mes=m_, area='', **_res(x.d)))
for tb_, col_, tk_ in [('liminares', 'datarecebimentoliminar', 'lim'), ('bloqueios', 'databloqueio', 'blq')]:
    q_ = c.execute(f"SELECT CAST({col_} AS DATE) a, CAST(criadoem AS DATE) b FROM '{F['pbl/' + tb_]}' WHERE criadoem >= TIMESTAMP '2026-01-01' AND {col_} IS NOT NULL AND year(CAST({col_} AS DATE)) >= 2024").df()
    q_['d'] = dias_uteis(q_.a.values.astype('datetime64[D]'), q_.b.values.astype('datetime64[D]'))
    q_['mes'] = pd.to_datetime(q_.b).dt.strftime('%Y-%m')
    for m_, x in q_.groupby('mes'):
        ok_ = x[(x.d >= 0) & (x.d <= 250)]
        if len(ok_): RET.append(dict(t=tk_, mes=m_, area='', fora=int(len(x) - len(ok_)), **_res(ok_.d)))

# ---------- casos de 2026 do painel de auditoria ----------
H = pd.read_csv(HIST, sep=';', dtype=str, keep_default_na=False)
fotos = sorted(H.foto.unique()); meta['fotos'] = fotos
H['lid'] = H.lid.where(H.lid != '', H.pasta) if 'lid' in H.columns else H.pasta   # identificador da liminar (pasta ou pasta-N)
def bdays(a, b):
    a = pd.to_datetime(a, errors='coerce'); b = pd.to_datetime(b, errors='coerce'); m = a.notna() & b.notna()
    out = pd.Series(np.nan, index=a.index)
    out[m] = dias_uteis(a[m].values.astype('datetime64[D]'), b[m].values.astype('datetime64[D]'))
    return out
if 'dec1' not in H.columns:   # 1º deferimento de 2026 (o histórico traz em dec o último deferimento antes do cumprimento)
    d1 = c.execute(f"SELECT pasta, strftime(min(data), '%Y-%m-%d') d1 FROM ev WHERE evento IN ({defs}) AND data >= DATE '2026-01-01' GROUP BY 1").df().set_index('pasta').d1
    H['dec1'] = H.pasta.map(d1).fillna(H.dec)
H['dec1'] = H.dec1.where(H.dec1 != '', H.dec)
H['idade'] = bdays(H.dec1, H.foto)          # dias úteis desde a decisão (1º deferimento, com feriados)
H['d_dev'] = bdays(H.dec1, H.p_dev)            # decisão -> área devolveu
H['d_area'] = bdays(H.p_area1, H.p_dev)       # ciclo nas áreas
fimc = H.j_integral.where(H.j_integral != '', H.j_parcial)
if 'j_cump1' in H.columns: fimc = H.j_cump1.where(H.j_cump1 != '', fimc)   # 1º cumprimento, integral ou parcial
H['cump1'] = fimc
# data fatal: prazo final calculado pela PBL (recebimento da liminar + prazo em horas, dias corridos), da foto da PBL de cada data
PF = {}
for f in fotos:
    pl = os.path.join(PR, 'pbl', 'liminares', f + '.parquet')
    if not os.path.exists(pl):
        cands = sorted(x for x in glob.glob(os.path.join(PR, 'pbl', 'liminares', '*.parquet')) if data_de(x) not in PBL_DIARIOS); pl = max([x for x in cands if data_de(x) <= f] or cands[:1])   # foto só usa extração completa
    # 16/12: a PBL nova (30/11 e 15/12) traz o prazo como data e hora; a de 11/12, como número de série do Excel
    PF[f] = c.execute(f"""SELECT 'L' || id pid, coalesce(
        CASE WHEN try_cast(CAST(prazofinalparacumprimento AS VARCHAR) AS DOUBLE) > 40000 THEN strftime(DATE '1899-12-30' + CAST(try_cast(CAST(prazofinalparacumprimento AS VARCHAR) AS DOUBLE) AS INT), '%Y-%m-%d') END,
        strftime(try_cast(CAST(prazofinalparacumprimento AS VARCHAR) AS TIMESTAMP), '%Y-%m-%d')) pf
      FROM '{pl}' WHERE try_cast(CAST(prazocumprimentohoras AS VARCHAR) AS DOUBLE) > 0 AND prazofinalparacumprimento IS NOT NULL""").df().dropna().set_index('pid').pf
H['pfim'] = [PF[f].get(p, '') if p else '' for f, p in zip(H.foto, H.p_id)]
# intimação = recebimento da liminar pela empresa (PBL), quando a liminar começa a valer (Atila, 12/12: "Demora e bloqueio" com 3 visões)
RC = {}
for f in fotos:
    pl = os.path.join(PR, 'pbl', 'liminares', f + '.parquet')
    if not os.path.exists(pl):
        cands = sorted(x for x in glob.glob(os.path.join(PR, 'pbl', 'liminares', '*.parquet')) if data_de(x) not in PBL_DIARIOS); pl = max([x for x in cands if data_de(x) <= f] or cands[:1])   # foto só usa extração completa
    RC[f] = c.execute(f"""SELECT 'L' || id pid, strftime(CAST(datarecebimentoliminar AS DATE), '%Y-%m-%d') rc
      FROM '{pl}' WHERE datarecebimentoliminar IS NOT NULL AND year(CAST(datarecebimentoliminar AS DATE)) >= 2020""").df().set_index('pid').rc
H['dint'] = [RC[f].get(p, '') if p else '' for f, p in zip(H.foto, H.p_id)]
# pedido de petição de cumprimento (Atila 12/12, 20h40): conta quando a JUDICIALIZAÇÃO mandou peticionar = evento "Judicialização - Cumprimento de
# obrigação ... Integral" (total) ou "... Parcial" (parcial), inclusive as variações TEA/Home Care, realizado <> 'Não'. Não usa a requisição finalizada
# pelo escritório, porque os escritórios podem não estar atualizando. Tratativa sem comprovação e diligência ficam fora. Existe desde 15/09/2026.
c.execute(f"""CREATE OR REPLACE TABLE pet AS SELECT pasta, CAST(data AS DATE) dreq, CAST(data AS DATE) dpet, CASE WHEN evento ILIKE '%Parcial%' THEN 'P' ELSE 'T' END t
  FROM '{F['projuris/andamentos']}' WHERE evento ILIKE 'Judicialização - Cumprimento de obrigação%' AND (evento ILIKE '%Integral%' OR evento ILIKE '%Parcial%')
    AND coalesce(realizado, '') <> 'Não' AND CAST(data AS DATE) <= DATE '{data_de(F['projuris/andamentos'])}'""")
PT = c.execute(f"""SELECT d.lid, min(p.dpet) FILTER (WHERE p.t = 'P') pp, min(p.dpet) FILTER (WHERE p.t = 'T') pt FROM pet p JOIN d USING (pasta) WHERE {JAN('p', 'dreq')} GROUP BY 1""").df().set_index('lid')
H['pparc'] = H.lid.astype(str).map(PT.pp.astype(str)).where(lambda x: x.notna() & (x != 'NaT'), '')
H['ptot'] = H.lid.astype(str).map(PT.pt.astype(str)).where(lambda x: x.notna() & (x != 'NaT'), '')
H['k_parc'] = bdays(H.dint, H.pparc); H['k_tot'] = bdays(H.dint, H.ptot); H['k_idade'] = bdays(H.dint, H.foto)
GBD = GB.assign(lid=GB.lid.astype(str), dinc=pd.to_datetime(GB.dinc).dt.strftime('%Y-%m-%d')).groupby('lid').dinc.apply(list).to_dict()
def kbl(lid, t0):
    ds_ = GBD.get(str(lid))
    if not ds_ or not t0: return []
    k = bdays(pd.Series([t0] * len(ds_)), pd.Series(ds_))
    return sorted(int(v) for v in k if v == v and v >= 0)
H['k_bloq'] = [kbl(l, t) for l, t in zip(H.lid, H.dint)]
H['d_pet'] = bdays(H.dec1, H.j_pet)            # decisão -> 1ª petição de cumprimento (requisição ao escritório executada)
H['d_ipet'] = bdays(H.dint, H.j_pet)           # intimação -> 1ª petição de cumprimento
H['d_cump'] = bdays(H.dec1, fimc)             # 1ª decisão da liminar -> cumprimento lançado (16/12: igual ao universo das faixas, que conta da 1ª decisão)
def _voltas(c_):
    e_ = [x.strip() for x in c_.split('>')] if c_ else []; J_ = ('Jurídico', 'Judicialização')
    return sum(1 for i_ in range(1, len(e_)) if e_[i_] in J_ and e_[i_ - 1] not in J_)
H['idas'] = H.p_caminho.map(_voltas)  # retornos à Judicialização/Jurídico: passagens de uma área para eles (revisão 12/12)

# ---------- compactação: dicionários de texto ----------
class Dic:
    def __init__(s): s.v = []; s.i = {}
    def __call__(s, x):
        x = '' if x is None or (isinstance(x, float) and np.isnan(x)) else str(x)
        if x not in s.i: s.i[x] = len(s.v); s.v.append(x)
        return s.i[x]
DC = {k: Dic() for k in ['coorte', 'tipo', 'n1', 'n2', 'n3', 'uf', 'r12', 'etapa', 'area', 'lsit', 'laba', 'desf', 'obj', 'falta', 'mot', 'jreq', 'caminho', 'setor', 'pend', 'nat', 'pmot', 'erro', 'egrp', 'pcom']}
mes0 = pd.Period(CORTE[:7], 'M')
def mi(x):
    if x is None or pd.isna(x) or x == '': return -1
    return (pd.Period(pd.Timestamp(x), 'M') - mes0).n
def num(x, nd=0):
    try:
        v = float(x)
        return None if np.isnan(v) else (round(v, nd) if nd else int(round(v)))
    except (TypeError, ValueError): return None
def ds(x):
    if x is None or (not isinstance(x, str) and pd.isna(x)) or x == '': return ''
    return str(x)[:10]

# tipo: o do painel (caminho real na PBL) quando houver; senão o do ProJuris
ult_foto = H[H.foto == fotos[-1]].drop_duplicates('lid', keep='last').set_index('lid')
L['lid'] = L.lid.astype(str)
L['tipo'] = L.lid.map(ult_foto.tipo).where(lambda s: s.notna() & (s != 'Sem classificação'), L.tipo_pj)
LR = [[r.lid, mi(r.dt), DC['coorte'](r.coorte), DC['tipo'](r.tipo), DC['n1'](r.n1), DC['n2'](r.n2), DC['n3'](r.n3), DC['uf'](r.uf), DC['r12'](r.r12),
       mi(r.dfim), 1 if r.tfim == 'C' else 0, r.reit, mi(r.dbloq), num(r.vbloq), num(r.vlib), r.multa, r.delib,
       num(dias_uteis(np.datetime64(r.dt, 'D'), np.datetime64(r.dbloq, 'D'))) if pd.notna(r.dbloq) else None, DC['nat'](r.nat)]
      for r in L.itertuples()]
BLQ = {}
for r in GB.itertuples():
    BLQ.setdefault(str(r.lid), []).append([mi(r.dinc), num(r.v), num(r.vl), num(r.vd), num(r.vp), num(r.vt), int(r.mul), num(r.vrj)])   # 3 devolvido, 4 pago ao autor, 5 preso em depósito judicial, 6 multa na classificação (2 só multa, 1 junto com a obrigação)
for r in LR: r.append(BLQ.get(str(r[0]), []))
for r, vc in zip(LR, L.vcond): r.append(num(vc))   # 20: bloqueio de condenação (à parte)
for r in LR: r.append('lim')   # 21: origem do bloqueio (Atila 13/12: seção 4 soma todo bloqueio, com filtro de origem)
# 22: multa por descumprimento (Atila 13/12): periodicidade do ProJuris (campo da pasta) e, se vazio, valor de multa na PBL (sem periodicidade)
#   D = diária (DIÁRIA ou DIÁRIA /POR ATO) · O = outra periodicidade (fixa, horária, por ato) · P = valor de multa só na PBL, periodicidade não informada
#   N = "NÃO SE APLICA" no ProJuris · X = sem informação nas duas bases
_ml = c.execute(f"""WITH pb AS (SELECT p.chave_processo k, max(TRY_CAST(l.multadescumprimento AS DOUBLE)) mp FROM '{F['pbl/liminares']}' l
     JOIN '{F['pbl/processos']}' p ON l.idprocesso = p.id WHERE p.chave_processo IS NOT NULL GROUP BY 1)
  SELECT CAST(p.pasta AS VARCHAR) pasta, p.periodicidade_da_multa per, pb.mp FROM '{F['projuris/processos']}' p LEFT JOIN pb ON pb.k = p.chave_processo""").df()
_ml = _ml.drop_duplicates('pasta').set_index('pasta')
def _mcod(pasta):
    if pasta not in _ml.index: return 'X'
    per, mp = _ml.at[pasta, 'per'], _ml.at[pasta, 'mp']
    per = '' if per is None or (not isinstance(per, str) and pd.isna(per)) else per
    if per.startswith('DIÁRIA'): return 'D'
    if per in ('FIXA', 'HORÁRIA', 'POR ATO'): return 'O'
    if per == 'NÃO SE APLICA': return 'N'
    return 'P' if (mp is not None and not pd.isna(mp) and mp > 0) else 'X'
for r, pa in zip(LR, L.pasta): r.append(_mcod(str(pa)))
meta['multa'] = {k: sum(1 for r in LR if r[22] == k) for k in 'DOPNX'}
# liminares antes de 2024 com bloqueio de 2024 em diante: mesmo formato, mês da decisão = -1 (só entram na evolução dos bloqueios)
B0 = {}
for r in GB0.itertuples(): B0.setdefault(str(r.lid), []).append([mi(r.dinc), num(r.v), num(r.vl), num(r.vd), num(r.vp), num(r.vt), int(r.mul), num(r.vrj)])
LX0 = c.execute(f"""SELECT d0.lid, coalesce(CASE p.tipo_classificacao_civel WHEN 'ASSISTENCIAL' THEN 'Assistencial' WHEN 'NÃO ASSISTENCIAL' THEN 'Não assistencial' END, 'Sem classificação') tipo,
   coalesce(p.causa_de_pedir_n1, 'NÃO INFORMADO') n1, coalesce(p.motivo_n2, 'NÃO INFORMADO') n2, coalesce(p.tipo_de_demanda_n3, 'NÃO INFORMADO') n3,
   coalesce(p.uf_foro, '?') uf, {OPERACAO_SQL.format(p='p.')} r12,
   CASE WHEN p.natureza IS NULL THEN 'Não informada' WHEN p.natureza ILIKE 'C_vel' THEN 'Cível' WHEN p.natureza ILIKE '%trabalh%' THEN 'Trabalhista'
     WHEN p.natureza ILIKE 'Tribut%' THEN 'Tributária' WHEN p.natureza ILIKE '%ANS%' THEN 'Regulatória (ANS)' WHEN p.natureza = 'Criminal' THEN 'Criminal' ELSE 'Outras' END nat
  FROM d0 LEFT JOIN '{F['projuris/processos']}' p USING (pasta)""").df()
LX = [[str(r.lid), -1, DC['coorte']('Backlog'), DC['tipo'](r.tipo), DC['n1'](r.n1), DC['n2'](r.n2), DC['n3'](r.n3), DC['uf'](r.uf), DC['r12'](r.r12),
       -1, 0, 0, -1, None, None, 0, 0, None, DC['nat'](r.nat), B0[str(r.lid)], 0, 'lim0', None] for r in LX0.itertuples() if str(r.lid) in B0]
CR = {}
for f in fotos:
    x = H[H.foto == f]
    CR[f] = [[r.lid, r.cnj, DC['coorte'](r.coorte), DC['tipo'](r.tipo), DC['obj'](r.objeto), ds(r.dec1), num(r.idade),
              r.p_id, DC['area'](r.p_grupo), num(r.p_parado), num(r.p_prazo), ds(r.p_area1), ds(r.p_dev), DC['caminho'](r.p_caminho),
              DC['desf'](r.j_desf), ds(r.cump1), DC['jreq'](r.j_req), ds(r.j_pet), num(r.j_bloq), 1 if r.j_reit == 'Sim' else 0, num(r.j_dias),
              DC['lsit'](r.l_sit), DC['laba'](r.l_aba), DC['etapa'](r.etapa), int(r.dev1809 or 0), [DC['falta'](z.strip()) for z in r.falta.split(' ; ') if z.strip()],
              num(r.d_dev), num(r.d_area), num(r.d_cump), num(r.idas), DC['setor'](r.l_setor), DC['pend'](r.l_pend), r.p_status,
              DC['pmot'](r.p_motivo), ds(r.j_integral), ds(r.j_parcial), r.j_outro, ds(r.l_conc), DC['pcom'](r.p_com), ds(r.p_ult), r.p_fech, ds(r.dec), ds(r.pfim), num(r.d_pet), num(r.d_ipet), ds(r.dint), r.k_bloq, num(r.k_parc), num(r.k_tot), num(r.k_idade)]
             for r in x.itertuples()]

# ---------- planilha da Judicialização x ProJuris: o que não liga (Atila 13/12) ----------
# Cada processo da planilha (coluna Processo) é procurado no ProJuris pelo Processo; se não existe, pelo Processo pai e depois pelo
# Nº do bloqueio/liminar (mesma regra do painel de auditoria). Depois: tem decisão de liminar (deferimento) no ProJuris? Se não, por quê.
PLG, PLL = {}, []
_abas = [a for a in ['hotline', 'tea', 'cirurgia', 'onco', 'n_assist', 'outros', 'ongoing', 'ongoing_dia', 'homecare', 'processos_antes_do_01_06']
         if glob.glob(os.path.join(PR, 'planilha_judicializacao', 'aba_' + a, '????-??-??.parquet'))]
# planilha operacional (layout V7, desde 15/12): abas de esteira -> prontas/planilha_judicializacao/esteira_* ; vale a data mais recente
_EST = sorted({os.path.basename(os.path.dirname(x)) for x in glob.glob(os.path.join(PR, 'planilha_judicializacao', 'esteira_*', '????-??-??.parquet'))})
_dEST = max([data_de(ult('planilha_judicializacao', t)) for t in _EST], default='')
_dOLD = max([data_de(ult('planilha_judicializacao', 'aba_' + a)) for a in _abas], default='')
PLV7 = bool(_EST) and _dEST >= _dOLD
# ordem das abas como na planilha (desempate da "última linha")
_ORD = ['esteira_distribuicao', 'esteira_medprev', 'esteira_cirurgia', 'esteira_homecare', 'esteira_tea', 'esteira_hotline', 'esteira_oncologia', 'esteira_geral', 'esteira_campanhas', 'esteira_nao_assistencial']
_EST = sorted(_EST, key=lambda t: (_ORD.index(t) if t in _ORD else 99, t))
def _dsql(x):
    "data do input: data, texto de data ou número de série do Excel (algumas abas vêm como texto)"
    return (f"coalesce(try_cast({x} AS DATE), CASE WHEN regexp_full_match(trim(CAST({x} AS VARCHAR)), '[0-9]{{5}}([.][0-9]+)?') "
            f"THEN DATE '1899-12-30' + CAST(floor(CAST(trim(CAST({x} AS VARCHAR)) AS DOUBLE)) AS INTEGER) END)")
if PLV7: _abas = _EST
if _abas:
    def _col(f, c, alt='NULL'):
        return c if c in [x[0] for x in c_.execute(f"DESCRIBE SELECT * FROM '{f}'").fetchall()] else alt
    c_ = c; partes = []
    for a_ in _abas:
        f_ = ult('planilha_judicializacao', a_ if PLV7 else 'aba_' + a_)
        if PLV7:
            # mesmo papel das colunas antigas: Processo = número do processo da liminar (ou o principal, se vazio); Processo pai = processo principal;
            # Nº do bloqueio/liminar = número do bloqueio; concluído = data da conclusão preenchida ou setor "Jurídico/Concluído"
            _cc = f"coalesce(CAST({_col(f_, 'data_da_conclusao_envio_para_jc')} AS VARCHAR), {_col(f_, 'data_da_conclusao_envio_para_jc_texto')})"
            partes.append(f"""SELECT '{a_[8:].upper() if a_.startswith('esteira_') else a_.upper()}' aba, CAST(coalesce({_col(f_, 'numero_do_processo_liminar')}, {_col(f_, 'processo_principal')}) AS VARCHAR) proc,
              CAST({_col(f_, 'processo_principal')} AS VARCHAR) pai, CAST({_col(f_, 'numero_do_bloqueio')} AS VARCHAR) nlim, CAST({_col(f_, 'bloq_ou_liminar')} AS VARCHAR) tipo,
              CASE WHEN {_cc} IS NOT NULL OR regexp_replace(upper(strip_accents(coalesce(CAST({_col(f_, 'setor_area_responsavel')} AS VARCHAR), ''))), '[^A-Z]', '', 'g') = 'JURIDICOCONCLUIDO' THEN 'S' END conc,
              {_dsql(_col(f_, 'data_do_input'))} dinp FROM '{f_}' WHERE coalesce({_col(f_, 'numero_do_processo_liminar')}, {_col(f_, 'processo_principal')}) IS NOT NULL""")
        else:
            partes.append(f"""SELECT '{a_.upper()}' aba, CAST(processo AS VARCHAR) proc, CAST({_col(f_, 'processo_pai')} AS VARCHAR) pai, CAST({_col(f_, 'no_do_bloqueio_liminar')} AS VARCHAR) nlim,
              CAST({_col(f_, 'tipo_liminar_bloqueio')} AS VARCHAR) tipo, CAST({_col(f_, 'data_da_conclusao')} AS VARCHAR) conc, NULL::DATE dinp FROM '{f_}' WHERE processo IS NOT NULL""")
        meta['bases']['planilha'] = data_de(f_)
    # 15/12 (Atila: "todas as abas"): Kanban (aba oculta, filas Backlog/Ongoing/Hotline) e Acervo (pré-análise) também contam como planilha
    if PLV7:
        for _t in ('kanban', 'acervo'):
            if glob.glob(os.path.join(PR, 'planilha_judicializacao', _t, '????-??-??.parquet')):
                partes.append(f"""SELECT '{_t.upper()}' aba, CAST(processo AS VARCHAR) proc, NULL::VARCHAR pai, NULL::VARCHAR nlim, NULL::VARCHAR tipo, NULL::VARCHAR conc, NULL::DATE dinp
                  FROM '{ult('planilha_judicializacao', _t)}' WHERE processo IS NOT NULL""")
    c.execute("CREATE TABLE plr0 AS " + ' UNION ALL '.join(partes))
    if PLV7 and glob.glob(os.path.join(PR, 'planilha_judicializacao', 'kanban', '????-??-??.parquet')):
        c.execute(f"""CREATE TABLE plr AS SELECT r.*, true aba_v7, k.fila FROM plr0 r LEFT JOIN (SELECT chave_processo k, max(upper(fila_kanban)) fila
          FROM '{ult('planilha_judicializacao', 'kanban')}' WHERE upper(fila_kanban) IN ('BACKLOG', 'ONGOING') GROUP BY 1) k ON k.k = nullif(regexp_replace(coalesce(r.proc, ''), '[^0-9]', '', 'g'), '')""")
    else:
        c.execute(f"CREATE TABLE plr AS SELECT *, {'true' if PLV7 else 'false'} aba_v7, NULL::VARCHAR fila FROM plr0")
    dg = lambda x: f"nullif(regexp_replace(coalesce({x}, ''), '[^0-9]', '', 'g'), '')"
    c.execute(f"""CREATE TABLE pl1 AS SELECT {dg('proc')} k0, min(proc) proc, string_agg(DISTINCT aba, ', ' ORDER BY aba) abas,
        max(CASE WHEN aba IN ('ONGOING', 'ONGOING_DIA') THEN 0 WHEN aba_v7 AND coalesce(fila, CASE WHEN dinp >= DATE '2026-06-01' THEN 'ONGOING' END, '') = 'ONGOING' THEN 0 ELSE 1 END) bk, max({dg('pai')}) k1, max({dg('nlim')}) k2,
        min(pai) pai, min(nlim) nlim, min(upper(trim(tipo))) tipo, max(CASE WHEN conc IS NOT NULL AND conc <> '' THEN 1 ELSE 0 END) conc
        FROM plr WHERE {dg('proc')} IS NOT NULL GROUP BY 1""")
    c.execute(f"CREATE TABLE pjk AS SELECT chave_processo k, min(CAST(pasta AS VARCHAR)) pasta, arg_min(status, CAST(pasta AS VARCHAR)) status, arg_min(status_da_liminar, CAST(pasta AS VARCHAR)) stl FROM '{F['projuris/processos']}' WHERE chave_processo IS NOT NULL GROUP BY 1")
    c.execute(f"CREATE TABLE pblk AS SELECT DISTINCT chave_processo k FROM '{F['pbl/processos']}' WHERE chave_processo IS NOT NULL")
    # 16/12: número de liminar ou de bloqueio que a PBL guarda dentro de outro processo (em geral cumprimento ou incidente) -> processo principal
    c.execute(f"""CREATE OR REPLACE TABLE pbln AS SELECT n, any_value(k) k FROM (
        SELECT {dg('l.numeroliminar')} n, p.chave_processo k FROM '{F['pbl/liminares']}' l JOIN '{F['pbl/processos']}' p ON CAST(p.id AS VARCHAR) = CAST(l.idprocesso AS VARCHAR)
        UNION ALL SELECT {dg('b.numerobloqueio')}, p.chave_processo FROM '{F['pbl/bloqueios']}' b JOIN '{F['pbl/processos']}' p ON CAST(p.id AS VARCHAR) = CAST(b.idprocesso AS VARCHAR))
      WHERE length(n) = 20 AND k IS NOT NULL AND n <> k AND n NOT IN (SELECT k FROM pblk) GROUP BY 1""")
    c.execute(f"""CREATE TABLE pl2 AS SELECT p.*, CASE WHEN a.k IS NOT NULL THEN 'proc' WHEN b.k IS NOT NULL THEN 'pai' WHEN x.k IS NOT NULL THEN 'nlim' WHEN y.k IS NOT NULL THEN 'princ' END lig,
        coalesce(a.k, b.k, x.k, y.k) kpj, coalesce(a.pasta, b.pasta, x.pasta, y.pasta) pasta, coalesce(a.status, b.status, x.status, y.status) status, coalesce(a.stl, b.stl, x.stl, y.stl) stl,
        (coalesce(p.k0 IN (SELECT k FROM pblk), false) OR coalesce(p.k1 IN (SELECT k FROM pblk), false) OR coalesce(p.k2 IN (SELECT k FROM pblk), false)
         OR coalesce(p.k0 IN (SELECT n FROM pbln), false)) pbl
        FROM pl1 p LEFT JOIN pjk a ON a.k = p.k0 LEFT JOIN pjk b ON b.k = p.k1 LEFT JOIN pjk x ON x.k = p.k2
        LEFT JOIN pbln pn ON pn.n = p.k0 LEFT JOIN pjk y ON y.k = pn.k""")
    c.execute(f"CREATE TABLE plp AS SELECT DISTINCT pasta FROM ev WHERE evento IN ({defs})")
    c.execute(f"""CREATE TABLE plrec AS SELECT DISTINCT CAST(pasta AS VARCHAR) pasta FROM '{F['projuris/andamentos']}' WHERE evento ILIKE 'Deferimento de Efeito Ativo em Agravo%Adverso%' OR evento ILIKE 'Deferimento de Tutela Recursal%'""")
    c.execute(f"""CREATE TABLE plsin AS SELECT DISTINCT CAST(pasta AS VARCHAR) pasta FROM '{F['projuris/andamentos']}' WHERE evento ILIKE 'Reiteração de Intimação para cumprimento de Liminar%'
        OR evento = 'LIMINAR NÃO CUMPRIDA' OR evento ILIKE 'Atualização PBL - Cumprimento de Liminar%' OR evento ILIKE 'Requisitar Subsídios - Liminar%' OR evento ILIKE 'Solicitação de Subsídios Liminar%'""")
    c.execute(f"""CREATE TABLE plg AS SELECT DISTINCT CAST(pasta AS VARCHAR) pasta, max(CASE WHEN upper(coalesce(bloqueio_classificacao, '')) LIKE 'CONDENA%' THEN 1 ELSE 0 END) OVER (PARTITION BY pasta) cond,
        max(CASE WHEN upper(coalesce(bloqueio_classificacao, '')) NOT LIKE 'CONDENA%' THEN 1 ELSE 0 END) OVER (PARTITION BY pasta) outro
        FROM '{F['projuris/garantias']}' WHERE garantia IN ('BLOQUEIO JUDICIAL', 'DJO JUDICIAL', 'PENHORA ONLINE (SISBAJUD)')""")
    X = c.execute("""SELECT p.*, coalesce(CAST(p.pasta IN (SELECT CAST(pasta AS VARCHAR) FROM plp) AS INT), 0) lim, coalesce(CAST(p.pasta IN (SELECT pasta FROM plrec) AS INT), 0) rec,
        coalesce(CAST(p.pasta IN (SELECT pasta FROM plsin) AS INT), 0) sin, coalesce(g.cond, 0) cond, coalesce(g.outro, 0) bq
        FROM pl2 p LEFT JOIN (SELECT pasta, max(cond) cond, max(outro) outro FROM plg GROUP BY 1) g USING (pasta)""").df()
    def _dv(k):
        k = str(k or '')
        if len(k) != 20 or not k.isdigit(): return False
        return 98 - (int(k[:7] + k[9:] + '00') % 97) == int(k[7:9])
    def cat(r):
        if r.lig is None or (isinstance(r.lig, float)):
            if r.pbl: return 'pbl'
            return 'nao' if _dv(r.k0) else 'inv'
        if r.lim: return 'ok' if r.lig == 'proc' else 'alt'
        if r.rec: return 'rec'
        if r.sin or str(r.stl or '').upper() == 'DEFERIDA': return 'sin'
        if r.cond and not r.bq: return 'cond'
        if r.bq or r.cond: return 'bq'
        return 'nada'
    X['cat'] = [cat(r) for r in X.itertuples()]
    _pai = X.pai.astype('string').fillna('').str.upper().str.strip()
    X['marca'] = np.where(_pai.str.contains('PROJ') & ~_pai.str.contains(r'\d'), np.where(_pai.str.contains('CADASTRADO NO'), 'Cadastrado', 'Sem cadastro'), '')
    meta['planilha_marca'] = X[X.marca != ''].groupby(['marca', 'cat']).size().unstack(fill_value=0).to_dict('index')
    for r in X.itertuples():
        g_ = 'b' if r.bk else 'o'
        PLG.setdefault(r.cat, {}).setdefault(g_, [0, 0]); PLG[r.cat][g_][0] += 1; PLG[r.cat][g_][1] += 0 if r.conc else 1
    if not EXT:
        LIG = {'proc': 'Processo', 'pai': 'Processo pai', 'nlim': 'Nº do bloqueio/liminar', 'princ': 'Processo principal na PBL'}
        sv = lambda v: '' if v is None or (isinstance(v, float) and np.isnan(v)) or v is pd.NA else str(v)
        # 16/12 (auditoria 2): os campos de número da planilha às vezes trazem nome do beneficiário ou tratamento; só fica número (ou marca de cadastro)
        def sn_(v):
            v = sv(v)
            if not v or re.fullmatch(r'[\d\s.\-/]+', v): return v
            if len(v) <= 40 and re.search(r'PROJ|PBL', v.upper()) and not re.search(r'[a-zà-ú]{3,}', v.replace('Projuris', '').replace('projuris', '')): return v
            ns = re.findall(r'\d[\d.\-/]{6,}\d', v)
            return ' '.join(ns) + ' (texto não exibido)' if ns else 'Texto (não exibido)'
        PLL = [[sn_(r.proc), sv(r.abas), 'Backlog' if r.bk else 'Ongoing', sv(r.tipo), sn_(r.pai), sn_(r.nlim), r.cat, LIG.get(r.lig, '') if isinstance(r.lig, str) else '',
                sv(r.pasta), sv(r.status), 'Sim' if r.conc else 'Não', 'Planilha diz: fora do ProJuris' if r.marca == 'Sem cadastro' else ''] for r in X.itertuples() if r.cat != 'ok' or r.marca == 'Sem cadastro']
    meta['planilha_ligacao'] = PLG

# ---------- visão total (Atila 13/12): tudo que existe nas 3 bases, o que entra no painel e o que fica fora ----------
TOT = {}
_B = data_de(F['projuris/andamentos']); _PRC = F['projuris/processos']
_BG = data_de(F['projuris/garantias'])   # FarolJud: corte dos bloqueios = data das garantias, como no funil e em "Quanto custa" (era a dos andamentos: com a API as duas datas podem ser diferentes)
c.execute(f"CREATE OR REPLACE TABLE fimall AS SELECT d.lid, min(e.data) dfim FROM ev e JOIN ept d USING (pasta) WHERE {JAN('e', 'data')} AND e.cl IS NOT NULL GROUP BY 1")
c.execute(f"""CREATE OR REPLACE TABLE eall AS SELECT e.lid, e.pasta, e.dt, e.prox, f.dfim, p.chave_processo k, p.natureza ILIKE 'C_vel' civ
  FROM ept e LEFT JOIN fimall f USING (lid) LEFT JOIN '{_PRC}' p USING (pasta)""")
_H = H[H.foto == H.foto.max()]
_hl = set(_H.lid.astype(str))
_E = c.execute("SELECT lid, dt, prox, dfim, k, civ FROM eall").df()
_E['caso'] = _E.lid.astype(str).isin(_hl)
_e24 = _E[_E.dt >= pd.Timestamp(CORTE)]
_r = lambda m: int(m.sum())
_dec = pd.to_datetime(_H.dec1, errors='coerce')
TOT['lim'] = {'base': _B, 'foto': str(_H.foto.max()), 'e24': len(_e24), 'e24_civ': _r(_e24.civ.fillna(False)),
  'e26': _r(_e24.dt >= pd.Timestamp('2026-01-01')), 'e2425': _r(_e24.dt < pd.Timestamp('2026-01-01')),
  'f_naoult': _r((_e24.dt < pd.Timestamp('2026-01-01')) & _e24.prox.notna() & ~_e24.caso),
  'f_desf': _r((_e24.dt < pd.Timestamp('2026-01-01')) & _e24.prox.isna() & ~_e24.caso),
  'c_ant24': _r(_dec < pd.Timestamp(CORTE)), 'casos': len(_H),
  'c26': _r(_dec >= pd.Timestamp('2026-01-01')), 'c2425': _r((_dec >= pd.Timestamp(CORTE)) & (_dec < pd.Timestamp('2026-01-01'))),
  'desf': {k: int(v) for k, v in _H.j_desf.value_counts().items()},
  'a24_aberta': _r((_E.dt < pd.Timestamp(CORTE)) & _E.prox.isna() & _E.dfim.isna() & ~_E.caso)}
assert TOT['lim']['e24'] == TOT['lim']['e26'] + TOT['lim']['c2425'] + TOT['lim']['f_desf'] + TOT['lim']['f_naoult'], 'visão total: degraus das liminares não fecham'
assert TOT['lim']['casos'] == TOT['lim']['c26'] + TOT['lim']['c2425'] + TOT['lim']['c_ant24'], 'visão total: casos não fecham'
# processos com sinal de liminar e sem nenhum evento de deferimento (cada processo uma vez, na ordem abaixo)
c.execute("CREATE OR REPLACE TABLE kl AS SELECT DISTINCT k FROM eall WHERE k IS NOT NULL")
c.execute(f"""CREATE OR REPLACE TABLE pjp AS SELECT chave_processo k, max(CASE WHEN status_da_liminar = 'DEFERIDA' AND status NOT ILIKE 'Encerr%' AND data_de_cadastro >= DATE '{CORTE}' THEN 1 ELSE 0 END) defa,
   max(CASE WHEN status_da_liminar = 'DEFERIDA' THEN 1 ELSE 0 END) def FROM '{_PRC}' WHERE chave_processo IS NOT NULL GROUP BY 1""")
c.execute(f"""CREATE OR REPLACE TABLE pblx AS SELECT p.chave_processo k, max(CASE WHEN x.t = 'L' THEN 1 ELSE 0 END) l, max(CASE WHEN x.t = 'B' THEN 1 ELSE 0 END) b,
   max(CASE WHEN x.ab THEN 1 ELSE 0 END) ab, 0 dentro
  FROM (SELECT CAST(idprocesso AS VARCHAR) idp, 'L' t, coalesce(statusoperacional, '') NOT IN ('Finalizado', 'Arquivado') ab FROM '{F['pbl/liminares']}' WHERE regexp_matches(id, '^[0-9]+$')
        UNION ALL SELECT CAST(idprocesso AS VARCHAR), 'B', coalesce(statusoperacional, '') NOT IN ('Finalizado', 'Arquivado') FROM '{F['pbl/bloqueios']}' WHERE regexp_matches(id, '^[0-9]+$')) x
  JOIN '{F['pbl/processos']}' p ON CAST(p.id AS VARCHAR) = x.idp WHERE p.chave_processo IS NOT NULL GROUP BY 1""")
if _abas:   # 16/12: o número guardado dentro de outro processo da PBL também conta como "está na PBL" (mesmos sinais do processo principal)
    c.execute("INSERT INTO pblx SELECT n.n, b.l, b.b, b.ab, 1 FROM pbln n JOIN pblx b ON b.k = n.k WHERE n.n NOT IN (SELECT k FROM pblx)")
_pl = X[['k0', 'kpj', 'cat']].copy() if _abas else pd.DataFrame(columns=['k0', 'kpj', 'cat'])
_pl['kk'] = _pl.kpj.where(_pl.kpj.notna(), _pl.k0).astype(str); c.register('plk_df', _pl[['kk', 'cat']]); c.execute("CREATE OR REPLACE TABLE plk AS SELECT DISTINCT kk k, cat FROM plk_df")
_S = c.execute("""WITH u AS (SELECT k FROM pjp WHERE defa = 1 UNION SELECT k FROM pblx WHERE dentro = 0 UNION SELECT k FROM plk)
  SELECT u.k, coalesce(pj.defa, 0) defa, pj.k IS NOT NULL inpj, coalesce(b.l, 0) l, coalesce(b.b, 0) b, coalesce(b.ab, 0) ab, pl.k IS NOT NULL inpl
  FROM u LEFT JOIN pjp pj USING (k) LEFT JOIN pblx b USING (k) LEFT JOIN (SELECT DISTINCT k FROM plk) pl USING (k) WHERE u.k NOT IN (SELECT k FROM kl)""").df()
def _gs(r):
    if r.defa: return 'def'
    if r.inpj and r.l: return 'pbl_l'
    if r.inpj and r.b: return 'pbl_b'
    if r.inpj and r.inpl: return 'pl_pj'
    if (r.l or r.b): return 'pbl_fora'
    return 'pl_fora'
_S['g'] = [_gs(r) for r in _S.itertuples()]
TOT['sinal'] = {g: {'n': int(len(x)), 'pbl_ab': int(x.ab.sum()), 'pl': int(x.inpl.sum())} for g, x in _S.groupby('g')}
# bloqueios desde 2024 (garantias, mesma regra do painel: sem duplicidade e sem valor impossível), por origem e ano
c.execute("CREATE OR REPLACE TABLE gw AS SELECT x.pasta, x.dinc, x.v, x.vl FROM gb x JOIN d USING (pasta) WHERE " + JAN('x', 'dinc'))
c.execute("CREATE OR REPLACE TABLE gw0 AS SELECT x.pasta, x.dinc, x.v, x.vl FROM gb x JOIN d0 d USING (pasta) WHERE " + JAN('x', 'dinc'))
_G = c.execute(f"""WITH pl AS (SELECT DISTINCT pasta FROM ept), pp AS (SELECT CAST(pasta AS VARCHAR) pasta, chave_processo k, status_da_liminar sl FROM '{_PRC}')
  SELECT year(g.dinc) ano, CASE
    WHEN EXISTS (SELECT 1 FROM gw w WHERE w.pasta = g.pasta AND w.dinc = g.dinc AND w.v = g.v) THEN 'lim'
    WHEN EXISTS (SELECT 1 FROM gw0 w WHERE w.pasta = g.pasta AND w.dinc = g.dinc AND w.v = g.v) THEN 'lim0'
    WHEN g.pasta IN (SELECT pasta FROM pl) THEN 'antes'
    WHEN pp.k IN (SELECT k FROM kl) THEN 'outra'
    WHEN pp.sl = 'DEFERIDA' THEN 'def'
    WHEN pp.k IN (SELECT k FROM pblx) THEN 'pbl'
    WHEN pp.k IN (SELECT k FROM plk) THEN 'pla'
    ELSE 'sem' END o, count(*) n, sum(g.v) v, sum(g.v - coalesce(g.vl, 0)) p
  FROM gb g LEFT JOIN pp USING (pasta) WHERE g.dinc >= DATE '{CORTE}' AND g.dinc <= DATE '{_BG}' GROUP BY ALL""").df()
TOT['blq'] = [[int(r.ano), r.o, int(r.n), float(r.v), float(r.p)] for r in _G.itertuples()]
TOT['blq_data'] = _BG   # FarolJud: até que dia vão os bloqueios (o painel externo não traz meta.bases)
# bloqueios sem liminar lançada (mesma classificação de origem): entram na seção 4, base caixa, com filtro de origem (Atila 13/12)
_GF = c.execute(f"""WITH pl AS (SELECT DISTINCT pasta FROM ept), pp AS (SELECT CAST(pasta AS VARCHAR) pasta, chave_processo k, status_da_liminar sl,
     coalesce(CASE tipo_classificacao_civel WHEN 'ASSISTENCIAL' THEN 'Assistencial' WHEN 'NÃO ASSISTENCIAL' THEN 'Não assistencial' END, 'Sem classificação') tipo,
     coalesce(causa_de_pedir_n1, 'NÃO INFORMADO') n1, coalesce(motivo_n2, 'NÃO INFORMADO') n2, coalesce(tipo_de_demanda_n3, 'NÃO INFORMADO') n3, coalesce(uf_foro, '?') uf, {OPERACAO_SQL.format(p='')} r12,
     CASE WHEN natureza IS NULL THEN 'Não informada' WHEN natureza ILIKE 'C_vel' THEN 'Cível' WHEN natureza ILIKE '%trabalh%' THEN 'Trabalhista'
       WHEN natureza ILIKE 'Tribut%' THEN 'Tributária' WHEN natureza ILIKE '%ANS%' THEN 'Regulatória (ANS)' WHEN natureza = 'Criminal' THEN 'Criminal' ELSE 'Outras' END nat FROM '{_PRC}')
  SELECT g.pasta, g.dinc, g.v, g.vl, g.vd, g.vp, g.vt, g.mul, g.vrj, pp.tipo, pp.n1, pp.n2, pp.n3, pp.uf, pp.r12, pp.nat, CASE
    WHEN g.pasta IN (SELECT pasta FROM pl) THEN 'antes'
    WHEN pp.k IN (SELECT k FROM kl) THEN 'outra'
    WHEN pp.sl = 'DEFERIDA' THEN 'def'
    WHEN pp.k IN (SELECT k FROM pblx) THEN 'pbl'
    WHEN pp.k IN (SELECT k FROM plk) THEN 'pla'
    ELSE 'sem' END o
  FROM gb g LEFT JOIN pp USING (pasta) WHERE g.dinc >= DATE '{CORTE}' AND g.dinc <= DATE '{_BG}'
    AND NOT EXISTS (SELECT 1 FROM gw w WHERE w.pasta = g.pasta AND w.dinc = g.dinc AND w.v = g.v)
    AND NOT EXISTS (SELECT 1 FROM gw0 w WHERE w.pasta = g.pasta AND w.dinc = g.dinc AND w.v = g.v)""").df()
_nf = 0
for (pa_, o_), x in _GF.groupby(['pasta', 'o'], sort=True):
    r0 = x.iloc[0]; _nf += len(x)
    LX.append(['F' + str(pa_) + '-' + o_, -1, DC['coorte']('Backlog'), DC['tipo'](r0.tipo or 'Sem classificação'), DC['n1'](r0.n1 or 'NÃO INFORMADO'), DC['n2'](r0.n2 or 'NÃO INFORMADO'),
               DC['n3'](r0.n3 or 'NÃO INFORMADO'), DC['uf'](r0.uf or '?'), DC['r12'](r0.r12 or 'Outra'), -1, 0, 0, -1, None, None, 0, 0, None, DC['nat'](r0.nat or 'Não informada'),
               [[mi(z.dinc), num(z.v), num(z.vl), num(z.vd), num(z.vp), num(z.vt), int(z.mul), num(z.vrj)] for z in x.itertuples()], 0, o_, None])
_esp = sum(int(r[2]) for r in TOT['blq'] if r[1] not in ('lim', 'lim0'))
assert _nf == _esp, f'bloqueios fora: {_nf} linhas na seção 4 x {_esp} na visão total'

_C = c.execute(f"SELECT year(dinc) ano, count(*) n, sum(v) v FROM gbt WHERE cond = 1 AND dinc >= DATE '{CORTE}' AND dinc <= DATE '{_BG}' GROUP BY 1").df()
TOT['cond'] = [[int(r.ano), int(r.n), float(r.v)] for r in _C.itertuples()]
# multa (astreintes) nos bloqueios de condenação, por ano: [ano, mul, n, valor, pago ao autor] (13/12: total pago em multa)
_CM = c.execute(f"SELECT year(dinc) ano, mul, count(*) n, sum(v) v, sum(vp) vp FROM gbt WHERE cond = 1 AND mul > 0 AND dinc >= DATE '{CORTE}' AND dinc <= DATE '{_BG}' GROUP BY 1, 2 ORDER BY 1, 2").df()
TOT['condm'] = [[int(r.ano), int(r.mul), int(r.n), float(r.v), float(r.vp)] for r in _CM.itertuples()]
_P = c.execute(f"""SELECT (SELECT count(*) FROM '{F['pbl/processos']}') proc,
  (SELECT count(*) FROM '{F['pbl/liminares']}' WHERE regexp_matches(id, '^[0-9]+$')) l, (SELECT count(*) FROM '{F['pbl/bloqueios']}' WHERE regexp_matches(id, '^[0-9]+$')) b,
  (SELECT count(*) FROM '{F['pbl/liminares']}' WHERE regexp_matches(id, '^[0-9]+$') AND coalesce(statusoperacional, '') NOT IN ('Finalizado', 'Arquivado')) la,
  (SELECT count(*) FROM '{F['pbl/bloqueios']}' WHERE regexp_matches(id, '^[0-9]+$') AND coalesce(statusoperacional, '') NOT IN ('Finalizado', 'Arquivado')) ba""").fetchone()
TOT['pbl'] = dict(zip(['proc', 'l', 'b', 'la', 'ba'], [int(x) for x in _P])); TOT['pbl']['data'] = data_de(F['pbl/liminares'])
if data_de(F['pbl/liminares']) in PBL_DIARIOS: TOT['pbl']['diarios'] = {k: v for k, v in PBL_DIARIOS[data_de(F['pbl/liminares'])].items() if k in ('base', 'novas_liminares', 'novos_bloqueios', 'valor_novos_bloqueios', 'processos_novos_na_pbl')}; meta['pbl_diarios'] = TOT['pbl']['diarios']   # sem nomes de arquivo no painel
# risco (13/12): campos de contingência e de multa da pasta no ProJuris, para as liminares sem registro de desfecho na última data
# (por pasta: a mesma pasta pode ter mais de uma liminar; o valor é da pasta). 'civ' = só Cível; 'all' = todas as naturezas.
_HA = _H[_H.j_desf.astype(str).str.strip().isin(['Nenhum registro', 'Nenhum', ''] ) | _H.j_desf.isna()][['pasta', 'natureza']].copy()
_HA['pasta'] = _HA.pasta.astype(str); _HA['civ'] = _HA.natureza.astype(str).str.match('C.vel')
c.register('_ha', _HA.drop_duplicates('pasta'))
_RQ = c.execute(f"""SELECT h.civ, count(*) n, count(nullif(p.valor_risco_atualizado, 0)) nr, sum(p.valor_risco_atualizado) r, sum(p.valor_provavel_atualizado) prov,
    sum(p.valor_possivel_atualizado) poss, sum(p.valor_perda_remota_atualizado) rem,
    count(*) FILTER (WHERE upper(p.periodicidade_da_multa) LIKE 'DI%RIA%' AND p.valor_da_multa > 0) nmd,
    sum(p.valor_da_multa) FILTER (WHERE upper(p.periodicidade_da_multa) LIKE 'DI%RIA%' AND p.valor_da_multa > 0) vmd,
    count(*) FILTER (WHERE upper(p.periodicidade_da_multa) LIKE 'DI%RIA%') nd,
    count(*) FILTER (WHERE upper(p.periodicidade_da_multa) LIKE 'DI%RIA%' AND p.valor_maximo_da_multa > 0) nteto,
    sum(p.valor_maximo_da_multa) FILTER (WHERE upper(p.periodicidade_da_multa) LIKE 'DI%RIA%' AND p.valor_maximo_da_multa > 0) vteto,
    count(*) FILTER (WHERE upper(p.periodicidade_da_multa) LIKE 'DI%RIA%' AND p.valor_da_multa > 100000) nalto,
    sum(p.valor_da_multa) FILTER (WHERE upper(p.periodicidade_da_multa) LIKE 'DI%RIA%' AND p.valor_da_multa > 100000) valto
  FROM _ha h JOIN (SELECT CAST(pasta AS VARCHAR) pasta, * EXCLUDE (pasta) FROM '{_PRC}') p USING (pasta) GROUP BY 1""").df()
def _rk(m):
    x = _RQ[m].sum(numeric_only=True)
    return {k: (float(x[k]) if k in ('r', 'prov', 'poss', 'rem', 'vmd', 'vteto', 'valto') else int(x[k])) for k in ['n', 'nr', 'r', 'prov', 'poss', 'rem', 'nmd', 'vmd', 'nd', 'nteto', 'vteto', 'nalto', 'valto']}
TOT['risco'] = {'civ': _rk(_RQ.civ == True), 'all': _rk(_RQ.civ.notna()), 'data': data_de(_PRC)}
# risco por caso (13/12, ideia da outra apresentação: onde o risco está parado): risco atualizado e provável da PASTA, em C[50] e C[51]
# (a pasta conta uma vez no painel, mesmo com mais de uma liminar)
_RP = {str(k): (float(r or 0), float(pv or 0)) for k, r, pv in c.execute(f"SELECT CAST(pasta AS VARCHAR), max(valor_risco_atualizado), max(valor_provavel_atualizado) FROM '{_PRC}' WHERE pasta IS NOT NULL GROUP BY 1").fetchall()}
for f in CR:
    for r in CR[f]:
        rp = _RP.get(str(r[0]).split('-')[0]); r += [rp[0] if rp else None, rp[1] if rp else None]
# saídas do dinheiro por mês, pela DATA DA LIBERAÇÃO (13/12): relatório de liberações das garantias de bloqueio (bloqueio judicial,
# depósito judicial, penhora on-line), sem garantias marcadas duplicidade/estornado, liberação limitada ao valor da garantia, valores
# acima de R$ 50 mi e datas depois da base fora; liberação repetida (mesma garantia, motivo, data e valor) conta uma vez.
# Grupos como na seção 4: d devolvido à empresa, p pago ao autor, o outro motivo, t transferência para depósito judicial (não é saída).
# [mês, natureza (como no filtro), grupo, condenação 1/0, quantidade, valor]
_LB = data_de(F['projuris/liberacoes'])
_qq = lambda t: ', '.join("'" + x.replace("'", "''") + "'" for x in t)
_LQ0 = c.execute(f"""SELECT DISTINCT CAST(pasta AS VARCHAR) pasta, garantia, CAST(data_de_inclusao_inicio_da_vigencia AS DATE) dinc, valor_da_garantia v, coalesce(trim(numero_do_documento), '') doc,
    motivo_da_liberacao mot, CAST(data_liberacao AS DATE) dl, least(valor_resgatado, valor_da_garantia) vr, natureza,
    CASE WHEN upper(coalesce(bloqueio_classificacao, '')) LIKE 'CONDENA%' THEN 1 ELSE 0 END cond
  FROM ({sql_liberacoes_validas(F['projuris/liberacoes'])}) WHERE garantia IN {TIPOS_BLOQ}
    AND coalesce(bloqueio_classificacao, '') NOT LIKE '%DUPLICIDADE%' AND upper(coalesce(bloqueio_classificacao, '')) <> 'ESTORNADO'
    AND coalesce(valor_resgatado, 0) < 5e7 AND coalesce(valor_da_garantia, 0) < 5e7 AND valor_resgatado > 0""").df()
_LQ0['g'] = np.select([_LQ0.mot.isin(LIB_RES) | (_LQ0.mot.isin(LIB_DEV) & ~_LQ0.garantia.fillna('').isin(TIPOS_DIRETO)), _LQ0.mot.isin(LIB_DEV), _LQ0.mot.isin(LIB_PAG), _LQ0.mot.isin(LIB_TRF)], ['r', 'd', 'p', 't'], 'o')   # r = resgatado (resgate judicial, ou desbloqueio de garantia de depósito), d = desbloqueado (conceitos do jurídico, 16/12)
# mesmo dinheiro lançado duas vezes (auditoria 13/12, mesma ideia do pareamento da seção 4): depósito judicial (DJO) com saída lançada que repete,
# na mesma pasta, um bloqueio/penhora de valor igual (até 1%) lançado nos 90 dias antes, que também tem saída lançada -> a saída do bloqueio
# não conta (vale a do depósito, destino final do dinheiro). Um para um: o mais próximo em valor e, no empate, o mais recente.
_gk = ['pasta', 'garantia', 'dinc', 'v', 'doc']
# candidatos: todo bloqueio da pasta, inclusive o que só foi transferido (é a origem real do depósito); a saída só sai se o bloqueio escolhido tiver saída
_sx = _LQ0[_LQ0.g != 't'].groupby(_gk, dropna=False).size().reset_index()[_gk]
_sa = _LQ0.groupby(_gk, dropna=False).size().reset_index()[_gk]
_dj = _sx[_sx.garantia == 'DJO JUDICIAL'].reset_index(drop=True); _bl = _sa[_sa.garantia != 'DJO JUDICIAL'].reset_index(drop=True)
_cd = _dj.reset_index().merge(_bl.reset_index(), on='pasta', suffixes=('', '_b'))
_cd = _cd[(abs(_cd.v_b - _cd.v) <= .01 * _cd.v) & (_cd.dinc_b <= _cd.dinc) & ((pd.to_datetime(_cd.dinc) - pd.to_datetime(_cd.dinc_b)).dt.days <= 90)]
_cd = _cd.assign(dv=abs(_cd.v_b - _cd.v)).sort_values(['index', 'dv', 'dinc_b'], ascending=[True, True, False])
_ub, _tira = set(), []
for _r in _cd.itertuples(index=False):
    if _r.index_b in _ub: continue
    if any(x == _r.index for x, _ in _tira): continue
    _ub.add(_r.index_b); _tira.append((_r.index, _r.index_b))
_fora = _bl.loc[[b for _, b in _tira]].merge(_sx, on=_gk).assign(_x=1) if _tira else _bl.head(0).assign(_x=1)
_LQ0 = _LQ0.merge(_fora, on=_gk, how='left')
_LQ0['dl'] = pd.to_datetime(_LQ0.dl); _LQ0 = _LQ0[(_LQ0.dl >= pd.Timestamp(CORTE)) & (_LQ0.dl <= pd.Timestamp(_LB))]
_rep = _LQ0[(_LQ0._x == 1) & (_LQ0.g != 't')]
TOT_LIB_REP = [int(len(_rep)), float(_rep.vr.sum())]
_LQ0 = _LQ0[~((_LQ0._x == 1) & (_LQ0.g != 't'))]
_LQ0['m'] = pd.to_datetime(_LQ0.dl).dt.strftime('%Y-%m')
_NATC = lambda x: 'Cível' if isinstance(x, str) and re.fullmatch(r'C.vel', x, re.I) else ('Não informada' if not isinstance(x, str) or not x else ('Trabalhista' if 'trabalh' in x.lower() else 'Tributária' if x.lower().startswith('tribut') else 'Regulatória (ANS)' if 'ans' in x.lower() else 'Criminal' if x == 'Criminal' else 'Outras'))
_LQ0['nat'] = _LQ0.natureza.map(_NATC)
_LQ = _LQ0.groupby(['m', 'nat', 'g', 'cond']).agg(n=('vr', 'size'), v=('vr', 'sum')).reset_index()
TOT['lib'] = {'data': _LB, 'rep': TOT_LIB_REP, 'r': [[mi(r.m + '-01'), r.nat, r.g, int(r.cond), int(r.n), float(r.v)] for r in _LQ.itertuples()]}
# pagamentos pelo fluxo financeiro (13/12): requisições financeiras do ProJuris (módulo Requisições), tipos "FINANCEIRO - FLUXO NORMAL"
# (novo, desde 19/06/26), o fluxo normal antigo (inativado na mesma época) e o fluxo especial (ativo e inativo), sem os "diversos" sem processo:
# pagamentos lançados para o SAP, um por requisição. Só executadas ou finalizadas (auditoria 13/12: pedido em andamento não é pago); valor acima de R$ 50 mi fora (digitação); mês = data de lançamento no SAP (ou cadastro). A pasta vem do
# relatório de requisições por processo (mesmo número de requisição). Grupos pelo tipo de pagamento: c condenação, a acordo,
# m multa (astreintes), u custas, o outros (depósito recursal, seguro garantia, pensão...). lim = pasta com liminar acompanhada no painel.
# [mês, natureza (como no filtro), grupo, lim 1/0, quantidade, valor]
_RF = glob.glob(os.path.join(PR, 'projuris', 'requisicoes_financeiras', '????-??-??.parquet'))
if _RF:
    _RF = sorted(_RF)[-1]; _LPAS = {str(r[0]).split('-')[0] for r in LR}
    _FQ = c.execute(f"""WITH r AS (SELECT numero_requisicao, any_value(CAST(pasta AS VARCHAR)) pasta FROM '{F['projuris/requisicoes']}' GROUP BY 1),
      n AS (SELECT CAST(pasta AS VARCHAR) pasta, any_value(natureza) natureza FROM '{_PRC}' WHERE pasta IS NOT NULL GROUP BY 1)
    SELECT strftime(coalesce(f.data_de_lancamento_sap, f.data_de_cadastro), '%Y-%m') m, r.pasta, n.natureza,
      CASE WHEN f.tipo_de_pagamento ILIKE '%ASTREINT%' OR f.tipo_de_pagamento ILIKE 'CONDENA%MULTA%' THEN 'm' WHEN f.tipo_de_pagamento ILIKE 'CONDENA%' THEN 'c'
           WHEN f.tipo_de_pagamento ILIKE 'ACORDO%' THEN 'a' WHEN f.tipo_de_pagamento ILIKE 'CUSTAS%' THEN 'u' ELSE 'o' END g, f.valor v
    FROM '{_RF}' f LEFT JOIN r ON r.numero_requisicao = f.numero_requisicao LEFT JOIN n ON n.pasta = r.pasta
    WHERE (f.tipo_requisicao ILIKE 'FINANCEIRO%FLUXO NORMAL%' OR f.tipo_requisicao ILIKE 'FINANCEIRO%FLUXO ESPECIAL%') AND f.tipo_requisicao NOT ILIKE '%DIVERSOS%'
      AND f.status IN ('EXECUTADA', 'FINALIZADA') AND f.valor > 0 AND f.valor < 5e7
      AND coalesce(f.data_de_lancamento_sap, f.data_de_cadastro) BETWEEN DATE '{CORTE}' AND DATE '{data_de(_RF)}'""").df()
    _FQ['nat'] = _FQ.natureza.map(_NATC); _FQ['lim'] = _FQ.pasta.isin(_LPAS).astype(int)
    _FA = _FQ.groupby(['m', 'nat', 'g', 'lim']).agg(n=('v', 'size'), v=('v', 'sum')).reset_index()
    TOT['fin'] = {'data': data_de(_RF), 'semp': int(_FQ.pasta.isna().sum()), 'r': [[mi(r.m + '-01'), r.nat, r.g, int(r.lim), int(r.n), float(r.v)] for r in _FA.itertuples()]}
    meta['bases']['projuris/requisicoes_financeiras'] = data_de(_RF)
# movimento nas contas judiciais pelo banco (13/12): requisições "Resultados - movimentação financeira" do ProJuris (módulo Requisições),
# uma por aviso do banco lançado no SAP: título = tipo do movimento, detalhes = número do processo, conta razão = conta judicial.
# B bloqueio judicial; D aviso de desbloqueio; J depósito judicial (DJO); R resgate (saída do depósito).
# 15/12 (reuniões com a área financeira, decisão Atila): mês pela Data Efetiva (data do banco, dia em que o dinheiro se moveu; 17/12: conceito confirmado pela gestão de garantias do jurídico), não pela data do documento;
# título: todas as grafias de bloqueio (BLOQUEIO JUDICIAL, BLOQ JUDICIAL, BLOQ. JUDICIAL, BLOQUEIO DE SALDO...), desbloqueio em todas as grafias (DESBLOQ., DESBL JUDICIAL...) menos "desenrola". Um desbloqueio com depósito judicial de mesmo valor (até 1%)
# no mesmo processo em até 15 dias é o bloqueio virando depósito (t: o dinheiro segue preso); desbloqueio sem par = d (volta à empresa);
# depósito sem par = j (depósito feito sem bloqueio antes). Pareamento 1 para 1, o mais próximo em valor e depois em data.
# Natureza pela conta razão (13171913.. cível, ..14.. trabalhista, ..12.. tributária). Sem reprovadas/canceladas; >= R$ 50 mi fora;
# mesmo documento, tipo, data, valor e processo conta uma vez. [mês, natureza, k (B t d j r), quantidade, valor]
# 16/12: até set/23 o valor do lançamento vem no campo valor (valor_bloqueio vazio); de out/23 em diante, em valor_bloqueio
_MF = glob.glob(os.path.join(PR, 'projuris', 'movimentacao_financeira', '????-??-??.parquet'))
if _MF:
    _MF = sorted(_MF)[-1]
    # 16/12: o número do processo é lido em Python (regras.numero_processo: espaço invisível, número no meio do texto, separador trocado,
    # número colado). cnj0 = leitura antiga (só no começo do texto), guardada para conferir que a nova nunca perde um número.
    confere_leitura()
    _MV = c.execute(f"""SELECT DISTINCT detalhes, coalesce(regexp_replace(regexp_extract(replace(detalhes, chr(160), ' '), '^\\s*(\\d{{7}}-?\\d{{2}}\\.?\\d{{4}}\\.?\\d\\.?\\d{{2}}\\.?\\d{{4}})', 1), '[^0-9]', '', 'g'), '') cnj0,
        CASE WHEN ltrim(titulo, ' ;.') ILIKE 'BLOQ%' THEN 'B' WHEN ltrim(titulo, ' ;.') ILIKE 'DESBL%' AND ltrim(titulo, ' ;.') NOT ILIKE '%DESENROLA%' THEN 'D' WHEN ltrim(titulo, ' ;.') ILIKE 'DJO%' THEN 'J' WHEN ltrim(titulo, ' ;.') ILIKE 'RESGATE%' THEN 'R' END k,
        CASE WHEN conta_razao LIKE '13171913%' THEN 'Cível' WHEN conta_razao LIKE '13171914%' THEN 'Trabalhista' WHEN conta_razao LIKE '13171912%' THEN 'Tributária' ELSE 'Outras' END nat,
        CAST(data_efetiva AS DATE) d, coalesce(nullif(valor_bloqueio, 0), valor) v, coalesce(numero_do_documento, numero_requisicao) doc
      FROM '{_MF}' WHERE tipo_requisicao ILIKE '%MOVIMENTA%FINANC%' AND coalesce(status, '') NOT IN ('REPROVADA', 'CANCELADA')
        AND coalesce(nullif(valor_bloqueio, 0), valor) > 0 AND coalesce(nullif(valor_bloqueio, 0), valor) < 5e7 AND CAST(data_efetiva AS DATE) BETWEEN DATE '{CORTE}' AND DATE '{data_de(_MF)}'
        AND (ltrim(titulo, ' ;.') ILIKE 'BLOQ%' OR (ltrim(titulo, ' ;.') ILIKE 'DESBL%' AND ltrim(titulo, ' ;.') NOT ILIKE '%DESENROLA%') OR ltrim(titulo, ' ;.') ILIKE 'DJO%' OR ltrim(titulo, ' ;.') ILIKE 'RESGATE%')""").df()
    _cnj = {t: numero_processo(t) for t in _MV.detalhes.drop_duplicates()}; _MV['cnj'] = _MV.detalhes.map(_cnj).fillna('')
    _perdeu = _MV[(_MV.cnj0 != '') & (_MV.cnj == '')]
    if len(_perdeu): raise AssertionError(f'leitura nova perdeu {len(_perdeu)} números que a antiga lia: {_perdeu.detalhes.head(5).tolist()}')
    _MV['ileg'] = (_MV.cnj == '') & _MV.detalhes.map(lambda t: parece_ter_numero(t))   # 18 ou mais dígitos, mas nenhum número de processo legível
    _MV = _MV.drop(columns=['detalhes', 'cnj0']).sort_values('ileg', ascending=False).drop_duplicates([x for x in _MV.columns if x not in ('detalhes', 'cnj0', 'ileg')])
    _ileg = _MV[_MV.ileg]; _MV = _MV.drop(columns=['ileg'])
    print(f'movimentação judicial: {len(_MV)} lançamentos; sem número lido {int((_MV.cnj == "").sum())}, dos quais {len(_ileg)} '
          f'(R$ {_ileg.v.sum() / 1e6:.1f} mi) têm 18 ou mais dígitos, mas nenhum número de processo legível (digitado com erro)')
    _MV['d'] = pd.to_datetime(_MV.d); _MV = _MV.sort_values(['cnj', 'k', 'd', 'v', 'doc', 'nat'], kind='stable').reset_index(drop=True); _MV['kk'] = _MV.k
    _dd = _MV[(_MV.k == 'D') & (_MV.cnj != '')].reset_index(); _jj = _MV[(_MV.k == 'J') & (_MV.cnj != '')].reset_index()
    _pp = _dd.merge(_jj, on=['cnj', 'nat'], suffixes=('', '_j'))   # mesma natureza (conta) e desempate fixo: interno e externo iguais
    _pp = _pp[(abs(_pp.v_j - _pp.v) <= .01 * _pp.v) & (abs((_pp.d_j - _pp.d).dt.days) <= 15)]
    _pp = _pp.assign(dv=abs(_pp.v_j - _pp.v), dd_=abs((_pp.d_j - _pp.d).dt.days)).sort_values(['dv', 'dd_', 'index', 'index_j'], kind='stable')
    _ud, _uj = set(), set()
    for _r in _pp[['index', 'index_j']].itertuples(index=False):
        if _r.index in _ud or _r.index_j in _uj: continue
        _ud.add(_r.index); _uj.add(_r.index_j)
    _MV.loc[list(_ud), 'kk'] = 't'; _MV.loc[list(_uj), 'kk'] = 'x'   # x = depósito que é o mesmo dinheiro do desbloqueio (não soma de novo)
    _MV.loc[(_MV.k == 'D') & (_MV.kk == 'D'), 'kk'] = 'd'; _MV.loc[(_MV.k == 'J') & (_MV.kk == 'J'), 'kk'] = 'j'; _MV.loc[_MV.k == 'R', 'kk'] = 'r'
    # 14/12 (regra Atila): bloqueio em excesso = desbloqueio sem par até 5 dias úteis (18/12; era 10 dias corridos) depois de um bloqueio no mesmo processo (desfeito por ordem
    # judicial em dias: o mesmo valor bloqueado em mais de uma conta) -> e, fica fora de tudo. Resgate judicial (R) = saiu da conta judicial
    # e voltou para a empresa (regra da área de bloqueios, reunião 14/12): é sempre resgatado. rv = já ligado a uma liberação do ProJuris
    # (mesmo processo, até 1%, até 30 dias, 1 para 1); rp = ainda sem essa ligação (na maioria, requisição ainda não ligada à pasta).
    _bb = _MV[(_MV.k == 'B') & (_MV.cnj != '')][['cnj', 'nat', 'd']].rename(columns={'d': 'db'})
    _ee = _MV[_MV.kk == 'd'].reset_index().merge(_bb, on=['cnj', 'nat'])
    _ee = _ee[(_ee.d >= _ee.db) & (dias_uteis(_ee.db.values.astype('datetime64[D]'), _ee.d.values.astype('datetime64[D]')) <= 5)]   # 18/12 (Atila): 5 dias úteis, com feriados (era 10 dias corridos)
    _MV.loc[sorted(set(_ee['index'])), 'kk'] = 'e'
    # Atila 16/12: o excesso sai no MÊS DO BLOQUEIO que ele desfaz (o bloqueio mais recente do processo até 5 dias úteis antes), não no mês do
    # desbloqueio: o mês fechado muda de forma retroativa por até 5 dias úteis, quando o desbloqueio é lançado.
    _edb = _ee.sort_values('db').groupby('index').db.last()
    _MV['dm'] = _MV.d; _MV.loc[_edb.index, 'dm'] = _edb.values
    _LR = c.execute(f"""SELECT regexp_replace(coalesce(chave_processo, numero_atual_sem_mascara, ''), '[^0-9]', '', 'g') cnj, motivo_da_liberacao mot,
        CAST(data_liberacao AS DATE) dl, coalesce(nullif(valor_resgatado, 0), valor_liberado) vl FROM ({sql_liberacoes_validas(F['projuris/liberacoes'])}) WHERE data_liberacao >= DATE '2023-12-01' ORDER BY ALL""").df()
    _LR['dl'] = pd.to_datetime(_LR.dl); _LR = _LR[_LR.cnj != ''].reset_index(drop=True).reset_index().rename(columns={'index': 'li'})
    _rr = _MV[(_MV.k == 'R') & (_MV.cnj != '')].reset_index().merge(_LR, on='cnj')
    _rr = _rr[(abs(_rr.vl - _rr.v) <= .01 * _rr.v) & (abs((_rr.dl - _rr.d).dt.days) <= 30)]
    _rr = _rr.assign(dv=abs(_rr.vl - _rr.v), dd_=abs((_rr.dl - _rr.d).dt.days)).sort_values(['dv', 'dd_', 'index', 'li'], kind='stable')
    _ur, _ul = {}, set()
    for _r in _rr[['index', 'li', 'mot']].itertuples(index=False):
        if _r.index in _ur or _r.li in _ul: continue
        _ur[_r.index] = _r.mot; _ul.add(_r.li)
    _MV.loc[_MV.k == 'R', 'kk'] = 'rp'; _MV.loc[[i for i, m in _ur.items() if m in LIB_DEV], 'kk'] = 'rv'
    _MV['m'] = _MV.dm.dt.strftime('%Y-%m')   # e = mês do bloqueio desfeito; o resto, mês do próprio lançamento
    # 17/12 (capacitação com a gestão de garantias do jurídico, decisão Atila): a ligação entre o banco (SAP) e o ProJuris é pelo NÚMERO DO
    # DOCUMENTO, não pelo número do processo escrito no texto. Bloqueio e transferência (DJO) criam garantia na pasta com o mesmo documento:
    # kp = processo principal da pasta dessa garantia (mesmo documento e valor até 1%; documento ligado a um processo só). Desbloqueio e resgate
    # não criam garantia: herdam o kp do número lido no texto quando esse número leva a um único processo principal pelos documentos; senão
    # fica o número lido. O pareamento interno do banco (desbloqueio x DJO, excesso, resgate) continua pelo número lido (cnj), que é o mesmo
    # nos quatro movimentos; kp só muda a qual processo do ProJuris o dinheiro é atribuído (tabelas por processo).
    _GD = c.execute(f"""SELECT trim(numero_do_documento) doc, valor_da_garantia vg, regexp_replace(coalesce(chave_processo, ''), '[^0-9]', '', 'g') kg
      FROM '{F['projuris/garantias']}' WHERE coalesce(trim(numero_do_documento), '') <> '' AND garantia IN {TIPOS_BLOQ} AND coalesce(chave_processo, '') <> ''""").df()
    _x = _MV[_MV.k.isin(['B', 'J'])].reset_index()[['index', 'doc', 'v', 'cnj']].assign(doc=lambda d: d.doc.astype(str).str.strip()).merge(_GD, on='doc')
    _x = _x[(_x.vg - _x.v).abs() <= .01 * _x.v]
    _u = _x.groupby('index').kg.agg(lambda s: s.iloc[0] if s.nunique() == 1 else None).dropna()
    _MV['kp'] = _MV.cnj; _MV['kdoc'] = False
    _MV.loc[_u.index, 'kp'] = _u.values; _MV.loc[_u.index, 'kdoc'] = True
    _t2k = _MV[_MV.kdoc & (_MV.cnj != '')].groupby('cnj').kp.agg(lambda s: s.iloc[0] if s.nunique() == 1 else None).dropna()
    _h = ~_MV.kdoc & _MV.cnj.isin(_t2k.index); _MV.loc[_h, 'kp'] = _MV.loc[_h, 'cnj'].map(_t2k)
    print(f'ligação banco x ProJuris pelo documento: {int(_MV.kdoc.sum())} de {int(_MV.k.isin(["B", "J"]).sum())} bloqueios/DJO; '
          f'{int(_h.sum())} lançamentos herdam o processo pelo número lido; {int((_MV.kp != _MV.cnj).sum())} mudam de processo')
    # 14/12: sp = 1 quando a requisição ainda não foi ligada a uma pasta (status aguardando aprovação/execução/informações ou em requisição;
    # é o relatório "bloqueios não identificados" da área). vs = valor ainda sem pasta.
    _SP = set(c.execute(f"""SELECT DISTINCT coalesce(numero_do_documento, numero_requisicao) FROM '{_MF}' WHERE tipo_requisicao ILIKE '%MOVIMENTA%FINANC%'
        AND coalesce(status, '') NOT IN ('REPROVADA', 'CANCELADA', 'EXECUTADA', 'FINALIZADA')""").df().iloc[:, 0])
    _MV['vsp'] = np.where(_MV.doc.isin(_SP), _MV.v, 0.0)
    _MA = _MV[_MV.kk != 'x'].groupby(['m', 'nat', 'kk']).agg(n=('v', 'size'), v=('v', 'sum'), vs=('vsp', 'sum')).reset_index()
    # duplicidade sem liberação no ProJuris x banco: garantias marcadas "duplicidade bloqueada" desde jan/26, ainda sem liberação lançada;
    # no mesmo processo, desbloqueio sem par (volta à empresa) lançado pelo banco a partir de 5 dias antes da garantia
    _DP = c.execute(f"""SELECT chave_processo cnj, CAST(data_de_inclusao_inicio_da_vigencia AS DATE) di, valor_da_garantia - coalesce(valor_liberado, 0) ab
      FROM '{F['projuris/garantias']}' WHERE bloqueio_classificacao ILIKE '%DUPLICIDADE BLOQUEADA%' AND valor_da_garantia > 0 AND valor_da_garantia < 5e7
        AND coalesce(valor_liberado, 0) < valor_da_garantia AND data_de_inclusao_inicio_da_vigencia >= DATE '2026-01-01'""").df()
    _DA = _DP.groupby('cnj').agg(ab=('ab', 'sum'), di=('di', 'min')).reset_index(); _DA['di'] = pd.to_datetime(_DA.di)
    _cm = set(_MV.cnj[_MV.cnj != '']); _dr = _MV[_MV.kk.isin(['d', 'e'])][['cnj', 'd', 'v']].merge(_DA[['cnj', 'di']], on='cnj')
    _dr = _dr[_dr.d >= _DA.set_index('cnj').di.reindex(_dr.cnj).values - pd.Timedelta(days=5)].groupby('cnj').v.sum()
    _DA['ban'] = _DA.cnj.isin(_cm); _DA['vd'] = _DA.cnj.map(_dr).fillna(0); _DA['cob'] = np.minimum(_DA.ab, _DA.vd)
    TOT['mov'] = {'data': data_de(_MF), 'semp': int((_MV.cnj == '').sum()), 'kdoc': [int(_MV.kdoc.sum()), int(_MV.k.isin(['B', 'J']).sum()), int(_h.sum()), int((_MV.kp != _MV.cnj).sum())], 'ileg': [int(len(_ileg)), float(_ileg.v.sum())], 'r': [[mi(r.m + '-01'), r.nat, r.kk, int(r.n), float(r.v), float(r.vs)] for r in _MA.itertuples()],
                  'dup': {'n': int(len(_DA)), 'v': float(_DA.ab.sum()), 'nb': int(_DA.ban.sum()), 'vb': float(_DA.ab[_DA.ban].sum()),
                          'ncob': int((_DA.cob >= .99 * _DA.ab).sum()), 'vcob': float(_DA.cob.sum()), 'nsem': int((_DA.ban & (_DA.vd == 0)).sum()), 'vsem': float(_DA.ab[_DA.ban & (_DA.vd == 0)].sum())}}
    meta['bases']['projuris/movimentacao_financeira'] = data_de(_MF)
    # 17/12 (Atila: "de hoje em diante considerar esses números em todas as análises"): "ainda fora da empresa" pela movimentação judicial =
    # bloqueado (sem excesso) + depósito sem bloqueio antes - desbloqueado - resgatado - despesamento. Despesamento do mês = ligado a processo
    # (liberações, regra da área: g 'p', sem condenação) + o que a baixa contábil mensal do depósito judicial cível passa disso (regra 15/12:
    # título BX DEP, conta 131719130x, detalhes começa com BAIXA, sem RECEITA, de ago/26 em diante, pelo mês de referência do texto, sem repetir
    # o mesmo bloco). A baixa contábil ainda está a confirmar com a área.
    _BX = c.execute(f"""SELECT DISTINCT upper(detalhes) det, conta_razao, valor_bloqueio v FROM '{_MF}' WHERE tipo_requisicao ILIKE '%MOVIMENTA%FINANC%'
        AND coalesce(status, '') NOT IN ('REPROVADA', 'CANCELADA') AND upper(trim(titulo)) LIKE 'BX DEP%' AND conta_razao LIKE '131719130%'
        AND CAST(data_efetiva AS DATE) >= DATE '2026-08-01' AND upper(ltrim(detalhes)) LIKE 'BAIXA%' AND upper(detalhes) NOT LIKE '%RECEITA%'""").df()
    _BX['ref'] = _BX.det.str.extract(r"(JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)['. ]?(\d\d)")[0].map({k: i + 1 for i, k in enumerate(['JAN', 'FEV', 'MAR', 'ABR', 'MAI', 'JUN', 'JUL', 'AGO', 'SET', 'OUT', 'NOV', 'DEZ'])})
    _BX['ano'] = 2000 + pd.to_numeric(_BX.det.str.extract(r"(?:JAN|FEV|MAR|ABR|MAI|JUN|JUL|AGO|SET|OUT|NOV|DEZ)['. ]?(\d\d)")[0], errors='coerce')
    _BX = _BX.dropna(subset=['ref', 'ano']); _BX = _BX[(_BX.ano > 2026) | ((_BX.ano == 2026) & (_BX.ref >= 8))]
    _bxm = _BX.assign(m=_BX.ano.astype(int).astype(str) + '-' + _BX.ref.astype(int).astype(str).str.zfill(2)).groupby('m').v.sum()
    _pg = _LQ0[(_LQ0.g == 'p') & (_LQ0.cond == 0)].assign(nt=lambda x: x.nat.where(x.nat.isin(['Cível', 'Trabalhista', 'Tributária']), 'Outras')).groupby(['m', 'nt']).vr.sum()
    TOT['mov']['desp'] = [[mi(m + '-01'), nt, float(v)] for (m, nt), v in _pg.items() if v > 0]
    TOT['mov']['bx'] = [[mi(m + '-01'), float(v), float(max(0.0, v - _pg.get((m, 'Cível'), 0.0)))] for m, v in _bxm.items()]   # [mês, baixa do mês, a mais que o ligado a processo]
    print('despesamento pela baixa contábil (Cível, a mais que o ligado a processo):', {m: round(max(0.0, v - _pg.get((m, 'Cível'), 0.0)) / 1e6, 1) for m, v in _bxm.items()})
_pln = c.execute("SELECT count(*), count(*) FILTER (WHERE aba NOT IN ('ONGOING', 'ONGOING_DIA')) FROM plr").fetchone() if _abas else (0, 0)
TOT['pla'] = {'linhas': int(_pln[0]), 'proc': int(len(X)) if _abas else 0, 'bk': int(X.bk.sum()) if PLV7 and _abas else int(_pln[1]), 'data': meta['bases'].get('planilha', ''), 'v7': PLV7}
# ---------- setores segundo a planilha da Judicialização (V7, 15/12) x ProJuris e PBL ----------
# O setor é o ponto de vista da planilha da Judicialização (coluna "SETOR (ÁREA RESPONSÁVEL)"), não da PBL nem do ProJuris.
# Um processo por número do processo da liminar (ou o principal, se vazio); se alguma linha do processo diz "Jurídico/Concluído",
# o processo está concluído; senão vale o setor da linha mais recente (data do input; empate: a última linha).
SETN = {'JURIDICO/CONCLUIDO': 'CONCLUÍDO', 'JURIDICO CONCLUIDO': 'CONCLUÍDO', '': 'SEM INFORMAÇÃO', 'SETOR (AREA RESPONSAVEL)': 'SEM INFORMAÇÃO',
        'NEGOCIACAO COBRANCA': 'NEGOCIAÇÃO DE COBRANÇA', 'NEGOCIACAO DE COBRANCA': 'NEGOCIAÇÃO DE COBRANÇA', 'FIDELIZACAO DE REDE CREDENCIADA': 'FIDELIZAÇÃO REDE CREDENCIADA',
        'FIDELIZACAO REDE CREDENCIADA': 'FIDELIZAÇÃO REDE CREDENCIADA', 'CREDENCIAMENTO DE REDE PROPRIA': 'CREDENCIAMENTO REDE PRÓPRIA', 'CREDENCIAMENTO REDE PROPRIA': 'CREDENCIAMENTO REDE PRÓPRIA',
        'TEA/MEDPREV': 'MEDPREV/TEA', 'TEA/MEDPRED': 'MEDPREV/TEA', 'MEDPREV/TEA': 'MEDPREV/TEA', 'JURIDICO / JURIDICO CADASTRO': 'JURÍDICO', 'JURIDICO': 'JURÍDICO',
        'DIAGNOSTICO': 'DIAGNÓSTICO', 'INCONSISTENCIA NO CADASTRO': 'INCONSISTÊNCIA NO CADASTRO', 'FARMACIA': 'FARMÁCIA', 'FIDELIZACAO REDE PROPRIA': 'FIDELIZAÇÃO REDE PRÓPRIA',
        'REDE DIAGNOSTICO': 'REDE DIAGNÓSTICO', 'CONGENERES': 'CONGÊNERES', 'CLINICAS MEDICAS': 'CLÍNICAS MÉDICAS', 'CONTAS MEDICAS': 'CONTAS MÉDICAS', 'JUDICIALIZACAO': 'JUDICIALIZAÇÃO',
        'PARECER DO JURIDICO': 'PARECER DO JURÍDICO', 'NAO CADASTRADO NO PBL': 'NÃO CADASTRADO NO PBL', 'ENVIO PARA DEFINICAO DA CONDUTA A SER ADOTADA': 'ENVIO PARA DEFINIÇÃO DA CONDUTA'}
def _setn(v):
    v = '' if v is None or (isinstance(v, float) and v != v) or v is pd.NA else v
    v = re.sub(r'\s+', ' ', unicodedata.normalize('NFKD', str(v)).encode('ascii', 'ignore').decode().upper().strip())
    return SETN.get(v, v)
SET = {}
if PLV7:
    _sp = []
    for t in _EST:
        f_ = ult('planilha_judicializacao', t)
        _sp.append(f"""SELECT '{t[8:].upper() if t.startswith('esteira_') else t.upper()}' aba, file_row_number o, CASE WHEN length(regexp_replace(coalesce(CAST({_col(f_, 'numero_do_processo_liminar')} AS VARCHAR), ''), '[^0-9]', '', 'g')) = 20 THEN regexp_replace(CAST({_col(f_, 'numero_do_processo_liminar')} AS VARCHAR), '[^0-9]', '', 'g') ELSE nullif(regexp_replace(coalesce(CAST({_col(f_, 'processo_principal')} AS VARCHAR), ''), '[^0-9]', '', 'g'), '') END k,
          CAST({_col(f_, 'setor_area_responsavel')} AS VARCHAR) setor, {_dsql(_col(f_, 'data_do_input'))} dinp, CAST({_col(f_, 'tipo_de_pendencia')} AS VARCHAR) pend,
          CAST({_col(f_, 'bloq_ou_liminar')} AS VARCHAR) tipo FROM read_parquet('{f_}', file_row_number=true)""")
    _SR = c.execute(' UNION ALL '.join(_sp)).df()
    _SR = _SR[_SR.k.notna() & (_SR.k.str.len() == 20)].copy()
    # 15/12 (Atila: "todas as abas"): processos que só estão no Kanban (setor = "setor final") ou só no Acervo (sem setor) entram também
    _ja = set(_SR.k)
    for _t in ('kanban', 'acervo'):
        if not glob.glob(os.path.join(PR, 'planilha_judicializacao', _t, '????-??-??.parquet')): continue
        _ks = c.execute(f"""SELECT '{_t.upper()}' aba, 0 o, chave_processo k, {"CAST(setor_final AS VARCHAR)" if _t == 'kanban' else 'NULL::VARCHAR'} setor, NULL::DATE dinp, NULL::VARCHAR pend, NULL::VARCHAR tipo
            FROM '{ult('planilha_judicializacao', _t)}' WHERE length(chave_processo) = 20""").df()
        _ks = _ks[~_ks.k.isin(_ja)].drop_duplicates('k', keep='last'); _ja |= set(_ks.k)
        _SR = pd.concat([_SR, _ks], ignore_index=True)
    _SR['s'] = _SR.setor.map(_setn); _SR['ord'] = range(len(_SR))
    # tipo de pendência: só os valores da lista da planilha (os que se repetem, até 60 caracteres); texto livre (pode ter nome, carteirinha, decisão) não sai
    _pc = _SR.pend.astype('string').str.strip(); _vc = _pc.value_counts()
    _ok = set(_vc[(_vc >= 5) & (_vc.index.str.len() <= 60)].index)
    _SR['pend'] = _pc.where(_pc.isin(_ok) | _pc.isna(), 'Outro (texto livre)')
    _SR = _SR.sort_values(['k', 'dinp', 'ord'], na_position='first')
    _SC = _SR.groupby('k').agg(s=('s', 'last'), conc=('s', lambda x: (x == 'CONCLUÍDO').any()), dinp=('dinp', 'min'), aba=('aba', 'last'), pend=('pend', 'last'), tipo=('tipo', 'last'), n=('s', 'size'))
    _SC.loc[_SC.conc, 's'] = 'CONCLUÍDO'
    _SC = _SC.reset_index()
    # ligação: ProJuris (chave do processo), liminares acompanhadas no painel (última data) e PBL
    _pjn = c.execute(f"""SELECT chave_processo k, min(CAST(pasta AS VARCHAR)) pasta, bool_or(natureza ILIKE 'C_vel') civ,
        bool_or(upper(periodicidade_da_multa) LIKE 'DI%RIA%' AND valor_da_multa > 0) md FROM '{_PRC}' WHERE chave_processo IS NOT NULL GROUP BY 1""").df().set_index('k')
    _hk = _H.assign(sd=_H.j_desf.astype(str).str.strip().isin(['Nenhum registro', 'Nenhum', '']) | _H.j_desf.isna()).groupby('cnj').sd.agg(['size', 'sum'])
    _pblk = c.execute("SELECT k, l, b, ab FROM pblx").df().set_index('k')
    _lb = L.groupby('cnj').vbloq.sum()
    _SC['pj'] = _SC.k.isin(_pjn.index); _SC['civ'] = _SC.k.map(_pjn.civ).fillna(True).astype(bool)   # fora do ProJuris: conta como cível (a planilha é da Judicialização)
    _SC['md'] = _SC.k.map(_pjn.md).fillna(False).astype(bool)
    _SC['lim'] = _SC.k.isin(_hk.index); _SC['sd'] = _SC.k.map(_hk['sum']).fillna(0) > 0
    _SC['pbl'] = _SC.k.isin(_pblk.index); _SC['pbl_ab'] = _SC.k.map(_pblk.ab).fillna(0) > 0
    _SC['vb'] = _SC.k.map(_lb).fillna(0.0)
    def _agg(x):
        a = x[~x.conc]
        return {'n': int(len(x)), 'ab': int(len(a)), 'velho': str(a.dinp.min())[:10] if a.dinp.notna().any() else '', 'pj': int(a.pj.sum()), 'lim': int(a.lim.sum()), 'sd': int((a.lim & a.sd).sum()),
                'md': int((a.md & a.sd).sum()), 'pbl': int(a.pbl.sum()), 'pbl_ab': int(a.pbl_ab.sum()), 'vb': float(a.vb.sum()), 'nvb': int((a.vb > 0).sum()),
                'conc_sd': int((x.conc & x.lim & x.sd).sum()), 'ab_desf': int((~x.conc & x.lim & ~x.sd).sum()), 'conc_pbl_ab': int((x.conc & x.pbl_ab).sum())}
    for nm, m in [('all', _SC.k.notna()), ('civ', _SC.civ)]:
        x = _SC[m]; SET[nm] = {s_: _agg(g) for s_, g in x.groupby('s')}
        SET[nm + '_pend'] = {s_: {str(p): int(v) for p, v in g[~g.conc].pend.fillna('Sem informação').value_counts().head(6).items()} for s_, g in x.groupby('s') if (~g.conc).any()}
        SET[nm + '_aba'] = {s_: {str(p): int(v) for p, v in g[~g.conc].aba.value_counts().items()} for s_, g in x.groupby('s') if (~g.conc).any()}
    SET['linhas'] = int(len(_SR)); SET['proc'] = int(len(_SC)); SET['data'] = meta['bases'].get('planilha', '')
    SET['sem_chave'] = int(c.execute(' UNION ALL '.join(_sp).join(['SELECT count(*) FROM (', ') WHERE k IS NULL OR length(k) <> 20'])).fetchone()[0])
    SET['vlim'] = data_de(F['projuris/processos'])
# ---------- filtros de setor e de fontes no painel (Atila 15/12) ----------
# Para cada liminar do painel (lid): setor segundo a planilha da Judicialização (V7; "Fora da planilha" se o processo não está nela)
# e em que fontes o processo aparece: 1 = planilha com setor, 2 = PBL (liminar ou bloqueio), 4 = planilha sem setor. ProJuris = sempre (universo do painel).
SF = {}
if PLV7:
    DC['setv'] = Dic()
    _sm = dict(zip(_SC.k, _SC.s)); _pb = set(_pblk.index)
    _lc = {}
    for f in sorted(CR, reverse=True):
        for r in CR[f]: _lc.setdefault(str(r[0]), r[1])   # número do processo do próprio caso (foto mais recente primeiro)
    for r in L.itertuples(): _lc.setdefault(str(r.lid), r.cnj)
    _pc = dict(c.execute(f"SELECT CAST(pasta AS VARCHAR), any_value(chave_processo) FROM '{_PRC}' WHERE pasta IS NOT NULL GROUP BY 1").fetchall())
    for r in LX: _lc.setdefault(str(r[0]), _pc.get(str(r[0]).split('-')[0]))
    for lid, k in _lc.items():
        s_ = _sm.get(k)
        b_ = (0 if s_ is None else 4 if s_ == 'SEM INFORMAÇÃO' else 1) + (2 if k in _pb else 0)
        SF[lid] = [DC['setv'](s_ if s_ is not None else 'Fora da planilha'), b_]
meta['tot'] = {k: v for k, v in TOT.items() if k != 'blq'}
ERRR = [[e[0], DC['egrp'](e[1]), DC['erro'](e[2]), e[3], e[4]] for e in ERR]
if EXT:   # versão externa: sem número de processo, pasta ou dados de caso que identifiquem
    ids = {}
    def cid(x):   # mantém o sufixo da 2ª liminar da pasta (-2, -3...) para as contas por pasta continuarem certas
        p_, _, n_ = str(x).partition('-'); return ids.setdefault(('p', p_), str(len(ids) + 1)) + ('-' + n_ if n_ else '')
    pk = {}; kid = lambda x: pk.setdefault(x, len(pk) + 1) if x else None
    for r in LR + LX: r[0] = cid(r[0])
    for f in CR:
        for r in CR[f]:
            r[0] = cid(r[0]); r[1] = kid(r[1]); r[7] = ''; r[13] = 0; r[33:41] = [None] * 8
            r[50:52] = [None if z is None else (max(1, round(z, -3)) if z > 0 else z) for z in r[50:52]]   # risco da pasta arredondado a milhar (não vira impressão digital)
            # datas ficam exatas (13/12): cortar para o mês mudava as contas de prazo (data fatal) em relação à versão interna;
            # sem número de processo, pasta ou texto livre, a data sozinha não identifica o caso
    SF = {cid(k): v for k, v in SF.items()}   # 15/12 (auditoria): filtros de setor/fontes com o mesmo id anônimo dos casos
    meta.pop('bases', None)
    for k in ('pend', 'setor', 'caminho', 'pcom', 'pmot', 'obj'):   # textos livres (podem ter nome de pessoa e diagnóstico): fora
        if k != 'obj': DC[k].v = [''] * len(DC[k].v)
D = {'meta': meta, 'dic': {k: v.v for k, v in DC.items()}, 'ERR': ERRR, 'EXT': EXT,
     'L': LR, 'LX': LX, 'C': CR, 'CLASSES': CL.groupby('cl').evento.apply(list).to_dict() if not EXT else {}, 'NP': NP.to_dict('records'), 'EST': EST, 'ENT': ENT.to_dict('records'),
     'PAS': PAS, 'VV': VV, 'VVP': VVP, 'RET': RET, 'PLG': PLG, 'PLL': PLL, 'TOT': TOT, 'SET': SET, 'SF': SF}
# ---------- 15/12 (Atila): situação por processo, para consulta e para outra IA cruzar com uma lista de processos ----------
# Só na versão interna. Grava um pickle (DUMP_PROC) com uma linha por número de processo: liminares desde o corte, desfecho e etapa da
# última liminar (foto mais recente), dinheiro desde o corte (mesmas regras do painel) e presença no ProJuris, PBL e planilha.
if not EXT and os.environ.get('DUMP_PROC'):
    _k = lambda s_: s_.astype(str).str.replace(r'\D', '', regex=True)
    _L = L.assign(k=_k(L.cnj.fillna(''))); _L = _L[_L.k != '']
    _lim = _L.sort_values('dt').groupby('k').agg(n_lim=('lid', 'size'), dec_1a=('dt', 'min'), dec_ult=('dt', 'max'), lid_ult=('lid', 'last'))
    _HH = _H.assign(k=_k(_H.cnj))
    _hu = _HH.sort_values('dec1').drop_duplicates('k', keep='last').set_index('k')[['lid', 'j_desf', 'etapa', 'falta', 'p_status', 'p_com', 'p_grupo', 'l_sit', 'l_aba', 'l_setor', 'dec1', 'j_integral', 'j_parcial', 'j_outro', 'dint', 'p_prazo', 'pfim', 'cump1', 'd_cump', 'foto']]   # 17/12: prazos da liminar mais recente
    _hab = _HH.groupby('k').j_desf.agg(lambda x: int((x == 'Nenhum registro').sum())).rename('lim_sem_desfecho')
    _p2k = dict(c.execute(f"SELECT CAST(pasta AS VARCHAR), any_value(chave_processo) FROM '{_PRC}' WHERE pasta IS NOT NULL GROUP BY 1").fetchall())
    _g = c.execute(f"""SELECT CAST(pasta AS VARCHAR) pasta, sum(v) blq, sum(CASE WHEN dinc >= DATE '2026-01-01' THEN v END) blq26, count(*) nblq, min(dinc) blq_1o, max(dinc) blq_ult
        FROM gbt WHERE cond = 0 AND dinc >= DATE '{CORTE}' AND dinc <= DATE '{_BG}' GROUP BY 1""").df()
    _gc = c.execute(f"SELECT CAST(pasta AS VARCHAR) pasta, sum(v) cond FROM gbt WHERE cond = 1 AND dinc >= DATE '{CORTE}' AND dinc <= DATE '{_BG}' GROUP BY 1").df()
    _G = _g.merge(_gc, on='pasta', how='outer'); _G['k'] = _G.pasta.map(_p2k); _G = _G[_G.k.notna()].groupby('k').agg(blq=('blq', 'sum'), blq26=('blq26', 'sum'), nblq=('nblq', 'sum'), blq_1o=('blq_1o', 'min'), blq_ult=('blq_ult', 'max'), cond=('cond', 'sum'))
    _lq = _LQ0[_LQ0.cond == 0].assign(k=lambda x: x.pasta.map(_p2k)); _lq = _lq[_lq.k.notna()]
    _LQK = pd.DataFrame({'desp': _lq[_lq.g == 'p'].groupby('k').vr.sum(), 'lib_desbloq': _lq[_lq.g == 'd'].groupby('k').vr.sum(), 'lib_resgate': _lq[_lq.g == 'r'].groupby('k').vr.sum()})
    if _MF:
        _mv = _MV[(_MV.kp != '') & (_MV.kk != 'x')].assign(cnj=lambda d: d.kp)   # 17/12: processo principal pelo número do documento (kp)
        _MVK = pd.DataFrame({'dep_jud': _mv[_mv.kk.isin(['j', 't'])].groupby('cnj').v.sum(), 'desbloq': _mv[_mv.kk == 'd'].groupby('cnj').v.sum(),
                             'resgat': _mv[_mv.kk.isin(['rv', 'rp'])].groupby('cnj').v.sum(), 'blq_banco': _mv[_mv.k == 'B'].groupby('cnj').v.sum().sub(_mv[_mv.kk == 'e'].groupby('cnj').v.sum(), fill_value=0)})   # líquido: sem o bloqueio em excesso desfeito em até 5 dias úteis (e)
    else: _MVK = pd.DataFrame()
    _pj = c.execute(f"""SELECT chave_processo k, string_agg(DISTINCT CAST(pasta AS VARCHAR), ', ') pastas, any_value(natureza) natureza, bool_or(status NOT ILIKE 'Encerr%') ativa,
        any_value(tipo_de_demanda_n3) tema, any_value(motivo_n2) motivo, any_value(causa_de_pedir_n1) causa, any_value(uf_foro) uf, any_value({OPERACAO_SQL.format(p='')}) operacao,
        bool_or(tem_aplicacao_de_multa = 'Sim' OR coalesce(valor_da_multa, 0) > 0) multa, max(coalesce(valor_da_multa, 0)) v_multa, any_value(periodicidade_da_multa) per_multa
        FROM '{_PRC}' WHERE chave_processo IS NOT NULL GROUP BY 1""").df().set_index('k')
    _pb = c.execute("SELECT k, l pbl_lim, b pbl_blq, ab pbl_aberto FROM pblx").df().drop_duplicates('k').set_index('k')
    _pla = _SC.set_index('k')[['s', 'aba']].rename(columns={'s': 'pla_setor', 'aba': 'pla_aba'}) if PLV7 else pd.DataFrame()
    _dl = set(c.execute("SELECT chave_processo FROM delib").df().iloc[:, 0])
    _PP = pd.concat([_pj, _lim, _hu.add_prefix('h_'), _hab, _G, _LQK, _MVK, _pb, _pla], axis=1)
    _PP.index.name = 'k'; _PP['delib'] = _PP.index.isin(_dl)
    _pbn = c.execute("SELECT n, k FROM pbln").df() if _abas else pd.DataFrame(columns=['n', 'k'])
    _pbk = set(c.execute(f"SELECT DISTINCT chave_processo FROM '{F['pbl/processos']}' WHERE chave_processo IS NOT NULL").df().iloc[:, 0])
    pd.to_pickle({'PP': _PP, 'corte': CORTE, 'bases': meta['bases'], 'pbl_dentro': dict(zip(_pbn.n, _pbn.k)), 'pbl_proc': _pbk}, os.environ['DUMP_PROC'])
js = json.dumps(D, ensure_ascii=False, separators=(',', ':'), default=lambda o: None if pd.isna(o) else (o.item() if hasattr(o, 'item') else str(o)))
# nomes de área por extenso (regra: sem abreviações; siglas de área em caixa alta)
for x, y in [('Não assist. (Cafex/Fat./Cad.)', 'Não assistencial (CAFEX, Faturamento, Cadastro)'), ('GNMed', 'GNMED'), ('Rede/atendimento', 'Rede e atendimento')]:
    js = js.replace(x, y)
open(saida + '.parcial', 'w', encoding='utf-8').write(js); os.replace(saida + '.parcial', saida)
print(json.dumps({'erros_projuris': len(ERR), 'liminares_desde_2024': len(LR), 'casos_2026_por_foto': {f: len(v) for f, v in CR.items()}, 'mb': round(len(js) / 1e6, 1), **meta}, ensure_ascii=False))
