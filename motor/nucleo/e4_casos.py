# Passo 4: cruza ProJuris + PBL + planilha -> casos.pkl (uma linha por LIMINAR com 1ª decisão no ano; 12/12: pasta pode ter mais de uma, coluna lid)
# uso: python3 e4_casos.py PASTA_TRABALHO DATA_REF(AAAA-MM-DD) DATA_PROJURIS(AAAA-MM-DD)
# Regras (combinadas com o Atila em 11/12/2026):
#  - início = último deferimento antes do 1º cumprimento; backlog x ongoing pelo cadastro do 1º deferimento (corte 01/06/2026)
#  - etapa, desfecho e "o que falta" iguais ao slide "Como os casos terminam"
import pandas as pd, numpy as np, sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comum import bd, grava_json
from regras import classe_evento, CURSO, GAP_NOVA, DEFS   # 12/12: mesmas regras do painel gerencial
W, REFD, PJD = sys.argv[1:4]; REF = pd.Timestamp(REFD)
REF_PBL = pd.Timestamp(sys.argv[4]) if len(sys.argv) > 4 else REF   # JudHub: dia da última passagem da PBL; o "parado com a área" não corre depois do que a PBL conta
a = pd.read_pickle(os.path.join(W, 'andam.pkl')); r = pd.read_pickle(os.path.join(W, 'req.pkl'))
# 12/12: ordem fixa das linhas, para o desempate (mesma data) não depender da ordem do arquivo de origem
a = a.sort_values([c for c in ['pasta','data','data_cad','evento','cnj','serial','realizado'] if c in a.columns], kind='stable', na_position='last').reset_index(drop=True)
r = r.sort_values(list(r.columns), kind='stable', na_position='last').reset_index(drop=True)
a = a[a.data.notna()]
# 12/12 (auditoria): evento que cumpre ou encerra (regras.classe_evento) só vale se realizado <> 'Não' e com data até a data da base
# (ex.: 'Diligência - Certificar Arquivamento' com realizado 'Não' é tarefa agendada, não arquivamento). Deferimentos e demais eventos ficam como estão.
CL = pd.Series({e: classe_evento(e) for e in a.evento.unique()})
ok_ev = a.realizado.fillna('').str.strip().ne('Não') & (a.data <= REF) if 'realizado' in a.columns else (a.data <= REF)
a = a[a.evento.map(CL).isna() | ok_ev]
# 12/12: DEFS vem de regras.py (inclui o evento antigo da NDI "DESATIVADO - PC1 - ... Concessão de Tutela Antecipada")
# ---------- p1b: linha do tempo no ProJuris
# 12/12 (regra aprovada pelo Atila, regras.sql_episodios): uma pasta pode ter mais de uma LIMINAR. Nova decisão de deferimento abre liminar nova
# só se vier mais de 30 dias corridos depois da decisão anterior E não for "no Curso do Processo (Sentença/Recurso)". Deferimento com
# realizado 'Não' conta. Caso do painel = liminar (lid) com 1ª decisão em 2026; tudo (desfecho, requisição, bloqueio, PBL) é lido na janela [dt, prox).
A0 = a[a.evento.isin(DEFS) & (a.data <= REF)]
dd = A0.groupby(['pasta', 'data']).agg(cad=('data_cad', 'min'), so_curso=('evento', lambda x: bool((x == CURSO).all()))).reset_index().sort_values(['pasta', 'data'])
dd['ant'] = dd.groupby('pasta').data.shift()
dd['nova'] = dd.ant.isna() | (((dd.data - dd.ant).dt.days > GAP_NOVA) & ~dd.so_curso)
dd['ep'] = dd.groupby('pasta').nova.cumsum().astype(int)
E = dd.groupby(['pasta', 'ep']).agg(dt=('data', 'min'), ndec=('data', 'size')).reset_index()
E = E.merge(dd[['pasta', 'data', 'cad']].rename(columns={'data': 'dt'}), on=['pasta', 'dt'])
E['prox'] = E.groupby('pasta').dt.shift(-1)
E['lid'] = np.where(E.ep == 1, E.pasta, E.pasta + '-' + E.ep.astype(str))
E = E[E.dt <= PJD]
# 13/12 (Atila escolheu "as duas, com filtro"): além das liminares com 1ª decisão em 2026, entram as liminares ANTERIORES a 2026
# que são a última da pasta (sem liminar posterior) e (a) são de 2024 ou 2025 ou (b) o processo está na planilha da Judicialização.
# Depois do cálculo do desfecho, as de 2024-2025 fora da planilha só ficam se estiverem sem desfecho (em aberto).
# 13/12 (Atila): a linha da planilha liga pelo "Processo"; se esse número não existe no ProJuris, tenta o "Processo pai" e depois o "Nº do bloqueio/liminar"
CASEK = set(a.cnj.astype(str).str.replace(r'\D', '', regex=True))
def chave_planilha(P):
    dg = lambda c: P[c].astype('string').fillna('').str.replace(r'\D', '', regex=True) if c in P.columns else pd.Series('', index=P.index, dtype='string')
    k0, k1, k2 = dg('proc'), dg('pai'), dg('nlim')
    return k0.where(k0.isin(CASEK), k1.where(k1.isin(CASEK), k2.where(k2.isin(CASEK), k0))).astype(str)
_P0 = pd.read_pickle(os.path.join(W, 'planilha.pkl')); PLK = set(chave_planilha(_P0))
_k = A0.drop_duplicates(['pasta']).set_index('pasta').cnj.astype(str).str.replace(r'\D', '', regex=True)
E['_pl'] = E.pasta.map(_k).isin(PLK)
# 15/12 (Atila): histórico completo desde o corte (padrão 01/01/2022): entram TODAS as liminares decididas desde o corte (com ou sem desfecho);
# anteriores ao corte só se forem a última da pasta e o processo estiver na planilha (e, depois do desfecho, só em aberto ou na planilha).
CORTE = os.environ.get('CORTE', '2022-01-01')
E = E[(E.dt >= CORTE) | (E.prox.isna() & E._pl)].drop(columns='_pl')
pri = A0.drop_duplicates(['pasta', 'data'])[['pasta', 'data', 'cnj', 'serial', 'evento']].rename(columns={'data': 'dt'})
D = E.merge(pri, on=['pasta', 'dt'], how='left').rename(columns={'dt': 'dt_def', 'cad': 'dt_def_cad', 'evento': 'ev_def'})
D['dt_def1'] = D.dt_def
def janela(df, datecol, base='dt_def', tol=0):
    "Liga eventos da pasta à liminar cuja janela [decisão - tol, próxima liminar) contém a data."
    x = df.merge(D[['lid', 'pasta', base, 'prox']].rename(columns={base: '_b'}), on='pasta')
    return x[(x[datecol] >= x._b - pd.Timedelta(days=tol)) & (x.prox.isna() | (x[datecol] < x.prox))].drop(columns=['_b', 'prox'])
ALL = a[a.evento.isin(DEFS)][['pasta','data','data_cad','evento']]
# 12/12 (aprovado pelo Atila): cumprimento = classe INT, PARC ou CUMP (registro antigo); tratativa sem comprovação é outro desfecho (ENC)
KC = a.evento.map(CL)
CU = janela(a[KC.isin(['INT', 'PARC', 'CUMP'])][['pasta','data']], 'data', tol=2).groupby('lid').data.min().rename('cu')
X = janela(ALL, 'data').join(CU, on='lid')
X = X[X.cu.notna() & (X.data <= X.cu)].sort_values('data', kind='stable').drop_duplicates('lid', keep='last')
D = D.merge(X[['lid','data','evento']].rename(columns={'data':'dl','evento':'evl'}), on='lid', how='left')
D['dt_def'] = D.dl.fillna(D.dt_def); D['ev_def'] = D.evl.fillna(D.ev_def); D = D.drop(columns=['dl','evl'])
def first_after(src, mask, datecol, name, extra=None, tol=2):
    s = janela(src[mask][['pasta', datecol] + (extra or [])], datecol, tol=tol).sort_values(datecol, kind='stable').drop_duplicates('lid').drop(columns='pasta')
    return s.rename(columns={datecol: name, **{e: name + '_' + e for e in (extra or [])}})
JE = a.evento.str.startswith('Judicialização - ') & ~a.evento.str.contains('DESATIVADO')
M = D.copy()
for p in [first_after(a, JE, 'data', 'ev_judic', ['evento']),
          first_after(a, KC.isin(['INT', 'CUMP']), 'data', 'ev_integral', ['evento']),   # integral inclui registro antigo de cumprimento (CUMP)
          first_after(a, KC.eq('PARC'), 'data', 'ev_parc'),
          first_after(r, r.tipo_req.str.startswith('JUDICIALIZAÇÃO - CUMPRIMENTO'), 'data_req', 'req_judic', ['hist_atual','status_req']),
          first_after(a, a.evento.str.startswith('Reiteração de Intimação'), 'data', 'reiteracao', tol=0)]:
    M = M.merge(p, on='lid', how='left')
# ---------- p2b: liga à PBL pelo CNJ e soma bloqueios
L = pd.read_pickle(os.path.join(W, 'pbl_L.pkl'))
x = M[['lid','cnj','dt_def1','prox']].rename(columns={'dt_def1':'dt_def'}).merge(L[['cnj','rid','tipo_real','class_pbl','cat','origem','t0','first_area','last_back','back','seq']], on='cnj')
x['gap'] = (x.t0 - x.dt_def).dt.days
x = x[(x.gap >= -3) & (x.prox.isna() | (x.t0 < x.prox - pd.Timedelta(days=3)))].sort_values('gap', kind='stable').drop_duplicates('lid')   # 12/12: só na janela da liminar
M = M.merge(x.drop(columns=['cnj','dt_def','prox']), on='lid', how='left')
g = pd.read_pickle(os.path.join(W, 'garant.pkl'))
g = g.rename(columns={'Pasta':'pasta','Garantia':'garantia','Tipo de Bloqueio':'tipo_bloq','Bloqueio Classificacao':'bc','Data de Inclusão/Início da Vigência':'dt_inc','Data Liberação':'dt_lib','Valor da Garantia':'valor',
                      'Data de cadastro':'dt_cad','Identificador de Garantias':'ident','Numero do Documento':'ndoc'})
for c in ['dt_cad', 'ident', 'ndoc']:
    if c not in g.columns: g[c] = np.nan
# 12/12: aceita texto (CSV do ProJuris) ou já tipado (pasta consolidada)
for c in ['dt_inc', 'dt_cad']:
    if not pd.api.types.is_datetime64_any_dtype(g[c]): g[c] = pd.to_datetime(g[c].astype('string').str.strip().str[:10], format='%d/%m/%Y', errors='coerce')
if not pd.api.types.is_numeric_dtype(g.valor): g['valor'] = pd.to_numeric(g.valor.str.replace('R$', '').str.replace('.', '').str.replace(',', '.').str.strip(), errors='coerce')
g['dt_inc'] = g.dt_inc.dt.normalize()
# 12/12 (regras.bloqueios, aprovado pelo Atila): mesma ordem de desempate do painel gerencial
g = g[g.garantia.isin(['BLOQUEIO JUDICIAL','DJO JUDICIAL','PENHORA ONLINE (SISBAJUD)'])]
g = g.sort_values(['pasta','garantia','dt_inc','valor','dt_cad','ident','ndoc','bc'], kind='stable', na_position='last').reset_index(drop=True); g['rid'] = g.index
# registro repetido (mesma pasta, tipo, data, valor e número de documento) conta uma vez: possível duplicidade sem a marca
nd = g.ndoc.astype('string').fillna('').str.strip()
# a cópia sem marca é a que conta: marcada DUPLICIDADE/ESTORNADO fica por último (sai pelo próprio filtro)
marc = g.bc.fillna('').str.contains('DUPLICIDADE') | g.bc.fillna('').str.upper().eq('ESTORNADO')
rep = g.assign(k=nd.where(nd != '', '#' + g.rid.astype(str)), m=marc.astype(int)).sort_values(['m', 'dt_cad', 'rid'], kind='stable', na_position='last').duplicated(['pasta','garantia','dt_inc','valor','k']).reindex(g.index)
bcu = g.bc.fillna('').str.upper()
ok = ~g.bc.fillna('').str.contains('DUPLICIDADE') & bcu.ne('ESTORNADO') & (g.valor > 0) & (g.valor < 5e7) & (g.dt_inc <= REF)
fora_dup = {'registros': int((rep & ok).sum()), 'valor': round(float(g.valor[rep & ok].sum()), 2)}
g['cond'] = bcu.str.startswith('CONDENA')   # bloqueio de condenação: fica à parte, não soma no bloqueio da liminar
g = g[ok & ~rep]
# depósito judicial (DJO) que repete, na mesma pasta, um bloqueio/penhora de mesmo valor (até 1%) dos 90 dias anteriores é o mesmo dinheiro:
# pareamento UM PARA UM, cada DJO anula só um bloqueio (valor mais próximo; no empate, o mais recente; depois o de menor ordem)
par = g[g.garantia == 'DJO JUDICIAL'].merge(g[g.garantia != 'DJO JUDICIAL'][['pasta','rid','valor','dt_inc']], on='pasta', suffixes=('', '_b'))
par = par[((par.valor_b - par.valor).abs() <= 0.01 * par.valor) & (par.dt_inc_b >= par.dt_inc - pd.Timedelta(days=90)) & (par.dt_inc_b <= par.dt_inc)]
par = par.assign(dv=(par.valor_b - par.valor).abs()).sort_values(['dt_inc', 'rid', 'dv', 'dt_inc_b', 'rid_b'], ascending=[True, True, True, False, True], kind='stable')
usado, anula = set(), set()
for j, b in zip(par.rid, par.rid_b):
    if j in anula or b in usado: continue
    anula.add(j); usado.add(b)
g = g[~g.rid.isin(anula)].drop(columns='rid')
# 13/12 (Atila aprovou): repetições que sobravam, mesma regra de regras._sem_repeticao do painel gerencial:
# (1) mesma pasta, tipo, data e valor com número de documento diferente: fica um; (2) depósito judicial que ainda repete o valor
# (até 1%) de um bloqueio/penhora da mesma pasta lançado até 90 dias antes (o bloqueio já tinha outro depósito): é o mesmo dinheiro
_r1 = g.duplicated(['pasta', 'garantia', 'dt_inc', 'valor'], keep='first')
_f1 = g[_r1]; g = g[~_r1]
_dj = g[g.garantia == 'DJO JUDICIAL'].reset_index().merge(g[g.garantia != 'DJO JUDICIAL'][['pasta', 'valor', 'dt_inc']], on='pasta', suffixes=('', '_b'))
_dj = _dj[((_dj.valor_b - _dj.valor).abs() <= 0.01 * _dj.valor) & (_dj.dt_inc_b <= _dj.dt_inc) & (_dj.dt_inc_b >= _dj.dt_inc - pd.Timedelta(days=90))]
_f2 = g.loc[_dj['index'].unique()]; g = g.drop(index=_dj['index'].unique())
_ff = pd.concat([_f1, _f2]); _ff = _ff[~_ff.cond]
rep_fora = {'registros': int(len(_ff)), 'valor': round(float(_ff.valor.sum()), 2)}
cond_val = round(float(g.valor[g.cond & g.pasta.isin(M.pasta)].sum()), 2)   # só processos do painel
g = g[~g.cond]
g = g.sort_values(['pasta','dt_inc','garantia','tipo_bloq','bc','valor'], kind='stable', na_position='last')
gg = janela(g, 'dt_inc', base='dt_def1').sort_values('dt_inc', kind='stable')   # 12/12: bloqueio na janela da liminar
first = gg.drop_duplicates('lid')[['lid','tipo_bloq']].rename(columns={'tipo_bloq':'bloq_tipo'})
tot = gg.groupby('lid').agg(bloq_val=('valor','sum')).reset_index()
M = M.merge(first, on='lid', how='left').merge(tot, on='lid', how='left')
tb = M.bloq_tipo.map({'ASSISTENCIAL':'Assistencial','NÃO ASSISTENCIAL':'Não assistencial','MISTO':'Misto'})
M['tipo'] = M.tipo_real.where(M.tipo_real.isin(['Assistencial','Não assistencial','Misto'])).fillna(M.class_pbl.where(M.class_pbl.isin(['Assistencial','Não assistencial']))).fillna(tb).fillna('Sem classificação')
# ---------- p3b: dias úteis decisão -> cumprimento integral
# 12/12 (auditoria de regras): fim = 1º cumprimento lançado, integral OU parcial (regra do Atila de 11/12)
CUMPRE = KC.isin(['INT', 'PARC', 'CUMP'])
M = M.merge(first_after(a, CUMPRE, 'data', 'ev_cump'), on='lid', how='left')
M['i9'] = bd(M.dt_def, M.ev_cump)
# ---------- export: situação de cada caso
P = pd.read_pickle(os.path.join(W, 'planilha.pkl'))
M = M.join(L.set_index('rid')[['fechado','last_dest','last_dt','StatusOperacional','AtualmenteCom','MotivoLiminarEncerrada','PrazoCumprimentoHoras']], on='rid')
CU = M.ev_parc.notna()   # 12/12: parcial = evento de cumprimento parcial da Judicialização (antes: 1º evento qualquer da Judicialização)
# 12/12: outro desfecho = evento que cumpre por registro antigo (CUMP) ou encerra sem cumprimento (ENC), pela lista explícita de regras.classe_evento.
# Antes, um padrão de texto pegava o próprio deferimento "(Sentença/Recurso)", sentença procedente, tentativa de acordo etc.
F = janela(a[KC.eq('ENC')][['pasta','data','evento']], 'data').sort_values('data', kind='stable').drop_duplicates('lid').set_index('lid')   # 12/12: na janela da liminar
M['outro_ev'] = M.lid.map(F.evento); M['outro_dt'] = M.lid.map(F.data)
M['desfecho'] = np.select([M.ev_integral.notna(), CU, M.outro_ev.notna()], ['Cumprimento integral','Cumprimento parcial','Outro desfecho'], 'Nenhum registro')
M['parcial_dt'] = M.ev_parc.where(CU & M.ev_integral.isna())
P['k'] = chave_planilha(P)   # 13/12: Processo -> Processo pai -> Nº do bloqueio/liminar
Pl = P.sort_values('receb').drop_duplicates('k', keep='last').set_index('k')
M['k'] = M.cnj.astype(str).str.replace(r'\D', '', regex=True)
for c, s in [('pl_aba','aba'),('pl_setor','setor'),('pl_pend','pend'),('pl_conc','conclusao')]: M[c] = M.k.map(Pl[s])
s = M.pl_setor.fillna('')
M['pl_sit'] = np.select([M.pl_aba.isna(), M.pl_setor.isna(), s.str.contains('Conclu', case=False) | M.pl_conc.notna(), s.str.fullmatch('Jurídico', case=False) | s.str.contains('Diagn|Inconsist', case=False)],
                        ['Não está','Na planilha, sem setor','Concluído (Judicialização encerrou)','Com a Judicialização'], 'Com a área')
# 11/12: antes, linha da planilha sem setor contava como "Não está" (26 casos em 11/12); agora só conta quem não tem linha.
M['coorte'] = np.where(M.dt_def_cad >= '2026-06-01', 'Ongoing', 'Backlog')
M['dev1809'] = (M.back == True) & (M.last_back >= '2026-09-18')
jur = M.last_dest.isin(['Jurídico','Judicialização'])
aberto = M.desfecho == 'Nenhum registro'
M['etapa'] = np.select([~aberto, M.rid.isna(), M.fechado == True, ~jur & M.last_dest.notna(), jur & M.first_area.isna() | M.last_dest.isna()],
  ['Com desfecho no ProJuris','1 Ainda não chegou à PBL','5 Fechado na PBL, sem registro no ProJuris','3 Com a área: a área precisa agir','2 Cadastrado, ainda não foi para a área'], '4 Área devolveu: Judicialização precisa agir')
REFS = pd.Series(REF, index=M.index)
M['parado'] = bd(M.last_dt, pd.Series(min(REF, REF_PBL), index=M.index)); M['idade'] = bd(M.dt_def1, REFS)   # 12/12: idade pela 1ª decisão de 2026 (regra do Atila: só o tempo até o cumprimento usa o último deferimento)
M['idade_pbl'] = bd(M.dt_def1, pd.Series(min(REF, REF_PBL), index=M.index))   # JudHub: falta de cadastro só até o dia que a PBL conta
fl = []
for r_ in M.itertuples():
    f = []
    if r_.desfecho == 'Nenhum registro':
        if r_.etapa.startswith('4'): f.append('R|Lançar o cumprimento no ProJuris (a área já devolveu)')
        if r_.etapa.startswith('5'): f.append('R|Registrar no ProJuris (já fechado na PBL)')
        if r_.pl_sit.startswith('Concluído'): f.append('R|Planilha concluída sem registro no ProJuris')
        if r_.etapa.startswith('1') and r_.idade_pbl > 5: f.append('R|Cadastrar na PBL/Pulso')
        if r_.etapa.startswith('2'): f.append('R|Enviar à área (cadastrado na PBL, nunca foi para a área)')  # 12/12, aprovado pelo Atila
        if r_.etapa.startswith('3') and r_.parado == r_.parado and r_.parado > 5: f.append('A|Cobrar a área (parado há mais de 5 dias úteis)')
        if r_.coorte == 'Ongoing' and r_.pl_sit == 'Não está': f.append('A|Incluir na planilha da Judicialização')
    else:
        if r_.rid == r_.rid and r_.fechado != True: f.append('A|Encerrar na PBL (já tem desfecho no ProJuris)')
        if r_.req_judic_status_req == 'Aguardando execução': f.append('B|Escritório peticionar (requisição aguardando execução)')
    fl.append(' ; '.join(f))
M['falta'] = fl
# 13/12: liminares anteriores a 2026 só ficam se estiverem em aberto ou na planilha da Judicialização
_ant = M.dt_def1 < CORTE
M = M[~_ant | (M.desfecho == 'Nenhum registro') | M.pl_aba.notna()].copy()
d = lambda s: s.dt.strftime('%Y-%m-%d').where(s.notna(), '')
out = pd.DataFrame({'cnj':M.cnj,'pasta':M.pasta,'lid':M.lid,'liminar':M.ep.map(lambda n: f'{n}ª liminar da pasta'),'coorte':M.coorte,'tipo':M.tipo,'objeto':M.cat.fillna(''),'dec':d(M.dt_def),'dec1':d(M.dt_def1),'idade':M.idade,
 'p_id':M.rid.fillna(''),'p_status':M.StatusOperacional.fillna(''),'p_com':M.AtualmenteCom.fillna(''),'p_grupo':M.last_dest.fillna(''),'p_fech':M.fechado.map({True:'Sim',False:'Não'}).fillna(''),
 'p_motivo':M.MotivoLiminarEncerrada.replace('NULL', np.nan).fillna(''),'p_prazo':pd.to_numeric(M.PrazoCumprimentoHoras, errors='coerce'),'p_area1':d(M.first_area),'p_dev':d(M.last_back),'p_ult':d(M.last_dt),'p_parado':M.parado,'p_caminho':M.seq.fillna(''),
 'j_desf':M.desfecho,'j_integral':d(M.ev_integral),'j_parcial':d(M.parcial_dt),'j_cump1':d(M.ev_cump),'j_outro':(M.outro_ev.fillna('') + ' ' + d(M.outro_dt)).str.strip(),'j_req':M.req_judic_status_req.fillna(''),'j_pet':d(M.req_judic_hist_atual.where(M.req_judic_status_req.isin(['Finalizada','Executada']))),
 'j_bloq':M.bloq_val.round(2),'j_reit':M.reiteracao.notna().map({True:'Sim',False:''}),'j_dias':M.i9,
 'l_sit':M.pl_sit,'l_aba':M.pl_aba.fillna(''),'l_setor':M.pl_setor.fillna(''),'l_pend':M.pl_pend.fillna(''),'l_conc':d(M.pl_conc),
 'etapa':M.etapa,'dev1809':M.dev1809.map({True:1,False:0}),'falta':M.falta})
out['dec_mes'] = out.dec1.str[:7]   # 12/12: período (filtro de mês) pela 1ª decisão
# 12/12: natureza do processo (Cível, Trabalhista...), da base de processos do ProJuris (gera o e1c_consolidado). Sem ela: "Não informada".
fn = os.path.join(W, 'natureza.pkl')
nat = pd.read_pickle(fn).set_index('pasta').natureza if os.path.exists(fn) else pd.Series(dtype=str)
out['natureza'] = out.pasta.astype(str).map(nat).fillna('Não informada')
# 15/12: UF, tema (n3), motivo (n2), operação, multa e situação da pasta no ProJuris (filtros do painel)
if os.path.exists(fn):
    _nx = pd.read_pickle(fn).set_index('pasta')
    for _c in ['uf', 'tema', 'motivo', 'operacao', 'multa', 'pasta_status']:
        out[_c] = out.pasta.astype(str).map(_nx[_c]).fillna('') if _c in _nx.columns else ''
# 15/12: a coluna de pendência da planilha V7 traz texto livre (pode ter nome, CPF, carteirinha): só fica a categoria curta
_lp = out.l_pend.astype(str)
out['l_pend'] = _lp.where((_lp.str.len() <= 45) & ~_lp.str.contains(r'\d{5,}|\n', regex=True), 'Texto livre (não exibido)').where(_lp != '', '')
out.to_pickle(os.path.join(W, 'casos.pkl'))
info = {'bloqueio_fora_por_duplicidade': fora_dup, 'bloqueio_repeticoes_fora': rep_fora, 'bloqueio_condenacao_fora': cond_val, 'casos': len(out), 'ligados_a_pbl': int((out.p_id != '').sum()), 'desfecho': out.j_desf.value_counts().to_dict(), 'etapa': out.etapa.value_counts().to_dict()}
grava_json(info, os.path.join(W, 'info_casos.json')); print(info)
