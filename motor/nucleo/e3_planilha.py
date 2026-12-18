# Passo 3: planilha operacional da Judicialização -> planilha.pkl
# uso: python3 e3_planilha.py PLANILHA.xlsx PASTA_TRABALHO
import openpyxl, sys, os, pandas as pd, warnings, unicodedata, datetime as dt
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from comum import assinatura, grava_json
warnings.filterwarnings('ignore')
src, W = sys.argv[1:3]
def norm(s): return unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower().strip()
want = {'receb':['data do recebimento da base','data  recebimento'],'conclusao':['data da conclusao'],'proc':['processo'],'pai':['processo pai'],'nlim':['no do bloqueio/liminar','n do bloqueio/liminar','nº do bloqueio/liminar'],'setor':['setor (area responsavel)'],'pend':['tipo de pendencia']}
wb = openpyxl.load_workbook(src, read_only=True, data_only=True)
rows = []; abas = {}
# 15/12: planilha operacional V7 (abas de esteira, cabeçalho na linha 2). Mesma regra do painel gerencial: um processo por número
# (processo da liminar; se vazio, o principal); se alguma linha diz "Jurídico/Concluído" o processo está concluído; senão vale a linha
# com a data do input mais recente (empate: a última, na ordem das abas). Abas de pessoas/listas não são lidas (Kanban e Acervo entram desde 15/12, veja abaixo).
ESTEIRAS = ['distribuicao', 'medprev', 'cirurgia', 'homecare', 'tea', 'hotline', 'oncologia', 'esteira geral', 'campanhas', 'nao assistencial']
V7 = any(norm(ws.title) in ('esteira geral', 'base kanban alimentacao') for ws in wb.worksheets)
if V7:
    w7 = {'receb': ['data do input'], 'conclusao': ['data da conclusao (envio para jc)', 'data da conclusao'], 'proc': ['numero do processo liminar'],
          'pai': ['processo principal'], 'nlim': ['numero do bloqueio'], 'setor': ['setor (area responsavel)'], 'pend': ['tipo de pendencia']}
    def _dt(v):
        if isinstance(v, (dt.datetime, dt.date)): return v
        try: f = float(str(v).strip()); return dt.datetime(1899, 12, 30) + dt.timedelta(days=int(f)) if 20000 < f < 80000 else None
        except (TypeError, ValueError): return None
    ordem = 0
    for ws in sorted([w for w in wb.worksheets if norm(w.title) in ESTEIRAS], key=lambda w: ESTEIRAS.index(norm(w.title))):
        it = ws.iter_rows(values_only=True); next(it, None)
        h = [norm(x) for x in next(it, [])]
        idx = {k: next((h.index(c) for c in v if c in h), None) for k, v in w7.items()}
        assert idx['proc'] is not None and idx['pai'] is not None, f'Planilha V7: aba {ws.title} sem colunas de processo'
        n = 0
        for r in it:
            g = lambda k: r[idx[k]] if idx[k] is not None and idx[k] < len(r) else None
            pr = g('proc') if g('proc') not in (None, '') else g('pai')
            if pr in (None, ''): continue
            rows.append({'aba': ws.title.strip(), 'proc': pr, 'pai': g('pai'), 'nlim': g('nlim'), 'setor': g('setor'), 'pend': g('pend'),
                         'receb': _dt(g('receb')), 'conclusao': g('conclusao') if isinstance(g('conclusao'), (dt.datetime, dt.date)) else None, '_o': ordem}); n += 1; ordem += 1
        abas[ws.title.strip()] = n
    df = pd.DataFrame(rows)
    df['_k'] = df.proc.astype(str).str.replace(r'\D', '', regex=True)
    df['_c'] = df.setor.map(lambda v: 'juridicoconcluido' == ''.join(ch for ch in norm(v) if ch.isalpha()))
    df['_r'] = pd.to_datetime(df.receb, errors='coerce')
    df = df.sort_values(['_k', '_r', '_o'], na_position='first', kind='stable')
    conc = df.groupby('_k')._c.transform('any')
    ult = ~df.duplicated('_k', keep='last')
    pc = df[df._c].drop_duplicates('_k', keep='last').set_index('_k')   # linha concluída mais recente do processo
    fica = df[ult].copy()
    tro = fica._k.isin(pc.index) & ~fica._c
    for c in ['aba', 'setor', 'pend', 'conclusao']: fica.loc[tro, c] = fica.loc[tro, '_k'].map(pc[c])
    fica.loc[tro, 'setor'] = fica.loc[tro, 'setor'].fillna('Jurídico/Concluído')
    df = fica.drop(columns=['_k', '_c', '_r', '_o'])
    # 15/12 (Atila: "todas as abas"): processos que só estão no Kanban (aba oculta "BASE KANBAN ALIMENTAÇÃO") ou no Acervo (pré-análise) entram
    # também, com a aba "Kanban - <fila>" ou "Acervo". Esteira vale mais que Kanban, que vale mais que Acervo. Setor do Kanban = "setor final".
    na = lambda v: ''.join(ch for ch in norm(v) if ch.isalnum())
    ja = set(df.proc.astype(str).str.replace(r'\D', '', regex=True))
    for nome, rot in [('base kanban alimentacao', 'Kanban'), ('acervo', 'Acervo')]:
        ws = next((w for w in wb.worksheets if norm(w.title) == nome), None)
        if ws is None: continue
        it = ws.iter_rows(values_only=True); h = [na(x) for x in next(it, [])]
        ip = h.index('processo') if 'processo' in h else None
        if ip is None: continue
        iset = h.index('setorfinal') if 'setorfinal' in h else None; ifi = h.index('filakanban') if 'filakanban' in h else None
        n = 0; extra = []
        for r in it:
            pr = r[ip] if ip < len(r) else None; k = ''.join(ch for ch in str(pr or '') if ch.isdigit())
            if not k or k in ja: continue
            fila = str(r[ifi]).strip() if ifi is not None and ifi < len(r) and r[ifi] not in (None, '') else ''
            setor = r[iset] if iset is not None and iset < len(r) and r[iset] not in (None, '', '-') else None
            extra.append({'aba': rot + (' - ' + fila if rot == 'Kanban' and fila else ''), 'proc': pr, 'pai': None, 'nlim': None,
                          'setor': setor if rot == 'Kanban' else None, 'pend': None, 'receb': None, 'conclusao': None}); ja.add(k); n += 1
        abas[rot + ' (só lá)'] = n
        if extra: df = pd.concat([df, pd.DataFrame(extra)], ignore_index=True)
    for c in ['receb', 'conclusao']:
        df[c] = pd.to_datetime(df[c].where(df[c].map(lambda v: isinstance(v, (dt.datetime, dt.date)))), errors='coerce')
    df.to_pickle(os.path.join(W, 'planilha.pkl'))
    info = {**assinatura(src), 'linhas': len(df), 'abas': abas, 'layout': 'V7 (um registro por processo)', 'ultimo_recebimento': str(df.receb.max())[:10]}
    grava_json(info, os.path.join(W, 'info_planilha.json')); print(info); sys.exit(0)
for ws in wb.worksheets:
    if ws.title == 'Validações': continue
    it = ws.iter_rows(values_only=True)
    try: h = [norm(x) for x in next(it)]
    except StopIteration: continue
    idx = {k: next((h.index(c) for c in v if c in h), None) for k, v in want.items()}
    assert idx['proc'] is not None, f'Planilha: aba {ws.title} sem coluna Processo'
    n = 0
    for r in it:
        if r[idx['proc']] is None: continue
        rows.append({'aba': ws.title, **{k: (r[i] if i is not None and i < len(r) else None) for k, i in idx.items()}}); n += 1
    abas[ws.title] = n
df = pd.DataFrame(rows)
for c in ['receb', 'conclusao']:
    df[c] = pd.to_datetime(df[c].where(df[c].map(lambda v: isinstance(v, (dt.datetime, dt.date)))), errors='coerce')
df.to_pickle(os.path.join(W, 'planilha.pkl'))
info = {**assinatura(src), 'linhas': len(df), 'abas': abas, 'ultimo_recebimento': str(df.receb.max())[:10]}
grava_json(info, os.path.join(W, 'info_planilha.json')); print(info)
