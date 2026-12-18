# Passo 2b: caminho de cada liminar pelas áreas -> pbl_L.pkl (lógica igual à do deck de SLA, t2/t3/t5)
# uso: python3 e2b_pbl_caminhos.py PASTA_TRABALHO
import pandas as pd, numpy as np, sys, os, re, time
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comum import data_pbl, grava_json
W = sys.argv[1]; t0 = time.time()
X = pd.read_pickle(os.path.join(W, 'pbl_tabelas.pkl')); T = X['T']; src_info = X['info']
# ---- t2: passagens entre áreas
from areas import grp, ASSIST, NASSIST, JUR
t = T['transacoes'].copy()
t['dt'] = data_pbl(t.DataEnvio)
n_texto = int(pd.to_numeric(t.DataEnvio, errors='coerce').isna().sum())  # datas vazias ou em texto (texto é lido como mês/dia/ano)
t = t[t.dt.notna() & (t.dt >= '2025-07-01')]
t['IdLiminar'] = t.IdLiminar.replace('NULL', np.nan)
t['kind'] = np.where(t.IdLiminar.notna(), 'L', 'B')
t['rid'] = t.kind + np.where(t.kind == 'L', t.IdLiminar.fillna(''), t.IdBloqueio.fillna(''))
t['g_dest'] = t.PerfilDestino.map(grp); t['g_orig'] = t.PerfilOrigem.map(grp)
t = t.sort_values(['rid', 'dt', 'ID'])
t['dev'] = t.Devolvido.eq('Sim')
# ---- t3: um registro por liminar/bloqueio
def cat(s):
    s = str(s).upper()
    for pat, nome in [('TEA|TERAPIA|NEURODES','TEA/terapias'),('HOME','Home care'),('ONCO','Medicamento onco'),('MEDICAMENTO','Medicamento'),('CIRURGIA|INTERNA|OPME|MATERIA','Cirurgia/internação/OPME'),
                      ('EXAME|CONSULTA|DIAGN|PROCED','Exame/consulta'),('REATIVA|MANUTEN|CONTRAT|ALTERA','Reativação/manutenção plano'),('INEXIG|COBRAN|DÉBITO|DEBITO|BOLETO','Cobrança/inexigibilidade'),
                      ('REAJUSTE','Reajuste'),('EXIBI|ARQUIV|DOCUMENT','Exibição de documentos'),('ASTREINT|CONDENA|INDENIZ','Astreintes/condenação')]:
        if re.search(pat, s): return nome
    return 'Outros/a informar'
recs = []
for name, kind in [('liminares', 'L'), ('bloqueios', 'B')]:
    r = T[name]; r = r[r.ID.str.isnumeric().fillna(False)].copy()
    r['rid'] = kind + r.ID; r['kind'] = kind
    keep = ['rid','kind','IdProcesso','Classificacao','TipoSolicitacao','TipoMarcacao','StatusOperacional','AtualmenteCom']
    if kind == 'L': keep += ['PrazoCumprimentoHoras','MotivoLiminarEncerrada']
    recs.append(r[keep])
R = pd.concat(recs)
R['class_pbl'] = R.Classificacao.str.upper().str.strip().map({'ASSISTENCIAL':'Assistencial','NÃO ASSISTENCIAL':'Não assistencial'}).fillna('A informar')
R['cat'] = R.TipoSolicitacao.map(cat)
R['origem'] = np.where(R.TipoMarcacao.str.contains('Backlog', na=False), 'Backlog', 'Novo caso')
R['fechado'] = R.StatusOperacional.isin(['Finalizado', 'Arquivado'])
# resumo por liminar (vetorizado; mesmo resultado do groupby original)
tl = t[t.kind == 'L'].reset_index(drop=True)
novo = (tl.rid != tl.rid.shift()) | (tl.g_dest != tl.g_dest.shift())
seq = tl[novo].groupby('rid', sort=False).g_dest.agg(' > '.join)
g = tl.groupby('rid')
hasA = tl.g_dest.isin(ASSIST).groupby(tl.rid).any(); hasN = tl.g_dest.isin(NASSIST).groupby(tl.rid).any()
tipo = pd.Series(np.select([hasA & hasN, hasA, hasN], ['Misto', 'Assistencial', 'Não assistencial'], 'Só jurídico'), index=hasA.index)
S = pd.DataFrame({'seq': seq, 'tipo_real': tipo, 't0': g.dt.min(),
    'first_area': tl[~tl.g_dest.isin(JUR)].groupby('rid').dt.min(),
    'last_back': tl[(~tl.g_orig.isin(JUR)) & tl.g_dest.isin(JUR)].groupby('rid').dt.max(),
    'last_dt': g.dt.max(), 'last_dest': g.g_dest.last()})
L = R[R.kind == 'L'].merge(S, left_on='rid', right_index=True, how='left')
L = L[L.seq.notna()].copy()
# ---- t5
L['back'] = L.last_back.notna() & (L.last_back > L.first_area) & L.last_dest.isin(JUR)
P = T['processos'][['ID', 'NumeroProcessoPrincipal']].copy(); P['cnj'] = P.NumeroProcessoPrincipal.str.replace(r'\D', '', regex=True)
L = L.merge(P[['ID', 'cnj']], left_on='IdProcesso', right_on='ID', how='left')
L.to_pickle(os.path.join(W, 'pbl_L.pkl'))
info = {**src_info, 'liminares': len(T['liminares']), 'passagens': len(T['transacoes']), 'processos': len(T['processos']),
        'liminares_com_passagem': len(L), 'ultima_passagem': str(t.dt.max())[:16], 'datas_vazias_ou_em_texto': n_texto}
grava_json(info, os.path.join(W, 'info_pbl.json')); print(info, round(time.time() - t0), 's')
