"""17/12 (Atila: "Somar ao painel e ao FarolJud"): soma à PBL os registros novos dos relatórios diários que chegam por e-mail
(zips "relatorio de novas liminares.xlsm" / "relatorio de novos bloqueios.xlsm", aba Base Completa).

Uso: python3 pbl_diarios.py PASTA_DOS_ZIPS DATA   (ex.: brutas/2026-12-17/pbl_diarios 2026-12-17)
Grava prontas/pbl/{liminares,bloqueios,processos}/DATA.parquet = extração completa mais recente (que não seja diária)
+ só os IDs acima do maior ID dessa extração (mesma regra do FarolJud). Registros já existentes não mudam.
Não copia dados pessoais dos relatórios (nome, CPF, carteirinha, médico, resumo clínico): só ID, processo, datas,
"Atualmente com", classificação e valor do bloqueio. As outras tabelas da PBL (transações etc.) seguem da extração completa.
Registra em prontas/pbl/diarios.json, para o motor não tratar DATA como foto completa (estoque por área continua nas extrações completas).
"""
import sys, os, glob, json, re, zipfile, io, datetime
import pandas as pd, numpy as np, openpyxl

AQUI = os.path.dirname(os.path.abspath(__file__)); PR = os.path.join(os.environ['JUDHUB_MOTOR_PRONTAS'], 'pbl')   # JudHub: prontas/ vem do comando (era PASTA/prontas)
pasta, data = sys.argv[1], sys.argv[2]
DJ = os.path.join(PR, 'diarios.json'); DI = json.load(open(DJ)) if os.path.exists(DJ) else {}
base = max(os.path.basename(p)[:10] for p in glob.glob(os.path.join(PR, 'liminares', '????-??-??.parquet')) if os.path.basename(p)[:10] not in DI and os.path.basename(p)[:10] != data)
dig = lambda s: re.sub(r'\D', '', str(s if s is not None else ''))

def ler(zf, nome):
    wb = openpyxl.load_workbook(io.BytesIO(zf.read(nome)), read_only=True, data_only=True)
    ws = wb['Base Completa']; it = ws.iter_rows(values_only=True); h = [str(x) for x in next(it)]
    return pd.DataFrame([r for r in it if any(v is not None for v in r)], columns=h)

L, B, zips = [], [], []
def _quando(z):   # ordem real dos relatórios: data de modificação gravada nas planilhas (docProps/core.xml); o nome e a hora do zip não garantem a ordem
    try:
        zf_, ds_ = zipfile.ZipFile(z), []
        for n_ in zf_.namelist():
            if n_.lower().endswith('.xlsm'):
                x_ = zipfile.ZipFile(io.BytesIO(zf_.read(n_))).read('docProps/core.xml').decode('utf-8', 'ignore')
                ds_ += re.findall(r'<dcterms:modified[^>]*>([^<]+)<', x_)
        return max(ds_) if ds_ else ''
    except Exception: return ''
_n = lambda z: int(re.findall(r'(\d+)', os.path.basename(z))[-1]) if re.findall(r'(\d+)', os.path.basename(z)) else 0
for z in sorted(glob.glob(os.path.join(pasta, '*')), key=lambda z: (_quando(z), _n(z))):
    try: zf = zipfile.ZipFile(z)
    except zipfile.BadZipFile: continue
    nomes = zf.namelist()
    nl = [n for n in nomes if 'novas liminares' in n.lower() and n.lower().endswith('.xlsm')]
    nb = [n for n in nomes if 'novos bloqueios' in n.lower() and n.lower().endswith('.xlsm')]
    if not nl and not nb: continue
    zips.append(os.path.basename(z))
    for n in nl: d_ = ler(zf, n); d_['_ord'] = len(zips); L.append(d_)
    for n in nb: d_ = ler(zf, n); d_['_ord'] = len(zips); B.append(d_)
L = pd.concat(L) if L else pd.DataFrame(); B = pd.concat(B) if B else pd.DataFrame()
dt = lambda s: pd.to_datetime(s, errors='coerce', dayfirst=True)

P0 = pd.read_parquet(os.path.join(PR, 'processos', base + '.parquet'))
L0 = pd.read_parquet(os.path.join(PR, 'liminares', base + '.parquet'))
B0 = pd.read_parquet(os.path.join(PR, 'bloqueios', base + '.parquet'))
mx = lambda df: int(pd.to_numeric(df.id, errors='coerce').max())
pid = P0.assign(n=pd.to_numeric(P0.id, errors='coerce')).dropna(subset=['chave_processo']).sort_values('n').drop_duplicates('chave_processo', keep='last').set_index('chave_processo').id.astype(str).to_dict()

def novos(df, maxid):
    if df.empty: return df
    df = df.assign(ID=pd.to_numeric(df['ID'], errors='coerce')).dropna(subset=['ID'])
    df['ID'] = df.ID.astype(int); df = df.sort_values('_ord').drop_duplicates('ID', keep='last')   # o relatório mais novo vale
    df = df[df.ID > maxid].copy(); df['k'] = df['Número do Processo Principal'].map(dig)
    return df

Ln, Bn = novos(L, mx(L0)), novos(B, mx(B0))
ks = sorted(set(Ln.get('k', pd.Series(dtype=str))) | set(Bn.get('k', pd.Series(dtype=str))))
ks_novos = [k for k in ks if k and k not in pid]
fmt = lambda k: f'{k[:7]}-{k[7:9]}.{k[9:13]}.{k[13]}.{k[14:16]}.{k[16:]}' if len(k) == 20 else k
_cr = lambda df, c_: dt(df[c_]) if c_ in df else pd.NaT
cri = {}
for df_, c_ in [(Ln, 'Data da Liminar (Data de Criação)'), (Bn, 'Data do Bloqueio (Data de Criação)')]:
    if len(df_):
        for k, d_ in zip(df_.k, dt(df_[c_])): cri[k] = min(cri.get(k, d_), d_) if pd.notna(d_) else cri.get(k)
Pn = pd.DataFrame({'chave_processo': ks_novos, 'id': ['D' + k for k in ks_novos], 'numeroprocessoprincipal': [fmt(k) for k in ks_novos],
                   'criadoem': [cri.get(k) for k in ks_novos], 'criadopor': 'relatório diário da PBL'})
for k in ks_novos: pid[k] = 'D' + k
P1 = pd.concat([P0, Pn.reindex(columns=P0.columns)], ignore_index=True)

def cls(s): return s.fillna('').astype(str).str.strip().replace({'': None})   # mesmo texto da extração completa (ex.: 'Assistencial', 'Não assistencial')
Lw = pd.DataFrame({'id': Ln.ID.astype(str), 'idprocesso': Ln.k.map(pid), 'atualmentecom': Ln['Atualmente com'], 'classificacao': cls(Ln['Classificação']),
                   'datarecebimentoliminar': dt(Ln['Data de Recebimento da Liminar']), 'criadoem': dt(Ln['Data da Liminar (Data de Criação)']),
                   'criadopor': 'relatório diário da PBL'}) if len(Ln) else pd.DataFrame(columns=['id'])
_v = pd.to_numeric(Bn['Valor Bloqueio'], errors='coerce') if len(Bn) else None
Bw = pd.DataFrame({'id': Bn.ID.astype(str), 'idprocesso': Bn.k.map(pid), 'atualmentecom': Bn['Atualmente com'], 'classificacao': cls(Bn['Classificação']),
                   'databloqueio': dt(Bn['Data do Bloqueio']), 'criadoem': dt(Bn['Data do Bloqueio (Data de Criação)']),
                   'valorbloqueioassistencial': np.where(cls(Bn['Classificação']).str.upper().eq('NÃO ASSISTENCIAL'), np.nan, _v),
                   'valorbloqueionaoassistencial': np.where(cls(Bn['Classificação']).str.upper().eq('NÃO ASSISTENCIAL'), _v, np.nan),
                   'criadopor': 'relatório diário da PBL'}) if len(Bn) else pd.DataFrame(columns=['id'])
def junta(df0, dfn):
    dfn = dfn.reindex(columns=df0.columns)
    for c_ in df0.columns:
        if str(df0[c_].dtype).startswith('datetime'): dfn[c_] = pd.to_datetime(dfn[c_], errors='coerce').astype(df0[c_].dtype)
        elif pd.api.types.is_bool_dtype(df0[c_]) or not pd.api.types.is_numeric_dtype(df0[c_]):   # texto (object ou str do pandas 3)
            dfn[c_] = dfn[c_].map(lambda x: None if x is None or (isinstance(x, float) and np.isnan(x)) or x is pd.NaT else str(x)).astype(df0[c_].dtype)
        else: dfn[c_] = pd.to_numeric(dfn[c_], errors='coerce').astype(df0[c_].dtype)
    return pd.concat([df0, dfn], ignore_index=True)
L1, B1 = junta(L0, Lw), junta(B0, Bw)
assert L1.id.is_unique and B1.id.is_unique
for c_ in ['idprocesso', 'classificacao', 'atualmentecom', 'criadopor']:   # conferência: nenhum campo preenchido nos relatórios pode se perder ao juntar
    for w_, j_ in [(Lw, L1), (Bw, B1)]:
        if len(w_) and c_ in w_: assert j_.set_index('id').loc[w_.id, c_].notna().sum() == w_[c_].notna().sum(), 'campo perdido ao juntar: ' + c_
assert P1.set_index('id').loc[Pn.id, 'numeroprocessoprincipal'].notna().all() if len(Pn) else True
for t, df_ in [('liminares', L1), ('bloqueios', B1), ('processos', P1)]: df_.to_parquet(os.path.join(PR, t, data + '.parquet'), index=False)
DI[data] = {'base': base, 'zips': zips, 'novas_liminares': int(len(Ln)), 'novos_bloqueios': int(len(Bn)), 'valor_novos_bloqueios': round(float(_v.sum()) if _v is not None else 0, 2),
            'processos_novos_na_pbl': len(ks_novos), 'id_max_base': {'liminar': mx(L0), 'bloqueio': mx(B0)}, 'gerado': datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}
json.dump(DI, open(DJ, 'w'), ensure_ascii=False, indent=1)
print(json.dumps(DI[data], ensure_ascii=False))
