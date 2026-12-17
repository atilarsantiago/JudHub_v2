"""15/12 (Atila): tabela "situação por processo" para o painel gerencial (versão interna) e para outra IA cruzar com uma lista.
Uso: python3 ia_processos.py PP.pkl X.pkl SAIDA.csv.gz
  PP.pkl = dump do gerencial_dados.py (DUMP_PROC): liminares desde o corte, desfecho, etapa, dinheiro (mesmas regras do painel)
  X.pkl  = lista única de processos x bases (processos_por_base/montar.py): ProJuris, PBL, planilha (esteiras, Kanban, Acervo), Pulso, deliberação
Uma linha por número de processo; números que são documento/carteirinha em alguma base ficam fora (não são processo)."""
import sys, pandas as pd, numpy as np, gzip, io, json
pp, xp, out = sys.argv[1:4]
D = pd.read_pickle(pp); PP = D['PP']; X = pd.read_pickle(xp)
def _cpf(v):
    v = str(v)
    if len(v) != 11 or not v.isdigit() or len(set(v)) == 1: return False
    d1 = (sum(int(v[i]) * (10 - i) for i in range(9)) * 10) % 11 % 10; d2 = (sum(int(v[i]) * (11 - i) for i in range(10)) * 10) % 11 % 10
    return d1 == int(v[9]) and d2 == int(v[10])
_DOC = set(X.k[X.doc]); X = X[~X.doc].set_index('k')
# números que só aparecem na movimentação judicial do ProJuris (o texto do lançamento traz o número, mas ele não está em nenhuma base): entram também
_so = PP.index[~PP.index.isin(X.index) & ~PP.index.isin(_DOC) & (PP.index.astype(str).str.len() > 0)]
X = pd.concat([X, pd.DataFrame(index=_so)]); X.index.name = 'k'
for _c in ['pj', 'pbl', 'pbl_proc', 'pbl_num', 'pla', 'kan', 'ace', 'pul', 'del']: X[_c] = X[_c].fillna(False).astype(bool)
# 16/12 (auditoria 2): número que só a movimentação traz, mas que a PBL tem (como processo ou guardado dentro de outro processo)
_PD, _PK = D.get('pbl_dentro', {}), D.get('pbl_proc', set())
_m = X.index.isin(_so)
X.loc[_m, 'pbl_proc'] = X.index[_m].isin(list(_PK)); X.loc[_m, 'pbl_num'] = ~X.loc[_m, 'pbl_proc'] & X.index[_m].isin(list(_PD))
X.loc[_m, 'pbl'] = X.loc[_m, 'pbl_proc'] | X.loc[_m, 'pbl_num']
X.loc[_m & X.pbl_num, 'pbl_princ'] = [_PD.get(k) for k in X.index[_m & X.pbl_num]]
X.loc[_m & X.pbl, 'comb'] = 'PBL + movimentação judicial do ProJuris'
X['comb'] = X.comb.fillna('Só na movimentação judicial do ProJuris (lançamento de dinheiro)')
J = X.join(PP, how='left', rsuffix='_m')
fmt = lambda k: f'{k[:7]}-{k[7:9]}.{k[9:13]}.{k[13]}.{k[14:16]}.{k[16:]}' if len(k) == 20 else k
def dv(k):
    if len(k) != 20 or not k.isdigit(): return False
    return 98 - (int(k[:7] + k[9:] + '00') % 97) == int(k[7:9])
sn = lambda s: np.where(s.fillna(False).astype(bool), 'Sim', 'Não')
d10 = lambda s: pd.to_datetime(s, errors='coerce').dt.strftime('%Y-%m-%d').fillna('')
r2 = lambda s: s.fillna(0).round(2)
# número de cumprimento/incidente que só a PBL conhece (guardado dentro de outro processo): herda o cadastro do processo principal
_CAD = ['natureza', 'ativa', 'tema', 'motivo', 'causa', 'uf', 'operacao']
_pr = J.pbl_princ.where(J.pbl_princ.isin(J.index) & ~J.pj.fillna(False).astype(bool))
_herda = _pr.notna() & J.natureza.isna()
_src = J.reindex(_pr[_herda].values)[_CAD]; _src.index = _pr[_herda].index
J.loc[_herda, _CAD] = _src.values
_lig = J.pbl_princ.dropna().astype(str).reset_index().groupby('pbl_princ')['k'].agg(lambda l: ' '.join(sorted(l)))
o = pd.DataFrame(index=J.index)
o['numero_processo'] = [fmt(k) for k in J.index]
o['digitos'] = J.index
o['cnj_valido'] = ['Sim' if dv(k) else 'Não' for k in J.index]
o['bases'] = J.comb
o['projuris'] = sn(J.pj); o['pbl'] = sn(J.pbl)
o['pbl_como'] = np.select([J.pbl_proc.fillna(False).astype(bool), J.pbl_num.fillna(False).astype(bool)], ['número do processo', 'número de liminar/bloqueio dentro de outro processo'], '')
o['pbl_processo_principal'] = J.pbl_princ.fillna('').astype(str)
o['planilha_esteiras'] = sn(J.pla); o['planilha_kanban'] = sn(J.kan); o['planilha_acervo'] = sn(J.ace)
o['pulso'] = sn(J.pul); o['deliberacao_alta_gestao'] = sn(J['del'])
o['pastas_projuris'] = J.pastas.fillna('').astype(str)
o['pasta_leva_a_outro_numero'] = J.pasta_outro.fillna('').astype(str).map(lambda v: '' if v in _DOC or _cpf(v) else v)   # 16/12: número que é documento em alguma base não aparece
o['natureza'] = J.natureza.fillna('').astype(str)
o['cadastro_herdado_do_principal'] = np.where(_herda.reindex(J.index).fillna(False), 'Sim', '')
o['numeros_ligados_na_pbl'] = [' '.join(x for x in str(v).split() if x not in _DOC and not _cpf(x)) for v in _lig.reindex(J.index).fillna('').astype(str).values]
o['pasta_situacao'] = np.where(J.ativa.isna(), '', np.where(J.ativa.fillna(False).astype(bool), 'Ativa', 'Encerrada'))
for a, b in [('tema_n3', 'tema'), ('motivo_n2', 'motivo'), ('causa_de_pedir_n1', 'causa'), ('uf_foro', 'uf'), ('operacao', 'operacao')]: o[a] = J[b].fillna('').astype(str)
o['multa'] = np.where(J.multa.isna(), '', sn(J.multa)); o['valor_multa'] = r2(J.v_multa); o['periodicidade_multa'] = J.per_multa.fillna('').astype(str)
o['liminares_desde_corte'] = J.n_lim.fillna(0).astype(int)
o['primeira_decisao'] = d10(J.dec_1a); o['ultima_decisao'] = d10(J.dec_ult)
o['liminares_sem_desfecho'] = J.lim_sem_desfecho.fillna(0).astype(int)
for a, b in [('desfecho_ultima_liminar', 'h_j_desf'), ('etapa_ultima_liminar', 'h_etapa'), ('pbl_status', 'h_p_status'), ('pbl_com_quem', 'h_p_com'), ('pbl_area', 'h_p_grupo'),
             ('cumprimento_integral_em', 'h_j_integral'), ('cumprimento_parcial_em', 'h_j_parcial'), ('outro_desfecho', 'h_j_outro')]:
    o[a] = J[b].fillna('').astype(str)
# 17/12 (Atila): prazos da liminar mais recente, como na seção 6 (Prazos e marcos). Recebimento e data fatal vêm da PBL (prazo final = recebimento
# + prazo em horas, em dias corridos, sem descontar o recesso); cumprimento = 1º evento de cumprimento (integral ou parcial) lançado no ProJuris.
_dt = lambda s_: pd.to_datetime(s_.astype(object).where(s_.astype(str).str.len() > 0), errors='coerce')
_rc, _pf, _cp, _dc = _dt(J.h_dint), _dt(J.h_pfim), _dt(J.h_cump1), _dt(J.h_dec1); _fo = _dt(J.h_foto)
_ph = pd.to_numeric(J.h_p_prazo, errors='coerce')
o['liminar_recebida_em'] = d10(_rc)
o['prazo_juiz_horas'] = _ph.map(lambda x: str(int(x)) if x == x and x > 0 else '')
o['data_fatal'] = d10(_pf.where(_ph > 0))
o['primeiro_cumprimento_em'] = d10(_cp)
o['dias_uteis_decisao_ate_cumprimento'] = pd.to_numeric(J.h_d_cump, errors='coerce').map(lambda x: str(int(x)) if x == x else '')
_vf = _pf.notna() & (_ph > 0); _ant = _vf & _dc.notna() & (_pf < _dc)
_ab = J.h_j_desf.fillna('').eq('Nenhum registro')
o['cumprimento_no_prazo'] = np.select(
    [J.h_lid.isna(), _dc < pd.Timestamp('2026-09-18'), ~_vf, _ant, _cp.notna() & (_cp <= _pf), _cp.notna(), _ab & (_pf < _fo), _ab],
    ['', 'não medido (decisão antes de 18/09/2026)', 'sem prazo na PBL', 'prazo da PBL anterior à decisão', 'Sim', 'Não (cumprido depois da data fatal)', 'Não (em aberto, data fatal vencida)', 'em aberto, ainda no prazo'],
    'outro desfecho')
_atr = pd.Series('', index=J.index, dtype=object)
_med = _dc >= pd.Timestamp('2026-09-18')
_m1 = _med & _vf & ~_ant & _cp.notna() & (_cp > _pf); _atr[_m1] = (_cp - _pf)[_m1].dt.days.astype(int).astype(str)
_m2 = _med & _vf & ~_ant & _cp.isna() & _ab & (_pf < _fo); _atr[_m2] = (_fo - _pf)[_m2].dt.days.astype(int).astype(str)
o['dias_corridos_apos_data_fatal'] = _atr
o['o_que_falta'] = J.h_falta.fillna('').astype(str).str.split(' ; ').map(lambda l: ' | '.join(x[2:] if x[1:2] == '|' else x for x in l if x))
o['planilha_aba'] = J.pla_aba_m.fillna(J.pla_aba).fillna('').astype(str) if 'pla_aba_m' in J else J.pla_aba.fillna('').astype(str)
o['planilha_setor'] = J.pla_setor.fillna('').astype(str)
o['planilha_situacao_ultima_liminar'] = J.h_l_sit.fillna('').astype(str)
o['kanban_fila'] = J.kanban.fillna('').astype(str)
o['pulso_caso_aberto'] = np.where(J.pul.fillna(False).astype(bool), sn(J.pul_ab.fillna(0) > 0), '')
o['pulso_etapa'] = J.pul_et.fillna('').astype(str)
for a, b in [('bloqueado_desde_corte', 'blq'), ('bloqueado_2026', 'blq26'), ('condenacao_bloqueada', 'cond'), ('deposito_judicial', 'dep_jud'), ('desbloqueado_voltou_direto', 'desbloq'),
             ('resgatado_voltou_do_deposito', 'resgat'), ('despesamento_foi_para_o_adverso', 'desp'), ('liberacao_desbloqueio', 'lib_desbloq'), ('liberacao_resgate_judicial', 'lib_resgate'), ('bloqueio_lancado_pelo_banco', 'blq_banco')]:
    o[a] = r2(J[b])
o['bloqueios_qtd'] = J.nblq.fillna(0).astype(int); o['primeiro_bloqueio'] = d10(J.blq_1o); o['ultimo_bloqueio'] = d10(J.blq_ult)
# 17/12 (pedido: cruzar lista de processos com a petição pelo escritório): requisições da Judicialização ao escritório no ProJuris
# (tipo começa com "JUDICIALIZAÇÃO" e trata de cumprimento ou de tratativa sem comprovante). Data da solicitação = data da requisição;
# conclusão = "Histórico Atual" (última movimentação) quando a requisição está Finalizada ou Executada. Dias corridos.
import os, glob, re as _re
_rq = sorted(glob.glob(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'prontas', 'projuris', 'requisicoes', '*.parquet')))
REQ_BASE = ''
if _rq:
    REQ_BASE = os.path.basename(_rq[-1])[:10]
    R = pd.read_parquet(_rq[-1], columns=['numero_atual_sem_mascara', 'pasta', 'tipo_requisicao', 'status_2', 'data_da_requisicao', 'data_de_cadastro', 'historico_atual', 'numero_requisicao'])
    _t = R.tipo_requisicao.fillna('').str.upper()
    R = R[_t.str.startswith('JUDICIALIZA') & ~_t.str.contains('- DECIS', regex=False) & _t.str.contains('OBRIGAÇÃO DE FAZER', regex=False)].copy()   # auditoria 17/12: a requisição "DECISÃO ..." é o par da de cumprimento (não conta); TEA e home care não têm a palavra CUMPRIMENTO
    R['k'] = R.numero_atual_sem_mascara.fillna('').astype(str).str.replace(r'\D', '', regex=True)
    R = R[R.k != '']
    _tu = R.tipo_requisicao.str.upper()
    R['tipo'] = np.select([_tu.str.contains('TRATATIVA'), _tu.str.contains('BOOK'), _tu.str.contains('TRATAMENTO PARCIAL - TEA'), _tu.str.contains('INTEGRAL - TEA'), _tu.str.contains('INTEGRAL - HOME CARE'), _tu.str.endswith('- INTEGRAL'), _tu.str.endswith('- PARCIAL'), _tu.str.endswith('- EM ANDAMENTO')],
                          ['tratativa sem comprovante de cumprimento', 'book (home care ou TEA)', 'cumprimento parcial (TEA)', 'cumprimento integral (TEA)', 'cumprimento integral (home care)', 'cumprimento integral', 'cumprimento parcial', 'cumprimento em andamento'], 'cumprimento de obrigação de fazer')
    R['sol'] = pd.to_datetime(R.data_da_requisicao, errors='coerce').fillna(pd.to_datetime(R.data_de_cadastro, errors='coerce'))
    _h = pd.to_datetime(R.historico_atual.fillna('').astype(str).str.extract(r'(\d{2}/\d{2}/\d{4})')[0], format='%d/%m/%Y', errors='coerce')
    _fim = R.status_2.isin(['Finalizada', 'Executada']); _enc = R.status_2.isin(['Cancelada', 'Reprovada'])
    R['conc'] = _h.where(_fim); R['enc'] = _h.where(_enc)
    _bd = pd.Timestamp(REQ_BASE)
    R['dias'] = np.where(_fim, (R.conc - R.sol).dt.days, np.where(_enc, (R.enc - R.sol).dt.days, (_bd - R.sol).dt.days))
    R['conta'] = np.where(_fim, 'até a conclusão', np.where(_enc, 'até ser cancelada ou reprovada', 'em aberto: até a data da base'))
    R['aberta'] = ~_fim & ~_enc
    R = R.sort_values(['k', 'sol', 'numero_requisicao'])
    G = R.groupby('k'); U = G.tail(1).set_index('k')
    q = pd.DataFrame({'escritorio_requisicoes_qtd': G.size(), 'escritorio_requisicoes_abertas': G.aberta.sum(), 'escritorio_primeira_solicitacao_em': G.sol.min()})
    q['escritorio_ultima_solicitacao_em'] = U.sol; q['escritorio_ultima_tipo'] = U.tipo; q['escritorio_ultima_situacao'] = U.status_2.fillna('')
    q['escritorio_ultima_concluida_em'] = U.conc; q['escritorio_ultima_dias_corridos'] = U.dias; q['escritorio_ultima_dias_conta'] = U.conta
    _k = pd.Index(J.index).astype(str)
    for c_ in q.columns:
        v_ = q[c_].reindex(_k).values
        if c_.endswith('_em'): o[c_] = d10(pd.Series(v_, index=o.index))
        elif c_ in ('escritorio_requisicoes_qtd', 'escritorio_requisicoes_abertas', 'escritorio_ultima_dias_corridos'): o[c_] = pd.Series(v_, index=o.index).map(lambda x: '' if pd.isna(x) else str(int(x)))
        else: o[c_] = pd.Series(v_, index=o.index).fillna('').astype(str)
    VAL0 = {'bloqueado_desde_corte', 'bloqueado_2026', 'condenacao_bloqueada', 'deposito_judicial', 'desbloqueado_voltou_direto', 'resgatado_voltou_do_deposito', 'despesamento_foi_para_o_adverso', 'liberacao_desbloqueio', 'liberacao_resgate_judicial', 'bloqueio_lancado_pelo_banco', 'valor_multa'}
    _fora = q.index[~q.index.isin(_k)]
    if len(_fora):
        e_ = pd.DataFrame(index=_fora, columns=o.columns)
        for c_ in o.columns:
            if c_ in VAL0: e_[c_] = 0.0
            elif c_ in ('liminares_desde_corte', 'liminares_sem_desfecho', 'bloqueios_qtd'): e_[c_] = 0
            else: e_[c_] = ''
        e_['numero_processo'] = [fmt(k) for k in _fora]; e_['digitos'] = list(_fora); e_['cnj_valido'] = ['Sim' if dv(k) else 'Não' for k in _fora]
        e_['bases'] = 'Só na requisição ao escritório do ProJuris (a pasta guarda outro número de processo)'; e_['projuris'] = 'Sim'
        for c_ in ['pbl', 'planilha_esteiras', 'planilha_kanban', 'planilha_acervo', 'pulso', 'deliberacao_alta_gestao']: e_[c_] = 'Não'
        e_['pastas_projuris'] = R.groupby('k').pasta.agg(lambda l: ' '.join(sorted(set(str(x) for x in l if pd.notna(x) and str(x))))).reindex(_fora).fillna('').values
        for c_ in q.columns:
            v_ = q[c_].reindex(_fora)
            e_[c_] = d10(v_) .values if c_.endswith('_em') else (v_.map(lambda x: '' if pd.isna(x) else str(int(x))).values if c_ in ('escritorio_requisicoes_qtd', 'escritorio_requisicoes_abertas', 'escritorio_ultima_dias_corridos') else v_.fillna('').astype(str).values)
        o = pd.concat([o, e_])
    print('requisições ao escritório: base', REQ_BASE, 'requisições', len(R), 'processos', len(q), 'ligados à tabela', int(q.index.isin(_k).sum()))
o = o.reset_index(drop=True)
VAL = ['bloqueado_desde_corte', 'bloqueado_2026', 'condenacao_bloqueada', 'deposito_judicial', 'desbloqueado_voltou_direto', 'resgatado_voltou_do_deposito',
       'despesamento_foi_para_o_adverso', 'liberacao_desbloqueio', 'liberacao_resgate_judicial', 'bloqueio_lancado_pelo_banco', 'valor_multa']
for c_ in o.columns:   # sem ; aspas ou quebra de linha dentro dos campos: o CSV fica simples de ler (separador ;)
    if o[c_].dtype == object: o[c_] = o[c_].astype(str).str.replace(r'[;\r\n"]+', ' ', regex=True).str.strip()
o['o_que_falta'] = o.o_que_falta.str.replace(r'\s+ \s*', ' ', regex=True)
rel = (o.bases != 'ProJuris') | (o.liminares_desde_corte > 0) | (o[VAL[:-1]].sum(axis=1) > 0) | (o.escritorio_requisicoes_qtd != '')
for c_ in VAL: o[c_] = o[c_].map(lambda v: ('%.2f' % v).rstrip('0').rstrip('.') if v else '0')
# tabela A: processos com alguma informação além do cadastro (outra base, liminar ou dinheiro desde o corte); tabela B: só cadastro no ProJuris
MIN = ['numero_processo', 'cnj_valido', 'pastas_projuris', 'natureza', 'pasta_situacao', 'tema_n3', 'uf_foro', 'operacao']
res = {}
for nome, df in [('A', o[rel]), ('B', o[~rel][MIN])]:
    buf = io.StringIO(); df.to_csv(buf, sep=';', index=False); raw = buf.getvalue().encode('utf-8')
    open(out.replace('.csv.gz', f'_{nome}.csv.gz'), 'wb').write(gzip.compress(raw, 9)); res[nome] = {'linhas': int(len(df)), 'mb_csv': round(len(raw) / 1e6, 1), 'colunas': list(df.columns)}
import os
_mp = os.path.join(os.path.dirname(xp), 'meta.pkl'); DX = pd.read_pickle(_mp).get('DATAS', {}) if os.path.exists(_mp) else {}
json.dump({**res, 'corte': D['corte'], 'bases': {**D['bases'], **({'projuris/requisicoes': REQ_BASE} if REQ_BASE else {})}, 'datas_lista': DX}, open(out + '.json', 'w'), ensure_ascii=False)
print({k: (v['linhas'], v['mb_csv']) for k, v in res.items()})
