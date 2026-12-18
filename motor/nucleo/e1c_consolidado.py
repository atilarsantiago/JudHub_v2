# Passos 1 a 3 lendo da PASTA CONSOLIDADA (C:\00_DADOS_JUDICIALIZACAO\prontas) em vez dos arquivos brutos.
# Gera os mesmos andam.pkl, req.pkl, garant.pkl, pbl_tabelas.pkl, planilha.pkl e info_*.json que e1, e2a e e3.
# Depois segue igual: e2b_pbl_caminhos.py, e4_casos.py, e5, e6.
# A planilha vem do original em brutas\<data> (ver nota no fim).
# uso: python3 e1c_consolidado.py PASTA_CONSOLIDADA PASTA_TRABALHO [--pbl AAAA-MM-DD] [--projuris AAAA-MM-DD] [--planilha AAAA-MM-DD]
#      sem data = a mais recente que estiver no catálogo. Antes, 1x por sessão: bash PASTA_CONSOLIDADA/codigo/instalar.sh
import sys, os, json, time, argparse
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import glob, pandas as pd, numpy as np, duckdb
from listas_foto import EVENTOS, REQ_TIPOS   # JudHub: eram eventos.txt e req_tipos.txt
from comum import data_br, grava_json
from regras import classe_evento, DEFS
ap = argparse.ArgumentParser(); ap.add_argument('D'); ap.add_argument('W')
for k in ['pbl', 'projuris', 'planilha']: ap.add_argument('--' + k)   # JudHub: D = pasta prontas/ da rodada; --planilha = o arquivo .xlsx (sem ele, usa o planilha.pkl que já estiver em W)
A = ap.parse_args(); D, W = A.D, A.W; t0 = time.time(); AQUI = os.path.dirname(os.path.abspath(__file__))
# JudHub: o catálogo é a própria pasta (era catalogo.csv e colunas.csv). Os dias que só têm relatório diário da PBL ficam fora: não têm passagens entre áreas
_dj = os.path.join(D, 'pbl', 'diarios.json'); DIARIOS = json.load(open(_dj, encoding='utf-8')) if os.path.exists(_dj) else {}
cat = pd.DataFrame([{'fonte': f_, 'tabela': t_, 'data_base': os.path.basename(p_)[:10], 'arquivo_pronto': os.path.relpath(p_, D).replace(os.sep, '/')}
                    for f_ in ('projuris', 'pbl') for t_ in os.listdir(os.path.join(D, f_)) if os.path.isdir(os.path.join(D, f_, t_))
                    for p_ in glob.glob(os.path.join(D, f_, t_, '????-??-??.parquet')) if not (f_ == 'pbl' and os.path.basename(p_)[:10] in DIARIOS)])
db = duckdb.connect(); db.execute("SET memory_limit='1200MB'"); db.execute('SET threads=1; SET preserve_insertion_order=true')   # JudHub: ordem fixa (era 2 núcleos)
db.execute(f"SET temp_directory='{os.environ['JUDHUB_MOTOR_TMP']}'")   # JudHub: temporários na pasta do comando

def escolhe(fonte, tabelas, data):
    "Data-base mais recente (ou a pedida) em que TODAS as tabelas existem."
    c = cat[(cat.fonte == fonte) & cat.tabela.isin(tabelas)]
    ok = c.groupby('data_base').tabela.nunique(); ok = sorted(ok[ok == len(set(tabelas))].index)
    assert ok or fonte == 'projuris', f'{fonte}: catálogo sem {tabelas}'
    if fonte == 'projuris' and not data:   # JudHub: com a API, cada tabela do ProJuris tem a sua data (garantias vão só até a última leitura inteira)
        u = c.sort_values('data_base').drop_duplicates('tabela', keep='last'); assert len(u) == len(set(tabelas)), f'{fonte}: faltam tabelas {tabelas}'
        return u.data_base.max(), {r.tabela: r for r in u.itertuples()}
    d = data or ok[-1]; assert d in ok, f'{fonte}: data {d} não está completa no catálogo (há {ok})'
    return d, {r.tabela: r for r in c[c.data_base == d].itertuples()}
def faixa(s):
    "Data tipada -> só o dia; ano fora do que o leitor antigo aceita (ex.: 3036 digitado errado) fica vazio, como no e1."
    s = pd.to_datetime(s, errors='coerce'); ok = (s >= pd.Timestamp('1677-09-22')) & (s <= pd.Timestamp('2262-04-11'))
    return pd.to_datetime(s.where(ok).dt.normalize()).astype('datetime64[ns]')
def arq(r): return os.path.join(D, r.arquivo_pronto)
def origem(r): return {'pasta_consolidada': r.arquivo_pronto, 'data_base': r.data_base}   # JudHub: sem os dados do catálogo

# ---------- ProJuris (mesmos filtros do e1)
dpj, R = escolhe('projuris', ['andamentos', 'requisicoes', 'garantias'], A.projuris)
EVS = list(EVENTOS)
TPS = list(REQ_TIPOS)
DEF = list(DEFS)   # 12/12: lista de regras.py (inclui o evento antigo da NDI)
db.register('evs', pd.DataFrame({'e': EVS})); db.register('tps', pd.DataFrame({'e': TPS})); db.register('defs', pd.DataFrame({'e': DEF}))
fa = arq(R['andamentos'])
EVS += [e for (e,) in db.execute(f"SELECT DISTINCT trim(evento) FROM '{fa}' WHERE evento IS NOT NULL").fetchall() if classe_evento(e)]   # 12/12: eventos que encerram ou cumprem
db.execute(f"CREATE TEMP TABLE pastas AS SELECT DISTINCT trim(pasta) p FROM '{fa}' WHERE trim(evento) IN (SELECT e FROM defs)")
n_and = db.execute(f"SELECT count(*) FROM '{fa}'").fetchone()[0]
a = db.execute(f"""SELECT trim(numero_atual_sem_mascara) cnj, trim(pasta) pasta, trim(serial_import) serial, data, data_de_cadastro data_cad, coalesce(trim(evento),'') evento, trim(realizado) realizado
  FROM '{fa}' WHERE trim(pasta) IN (SELECT p FROM pastas) AND (trim(evento) IN (SELECT e FROM evs) OR starts_with(trim(evento), 'Judicialização'))""").df()
for c in ['data', 'data_cad']: a[c] = faixa(a[c])
a.to_pickle(os.path.join(W, 'andam.pkl'))
fr = arq(R['requisicoes'])
n_req = db.execute(f"SELECT count(*) FROM '{fr}'").fetchone()[0]
r = db.execute(f"""SELECT trim(numero_atual_sem_mascara) cnj, trim(pasta) pasta, data_da_requisicao data_req, data_de_cadastro data_cad, trim(historico_atual) hist_atual,
  trim(status_2) status_req, coalesce(trim(tipo_requisicao),'') tipo_req FROM '{fr}'
  WHERE trim(pasta) IN (SELECT p FROM pastas) AND (coalesce(trim(tipo_requisicao),'') IN (SELECT e FROM tps) OR upper(coalesce(tipo_requisicao,'')) LIKE '%JUDICIALIZA%')""").df()
for c in ['data_req', 'data_cad']: r[c] = faixa(r[c])
r['hist_atual'] = data_br(r.hist_atual)
r.to_pickle(os.path.join(W, 'req.pkl'))
fg = arq(R['garantias'])
g = db.execute(f"""SELECT pasta "Pasta", garantia "Garantia", tipo_de_bloqueio "Tipo de Bloqueio", bloqueio_classificacao "Bloqueio Classificacao",
  data_de_inclusao_inicio_da_vigencia "Data de Inclusão/Início da Vigência", data_liberacao "Data Liberação", valor_da_garantia "Valor da Garantia", data_de_cadastro "Data de cadastro", identificador_de_garantias "Identificador de Garantias", numero_do_documento "Numero do Documento" FROM '{fg}'""").df()
g.to_pickle(os.path.join(W, 'garant.pkl'))   # datas e valor já tipados: o e4 aceita os dois formatos
n_pastas = db.execute('SELECT count(*) FROM pastas').fetchone()[0]
# natureza do processo (mesma regra do painel gerencial), pela base de processos do ProJuris mais recente
dpr, RP = escolhe('projuris', ['processos'], None)
nat = db.execute(f"""SELECT DISTINCT trim(pasta) pasta, CASE WHEN natureza IS NULL THEN 'Não informada' WHEN natureza ILIKE 'C_vel' THEN 'Cível' WHEN natureza ILIKE '%trabalh%' THEN 'Trabalhista'
  WHEN natureza ILIKE 'Tribut%' THEN 'Tributária' WHEN natureza ILIKE '%ANS%' THEN 'Regulatória (ANS)' WHEN natureza = 'Criminal' THEN 'Criminal' ELSE 'Outras' END natureza,
  coalesce(nullif(trim(uf_foro), ''), '?') uf, coalesce(nullif(trim(tipo_de_demanda_n3), ''), 'NÃO INFORMADO') tema, coalesce(nullif(trim(motivo_n2), ''), 'NÃO INFORMADO') motivo,
  CASE grupo_contabilidade WHEN '31' THEN 'Hapvida' WHEN '1277' THEN 'NDI' ELSE 'Outra' END operacao,
  CASE WHEN tem_aplicacao_de_multa = 'Sim' OR coalesce(valor_da_multa, 0) > 0 THEN 'Sim' ELSE 'Não' END multa,
  CASE WHEN status ILIKE 'Encerr%' THEN 'Encerrada' ELSE 'Ativa' END pasta_status
  FROM '{arq(RP['processos'])}' WHERE pasta IS NOT NULL""").df().drop_duplicates('pasta')   # 15/12: + UF, tema (n3), motivo (n2), operação, multa, situação da pasta
nat.to_pickle(os.path.join(W, 'natureza.pkl'))
info = {'andamentos': {**origem(R['andamentos']), 'linhas': n_and, 'ultimo_cadastro': str(a.data_cad.max().date())},
        'requisicoes': {**origem(R['requisicoes']), 'linhas': n_req}, 'garantias': {**origem(R['garantias']), 'linhas': len(g)},
        'pastas_com_deferimento': n_pastas, 'natureza_de': origem(RP['processos']), 'lido_de': 'pasta consolidada'}
grava_json(info, os.path.join(W, 'info_projuris.json')); print('ProJuris', dpj, {k: v['linhas'] for k, v in info.items() if isinstance(v, dict) and 'linhas' in v}, round(time.time() - t0), 's')

# ---------- PBL: volta aos nomes originais das colunas e ao formato do e2a (texto; datas como número de série do Excel)
dpbl, R = escolhe('pbl', ['liminares', 'bloqueios', 'transacoes', 'processos'], A.pbl)
EXIGE = {'liminares': ['ID','IdProcesso','Classificacao','TipoSolicitacao','TipoMarcacao','StatusOperacional','AtualmenteCom','PrazoCumprimentoHoras','MotivoLiminarEncerrada'],
         'bloqueios': ['ID','IdProcesso','Classificacao','TipoSolicitacao','TipoMarcacao','StatusOperacional','AtualmenteCom'],
         'transacoes': ['ID','IdLiminar','IdBloqueio','DataEnvio','PerfilOrigem','PerfilDestino','Devolvido'],
         'processos': ['ID','NumeroProcessoPrincipal']}
T = {}
for k, cols in EXIGE.items():
    tem = {x[0] for x in db.execute(f"DESCRIBE SELECT * FROM '{arq(R[k])}'").fetchall()}   # JudHub: a coluna é o nome original em minúsculas (era colunas.csv)
    de = {c: c.lower() for c in cols}; falta = [c for c in cols if de[c] not in tem]
    assert not falta, f'PBL {k}: faltam colunas {falta}'
    df = db.execute(f"SELECT {', '.join(de[c] for c in cols)} FROM '{arq(R[k])}'").df(); df.columns = cols
    for c in cols:
        s = df[c]
        if pd.api.types.is_datetime64_any_dtype(s):   # data tipada -> número de série (como vem do Excel)
            df[c] = ((s - pd.Timestamp('1899-12-30')) / pd.Timedelta(days=1)).map(lambda v: repr(v) if pd.notna(v) else np.nan)
        elif pd.api.types.is_numeric_dtype(s): df[c] = s.map(lambda v: (str(int(v)) if float(v).is_integer() else repr(v)) if pd.notna(v) else np.nan)
        else: df[c] = s.where(s.isna(), s.astype(str).str.replace('\n', ' ').str.replace('\r', ' ').str.replace(';', ','))
    df = df.astype(object).where(df.notna(), np.nan)
    T[k] = df.replace(['', 'NULL', 'null', 'N/A', 'NA', 'nan', 'None'], np.nan)
pd.to_pickle({'T': T, 'info': origem(R['transacoes'])}, os.path.join(W, 'pbl_tabelas.pkl'))
print('PBL', dpbl, {k: len(v) for k, v in T.items()}, round(time.time() - t0), 's')

# ---------- Planilha da Judicialização: lê o ORIGINAL guardado em brutas\<data> com o próprio e3 (7 s).
# Motivo: a versão "pronta" converte também datas digitadas como texto (ex.: conclusão "17/11/2026"), e o painel
# só considera células de data de verdade. Usar a pronta mudaria ~150 casos: fica para decisão do Atila.
import subprocess
# JudHub: o arquivo vem do comando (a cópia que a fonte "Planilha da Judicialização" guardou); sem ele, vale o planilha.pkl já lido dessa mesma cópia
if A.planilha: subprocess.run([sys.executable, os.path.join(AQUI, 'e3_planilha.py'), A.planilha, W], check=True)
assert os.path.exists(os.path.join(W, 'planilha.pkl')) and os.path.exists(os.path.join(W, 'info_planilha.json')), 'Planilha: nenhuma leitura'
print('Planilha', round(time.time() - t0), 's')
