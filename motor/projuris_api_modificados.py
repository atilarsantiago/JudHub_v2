"""Registros MODIFICADOS no ProJuris, pela ordem de última modificação. SOMENTE LEITURA.

Teste ao vivo de 18/12/2026, em processo, garantia, liberação, quitação e lançamento:
- o filtro por última modificação é IGNORADO com o ctx; sem ele e com a data em DD/MM/AAAA, vale (ver FILTRADOS);
- a ordem decrescente por ULTIMA_MODIFICACAO funciona;
- os registros nunca modificados (data vazia) vêm todos primeiro: garantia 8.894, liberação 9.826, quitação 22.078,
  lançamento 83.529, os mesmos números da base local;
- depois desse bloco, a lista segue do modificado há menos tempo para trás.

Por dia mudam algumas centenas de garantias e alguns milhares de processos: em poucas páginas vêm as mudanças em
registros antigos, que antes só a releitura inteira (mais de 3 h por noite) trazia. A releitura inteira fica para o fim
de semana: ela ainda é a que tira da base o que foi apagado no ProJuris.

Como lê (buscar):
1. acha onde acaba o bloco sem data, por busca binária (cerca de 17 chamadas de 1 registro);
2. lê dali para trás, página a página. Cada página começa FOLGA_REGS antes do fim da anterior, para não pular nada se
   algum registro for apagado no meio;
3. para na página em que todos são de antes da MARCA menos FOLGA (1 h).

O que vem é sempre juntado à base, porque é o dado mais novo. A MARCA só anda quando a passada chega até ela: vira a
maior data vista no começo da passada. Mudança feita durante a leitura sobe para o topo, tem data maior e entra na
próxima passada. Uma passada que não termina por falta de tempo continua de onde parou na vez seguinte; as mudanças novas
entram no topo e empurram a lista para baixo, então nada fica para trás.
"""
import datetime as dt
import json
import os
import time

import numpy as np
import pandas as pd

from . import projuris_api as api

ORDEM = "ULTIMA_MODIFICACAO"
COL = "ultima-modificacao"
SERVICOS = ("garantia", "liberacao-garantia", "quitacao", "lancamento", "processo", "requisicao", "desdobramento")
ARQ_ESTADO = "modificados.json"
FOLGA = dt.timedelta(hours=1)
FOLGA_REGS = 5  # registros repetidos entre páginas (apagados no meio da leitura não abrem buraco)
DIAS_INICIAIS = 10  # 1ª passada: das mudanças dos 10 dias antes da mais nova que a base tem
# processos: a extração leu o trecho antigo de 15/12 19:04 a 16/12 10:05 e o recente depois (a mais nova da base é de
# 16/12 23:05): 2 dias para trás cobrem.
DIAS_INICIAIS_POR_SERVICO = {"processo": 2}
# Lidos só entre os modificados desde o dia da marca (filtro do ProJuris): todo processo tem data de modificação, o novo
# também, então o filtro traz novos e mudados. Medido ao vivo em 18/12: ~4,5 s por página (na tabela inteira, ~28 s).
FILTRADOS = {"processo", "requisicao", "desdobramento"}
MAX_PAGINAS = 3000
MAX_DIAS_SEM_INTEIRA = 9  # o atalho "desde a carga" vale até tantos dias depois dela (como a releitura inteira)


def arq_estado():
    return api.pasta() / ARQ_ESTADO


def estado():
    try:
        d = json.loads(arq_estado().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def _gravar_estado(s, v):
    d = estado()
    d[s] = v
    api.pasta().mkdir(parents=True, exist_ok=True)
    tmp = arq_estado().with_name(ARQ_ESTADO + ".parcial")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.replace(tmp, arq_estado())


def esquecer(s):
    """Sem passadas registradas para 's' (a base foi refeita do zero)."""
    if s in estado():
        _gravar_estado(s, {})


def _ts(v):
    """'2026-12-18 02:27:06.0' -> o mesmo texto sem a fração (compara como texto)."""
    if v is None or (not isinstance(v, str) and pd.isna(v)):
        return ""
    return str(v).strip()[:19]


def _arquivos_da_carga(s):
    """Os arquivos da extração completa de 's'. Os processos ficam de fora do atalho: a importação deles aceita uma
    pequena diferença com o total (não é uma carga exata); valem só com a releitura inteira."""
    p = api.pasta_extracao()
    return [p / f"estado_{s}.json", p / f"{s}.parcial.jsonl.gz", p / f"{s}.csv"]


def _identidade(arquivos):
    return [[x.name, x.stat().st_size, int(x.stat().st_mtime)] for x in arquivos if x.exists()]


def inicio_da_carga(s):
    """Quando começou a extração completa de 's' (criação dos arquivos dela na pasta da outra frente, só leitura)."""
    if s not in ("garantia", "liberacao-garantia", "quitacao", "lancamento"):
        return None
    try:
        arquivos = _arquivos_da_carga(s)
        if not all(x.exists() for x in arquivos):
            return None  # sem o parcial (criado no começo da leitura), a criação dos outros não diz quando começou
        st = [x.stat() for x in arquivos]
    except OSError:
        return None
    criado = min(getattr(x, "st_birthtime", x.st_ctime) for x in st)
    return dt.datetime.fromtimestamp(criado).strftime("%Y-%m-%d %H:%M:%S")


def registrar_carga(s):
    """Na importação da extração completa (projuris_api.importar_extracao): guarda o começo dela e a identidade dos
    arquivos, e recomeça as passadas de 's' (a primeira volta até antes da carga)."""
    if estado().get(s, {}).get("marca"):
        # já havia passadas sobre a base de antes: a importação mantém as versões dela (prevalece a base), então a
        # base não é a da extração nova; o atalho fica para a releitura inteira, e a cadeia das passadas continua
        return
    ini = inicio_da_carga(s)
    v = {"carga_desde": ini, "carga_arquivos": _identidade(_arquivos_da_carga(s))} if ini else {}
    _gravar_estado(s, v)


def _atalho_possivel(s, e, limite_da_passada=None, max_dias=MAX_DIAS_SEM_INTEIRA):
    """As condições do atalho que não dependem da conferência com o ProJuris (carga registrada, mesmos arquivos,
    cobertura desde antes dela, prazo)."""
    carga, cobre = e.get("carga_desde"), e.get("cobre_desde") or limite_da_passada
    if not (carga and cobre):
        return False
    try:
        if e.get("carga_arquivos") != _identidade(_arquivos_da_carga(s)):
            return False  # a extração foi refeita ou mexida: não é mais a da base
    except OSError:
        return False
    lim = (pd.Timestamp(carga) - FOLGA).strftime("%Y-%m-%d %H:%M:%S")
    return cobre <= lim and (dt.date.today() - pd.Timestamp(carga).date()).days <= max_dias


def em_dia_desde_a_carga(s, max_dias=MAX_DIAS_SEM_INTEIRA):
    """Dia até o qual a base de 's' equivale a uma releitura inteira sem esperar o fim de semana. Valem juntas:
    - a carga veio da extração completa (registrada na importação, com os mesmos arquivos ainda lá, de no máximo
      max_dias: depois disso, só com uma releitura inteira);
    - as passadas pelas modificações, emendadas, cobrem desde antes do começo dela (com a folga);
    - na última passada a posição da base confere com o ProJuris (nada apagado lá ficou aqui);
    - uma vez depois da carga, a amostra de posições conferiu (_amostra_confere);
    - nenhum empate grande de datas deixou a emenda das páginas incerta.
    None se alguma não valer."""
    e = estado().get(s, {})
    if not (e.get("total_confere") and e.get("amostra_ok") is True and e.get("completa_em")) or e.get("incerta"):
        return None
    if not _atalho_possivel(s, e, max_dias=max_dias):
        return None
    return em_dia(s)


def em_dia(s):
    """Dia (AAAA-MM-DD) até o qual a última passada completa cobre as mudanças: o dia em que ela começou (a cobertura
    vai até o topo lido no começo), ou None."""
    e = estado().get(s, {})
    q = e.get("iniciada_em") or e.get("completa_em")
    return q[:10] if q else None


def pelo_filtro(s):
    """'s' é lido pelo filtro de modificação (e a base tem a data)? Base ilegível: sim, para o erro aparecer só na
    leitura dela (buscar), e não antes de todas as tabelas."""
    import pyarrow.parquet as pq
    if s not in FILTRADOS or not api.arq_base(s).is_file():
        return False
    try:
        return (COL in pq.read_schema(api.arq_base(s)).names
                and bool((estado().get(s) or {}).get("marca") or _marca_inicial(s)))
    except Exception:  # noqa: BLE001
        return True


TOLERANCIA_TOTAL = 0.001  # processos a mais na base que no total do ProJuris (apagados lá): até 1 em mil
FALTA_TOTAL = 5  # e a menos: só os cadastrados entre a passada e a leitura do total (segundos depois)
DIAS_TOTAL = 2  # o total lido há mais tempo que isso não vale mais


def inicio_da_carga_processos():
    """Quando a outra frente começou a extração dos processos que foi importada (o começo do parcial), ou None."""
    try:
        st = (api.pasta_extracao() / "processo.parcial.jsonl.gz").stat()
    except OSError:
        return None
    return dt.datetime.fromtimestamp(getattr(st, "st_birthtime", st.st_ctime)).strftime("%Y-%m-%d %H:%M:%S")


def em_dia_pelo_filtro(s):
    """Dia até o qual a base de 's' (FILTRADOS) está em dia sem releitura inteira (a dos processos levaria mais de 12 h):
    as passadas, emendadas, cobrem desde antes do começo da extração, e o número de registros bate com o total do
    ProJuris lido no mesmo momento (_total_confere). None se alguma não valer.
    Limite: registros que a extração tivesse pulado e nunca mais mudaram só aparecem como falta no total se não houver
    apagados lá compensando, ou se passarem de FALTA_TOTAL. Os apagados no ProJuris ficam na base (tirá-los pede uma
    leitura inteira de uma vez só); passando da tolerância, deixa de estar em dia e o motor volta ao relatório."""
    e = estado().get(s, {})
    cobre, carga = e.get("cobre_desde"), e.get("carga_desde")
    if s not in FILTRADOS or not (cobre and carga and e.get("completa_em") and _total_confere(e)) or e.get("incerta"):
        return None
    if cobre > (pd.Timestamp(carga) - FOLGA).strftime("%Y-%m-%d %H:%M:%S"):
        return None
    return em_dia(s)


def _total_confere(e):
    """O total da tabela no ProJuris e as linhas da base, lidos juntos há pouco, batem? A mais, só os apagados lá (até a
    tolerância); a menos, quase nada: registro que falta aqui não volta pelo filtro se não for modificado."""
    total, linhas, em = e.get("total_geral"), e.get("linhas_no_total"), e.get("total_geral_em")
    if not (total and linhas and em) or (dt.date.today() - dt.date.fromisoformat(em)).days > DIAS_TOTAL:
        return False
    return -FALTA_TOTAL <= linhas - total <= max(20, TOLERANCIA_TOTAL * total)


def _total_geral(cli, s, est, livre=None):
    """O total da tabela inteira no ProJuris e as linhas da base no mesmo momento, uma vez por dia (de novo na passada
    seguinte se não bater); numa falha ficam os anteriores."""
    hoje = dt.date.today().isoformat()
    if est.get("total_geral_em") == hoje and _total_confere(est):
        return {}
    try:
        if livre:
            livre()
        cli.pagina(s, start=0, limite=1)
        return {"total_geral": cli.ultimo_total, "total_geral_em": hoje, "linhas_no_total": api._linhas(s)} \
            if cli.ultimo_total else {}
    except Exception:  # noqa: BLE001 — só a conferência; a passada já valeu
        return {}


def _juntar(s, novos, colunas_api):
    """Grava 'novos' na base (por chave, vale o novo). Colunas que só a carga inicial tinha ficam com o valor dela: o WS
    pode omitir um campo vazio num lote pequeno (o que a API já devolveu alguma vez fica vazio também aqui)."""
    k = api.chave(s)
    if s not in FILTRADOS:
        base = api.carregar(s)
        nova = api.upsert(s, base, novos)
        so_base = [c for c in base.columns if c not in colunas_api]
        if so_base:
            nova = nova.drop(columns=so_base).merge(base[[k] + so_base].astype("string"), on=k, how="left")
        api._gravar(s, nova)
        return
    # tabela grande (306 mil processos, 47 colunas; no pandas passa de 1 GB): no Arrow, de hora em hora
    import pyarrow as pa
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    destino = api.arq_base(s)
    t = pq.read_table(destino)
    df = api.upsert(s, None, novos)
    so_base = [c for c in t.column_names if c not in colunas_api]
    sai = pc.is_in(t[k], value_set=pa.array(df[k].tolist(), type=t.schema.field(k).type))
    if so_base:
        velhas = t.filter(sai).select([k] + so_base).to_pandas().astype("string")
        df = df.drop(columns=[c for c in so_base if c in df.columns]).merge(velhas, on=k, how="left")
    for c in df.columns:
        if c not in t.column_names:
            t = t.append_column(c, pa.nulls(t.num_rows, pa.large_string()))
    esquema = t.schema
    nt = pa.table({c: pa.array(df[c].astype(object).where(df[c].notna(), None).tolist() if c in df.columns
                               else [None] * len(df), type=esquema.field(c).type) for c in esquema.names}, schema=esquema)
    t = pa.concat_tables([t.filter(pc.invert(sai)), nt])
    t = t.take(pc.sort_indices(pc.cast(t[k], pa.int64())))
    parcial = destino.with_name(destino.name + ".parcial")
    pq.write_table(t, parcial)
    os.replace(parcial, destino)


def _marca_inicial(s):
    import pyarrow.parquet as pq
    a = api.arq_base(s)
    base = pd.read_parquet(a, columns=[COL]) if a.is_file() and COL in pq.read_schema(a).names else None
    v = base[COL].dropna().map(_ts) if base is not None else pd.Series(dtype=str)
    v = v[(v != "") & (v <= (dt.datetime.now() + FOLGA).strftime("%Y-%m-%d %H:%M:%S"))]  # sem datas no futuro
    if not len(v):
        return None
    dias = DIAS_INICIAIS_POR_SERVICO.get(s, DIAS_INICIAIS)
    marca = pd.Timestamp(v.max()) - pd.Timedelta(days=dias)
    carga = inicio_da_carga_processos() if s == "processo" else None
    if carga:  # algo mais novo já na base (a busca por ID) não encurta o período que a extração deixou por conferir
        marca = min(marca, pd.Timestamp(carga) - FOLGA)
    return marca.strftime("%Y-%m-%d %H:%M:%S")


def _pagina(cli, s, start, limite=api.POR_PAGINA, desde=None):
    """Registros da posição start na ordem decrescente por modificação (pela API, com renovação de sessão)."""
    return cli.pagina(s, start=start, decrescente=True, ordenar=ORDEM, limite=limite,
                      **({"mod_desde": desde} if desde is not None else {}))


def carga_parcial(s, registros, inicio_leitura, cobre_desde):
    """Começa a base de um dos PARCIAIS com 'registros' (todos os modificados desde 'cobre_desde', lidos a partir de
    'inicio_leitura'). As buscas seguintes continuam da mais nova. Só uma vez: com base já gravada, recusa."""
    if api.arq_base(s).is_file():
        raise api.DadosInconsistentes(f"{s}: a base já foi carregada")
    campos = list(api.CAMPOS[s])
    df = pd.DataFrame([{k: r.get(k, "") for k in campos} for r in registros], columns=campos).astype("string")
    if not len(df) or (df[COL].fillna("") == "").any():
        raise api.DadosInconsistentes(f"{s}: registros sem data de modificação (ou nenhum)")
    df = df[df[COL].map(_ts) >= cobre_desde]
    # nada depois do começo da leitura vira marca: o que mudou durante ela vem na busca seguinte
    marca = min(df[COL].map(_ts).max(), pd.Timestamp(inicio_leitura).strftime("%Y-%m-%d %H:%M:%S"))
    base = api.upsert(s, None, df)
    api._gravar(s, base)
    _gravar_estado(s, {"marca": marca, "cobre_desde": cobre_desde, "passada": None, "incerta": False,
                       "iniciada_em": pd.Timestamp(inicio_leitura).isoformat(timespec="seconds"),
                       "completa_em": dt.datetime.now().isoformat(timespec="seconds"), "colunas_api": campos})
    return len(base)


def _posicao_confere(cli, s):
    """A base tem exatamente os registros do ProJuris até o maior ID dela? Em ordem crescente de ID, a posição n-1 (n =
    linhas da base) tem de ser o maior ID da base e a posição n, vazia ou com ID maior. Um registro apagado lá (ou que
    falta aqui) abaixo do maior ID desloca a posição; os cadastrados depois (ID maior, ainda não buscados) não.
    Devolve (linhas, confere); qualquer falha conta como não conferido."""
    try:
        ids = pd.read_parquet(api.arq_base(s), columns=[api.chave(s)])[api.chave(s)].astype("int64")
        n, maior = len(ids), int(ids.max()) if len(ids) else 0
        del ids
        if not n:
            return 0, False
        regs = cli.pagina(s, start=n - 1, limite=2)
        k = api.chave(s)
        ok = bool(regs) and int(regs[0][k]) == maior and (len(regs) < 2 or int(regs[1][k]) > maior)
        return n, ok
    except Exception:  # noqa: BLE001 — a conferência é só a condição do atalho; a passada já está gravada
        return None, False


MAX_APAGADOS = 30  # mais que isso, espera a releitura inteira do fim de semana (cada um custa ~17 chamadas)


def _achar_apagados(cli, s, prazo_fim=None, livre=None, max_apagados=MAX_APAGADOS):
    """IDs da base que não existem mais no ProJuris (apagados lá depois da extração), por bissecção nas posições em
    ordem crescente de ID: enquanto nada foi apagado antes de p, o ID da posição p lá é o p-ésimo da base; o primeiro p
    em que não é marca um apagado (o ID lá é maior). Tira-o da conta e procura o próximo a partir dali.
    Devolve a lista (vazia: nada a tirar) ou None se não deu para concluir: sem tempo, falha de rede, mais de
    max_apagados, ou um registro lá que falta aqui (ID lá menor: não se resolve tirando, espera a releitura inteira)."""
    k = api.chave(s)
    try:
        ids = np.sort(pd.read_parquet(api.arq_base(s), columns=[k])[k].astype("int64").to_numpy())
        cache = {}

        def la(p):
            if p not in cache:
                if prazo_fim is not None and time.monotonic() > prazo_fim:
                    raise SemTempo()
                if livre:
                    livre()
                api._renovar_trava()
                r = cli.pagina(s, start=p, limite=1)
                cache[p] = int(r[0][k]) if r else None
            return cache[p]

        def confirmar(lo, vivos, no_fim):
            if lo == 0:
                return False  # lá não teria nada: não se tira a base inteira
            if prazo_fim is not None and time.monotonic() > prazo_fim:
                raise SemTempo()
            if livre:
                livre()
            api._renovar_trava()
            r = cli.pagina(s, start=lo - 1, limite=2)
            if not r or int(r[0][k]) != int(vivos[lo - 1]):
                return False
            if no_fim:
                return len(r) == 1 and cli.ultimo_total == lo
            return len(r) == 2 and int(r[1][k]) > int(vivos[lo])

        # piso dos apagados: lá o total só cresce com os novos; se já passa do máximo, desiste sem bissecção (auditoria)
        la(0)  # (a posição n-1 pode cair depois do fim lá, e a resposta vazia não traz o total)
        if cli.ultimo_total is not None and len(ids) - cli.ultimo_total > max_apagados:
            return None
        apagados, ini = [], 0
        while True:
            vivos = np.delete(ids, np.searchsorted(ids, apagados)) if apagados else ids
            n = len(vivos)
            if not n:
                return None
            fim = la(n - 1)
            if fim == int(vivos[-1]):
                return apagados  # as posições batem até o maior ID: nada mais apagado
            lo, hi = ini, n - 1  # o primeiro p em [lo, hi] em que lá != aqui (em hi não bate)
            while lo < hi:
                m = (lo + hi) // 2
                if la(m) == int(vivos[m]):
                    lo = m + 1
                else:
                    hi = m
            v = la(lo)
            if v is not None and v < int(vivos[lo]):
                return None  # lá tem um registro que falta aqui: tirar não resolve
            # confirma numa leitura nova (resposta vazia por engano ou registro apagado lá no meio da busca não tiram
            # nada): lá, a posição lo-1 é o vivos[lo-1] e a seguinte é maior que vivos[lo] (ou a tabela acaba ali)
            if not confirmar(lo, vivos, v is None):
                return None
            if v is None:  # lá acaba em lo (as anteriores batem): os daqui de lo em diante não existem mais lá
                apagados += [int(x) for x in vivos[lo:]]
            else:
                apagados.append(int(vivos[lo]))
            apagados.sort()
            if len(apagados) > max_apagados:
                return None
            ini = lo
            # o cache das posições >= lo foi lido com o registro apagado ainda na conta da base: continua valendo (lá
            # não mudou); a comparação é que passa a ser com a base sem ele
    except SemTempo:
        return None
    except Exception:  # noqa: BLE001 — rede, ProJuris ocupado ou erro daqui: não conclui, a base fica como está
        return None


def _tirar_apagados(s, apagados):
    """Tira da base os IDs apagados no ProJuris e guarda as linhas tiradas em projuris_api/apagados/ (não se perdem)."""
    k = api.chave(s)
    base = api.carregar(s)
    fora = base[k].astype("int64").isin(apagados)
    if not fora.any():
        return 0
    arq = api.pasta() / "apagados" / f"{s}_{dt.datetime.now():%Y%m%d_%H%M%S}.parquet"
    arq.parent.mkdir(parents=True, exist_ok=True)
    base[fora].to_parquet(arq, index=False)
    api._gravar(s, base[~fora].reset_index(drop=True))
    return int(fora.sum())


AMOSTRA_POSICOES = 200  # ~9 min a 2,6 s: na prática, de madrugada (a busca de hora em hora não tem esse tempo)


def _amostra_confere(cli, s, n_pontos=AMOSTRA_POSICOES, prazo_fim=None, livre=None):
    """Em ordem crescente de ID, o ID da posição p no ProJuris é o p-ésimo ID da base, em n_pontos posições espalhadas
    (quantis)? Pega o que a posição n-1 não vê: registro apagado lá durante a extração (a base ficou com ele e sem o
    vizinho que a extração pulou; a contagem até o maior ID não muda, mas o trecho entre os dois fica deslocado).
    Uma vez depois da carga. É uma amostra: um trecho deslocado mais curto que o espaço entre os pontos escapa (por
    isso o atalho vale só por MAX_DIAS_SEM_INTEIRA, até a releitura inteira do fim de semana).
    True/False: conferiu ou não; None: sem tempo, ProJuris ocupado ou falha de rede (tenta de novo depois)."""
    try:
        k = api.chave(s)
        ids = pd.read_parquet(api.arq_base(s), columns=[k])[k].astype("int64").sort_values().to_numpy()
        n = len(ids)
        if not n:
            return False
        for p in sorted({int(n * i / n_pontos) for i in range(n_pontos)} | {n - 1}):
            if prazo_fim is not None and time.monotonic() > prazo_fim:
                return None
            if livre:
                livre()
            api._renovar_trava()
            r = cli.pagina(s, start=p, limite=1)
            if not r:
                return None  # resposta vazia (às vezes vem): não decide; tenta de novo depois
            if int(r[0][k]) != int(ids[p]):
                return False  # só a diferença de ID decide que não confere
        return True
    except Exception:  # noqa: BLE001 — rede, ProJuris ocupado ou erro daqui: não decide
        return None


class SemTempo(Exception):
    pass


def _inicio_das_datas(cli, s, total, palpite=None, primeiro=None, prazo_fim=None, livre=None):
    """Primeira posição com data de modificação (antes dela, o bloco dos nunca modificados). 'primeiro': o registro
    da posição 0, já lido. Com o palpite da vez anterior, confere com 2 chamadas; só se mudou faz a busca binária.
    Cada chamada confere o prazo (SemTempo) e se o ProJuris continua livre."""
    def tem_data(p):
        if p == 0 and primeiro is not None:
            return not primeiro or bool(_ts(primeiro[0].get(COL)))
        if prazo_fim is not None and time.monotonic() > prazo_fim:
            raise SemTempo()
        if livre:
            livre()
        r = _pagina(cli, s, p, limite=1)
        return not r or bool(_ts(r[0].get(COL)))
    if tem_data(0):  # sem bloco sem data (processos): nada a procurar
        return 0
    lo, hi = 0, max(1, total)
    if palpite is not None and 0 < palpite <= total:
        # o bloco sem data quase só cresce (cadastros novos): galopa a partir do palpite até achar data e faz a binária
        # só nesse trecho (~2·log2 do crescimento, em vez de ~17 chamadas)
        if tem_data(palpite):
            if not tem_data(palpite - 1):
                return palpite
            hi = palpite  # encolheu: o começo está antes
        else:
            lo, passo = palpite + 1, 1
            while True:
                p = min(palpite + passo, max(1, total))
                if tem_data(p):
                    hi = p
                    break
                lo = p + 1
                if p >= max(1, total):
                    hi = lo
                    break
                passo *= 2
    while lo < hi:
        m = (lo + hi) // 2
        if tem_data(m):
            hi = m
        else:
            lo = m + 1
    return lo


def _ler_empate(cli, s, desde, t, pos, prazo_fim=None, livre=None):
    """O grupo de registros com a mesma data 't' (alteração em lote) que enche a página, na lista filtrada: a ordem dentro
    dele pode mudar de uma chamada para outra, então lê o grupo inteiro e confere pela contagem (os IDs diferentes lidos
    = o tamanho do grupo pelas posições), repetindo até bater. Devolve ({id: registro}, posição depois do grupo,
    o grupo é o fim da lista?, páginas lidas). Se não bateu: ({o que veio: vale, só não fecha o grupo}, None, None, páginas)."""
    k, paginas, grupo, antes, veio = api.chave(s), 0, {}, None, {}
    for _ in range(6):
        p, ini, fim, total, mudou, no_fim = max(0, pos - 1), None, None, None, False, False
        while True:
            if prazo_fim is not None and time.monotonic() > prazo_fim:
                return veio, None, None, paginas
            if livre:
                livre()
            api._renovar_trava()
            regs = _pagina(cli, s, p, desde=desde)
            paginas += 1
            datas = [_ts(r.get(COL)) for r in regs]
            if not regs or not cli.ultimo_total or any(b > a for a, b in zip(datas, datas[1:])):
                break
            mudou = mudou or (total is not None and cli.ultimo_total != total)
            total = cli.ultimo_total
            if ini is None:
                if datas[0] <= t and p > 0:  # a lista subiu: o grupo começa antes daqui
                    pos = max(0, p - api.POR_PAGINA)
                    break
                ini = next((p + i for i, d in enumerate(datas) if d <= t), None)
            novos = {r[k]: r for r, d in zip(regs, datas) if d == t}
            if ini is not None and antes is not None and antes[0] != ini:
                grupo, antes = {}, None  # a lista andou: só vale o que for lido daqui em diante
            grupo.update(novos)
            veio.update(novos)
            menor = next((i for i, d in enumerate(datas) if d < t), None)
            if menor is not None:
                fim = p + menor
                break
            if p + len(regs) >= total:
                fim, no_fim = p + len(regs), True
                break
            if len(regs) < api.POR_PAGINA:
                break  # página curta no meio: resposta suspeita
            p += len(regs)
        if ini is None or fim is None or mudou or (antes is not None and antes != (ini, fim)):
            grupo, antes = {}, None
            continue
        antes = (ini, fim)
        if len(grupo) == fim - ini:
            return grupo, fim, no_fim, paginas
    return veio, None, None, paginas


def buscar(cli, s, prazo_fim=None, livre=None, max_paginas=MAX_PAGINAS, com_amostra=True):
    """Uma passada (ou a continuação dela) das mudanças de 's'. Devolve o resumo."""
    if not api.arq_base(s).is_file():
        return None
    est = estado().get(s) or {}
    marca = est.get("marca") or _marca_inicial(s)
    if not marca:
        return None  # a base não tem datas de modificação: esta tabela fica só com a releitura inteira
    limite = (pd.Timestamp(marca) - FOLGA).strftime("%Y-%m-%d %H:%M:%S")
    k = api.chave(s)
    lidos, paginas = {}, 0
    if livre:
        livre()
    # com o filtro, a lista só tem os modificados desde o dia do limite: sem bloco sem data e sem o resto da tabela
    desde = pd.Timestamp(limite).date() if pelo_filtro(s) else None
    primeiro = _pagina(cli, s, 0, limite=1) if desde is None else None  # o total da tabela vem em cada registro
    total = (cli.ultimo_total or 0) if desde is None else 0
    try:
        inicio = 0 if desde is not None else \
            _inicio_das_datas(cli, s, total, est.get("sem_data"), primeiro, prazo_fim, livre)
    except SemTempo:
        return {"lidos": 0, "mudados": 0, "paginas": 0, "completo": False, "marca": marca, "total": total,
                "aviso": "sem tempo para achar o começo: na próxima vez"}
    passada = est.get("passada") or {}
    agora_ini = dt.datetime.now().isoformat(timespec="seconds")
    # a última data e os últimos IDs lidos (da página anterior, ou da passada que parou): a página seguinte tem de
    # emendar neles (exclusões no meio sobem a lista e abririam buraco calado)
    ultima, ref_ids = None, set()
    if passada.get("marca") == marca and passada.get("start") is not None:
        start, topo = max(inicio, int(passada["start"])), passada["topo"]  # continua a passada que parou
        iniciada = passada.get("iniciada_em") or agora_ini
        ultima = passada.get("ultima")
        ref_ids = set(passada.get("ultimos_ids") or [])
    else:
        start, topo, iniciada = inicio, None, agora_ini
    recuos, primeira, grande = 0, True, bool(passada.get("grande")) if passada.get("marca") == marca else False
    incerta, incerta_em = bool(est.get("incerta")), est.get("incerta_em")
    # data no futuro (relógio errado num registro) não vira marca: travaria a marca lá e nada mais seria lido
    teto = (dt.datetime.now() + FOLGA).strftime("%Y-%m-%d %H:%M:%S")
    futuro = 0
    alcancou, aviso_fim, total_filtro, vazias = False, None, None, 0
    try:
        while paginas < max_paginas:
            if prazo_fim is not None and time.monotonic() > prazo_fim:
                break
            if livre:
                livre()
            api._renovar_trava()
            regs = _pagina(cli, s, start, **({"desde": desde} if desde is not None else {}))
            paginas += 1
            n_pag, n0 = len(regs), 0
            if desde is not None and primeira and passada.get("total_filtro"):
                # continuação: os modificados desde a parada entraram no começo e empurraram a lista; pula o que já leu
                # (se pular demais, a página não emenda e a leitura recua)
                cresceu, passada = (cli.ultimo_total or 0) - passada["total_filtro"], {}
                if start > inicio and cresceu >= api.POR_PAGINA:
                    start += cresceu - FOLGA_REGS
                    continue
            if desde is not None and not n_pag and start > inicio and not vazias:
                vazias += 1  # pode ser uma resposta vazia passageira: pergunta de novo uma vez
                continue
            if desde is not None and not n_pag and start > inicio:
                # a lista encolheu para antes daqui: recomeça do topo
                ultima, ref_ids, start, topo, iniciada, grande = None, set(), inicio, None, agora_ini, False
                aviso_fim = "a lista encolheu: a passada recomeçou"
                break
            total_filtro = cli.ultimo_total
            datas = [_ts(r.get(COL)) for r in regs]
            if primeira or not ultima:
                primeira = False
                # cadastro novo entre a procura do começo e esta página: o bloco sem data cresceu e empurrou a lista;
                # os sem data do começo desta página ficam de fora (não são mudanças)
                n0 = 0
                while n0 < len(datas) and not datas[n0]:
                    n0 += 1
                regs, datas = regs[n0:], datas[n0:]
            ids = [str(r.get(k, "")) for r in regs]
            # emenda: a página começa antes do grupo de datas iguais do fim da anterior (o passo abaixo garante isso),
            # então a 1ª data é maior que a última lida; só um grupo maior que a página aceita pelos IDs (incerta)
            if ultima and datas and not (datas[0] > ultima or (grande and ref_ids & set(ids))):
                # não emenda na página anterior (exclusões subiram a lista): recua até emendar
                if start > inicio and recuos < 40:
                    start, recuos, primeira = max(inicio, start - api.POR_PAGINA), recuos + 1, True
                    continue
                ultima, ref_ids, start, topo, iniciada = None, set(), inicio, None, agora_ini  # não emendou: do zero
                primeira, recuos, grande = True, 0, False
                aviso_fim = "a continuação não emendou: a passada recomeçou"
                continue
            if ultima and datas:
                recuos = 0  # emendou: o limite de recuos vale para cada emenda
            if any(not d for d in datas):
                raise api.DadosInconsistentes(f"{s}: registro sem data de modificação depois do bloco sem data")
            if any(b > a for a, b in zip(datas, datas[1:])):
                raise api.DadosInconsistentes(f"{s}: o ProJuris não devolveu em ordem de modificação")
            if topo is None and datas:
                validas = [d for d in datas if d <= teto]
                futuro += len(datas) - len(validas)
                topo = validas[0] if validas else None
            for r in regs:
                if str(r.get(k, "")).isdigit():
                    lidos[r[k]] = r
            if datas and datas[-1] < limite:
                alcancou = True  # passou da marca (menos a folga)
                break
            if desde is not None and n_pag < api.POR_PAGINA:
                # fim da lista filtrada, se a própria resposta confirmar (não há página seguinte para emendar). Com o
                # filtro, o registro da marca sempre volta: lista vazia é resposta suspeita, não "nada mudou"
                alcancou = bool(n_pag and cli.ultimo_total) and start + n_pag >= cli.ultimo_total
                if not alcancou:
                    aviso_fim = f"página curta sem bater com o total ({start}+{n_pag} x {cli.ultimo_total}): marca mantida"
                break
            if desde is not None and len(datas) - datas.index(datas[-1]) + 1 >= n_pag:
                grupo, depois, no_fim, n = _ler_empate(cli, s, desde, datas[-1], start + datas.index(datas[-1]), prazo_fim, livre)
                paginas += n
                lidos.update(grupo)
                if depois is None:
                    # a próxima começa do topo: as mudanças novas não esperam o grupo fechar (o que já veio está na base)
                    ultima, ref_ids, start, topo, iniciada, grande = None, set(), inicio, None, agora_ini, False
                    aviso_fim = "muitos registros com a mesma data e a lista mudando: marca mantida, tento de novo na próxima vez"
                    break
                if no_fim:
                    alcancou = True
                    break
                # a próxima página começa no último do grupo: emenda pelos IDs dele
                ultima, ref_ids, grande, start = datas[-1], set(map(str, grupo)), True, depois - 1
                continue
            passo = n_pag  # sem registro com data nesta página (só sem data do começo): anda a página inteira
            if datas:
                ultima, ref_ids = datas[-1], set(ids[-FOLGA_REGS:])
                empate = len(datas) - next(i for i in range(len(datas) - 1, -1, -1) if datas[i] != ultima) - 1 \
                    if any(d != ultima for d in datas) else len(datas)
                # a próxima começa antes do grupo de datas iguais do fim desta (a ordem dentro de um empate pode mudar
                # de uma chamada para outra: o grupo inteiro vem numa página só), num registro com data desta página
                grande = empate + 1 > len(datas) or empate + 1 >= n_pag  # o grupo enche o que tem data na página
                if grande:
                    passo = max(1, n0, n_pag - FOLGA_REGS)  # nunca de volta para dentro do bloco sem data
                    incerta, incerta_em = True, dt.date.today().isoformat()  # a mais recente vale (pm.em_dia)
                else:
                    passo = n_pag - min(max(FOLGA_REGS, empate + 1), len(datas))
            if not n_pag or n_pag < api.POR_PAGINA:
                # fim da tabela só se a própria resposta confirmar: posição + registros = total informado
                t = cli.ultimo_total if n_pag else total
                alcancou = bool(t) and start + n_pag >= t
                if not alcancou:
                    aviso_fim = f"página curta sem bater com o total ({start}+{n_pag} x {t}): marca mantida"
                break
            start += passo
    finally:
        # o que veio vale sempre (é o mais novo): junta à base, mesmo sem chegar à marca
        mudados = 0
        colunas_api = sorted(set(est.get("colunas_api") or []).union(*(r.keys() for r in lidos.values())))
        if lidos:
            # só o que é novo ou tem data de modificação maior que a guardada (a 1ª página vem sempre: não regrava
            # a base inteira toda hora à toa)
            import pyarrow.parquet as pq
            tem_col = COL in pq.read_schema(api.arq_base(s)).names
            guard = pd.read_parquet(api.arq_base(s), columns=[k, COL] if tem_col else [k])
            ult = dict(zip(guard[k].astype(str), guard[COL].map(_ts) if tem_col else [""] * len(guard)))
            del guard
            novos = [r for i, r in lidos.items() if i not in ult or _ts(r.get(COL)) > ult[i]
                     or (desde is not None and _ts(r.get(COL)) != ult[i])]  # data errada (futura) corrigida lá
            mudados = len(novos)
            if novos:
                _juntar(s, novos, colunas_api)
        agora = dt.datetime.now().isoformat(timespec="seconds")
        if alcancou:
            no_prazo = prazo_fim is None or time.monotonic() < prazo_fim
            geral = {}
            if desde is not None:  # a conferência da posição leria o fim da tabela em ordem de ID (lento): vale o total
                linhas, confere = None, False
                if no_prazo and s not in api.PARCIAIS:
                    geral = _total_geral(cli, s, est, livre)
                if not est.get("carga_desde") and s == "processo" and inicio_da_carga_processos():
                    geral["carga_desde"] = inicio_da_carga_processos()
            else:
                linhas, confere = _posicao_confere(cli, s) if no_prazo else (None, False)
            tirados = est.get("apagados_tirados", 0)
            if not confere and linhas and com_amostra and no_prazo and not incerta and _atalho_possivel(s, est, limite):
                # apagados lá depois da extração: acha por bissecção, tira da base (guardados à parte) e confere de novo
                ap = _achar_apagados(cli, s, prazo_fim=prazo_fim, livre=livre)
                if ap:
                    tirados += _tirar_apagados(s, ap)
                    linhas, confere = _posicao_confere(cli, s)
            amostra = est.get("amostra_ok")  # True/False: já conferida (uma vez por carga); None: ainda não
            if amostra is None and com_amostra and confere and no_prazo and not incerta \
                    and _atalho_possivel(s, est, limite):  # (não na busca de hora em hora: não cabe nos 120 s)
                amostra = _amostra_confere(cli, s, prazo_fim=prazo_fim, livre=livre)  # exclusões durante a extração
            # cobre_desde: as passadas emendam umas nas outras (cada uma vai até a marca da anterior, menos a folga):
            # desde a primeira, nenhuma mudança ficou de fora
            _gravar_estado(s, {**est, "marca": min(topo or marca, teto), "completa_em": agora, "iniciada_em": iniciada,
                               "passada": None, "sem_data": inicio, "colunas_api": colunas_api,
                               "cobre_desde": est.get("cobre_desde") or limite, "incerta": incerta,
                               "incerta_em": incerta_em, "amostra_ok": amostra,
                               "total": total, "linhas": linhas, "total_confere": confere,
                               "apagados_tirados": tirados, **geral})
        else:
            _gravar_estado(s, {**est, "marca": marca, "sem_data": inicio,
                               "colunas_api": colunas_api,
                               "passada": {"marca": marca, "start": start, "topo": topo, "iniciada_em": iniciada,
                                           "ultima": ultima, "ultimos_ids": sorted(ref_ids), "grande": grande,
                                           **({"total_filtro": total_filtro} if total_filtro else {})},
                               "incerta": incerta, "incerta_em": incerta_em})
    del primeiro
    return {"lidos": len(lidos), "mudados": mudados, "paginas": paginas, "completo": alcancou, "marca": marca,
            "sem_data": inicio, "total": total,
            **({} if alcancou else {"aviso": aviso_fim or "não cheguei à marca: continuo na próxima vez"}),
            **({"datas_no_futuro": futuro} if futuro else {})}
