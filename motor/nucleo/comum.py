# Funções comuns do painel de auditoria. Não guarda dados.
import pandas as pd, numpy as np, os, json, hashlib, re, datetime as dt
from regras import FERIADOS   # cópia de C:\00_DADOS_JUDICIALIZACAO\codigo\regras.py (mesmas regras do painel gerencial)

def bd(a, b):
    "Dias úteis entre duas séries de datas, sem fins de semana nem feriados nacionais/Carnaval/Corpus Christi (12/12; NaN se faltar alguma)."
    m = a.notna() & b.notna(); out = pd.Series(np.nan, index=a.index)
    out[m] = np.busday_count(a[m].values.astype('datetime64[D]'), b[m].values.astype('datetime64[D]'), holidays=FERIADOS)
    return out

def data_br(s):
    "Converte texto dd/mm/aaaa (com ou sem espaço) em data."
    return pd.to_datetime(s.astype('string').str.strip(), format='%d/%m/%Y', errors='coerce')

def data_pbl(s):
    "Datas da PBL podem vir como número de série do Excel ou como texto ISO."
    n = pd.to_numeric(s, errors='coerce')
    a = pd.to_datetime(n, unit='D', origin='1899-12-30')
    b = pd.to_datetime(s.where(n.isna()).astype('string').str[:19], errors='coerce')
    return a.fillna(b)

def assinatura(path):
    st = os.stat(path)
    return {'arquivo': os.path.basename(path), 'bytes': st.st_size,
            'modificado': dt.datetime.utcfromtimestamp(st.st_mtime).strftime('%Y-%m-%d %H:%M UTC')}

def data_do_arquivo(path):
    "Data (horário de Brasília) em que o arquivo foi gerado/baixado."
    return (dt.datetime.utcfromtimestamp(os.stat(path).st_mtime) - dt.timedelta(hours=3)).strftime('%Y-%m-%d')

def versao_codigo(pasta):
    h = hashlib.sha1()
    for f in sorted(os.listdir(pasta)):
        if f.endswith('.py'): h.update(open(os.path.join(pasta, f), 'rb').read())
    return h.hexdigest()[:10]

def grava_json(obj, path):
    json.dump(obj, open(path, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
