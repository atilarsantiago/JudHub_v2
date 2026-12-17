"""Lista única de processos x bases (cópia adaptada de processos_por_base/montar.py da consolidação; veja ORIGEM.md).
Uso: python -B processos_por_base.py PRONTAS PULSO|- H.pkl GERENCIAL_DADOS.py PASTA_SAIDA  ->  PASTA_SAIDA/X.pkl e meta.pkl
Mudanças de encaixe (marcadas "FarolJud"): caminhos pela linha de comando, memória do DuckDB, data do Pulso pelo nome da
exportação mais nova (base-obrigacoes-*.csv) e, sem exportação do Pulso, a lista sai sem ele. Nenhuma regra mudou."""
# Lista única de processos x bases (15/12): ProJuris, PBL, planilha da Judicialização (V7), Pulso e deliberação da alta gestão
import sys, glob, os, re, pickle, unicodedata  # FarolJud: sem o caminho de bibliotecas do contêiner
import duckdb, pandas as pd, numpy as np
# FarolJud: caminhos vêm da linha de comando: PRONTAS PULSO(ou -) H.pkl GERENCIAL_DADOS.py PASTA_SAIDA
P, PU, HP, GD, OUT = sys.argv[1:6]; PU = None if PU == '-' else PU.rstrip('/\\') + '/'
ult = lambda s, t: sorted(glob.glob(f'{P}/{s}/{t}/????-??-??.parquet'))[-1]
c = duckdb.connect(); c.execute("SET memory_limit='1200MB'")  # FarolJud: memória do notebook (era 6GB)
c.execute("SET threads=1"); c.execute("SET preserve_insertion_order=true")  # FarolJud: 1 núcleo, como o motor (any_value estável)
if os.environ.get('JUDHUB_MOTOR_TMP'): c.execute(f"SET temp_directory='{os.environ['JUDHUB_MOTOR_TMP']}'")
dig = lambda x: f"nullif(regexp_replace(coalesce(CAST({x} AS VARCHAR), ''), '[^0-9]', '', 'g'), '')"
DATAS = {}
# ProJuris
f = ult('projuris', 'processos'); DATAS['ProJuris'] = f[-18:-8]
pj = c.execute(f"""SELECT {dig('chave_processo')} k, count(*) npast, string_agg(DISTINCT CAST(pasta AS VARCHAR), ', ' ORDER BY CAST(pasta AS VARCHAR)) pastas,
   string_agg(DISTINCT natureza, ' / ' ORDER BY natureza) nat, max(CASE WHEN status ILIKE 'Encerr%' THEN 0 ELSE 1 END) ativo,
   string_agg(DISTINCT status, ' / ' ORDER BY status) st
   FROM '{f}' GROUP BY 1""").df()
pj = pj[pj.k.notna()].set_index('k')
mp = c.execute(f"SELECT CAST(pasta AS VARCHAR) pasta, any_value({dig('chave_processo')}) k FROM '{f}' GROUP BY 1").df().dropna().set_index('pasta').k
DESC = {'ProJuris': int(c.execute(f"SELECT count(*) FROM '{f}' WHERE {dig('chave_processo')} IS NULL").fetchone()[0])}
def pasta_k(p):
    # pasta atual do ProJuris: primeiro grupo de dígitos ("123456", "123456 Reg 02"); "R2-..." é o número antigo da NDI, não a pasta atual
    t = str(p or '').strip()
    if not t or re.match(r'(?i)^R\d\s*-', t): return None
    m_ = re.match(r'\D*(\d+)', t)
    return mp.get(m_.group(1)) if m_ else None
H = pickle.load(open(HP, 'rb'))['_H']  # FarolJud: _H da rodada do motor (era /tmp/wr/cube_src.pkl)
H['sd'] = H.j_desf.astype(str).str.strip().isin(['Nenhum registro', 'Nenhum', '']) | H.j_desf.isna()
H['k'] = H.cnj.astype(str).str.replace(r'\D', '', regex=True)
hk = H.groupby('k').agg(nl=('sd', 'size'), nsd=('sd', 'sum'))
# PBL
fp, fl, fb = ult('pbl', 'processos'), ult('pbl', 'liminares'), ult('pbl', 'bloqueios'); DATAS['PBL'] = fp[-18:-8]
pbl = c.execute(f"""SELECT {dig('p.chave_processo')} k0, any_value(CAST(p.pastaprojuris AS VARCHAR)) pasta, count(DISTINCT p.id) np,
   count(DISTINCT CASE WHEN x.t='L' THEN x.id END) nl, count(DISTINCT CASE WHEN x.t='B' THEN x.id END) nb,
   max(CASE WHEN x.ab THEN 1 ELSE 0 END) ab
  FROM '{fp}' p LEFT JOIN (SELECT CAST(idprocesso AS VARCHAR) idp, id, 'L' t, coalesce(statusoperacional,'') NOT IN ('Finalizado','Arquivado') ab FROM '{fl}' WHERE regexp_matches(id, '^[0-9]+$')
     UNION ALL SELECT CAST(idprocesso AS VARCHAR), id, 'B', coalesce(statusoperacional,'') NOT IN ('Finalizado','Arquivado') FROM '{fb}' WHERE regexp_matches(id, '^[0-9]+$')) x
  ON CAST(p.id AS VARCHAR) = x.idp GROUP BY 1""").df()
# número da PBL fora do ProJuris, mas a pasta do ProJuris informada na PBL existe lá: vale o número do ProJuris
pbl['pk'] = pbl.pasta.map(lambda p: pasta_k(p) if p else None)
pbl0 = pbl
# números de liminar e de bloqueio guardados dentro de um processo da PBL (cumprimento, incidente etc.), diferentes do número do processo
PBLN = c.execute(f"""SELECT n, any_value(k) kp FROM (
   SELECT {dig('l.numeroliminar')} n, {dig('p.chave_processo')} k FROM '{fl}' l JOIN '{fp}' p ON CAST(p.id AS VARCHAR) = CAST(l.idprocesso AS VARCHAR)
   UNION ALL SELECT {dig('b.numerobloqueio')}, {dig('p.chave_processo')} FROM '{fb}' b JOIN '{fp}' p ON CAST(p.id AS VARCHAR) = CAST(b.idprocesso AS VARCHAR))
   WHERE length(n) = 20 AND n <> coalesce(k, '') GROUP BY 1""").df().set_index('n').kp
# Planilha V7 (abas de esteira) com a regra de setor do painel
SETN = {}
exec(re.search(r"SETN = \{.*?\n        'PARECER.*?\}\n", open(GD, encoding='utf-8').read(), re.S).group(0))
def setn(v):
    v = '' if v is None or (isinstance(v, float) and v != v) else v
    v = re.sub(r'\s+', ' ', unicodedata.normalize('NFKD', str(v)).encode('ascii', 'ignore').decode().upper().strip())
    return SETN.get(v, v)
EST = sorted(os.path.basename(d) for d in glob.glob(f'{P}/planilha_judicializacao/esteira_*'))
sp = []
for t in EST:
    f_ = ult('planilha_judicializacao', t); DATAS['Planilha'] = f_[-18:-8]
    cols = [r[0] for r in c.execute(f"DESCRIBE SELECT * FROM '{f_}'").fetchall()]
    di = 'data_do_input' if 'data_do_input' in cols else 'NULL'
    sp.append(f"""SELECT '{t[8:].upper()}' aba, file_row_number o, CASE WHEN length({dig('numero_do_processo_liminar')}) = 20 THEN {dig('numero_do_processo_liminar')} ELSE {dig('processo_principal')} END k,
      {dig('processo_principal')} kp, CAST(setor_area_responsavel AS VARCHAR) setor, TRY_CAST({di} AS DATE) dinp FROM read_parquet('{f_}', file_row_number=true)""")
SR = c.execute(' UNION ALL '.join(sp)).df(); DESC['Planilha'] = int(SR.k.isna().sum()); SR = SR[SR.k.notna()].copy()
# número da liminar que não está em nenhuma outra base, com o processo principal (20 dígitos) em alguma delas: vale o principal
OUTRAS = set(pj.index) | set(pbl.index)
SR['s'] = SR.setor.map(setn); SR['ord'] = range(len(SR)); SR = SR.sort_values(['k', 'dinp', 'ord'], na_position='first')
pla = SR.groupby('k').agg(s=('s', 'last'), conc=('s', lambda x: (x == 'CONCLUÍDO').any()), aba=('aba', lambda x: ', '.join(sorted(set(x)))), nlin=('s', 'size'))
pla.loc[pla.conc, 's'] = 'CONCLUÍDO'
ac = c.execute(f"SELECT {dig('chave_processo')} k, count(*) n FROM '{ult('planilha_judicializacao', 'acervo')}' GROUP BY 1").df().dropna(subset=['k']).set_index('k')
kb = c.execute(f"SELECT {dig('chave_processo')} k, any_value(fila_kanban) fila FROM '{ult('planilha_judicializacao', 'kanban')}' GROUP BY 1").df().dropna(subset=['k']).set_index('k')
# Pulso (FarolJud: exportações na pasta da fonte; sem elas, a lista sai sem o Pulso)
if PU:
    PO = [x for x in sorted(glob.glob(f'{PU}base-obrigacoes-????-??-??-????.csv')) if re.fullmatch(r'base-obrigacoes-\d{4}-\d{2}-\d{2}-\d{4}\.csv', os.path.basename(x))][-1].replace('\\', '/')
    pa = c.execute(f"""SELECT "Código" cod, "Etapa atual" etapa, CAST("Pasta ProJuris" AS VARCHAR) pasta, {dig('"Nº CNJ do processo"')} k
       FROM read_csv('{PU}casos-abertos-completo.csv', delim=';', header=true, all_varchar=true, quote='"', escape='"', max_line_size=10000000)""").df()
    DATAS['Pulso'] = PO[-19:-9]  # FarolJud: data no nome da exportação mais nova (era fixa)
    pa['pk'] = pa.pasta.map(pasta_k)
    pa['k0'] = pa.k
    pe = c.execute(f"""SELECT "Código do caso" cod, any_value({dig('"Nº do processo"')}) k, any_value("Etapa do caso") etapa
       FROM read_csv('{PO}', delim=';', header=true, all_varchar=true, quote='"', escape='"', max_line_size=10000000) GROUP BY 1""").df()
    pe = pe[~pe.cod.isin(set(pa.cod))]
    # (o número do Pulso e o da PBL são acertados pela pasta mais abaixo, depois de ler todas as bases)
    pe['k0'] = pe.k
else:
    pa = pd.DataFrame(columns=['cod', 'etapa', 'pasta', 'k', 'pk', 'k0'], dtype=object)
    pe = pd.DataFrame(columns=['cod', 'k', 'etapa', 'k0'], dtype=object)
# Deliberação da alta gestão
fd = sorted(glob.glob(f'{P}/deliberacao/aba_liminares_a_partir_01062026/*.parquet'))[-1]; fdb = sorted(glob.glob(f'{P}/deliberacao/aba_bloqueios_a_partir_de_01062026/*.parquet'))[-1]
DATAS['Deliberação'] = fd[-18:-8]
de0 = c.execute(f"""SELECT {dig('chave_processo')} k, 'liminares' a FROM '{fd}' UNION ALL SELECT {dig('chave_processo')}, 'bloqueios' FROM '{fdb}'""").df()
DESC['Deliberação'] = int(de0.k.isna().sum()); de0 = de0.dropna()
de0['k'] = de0.k.map(lambda k: [k[i:i + 20] for i in range(0, len(k), 20)] if len(k) % 20 == 0 and len(k) > 20 else [k]); de0 = de0.explode('k')
de = de0.groupby('k').agg(aba=('a', lambda x: ', '.join(sorted(set(x)))))
# acertos pela pasta do ProJuris: número que não aparece em nenhuma outra base, mas a pasta do ProJuris informada existe lá com outro número
RAW = {'pj': set(pj.index), 'pbl': set(pbl0.k0.dropna()) | set(PBLN.index), 'pla': set(SR.k) | set(SR.kp.dropna()) | set(kb.index) | set(ac.index), 'pul': set(pa.k0.dropna()) | set(pe.k0.dropna()), 'del': set(de.index)}
outras = lambda b: set().union(*[v for k_, v in RAW.items() if k_ != b])
OP = outras('pbl'); m_ = pbl0.pk.notna() & (pbl0.k0.isna() | ~pbl0.k0.isin(OP)); NPBL_PASTA = int((m_ & pbl0.k0.notna() & (pbl0.pk != pbl0.k0)).sum())
pbl0['k'] = np.where(m_, pbl0.pk, pbl0.k0)
pbl = pbl0[pbl0.k.notna()].groupby('k').agg(np=('np', 'sum'), nl=('nl', 'sum'), nb=('nb', 'sum'), ab=('ab', 'max'))
OU = outras('pul'); m_ = pa.pk.notna() & (pa.k0.isna() | ~pa.k0.isin(OU)); NPU_PASTA = int((m_ & pa.k0.notna() & (pa.pk != pa.k0)).sum())
pa['k'] = np.where(m_, pa.pk, pa.k0)
pu = pd.concat([pa.assign(ab=1)[['k', 'etapa', 'ab']], pe.assign(ab=0)[['k', 'etapa', 'ab']]])
npu_sem = int(pu.k.isna().sum()); pu = pu.dropna(subset=['k'])
puk = pu.groupby('k').agg(ncas=('ab', 'size'), ab=('ab', 'max'), etapa=('etapa', lambda x: ', '.join(sorted(set(x.dropna())))))
OUTRAS = set(pj.index) | set(pbl.index) | set(PBLN.index) | set(pu.k) | set(de.index) | set(kb.index) | set(ac.index)
mlim = SR.k.notna() & ~SR.k.isin(OUTRAS) & SR.kp.notna() & (SR.kp.str.len() == 20) & SR.kp.isin(OUTRAS) & (SR.kp != SR.k)
tro = SR[mlim].drop_duplicates('k').set_index('k').kp   # vale por número: todas as linhas desse número da liminar
NPLA_PRINC = int(len(tro)); SR['k'] = SR.k.map(lambda k: tro.get(k, k))
SR = SR.sort_values(['k', 'dinp', 'ord'], na_position='first')
pla = SR.groupby('k').agg(s=('s', 'last'), conc=('s', lambda x: (x == 'CONCLUÍDO').any()), aba=('aba', lambda x: ', '.join(sorted(set(x)))), nlin=('s', 'size'))
pla.loc[pla.conc, 's'] = 'CONCLUÍDO'
# universo
K = pd.Index(sorted(set(pj.index) | set(pbl.index) | set(pla.index) | set(puk.index) | set(de.index) | set(kb.index) | set(ac.index)))
X = pd.DataFrame(index=K)
X['pj'] = K.isin(pj.index); X['pbl_proc'] = K.isin(pbl.index); X['pbl_num'] = ~X.pbl_proc & K.isin(PBLN.index); X['pbl'] = X.pbl_proc | X.pbl_num; X['kan'] = K.isin(kb.index); X['ace'] = K.isin(ac.index); X['pla'] = K.isin(pla.index); X['pul'] = K.isin(puk.index); X['del'] = K.isin(de.index)
B = [('pj', 'ProJuris'), ('pbl', 'PBL'), ('pla', 'Planilha'), ('kan', 'Kanban'), ('ace', 'Acervo'), ('pul', 'Pulso'), ('del', 'Deliberação')]
X['pbl_princ'] = np.where(X.pbl_num, PBLN.reindex(K).values, None)
X['nb'] = X[[b for b, _ in B]].sum(axis=1)
X['comb'] = X.apply(lambda r: ' + '.join(n for b, n in B if r[b]), axis=1)
X['cnj20'] = X.index.str.len() == 20
X['nat'] = pj.nat.reindex(K).values; X['pastas'] = pj.pastas.reindex(K).values; X['pj_st'] = pj.st.reindex(K).values
X['pj_ativo'] = pj.ativo.reindex(K).values
X['lim'] = hk.nl.reindex(K).fillna(0).astype(int).values; X['lim_sd'] = hk.nsd.reindex(K).fillna(0).astype(int).values
X['pbl_l'] = pbl.nl.reindex(K).values; X['pbl_b'] = pbl.nb.reindex(K).values; X['pbl_ab'] = pbl.ab.reindex(K).values
X['pla_aba'] = pla.aba.reindex(K).values; X['pla_set'] = pla.s.reindex(K).values; X['pla_conc'] = pla.conc.reindex(K).values
X['kanban'] = kb.fila.reindex(K).values
X['pul_ab'] = puk.ab.reindex(K).values; X['pul_et'] = puk.etapa.reindex(K).values; X['pul_n'] = puk.ncas.reindex(K).values
X['del_aba'] = de.aba.reindex(K).values
pp = c.execute(f"SELECT {dig('chave_processo')} k0, CAST(pastaprojuris AS VARCHAR) pasta FROM '{fp}'").df()
pp['pk'] = pp.pasta.map(lambda p: pasta_k(p) if p else None); pp['k'] = pp.k0.map(dict(zip(pbl0.k0, pbl0.k)))
po = pd.concat([pp[['k', 'pk']], pa[['k', 'pk']]]).dropna(); po = po[po.k != po.pk]
po = pd.concat([po, po.rename(columns={'k': 'pk', 'pk': 'k'})])   # marca os dois lados: o número da PBL/Pulso e o número do ProJuris da pasta
po = po[po.k.isin(set(K))].groupby('k').pk.agg(lambda x: ', '.join(sorted(set(x))))
X['pasta_outro'] = po.reindex(K).values
# números que são documento (CPF, CNPJ, carteirinha, código do associado) em alguma base: não mostrar
DOC = set()
for q in [f"SELECT {dig(x)} FROM '{ult('projuris', 'processos')}'" for x in ['documento_autor', 'documento_adverso_principal', 'documento_principal_adverso', 'codigo_do_associado', 'documento_reu']] + \
         [f"SELECT {dig(x)} FROM '{fp}'" for x in ['cpf_cnpjparteadversa', 'codigocarteirinha']] + \
         [f"SELECT {dig(x)} FROM '{fd}'" for x in ['cpf', 'codigo_da_carteirinha']] + \
         ([] if not PU else [f"SELECT {dig(x)} FROM read_csv('{PU}casos-abertos-completo.csv', delim=';', header=true, all_varchar=true, quote='\"', escape='\"', max_line_size=10000000)" for x in ['"Pessoa — documento (CPF/CNPJ)"', '"Pessoa — identificador (carteirinha)"', '"PBL · Documento do beneficiário"']]):
    DOC |= set(r[0] for r in c.execute(q).fetchall() if r[0])
for t in EST:
    f_ = ult('planilha_judicializacao', t)
    if 'carteirinha' in [r[0] for r in c.execute(f"DESCRIBE SELECT * FROM '{f_}'").fetchall()]:
        DOC |= set(r[0] for r in c.execute(f"SELECT {dig('carteirinha')} FROM '{f_}'").fetchall() if r[0])
X['doc'] = (K.str.len() != 20) & K.isin(DOC)
NDOC = int(X.doc.sum())
X.index.name = 'k'; X = X.reset_index()
X.to_pickle(os.path.join(OUT, 'X.pkl')); pickle.dump(dict(DATAS=DATAS, npu_sem=npu_sem, nsr=len(SR), DESC=DESC, NPBL_PASTA=NPBL_PASTA, NPU_PASTA=NPU_PASTA, NPLA_PRINC=NPLA_PRINC, NDOC=NDOC, NPBLN=int(X.pbl_num.sum()), NPO=int(X.pasta_outro.notna().sum())), open(os.path.join(OUT, 'meta.pkl'), 'wb'))
