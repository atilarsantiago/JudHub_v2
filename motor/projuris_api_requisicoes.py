"""Requisições pela API do ProJuris (RequisicaoWS), SOMENTE LEITURA: completam três relatórios do ProJuris com o que foi
cadastrado ou mudou depois deles: requisições por processo, movimentação financeira e requisições financeiras.

A tabela tem mais de 1,4 milhão de registros: a base aqui guarda só as requisições modificadas desde DESDE (guardado no
estado), lidas pelo filtro de modificação (projuris_api_modificados, como os processos: toda requisição tem data de
modificação, a nova também). Na rodada, cada relatório sai com a linha da API no lugar da linha da mesma requisição
(só nas colunas do de/para) e com as requisições cadastradas do dia do relatório em diante. Requisição apagada no
ProJuris depois do relatório continua contando até o relatório seguinte.

De/para conferido em 18/12/2026 (19.693 requisições mudadas desde 14/12 x relatórios de 15/12): tipo, pasta, título,
conta razão, data efetiva, número do documento e valor do bloqueio 100% iguais; valor 99,2%; tipo de pagamento 99,8%
(o resto mudou depois do relatório).
"""
import datetime as dt
import os
from pathlib import Path

import pandas as pd

from . import projuris_api as api
from . import projuris_api_modificados as md

S = "requisicao"
NOME_NO_MOTOR = "ProJuris (API): requisições no motor"
MAX_DIAS = 2  # base parada há mais que isto: fica o relatório
MIN_IGUAIS = 0.97  # por coluna, nas requisições que estão nos dois (o resto mudou depois do relatório)
MAX_DIF_DIA = 0.05  # cadastradas no dia anterior ao relatório: diferença máxima de contagem (fração; no mínimo 20)
MIN_CASADAS = 30  # sem isto nos dois, não há o que conferir
MEMORIA_DUCKDB = "1500MB"
STATUS = {"A": "Aguardando aprovação", "C": "Cancelada", "E": "Aguardando execução", "I": "Aguardando Informações",
          "Q": "Em requisição", "R": "Reprovada", "X": "Executada", "Z": "Finalizada"}
FINAIS = ("FINALIZADA", "CANCELADA")  # não voltam atrás: nos dois têm de estar iguais
SO_DIGITOS = ("numero_atual_sem_mascara", "chave_processo")
# coluna do relatório: campo da API. Só as colunas que o motor usa (as outras ficam como no relatório; vazias nas novas)
COMUNS = {"numero_requisicao": "numero-requisicao", "tipo_requisicao": "id-tipo-requisicao-titulo",
          "data_de_cadastro": "data-cadastro", "data_da_requisicao": "data-cadastro"}
TABELAS = {
    "requisicoes": {**COMUNS, "pasta": "pasta-detail", "numero_atual_sem_mascara": "id-processo-req-num-des-atu",
                    "chave_processo": "id-processo-req-num-des-atu", "status_2": "status",
                    "historico_atual": "data-historico-atual-rule", "ultima_modificacao": "ultima-modificacao",
                    "unidade_organizacional": "id-unidade-organizacional-nome"},
    "movimentacao_financeira": {**COMUNS, "titulo": "titulo", "detalhes": "instrucao", "status": "status",
                                "conta_razao": "contarazao", "data_efetiva": "data-efetiva",
                                "data_de_lancamento": "data-lan", "data_do_documento": "data-doc",
                                "numero_do_documento": "nr-documento", "referencia": "referencia", "moeda": "moeda",
                                "valor": "valor", "valor_bloqueio": "valor-ordem-mf"},
    "requisicoes_financeiras": {**COMUNS, "status": "status", "tipo_de_pagamento": "id-obrigacao-custom-nome",
                                "valor": "valor", "valor_bloqueio": "valor-ordem-mf",
                                "data_de_lancamento_sap": "data-lanca-financ", "data_efetiva": "data-efetiva",
                                "numero_do_documento": "nr-documento", "registro_sap": "registro-sap-financ"},
}
# não mudam (ou quase) depois do cadastro: a conferência compara estas, onde o relatório tem valor
CONFERIR = {
    "requisicoes": ("pasta", "tipo_requisicao", "data_de_cadastro", "numero_atual_sem_mascara"),
    "movimentacao_financeira": ("titulo", "tipo_requisicao", "data_de_cadastro", "data_efetiva", "conta_razao",
                                "numero_do_documento", "valor_bloqueio"),
    "requisicoes_financeiras": ("tipo_requisicao", "data_de_cadastro", "tipo_de_pagamento", "valor",
                                "data_de_lancamento_sap"),
}
CAMPOS = tuple(dict.fromkeys(["id-requisicao", md.COL] + [a for t in TABELAS.values() for a in t.values()]))


def desde():
    """Primeiro dia inteiro de mudanças que a base tem, ou None."""
    return (md.estado().get(S) or {}).get("cobre_desde")


def tem_base():
    return api.arq_base(S).is_file() and bool(desde())


def carga_inicial(registros, inicio_leitura, cobre_desde):
    """Grava a base com 'registros' (todos os modificados desde 'cobre_desde', lidos a partir de 'inicio_leitura'). As
    buscas seguintes continuam da mais nova. Só uma vez: com base já gravada, recusa."""
    if tem_base():
        raise api.DadosInconsistentes("a base de requisições já foi carregada")
    df = pd.DataFrame([{k: r.get(k, "") for k in CAMPOS} for r in registros], columns=list(CAMPOS)).astype("string")
    if not len(df) or (df[md.COL].fillna("") == "").any():
        raise api.DadosInconsistentes("requisições sem data de modificação (ou nenhuma)")
    df = df[df[md.COL].map(md._ts) >= cobre_desde]
    agora = dt.datetime.now()
    # nada depois do começo da leitura vira marca: o que mudou durante ela vem na busca seguinte
    marca = min(df[md.COL].map(md._ts).max(), pd.Timestamp(inicio_leitura).strftime("%Y-%m-%d %H:%M:%S"))
    base = api.upsert(S, None, df)
    api._gravar(S, base)
    md._gravar_estado(S, {"marca": marca, "cobre_desde": cobre_desde, "passada": None, "incerta": False,
                          "iniciada_em": pd.Timestamp(inicio_leitura).isoformat(timespec="seconds"),
                          "completa_em": agora.isoformat(timespec="seconds"), "colunas_api": list(CAMPOS)})
    return len(base)


def _quote(v):
    return "'" + str(v).replace("'", "''") + "'"


def _conexao(pasta_tmp):
    import duckdb
    c = duckdb.connect()
    c.execute(f"SET memory_limit = '{MEMORIA_DUCKDB}'")
    c.execute(f"SET temp_directory = {_quote(Path(pasta_tmp).as_posix())}")
    return c


def converter(tabela, ref_arq, base=None):
    """A base da API no formato do relatório 'tabela' (só as colunas do de/para, com os tipos dele)."""
    import pyarrow.parquet as pq
    b = api.carregar(S) if base is None else base
    esquema = {f.name: str(f.type) for f in pq.read_schema(ref_arq)}
    out = pd.DataFrame(index=b.index)
    for c, a in TABELAS[tabela].items():
        if c not in esquema:
            raise ValueError(f"o relatório {tabela} não tem mais a coluna {c}")
        v = b[a].astype(object).where(b[a].fillna("").str.strip() != "", None)
        v = v.map(api._conserta, na_action="ignore")
        if c in SO_DIGITOS:
            v = v.astype("string").str.replace(r"\D", "", regex=True)
            v = v.where(v != "")
        elif c == "historico_atual":  # o relatório traz "DD/MM/AAAA ...": o motor usa só a data
            v = pd.to_datetime(v, errors="coerce", format="mixed").dt.strftime("%d/%m/%Y")
        elif a == "status":
            v = v.map(STATUS)
            v = v if c == "status_2" else v.str.upper()
        if esquema[c].startswith("timestamp"):
            out[c] = pd.to_datetime(v, errors="coerce", format="mixed").dt.normalize().astype("datetime64[us]")
        elif esquema[c] in ("double", "float", "int64"):
            out[c] = pd.to_numeric(v, errors="coerce").astype("float64")
        else:
            out[c] = v.astype(object).where(pd.notna(v), None).astype("string")
    out = out[out["numero_requisicao"].notna()]
    if tabela == "requisicoes":  # o relatório é por processo: só as que têm pasta
        out = out[out["pasta"].notna()]
    return out.drop_duplicates("numero_requisicao", keep="last").reset_index(drop=True)


def conferir(c, tabela, ref_arq, cobre_desde):
    """Problemas (vazio = pode usar) e os números, com a conversão registrada em 'api_rq' na conexão c."""
    R = f"read_parquet({_quote(Path(ref_arq).as_posix())})"
    dia = c.execute(f"SELECT max(CAST(data_de_cadastro AS DATE)) FROM {R}").fetchone()[0]
    if dia is None:
        return [f"{tabela}: o relatório não tem datas de cadastro"], {}, None
    vespera = dia - dt.timedelta(days=1)
    if cobre_desde[:10] > vespera.isoformat() or (cobre_desde[:10] == vespera.isoformat() and cobre_desde[11:19] > "00:00:00"):
        return [f"{tabela}: a base da API começa em {cobre_desde[:10]}, depois da véspera do relatório ({vespera})"], {}, dia
    problemas, iguais = [], {}
    conta = [f"count(r.{x})" + f", count(*) FILTER (WHERE r.{x} IS NOT NULL AND "
             + (f"abs(r.{x} - a.{x}) < 0.005)" if x.startswith("valor") else
                f"CAST(r.{x} AS DATE) = CAST(a.{x} AS DATE))" if x.startswith("data") else
                f"trim(CAST(r.{x} AS VARCHAR)) = trim(a.{x}))") for x in CONFERIR[tabela]]
    st = "status_2" if tabela == "requisicoes" else "status"
    final = f"upper(r.{st}) IN ({', '.join(map(_quote, FINAIS))})"
    v = c.execute(f"SELECT count(*), count(*) FILTER (WHERE {final}), count(*) FILTER (WHERE {final} AND "
                  f"upper(r.{st}) = upper(a.{st})), {', '.join(conta)} FROM {R} r JOIN api_rq a "
                  f"USING (numero_requisicao)").fetchone()
    casadas, nf, nf_ok = v[:3]
    for i, x in enumerate(CONFERIR[tabela]):
        n, ok = v[3 + 2 * i], v[4 + 2 * i]
        iguais[x] = [n, ok]
        if n and ok / n < MIN_IGUAIS and n - ok > 5:
            problemas.append(f"{tabela}.{x}: só {ok / n:.1%} igual ao relatório")
    if nf and nf_ok / nf < MIN_IGUAIS and nf - nf_ok > 5:
        problemas.append(f"{tabela}: só {nf_ok / nf:.1%} das finalizadas ou canceladas seguem assim na API")
    if casadas < MIN_CASADAS:
        problemas.append(f"{tabela}: só {casadas} requisições nos dois: não dá para conferir")
    na = c.execute("SELECT count(*) FROM api_rq WHERE tipo_requisicao IN (SELECT tipo_requisicao FROM tipos) "
                   "AND CAST(data_de_cadastro AS DATE) = ?", [vespera]).fetchone()[0]
    nr = c.execute(f"SELECT count(*) FROM {R} WHERE CAST(data_de_cadastro AS DATE) = ?", [vespera]).fetchone()[0]
    if abs(na - nr) > max(20, MAX_DIF_DIA * nr):
        problemas.append(f"{tabela} de {vespera}: {na} na API x {nr} no relatório")
    return problemas, {"casadas": casadas, "iguais": iguais, "finais": [nf, nf_ok],
                       "vespera": {"dia": vespera.isoformat(), "api": na, "relatorio": nr}}, dia


def montar(tabela, ref_arq, saida, base=None, cobre_desde=None, ate=None):
    """O relatório com as requisições da API por cima, gravado em 'saida' se a conferência passar. ate: dia até o qual a
    base está em dia (o nome do arquivo na rodada): as cadastradas depois dele ficam para a próxima.
    Devolve (problemas, números)."""
    import pyarrow.parquet as pq
    a = converter(tabela, ref_arq, base)
    tmp = Path(saida).with_name(Path(saida).name + ".parcial")
    R = f"read_parquet({_quote(Path(ref_arq).as_posix())})"
    c = _conexao(Path(saida).parent)
    try:
        c.register("api_rq_df", a)
        c.execute("CREATE TEMP TABLE api_rq AS SELECT * FROM api_rq_df")
        c.execute(f"CREATE TEMP TABLE tipos AS SELECT DISTINCT tipo_requisicao FROM {R}")  # o que o relatório traz
        problemas, n, dia = conferir(c, tabela, ref_arq, cobre_desde or desde())
        if problemas:
            return problemas, n
        cols = [f.name for f in pq.read_schema(ref_arq)]
        velhas = ", ".join(f'CASE WHEN a.numero_requisicao IS NULL THEN r."{x}" ELSE a."{x}" END AS "{x}"'
                           if x in TABELAS[tabela] else f'r."{x}"' for x in cols)
        novas = ", ".join(f'a."{x}"' if x in TABELAS[tabela] else f'NULL AS "{x}"' for x in cols)
        # requisições é por processo: a antiga que só depois do relatório ganhou pasta também entra
        faixa = "a.data_de_cadastro IS NOT NULL" if tabela == "requisicoes" else \
            f"CAST(a.data_de_cadastro AS DATE) >= DATE {_quote(dia)}"
        if ate:
            faixa += f" AND CAST(a.data_de_cadastro AS DATE) <= DATE {_quote(ate)}"
        so_novas = (f"FROM api_rq a WHERE {faixa} "
                    f"AND a.tipo_requisicao IN (SELECT tipo_requisicao FROM tipos) "
                    f"AND NOT EXISTS (SELECT 1 FROM {R} r WHERE r.numero_requisicao = a.numero_requisicao)")
        n["novas"] = c.execute(f"SELECT count(*) {so_novas}").fetchone()[0]
        n["de_tipos_fora_do_relatorio"] = c.execute(
            f"SELECT count(*) FROM api_rq WHERE CAST(data_de_cadastro AS DATE) >= DATE {_quote(dia)} "
            "AND tipo_requisicao NOT IN (SELECT tipo_requisicao FROM tipos WHERE tipo_requisicao IS NOT NULL)").fetchone()[0]
        c.execute(f"COPY (SELECT {velhas} FROM {R} r LEFT JOIN api_rq a USING (numero_requisicao) "
                  f"UNION ALL SELECT {novas} {so_novas}) TO {_quote(tmp.as_posix())} (FORMAT PARQUET)")
        antes = pq.ParquetFile(ref_arq).metadata.num_rows
        depois = pq.ParquetFile(tmp).metadata.num_rows
        if depois != antes + n["novas"]:
            raise ValueError(f"{tabela}: {depois} linhas, esperava {antes} + {n['novas']}")
        n["linhas"] = depois
        os.replace(tmp, saida)
    finally:
        c.close()
        tmp.unlink(missing_ok=True)
    return [], n


def preparar(prontas, pasta, tmp, hoje=None):
    """Os três relatórios completados com a API, todos ou nenhum (a pasta de cada pagamento vem do de requisições):
    se a base não estiver em dia ou algum não conferir, ficam os relatórios, com o motivo. Devolve (pasta, info)."""
    from . import projuris_api_motor as pm
    from .models import Conferencia
    if not tem_base():
        return pasta, {"usada": False, "motivo": "a base de requisições da API ainda não foi carregada"}
    info, destino, novos = {"usada": False, "conferencia": {}}, Path(tmp) / "prontas_api", []
    area = Path(tmp) / "requisicoes_api"
    try:
        data_api = md.em_dia(S)
        if not data_api or (md.estado().get(S) or {}).get("incerta"):
            raise pm.SemDados("a busca das requisições ainda não chegou ao fim")
        hoje_ = hoje or dt.date.today()
        if (hoje_ - dt.date.fromisoformat(data_api)).days > MAX_DIAS:
            raise pm.SemDados(f"a base de requisições da API está em dia só até {data_api}")
        area.mkdir(parents=True, exist_ok=True)
        base = api.carregar(S)
        for t in TABELAS:
            ref = pm._ult(prontas, t)
            if ref is None or ref.name[:10] >= data_api:
                raise pm.SemDados(f"o relatório {t} ({ref.name[:10] if ref else '-'}) não é mais velho que a API "
                                  f"({data_api})")
            problemas, info["conferencia"][t] = montar(t, ref, area / f"{t}.parquet", base, ate=data_api)
            if problemas:
                raise pm.SemDados("; ".join(problemas)[:600])
        if Path(pasta) != destino:
            pm._ligar_arvore(pasta, destino)
        for t in TABELAS:
            alvo = destino / "projuris" / t / f"{data_api}.parquet"
            novos.append(alvo)
            alvo.unlink(missing_ok=True)  # na cópia (link)
            os.replace(area / f"{t}.parquet", alvo)
        info.update(usada=True, data=data_api)
        Conferencia.objects.create(fonte_nome=NOME_NO_MOTOR, resultado="atualizada", detalhe=info)
        return destino, info
    except Exception as e:
        info.update(usada=False, motivo=str(e)[:700] if isinstance(e, pm.SemDados) else f"{type(e).__name__}: {e}"[:700])
        for a in novos:
            a.unlink(missing_ok=True)  # o relatório (link) segue valendo
        if Path(pasta) != destino and destino.exists():
            pm.shutil.rmtree(destino, ignore_errors=True)
        try:
            Conferencia.objects.create(fonte_nome=NOME_NO_MOTOR, resultado="erro", detalhe=info)
        except Exception:  # noqa: BLE001
            pass
        return pasta, info
    finally:
        pm.shutil.rmtree(area, ignore_errors=True)
