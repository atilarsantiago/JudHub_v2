"""Converte uma base bruta (CSV do ProJuris ou XLSX da PBL/planilhas) para o formato rápido (Parquet).

Uso:
  python3 converter.py ENTRADA FONTE TABELA DATA_BASE [--aba NOME_DA_ABA] [--zip-membro NOME.xlsx]
    ENTRADA    arquivo .csv, .xlsx ou .zip (zip: use --zip-membro para escolher o xlsx de dentro)
    FONTE      projuris | pbl | planilha | deliberacao | ...
    TABELA     nome curto da tabela (ex.: andamentos, liminares). Em xlsx com várias abas e sem --aba,
               cada aba vira FONTE/TABELA_<aba>.
    DATA_BASE  AAAA-MM-DD: data em que a base foi extraída do sistema.

Grava em PASTA/prontas/FONTE/TABELA/DATA_BASE.parquet (PASTA = pasta-mãe de codigo/) e acrescenta uma linha
no catálogo (catalogo/catalogo.csv) e as colunas em catalogo/colunas.csv. Nunca altera a ENTRADA.

O que a conversão faz (sempre igual, para todas as bases):
- nomes de colunas sem acento, minúsculos, com _ (ex.: "Data de cadastro" -> data_de_cadastro); nomes
  repetidos ganham _2, _3; o nome original fica no catálogo de colunas.
- colunas de data (nome começa com "data" ou contém "modificacao"/"vencimento"/"envio"/"prazo" etc.) viram
  data: aceita dd/mm/aaaa, dd/mm/aaaa hh:mm, AAAA-MM-DD..., e número de série do Excel. Se algum texto
  preenchido não for data, a coluna original fica também, com sufixo _texto, e o catálogo avisa.
- colunas de valor em reais ("R$ 1.234,56") viram número. Mesma regra do _texto se algo não converter.
- coluna chave_processo: só os dígitos do número do processo (CNJ), quando a base tem número de processo.
- textos vazios, "NULL", "#N/A" viram vazio.
"""
import sys, os, re, io, csv, json, time, zipfile, unicodedata, datetime as dt, argparse
sys.path.insert(0, os.path.expanduser('~/py'))
import duckdb, pyarrow as pa, pyarrow.parquet as pq

AQUI = os.path.dirname(os.path.abspath(__file__))
PASTA = os.path.dirname(AQUI)
VAZIO_SET = None
TMP = os.path.expanduser('~/conv_tmp'); os.makedirs(TMP, exist_ok=True)
VAZIOS = ['', 'NULL', 'null', '#N/A', 'N/A', 'n/a', 'NaN', 'nan', 'None', '<NA>']

VAZIO_SET = set(VAZIOS)

def nome(s, i):
    s = unicodedata.normalize('NFKD', str(s or '')).encode('ascii', 'ignore').decode().lower()
    s = re.sub(r'[^a-z0-9]+', '_', s).strip('_')
    if not s: s = f'coluna_{i+1}'
    if s[0].isdigit(): s = 'c_' + s
    return s

def nomes(orig):
    out, vistos = [], {}
    for i, o in enumerate(orig):
        n = nome(o, i); k = vistos.get(n, 0) + 1; vistos[n] = k
        out.append(n if k == 1 else f'{n}_{k}')
    return out

DATA_RE = re.compile(r'^(data|dt_|dta_)|_data$|_data_|modificacao|vencimento|^prazo_?data|dataenvio|datarecebimento|'
                     r'^data|criadoem|modificadoem|desde$|prazo_?final|^created|^modified|_em$|^inicio_da_vigencia|recebimento|conclusao')
VALOR_RE = re.compile(r'^(valor|montante|saldo)')
CHAVE_CAND = ['numero_atual_sem_mascara', 'numeroprocessoprincipal', 'numero_processo', 'numeroprocesso',
              'processo', 'n_processo', 'numero_do_processo', 'numero_atual_do_processo', 'numero_atual',
              'numero_do_processo_liminar', 'processo_principal']

def eh_data(c):
    return bool(DATA_RE.search(c)) and not re.search(r'(dias|horas|qtd|quantidade|usuario|por$|_por_|status|tipo)', c)

def L(c):
    "coluna (os textos vazios, NULL, #N/A... já viram vazio na leitura)"
    return f'"{c}"'

def expr_data(c):
    t = f'nullif(trim({L(c)}), \'\')'
    return (f"coalesce(try_strptime({t}, '%d/%m/%Y'), try_strptime({t}, '%d/%m/%Y %H:%M'), "
            f"try_strptime({t}, '%d/%m/%Y %H:%M:%S'), try_cast(left({t}, 19) AS TIMESTAMP), "
            f"CASE WHEN regexp_matches({t}, '^[0-9]{{4,5}}(\\.[0-9]+)?$') AND try_cast({t} AS DOUBLE) BETWEEN 20000 AND 80000 "
            f"THEN TIMESTAMP '1899-12-30' + to_microseconds(CAST(round(try_cast({t} AS DOUBLE) * 86400000000) AS BIGINT)) END)")

def expr_valor(c):
    t = f'nullif(trim(replace({L(c)}, \'R$\', \'\')), \'\')'
    return (f"CASE WHEN {t} LIKE '%,%' THEN try_cast(replace(replace({t}, '.', ''), ',', '.') AS DOUBLE) "
            f"ELSE try_cast({t} AS DOUBLE) END")

def con():
    c = duckdb.connect()
    c.execute(f"SET memory_limit='1200MB'; SET threads=4; SET temp_directory='{TMP}'; SET preserve_insertion_order=false")
    return c

# ---------- leitura de xlsx em fluxo (não carrega a planilha inteira na memória) ----------
from lxml import etree
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
RNS = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}'
def colidx(ref):
    m = re.match(r'([A-Z]+)', ref).group(1); n = 0
    for ch in m: n = n * 26 + ord(ch) - 64
    return n - 1

def abas_xlsx(zf):
    wb = etree.fromstring(zf.read('xl/workbook.xml'))
    rels = etree.fromstring(zf.read('xl/_rels/workbook.xml.rels'))
    alvo = {r.get('Id'): r.get('Target') for r in rels}
    out = []
    for s in wb.iter(NS + 'sheet'):
        t = alvo[s.get(RNS + 'id')].lstrip('/')
        out.append((s.get('name'), t if t.startswith('xl/') else 'xl/' + t))
    return out

def xlsx_para_parquet_bruto(zf, membro, destino, sst, cab_linha=1):
    """Escreve a aba como Parquet só com texto (todas as colunas VARCHAR). Devolve (nomes_originais, linhas).
    cab_linha: linha do Excel onde está o cabeçalho (as de cima são ignoradas; ex.: planilha operacional V7 = 2)."""
    writer = None; cab = None; buf = []; n = 0; larg = 0
    def flush():
        nonlocal writer
        if not buf: return
        cols = {f'c{i}': [r[i] if i < len(r) else None for r in buf] for i in range(larg)}
        tb = pa.table(cols, schema=pa.schema([(f'c{i}', pa.string()) for i in range(larg)]))
        if writer is None: writer = pq.ParquetWriter(destino, tb.schema, compression='zstd')
        writer.write_table(tb); buf.clear()
    for ev, row in etree.iterparse(zf.open(membro), tag=NS + 'row'):
        if cab_linha > 1 and int(row.get('r') or 0) < cab_linha:
            row.clear(); continue
        vals = {}
        for c in row.iter(NS + 'c'):
            v = c.find(NS + 'v'); t_ = c.get('t')
            if t_ == 'inlineStr': val = ''.join(c.itertext())
            elif v is None: continue
            elif t_ == 's': val = sst[int(v.text)]
            else: val = v.text or ''
            if val.strip() in VAZIO_SET: continue
            vals[colidx(c.get('r'))] = val
        row.clear()
        while row.getprevious() is not None: del row.getparent()[0]
        if not vals: continue
        if cab is None:
            larg = max(vals) + 1; cab = [vals.get(i, '') for i in range(larg)]
            continue
        buf.append([vals.get(i) for i in range(larg)]); n += 1
        if len(buf) >= 50000: flush()
    if cab is None: return None, 0
    flush()
    if writer is None:
        tb = pa.table({f'c{i}': pa.array([], pa.string()) for i in range(larg)})
        pq.write_table(tb, destino)
    else:
        writer.close()
    return cab, n

def ler_sst(zf):
    sst = []
    if 'xl/sharedStrings.xml' in zf.namelist():
        for ev, si in etree.iterparse(zf.open('xl/sharedStrings.xml'), tag=NS + 'si'):
            sst.append(''.join(t.text or '' for t in si.iter(NS + 't'))); si.clear()
    return sst

# ---------- conversão tipada (igual para csv e xlsx) ----------
def tipar_e_gravar(c, fonte_sql, orig, cols, saida):
    """fonte_sql: expressão FROM que devolve as colunas já com os nomes `cols`, tudo texto."""
    # tabelas muito largas (ex.: ProJuris 177 campos) usam menos memória com menos linhas de execução
    if len(cols) > 80: c.execute('SET threads=2')
    # 1) limpa vazios
    # (a limpeza vai dentro de cada expressão, para o leitor só abrir as colunas que cada passo usa)
    c.execute(f'CREATE OR REPLACE TEMP VIEW src AS SELECT * FROM {fonte_sql}')
    datas = [n for n in cols if eh_data(n)]; valores = [n for n in cols if VALOR_RE.search(n) and n not in datas]
    # 2) conta o que não converte (uma passada)
    falhas = {}
    if datas or valores:
        partes = [f'count(*) FILTER (WHERE ({L(n)}) IS NOT NULL AND ({expr_data(n)}) IS NULL) AS "d:{n}"' for n in datas]
        partes += [f'count(*) FILTER (WHERE ({L(n)}) IS NOT NULL AND ({expr_valor(n)}) IS NULL) AS "v:{n}"' for n in valores]
        partes += [f'count({L(n)}) AS "p:{n}"' for n in datas + valores]
        r = c.execute('SELECT ' + ', '.join(partes) + ' FROM src').fetchone()
        nomes_r = [d[0] for d in c.description]; R = dict(zip(nomes_r, r))
        for n in datas: falhas[n] = (R[f'd:{n}'], R[f'p:{n}'])
        for n in valores: falhas[n] = (R[f'v:{n}'], R[f'p:{n}'])
    # coluna que quase nunca converte não é data/valor: fica texto
    tipo = {}
    for n in datas + valores:
        f, p = falhas[n]
        if p == 0 or f / p > 0.5: tipo[n] = 'texto'
        else: tipo[n] = 'data' if n in datas else 'valor'
    sel, avisos = [], []
    for n in cols:
        if tipo.get(n) == 'data': sel.append(f'({expr_data(n)}) AS "{n}"')
        elif tipo.get(n) == 'valor': sel.append(f'({expr_valor(n)}) AS "{n}"')
        else: sel.append(f'({L(n)}) AS "{n}"')
        if tipo.get(n) in ('data', 'valor') and falhas[n][0] > 0:
            sel.append(f'({L(n)}) AS "{n}_texto"')
            avisos.append(f'{n}: {falhas[n][0]} de {falhas[n][1]} preenchidos não viraram {tipo[n]} (texto em {n}_texto)')
    chave = next((k for k in CHAVE_CAND if k in cols), None)
    if chave:
        sel.insert(0, f"nullif(regexp_replace({L(chave)}, '[^0-9]', '', 'g'), '') AS chave_processo")
    tmp = saida + '.parcial'
    rg = 200000 if len(cols) <= 80 else 25000
    if len(cols) > 80: c.execute('SET threads=1')
    c.execute(f"COPY (SELECT {', '.join(sel)} FROM src) TO '{tmp}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE {rg})")
    os.replace(tmp, saida)
    return tipo, avisos, chave

def catalogar(c, saida, fonte, tabela, data_base, entrada, membro, orig, cols, tipo, avisos, chave, t0):
    cat = os.path.join(PASTA, 'catalogo'); os.makedirs(cat, exist_ok=True)
    linhas = c.execute(f"SELECT count(*) FROM '{saida}'").fetchone()[0]
    st = os.stat(entrada)
    reg = {'fonte': fonte, 'tabela': tabela, 'data_base': data_base, 'linhas': linhas, 'colunas': len(cols),
           'chave_processo_de': chave or '', 'arquivo_pronto': os.path.relpath(saida, PASTA),
           'mb_pronto': round(os.path.getsize(saida) / 1e6, 1), 'arquivo_origem': os.path.basename(entrada) + (f' > {membro}' if membro else ''),
           'mb_origem': round(st.st_size / 1e6, 1),
           'origem_modificado_em': dt.datetime.fromtimestamp(st.st_mtime, dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'),
           'convertido_em': dt.datetime.now(dt.timezone.utc).strftime('%Y-%m-%d %H:%M UTC'), 'segundos': round(time.time() - t0),
           'avisos': ' | '.join(avisos)}
    def grava(path, linhas_novas, chave_fn):
        antigos = []
        if os.path.exists(path):
            with open(path, encoding='utf-8-sig', newline='') as fh: antigos = list(csv.DictReader(fh, delimiter=';'))
        ks = {chave_fn(r) for r in linhas_novas}
        antigos = [r for r in antigos if chave_fn(r) not in ks]
        todos = antigos + linhas_novas
        campos = list(linhas_novas[0].keys())
        with open(path + '.parcial', 'w', encoding='utf-8-sig', newline='') as fh:
            w = csv.DictWriter(fh, campos, delimiter=';'); w.writeheader(); w.writerows(todos)
        os.replace(path + '.parcial', path)
    grava(os.path.join(cat, 'catalogo.csv'), [reg], lambda r: (r['fonte'], r['tabela'], r['data_base']))
    # colunas: tipo final, preenchimento, exemplo
    sch = c.execute(f"DESCRIBE SELECT * FROM '{saida}'").fetchall()
    partes = ', '.join(f'count("{s[0]}")' for s in sch)
    cnt = c.execute(f"SELECT {partes} FROM '{saida}'").fetchone()
    mapa = dict(zip(cols, orig))
    linhas_col = []
    for (n, t, *_), k in zip(sch, cnt):
        ex = c.execute(f'SELECT CAST("{n}" AS VARCHAR) FROM \'{saida}\' WHERE "{n}" IS NOT NULL LIMIT 1').fetchone()
        if n == 'chave_processo': no = f'(dígitos de {mapa.get(chave, chave)})'
        elif n in mapa: no = mapa[n]
        elif n.endswith('_texto') and n[:-6] in mapa: no = mapa[n[:-6]] + ' (texto original)'
        else: no = ''
        linhas_col.append({'fonte': fonte, 'tabela': tabela, 'data_base': data_base, 'coluna': n, 'nome_original': no,
                           'tipo': {'VARCHAR': 'texto', 'TIMESTAMP': 'data', 'DOUBLE': 'número'}.get(t, t),
                           'preenchido_%': round(100 * k / linhas, 1) if linhas else 0, 'exemplo': (ex[0][:60] if ex else '')})
    grava(os.path.join(cat, 'colunas.csv'), linhas_col, lambda r: (r['fonte'], r['tabela'], r['data_base'], r['coluna']))
    return reg

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('entrada'); ap.add_argument('fonte'); ap.add_argument('tabela'); ap.add_argument('data_base')
    ap.add_argument('--aba'); ap.add_argument('--zip-membro'); ap.add_argument('--linha-cabecalho', type=int, default=1)
    a = ap.parse_args()
    assert re.match(r'^\d{4}-\d{2}-\d{2}$', a.data_base), 'DATA_BASE deve ser AAAA-MM-DD'
    c = con(); ext = a.entrada.lower().rsplit('.', 1)[-1]
    def destino(tab):
        d = os.path.join(PASTA, 'prontas', a.fonte, tab); os.makedirs(d, exist_ok=True)
        return os.path.join(d, a.data_base + '.parquet')
    if ext == 'csv':
        t0 = time.time()
        with open(a.entrada, encoding='utf-8-sig', newline='') as fh: orig = next(csv.reader(fh, delimiter=';'))
        cols = nomes(orig)
        cfg = ', '.join(f"'{n}': 'VARCHAR'" for n in cols)
        fonte_sql = (f"read_csv('{a.entrada}', delim=';', header=true, quote='\"', escape='\"', columns={{{cfg}}}, "
                     f"all_varchar=true, encoding='utf-8', nullstr={VAZIOS!r})")
        tipo, avisos, chave = tipar_e_gravar(c, fonte_sql, orig, cols, destino(a.tabela))
        reg = catalogar(c, destino(a.tabela), a.fonte, a.tabela, a.data_base, a.entrada, None, orig, cols, tipo, avisos, chave, t0)
        print(json.dumps(reg, ensure_ascii=False)); return
    # xlsx (direto ou dentro de zip)
    if ext == 'zip':
        Z = zipfile.ZipFile(a.entrada)
        alvo = [n for n in Z.namelist() if os.path.basename(n) == a.zip_membro]
        assert len(alvo) == 1, f'não achei {a.zip_membro} no zip'
        zf = zipfile.ZipFile(io.BytesIO(Z.read(alvo[0]))); membro = a.zip_membro
    else:
        zf = zipfile.ZipFile(a.entrada); membro = None
    sst = ler_sst(zf)
    abas = abas_xlsx(zf)
    if a.aba: abas = [x for x in abas if x[0] == a.aba]; assert abas, f'aba {a.aba} não existe'
    for nome_aba, arq in abas:
        t0 = time.time()
        tab = a.tabela if (a.aba or len(abas) == 1) else f'{a.tabela}_{nome(nome_aba, 0)}'
        bruto = os.path.join(TMP, 'bruto.parquet')
        orig, n = xlsx_para_parquet_bruto(zf, arq, bruto, sst, a.linha_cabecalho)
        if orig is None: print('aba vazia:', nome_aba); continue
        cols = nomes(orig)
        fonte_sql = '(SELECT ' + ', '.join(f'c{i} AS "{n}"' for i, n in enumerate(cols)) + f" FROM '{bruto}')"
        tipo, avisos, chave = tipar_e_gravar(c, fonte_sql, orig, cols, destino(tab))
        reg = catalogar(c, destino(tab), a.fonte, tab, a.data_base, a.entrada,
                        ((membro + ' > ') if membro else '') + f'aba {nome_aba}', orig, cols, tipo, avisos, chave, t0)
        print(json.dumps(reg, ensure_ascii=False))
        os.remove(bruto)

if __name__ == '__main__':
    main()
