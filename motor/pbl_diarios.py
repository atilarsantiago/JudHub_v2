"""PBL - relatórios diários: liminares e bloqueios novos que chegam por e-mail entre uma extração completa da PBL e outra.

A PBL não tem API. A extração completa (bases prontas pbl/liminares e pbl/bloqueios, que o motor lê) chega de tempos em
tempos; no meio, chegam todo dia os relatórios "relatorio de novas liminares.xlsm" e "relatorio de novos bloqueios.xlsm"
(aba "Base Completa"), soltos ou dentro de um .zip. Este módulo:
- lê todos os relatórios da pasta configurada (.zip, .xlsm, .xlsx), só lendo: nada é gravado na pasta de origem;
- fica só com os IDs ACIMA do maior ID da extração completa em uso (o resto ela já tem);
- tira as duplicidades entre relatórios: cada (tipo, ID) entra uma vez, valendo o relatório mais novo;
- grava o resultado em JUDHUB_PASTA_DADOS/pbl_diarios_base/diarios.parquet (fora do código, nunca no GitHub).
  Guarda só o necessário para o acompanhamento: sem nome, CPF ou carteirinha do beneficiário.
Quando uma extração completa nova cobre esses IDs, eles saem sozinhos (o filtro é refeito a cada consolidação).

O motor (motor/nucleo, regras.py) NÃO lê este arquivo: os números do painel gerencial não mudam. As telas do FarolJud
mostram estes registros à parte, marcados como "vindo do relatório diário".
"""
import datetime as dt
import io
import os
import re
import unicodedata
import zipfile
from pathlib import Path

import pandas as pd
from django.conf import settings

ABA = "Base Completa"
EXTENSOES = (".zip", ".xlsm", ".xlsx")
LIMINAR, BLOQUEIO = "liminar", "bloqueio"
# só o necessário para as telas (sem nome, CPF, carteirinha, procedimento ou resumo clínico)
COLUNAS = ["tipo", "id", "data", "criado_em", "numero_processo", "tipo_solicitacao", "valor_bloqueio",
           "classificacao", "atualmente_com", "relatorio", "relatorio_data"]
MAX_BYTES = 200 * 1024 * 1024  # relatório maior que isso não é lido (protege a memória: a leitura segura a trava do motor)

# cabeçalho do relatório (sem acento, minúsculo) -> coluna guardada
_DE_PARA = {
    "id": "id",
    "data de recebimento da liminar": "data",
    "data do bloqueio": "data",
    "data da liminar (data de criacao)": "criado_em",
    "data do bloqueio (data de criacao)": "criado_em",
    "numero do processo principal": "numero_processo",
    "tipo de solicitacao": "tipo_solicitacao",
    "valor bloqueio": "valor_bloqueio",
    "classificacao": "classificacao",
    "atualmente com": "atualmente_com",
}


class RelatorioInvalido(Exception):
    pass


def _simples(t):
    t = unicodedata.normalize("NFKD", str(t or "")).encode("ascii", "ignore").decode()
    return re.sub(r"\s+", " ", t).strip().lower()


def pasta_base():
    return Path(settings.PASTA_DADOS) / "pbl_diarios_base"


def arq_base():
    return pasta_base() / "diarios.parquet"


def _tipo(nome, cabecalho):
    n = _simples(nome)
    if "liminar" in n:
        return LIMINAR
    if "bloqueio" in n:
        return BLOQUEIO
    c = {_simples(x) for x in cabecalho}
    if "data de recebimento da liminar" in c:
        return LIMINAR
    if "data do bloqueio" in c:
        return BLOQUEIO
    raise RelatorioInvalido(f"não sei se {nome} é de liminares ou de bloqueios")


def _data(v):
    if v is None or v == "":
        return None
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, (int, float)) and 20000 < v < 80000:  # número de série do Excel
        return dt.date(1899, 12, 30) + dt.timedelta(days=int(v))
    for f in ("%d/%m/%Y", "%Y-%m-%d"):
        try:
            return dt.datetime.strptime(str(v).strip()[:10], f).date()
        except ValueError:
            pass
    return None


def _valor(v):
    if v is None or v == "":
        return None
    if isinstance(v, (int, float)):
        return float(v)
    t = re.sub(r"[^0-9,.-]", "", str(v))
    if "," in t:
        t = t.replace(".", "").replace(",", ".")
    try:
        return float(t)
    except ValueError:
        return None


def _id(v):
    """ID da liminar/bloqueio: número, "30566", "30566.0" ou "30.566" (milhar). None se não for um ID."""
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, float):
        v = int(v) if v.is_integer() else None
    if isinstance(v, int):
        return v if 0 < v < 10 ** 12 else None  # ID da PBL: número pequeno (um nº de processo na coluna errada não passa)
    t = str(v).strip()
    if re.fullmatch(r"[0-9]{1,12}(\.0+)?", t):
        return int(t.split(".")[0]) or None
    if re.fullmatch(r"[0-9]{1,3}([.,][0-9]{3})+", t):
        return int(re.sub(r"[.,]", "", t))
    return None


def ler_planilha(conteudo, nome, relatorio_data, avisos=None):
    """Linhas de um relatório (bytes do .xlsm/.xlsx). Erro claro se não tiver a aba ou a coluna ID.
    relatorio_data None: usa a data de modificação gravada na própria planilha. Linhas com algo escrito mas sem ID
    válido viram aviso (em avisos)."""
    import openpyxl
    try:
        wb = openpyxl.load_workbook(io.BytesIO(conteudo), read_only=True, data_only=True)
    except Exception as e:
        raise RelatorioInvalido(f"{nome}: não consegui abrir ({type(e).__name__})")
    try:
        if ABA not in wb.sheetnames:
            raise RelatorioInvalido(f"{nome}: sem a aba \"{ABA}\"")
        linhas = wb[ABA].iter_rows(values_only=True)
        cab = next(linhas, None) or ()
        tipo = _tipo(nome.split(" > ")[-1], cab)  # o nome do próprio relatório (o do .zip fala dos dois tipos)
        idx = {}
        for i, c in enumerate(cab):
            col = _DE_PARA.get(_simples(c))
            if col and col not in idx:
                idx[col] = i
        if "id" not in idx:
            raise RelatorioInvalido(f"{nome}: sem a coluna ID")
        if relatorio_data is None:
            relatorio_data = getattr(wb.properties, "modified", None) or getattr(wb.properties, "created", None)
            if isinstance(relatorio_data, dt.datetime):  # a planilha grava em UTC: passa para a hora local, como a do zip
                tz = relatorio_data.tzinfo or dt.timezone.utc
                relatorio_data = relatorio_data.replace(tzinfo=tz).astimezone().replace(tzinfo=None)
        saida, puladas = [], 0
        for r in linhas:
            def v(col):
                i = idx.get(col)
                return r[i] if i is not None and i < len(r) else None
            i = _id(v("id"))
            if i is None:
                if any(x not in (None, "") for x in r):
                    puladas += 1  # linha com conteúdo e sem ID válido (total, rodapé ou ID num formato novo)
                continue
            saida.append({
                "tipo": tipo, "id": i, "data": _data(v("data")), "criado_em": _data(v("criado_em")),
                "numero_processo": str(v("numero_processo") or "").strip() or None,
                "tipo_solicitacao": str(v("tipo_solicitacao") or "").strip() or None,
                "valor_bloqueio": _valor(v("valor_bloqueio")) if tipo == BLOQUEIO else None,
                "classificacao": str(v("classificacao") or "").strip() or None,
                "atualmente_com": str(v("atualmente_com") or "").strip() or None,
                "relatorio": nome, "relatorio_data": relatorio_data,
            })
        if puladas and avisos is not None:
            avisos.append(f"{nome}: {puladas} linha(s) com conteúdo e sem ID válido foram ignoradas")
        return saida
    finally:
        wb.close()


def listar(pasta):
    """Arquivos de relatório da pasta (só o primeiro nível), do mais antigo para o mais novo."""
    p = Path(pasta)
    if not p.is_dir():
        raise RelatorioInvalido(f"pasta não encontrada: {p}")
    arqs = [a for a in p.iterdir() if a.is_file() and a.suffix.lower() in EXTENSOES and not a.name.startswith("~$")]
    return sorted(arqs, key=lambda a: (a.stat().st_mtime, a.name))


def ler_pasta(pasta):
    """Todas as linhas de todos os relatórios da pasta, com a data do arquivo (vale o mais novo) e os avisos."""
    linhas, avisos = [], []

    def um(nome, ler_bytes, tamanho, quando):
        # um relatório ruim vira aviso e não impede os outros
        try:
            if tamanho > MAX_BYTES:
                raise RelatorioInvalido(f"{nome}: grande demais ({tamanho // 1048576} MB), não lido")
            got = ler_planilha(ler_bytes(), nome, quando, avisos)
        except RelatorioInvalido as e:
            avisos.append(str(e))
            return []
        except Exception as e:
            avisos.append(f"{nome}: não consegui ler ({type(e).__name__})")
            return []
        return got

    for a in listar(pasta):
        mtime = dt.datetime.fromtimestamp(a.stat().st_mtime)
        if a.suffix.lower() != ".zip":
            # data do relatório: a gravada na planilha (a do arquivo só se a planilha não tiver)
            got = um(a.name, a.read_bytes, a.stat().st_size, None)
            linhas += [{**x, "relatorio_data": x["relatorio_data"] or mtime} for x in got]
            continue
        try:
            with zipfile.ZipFile(a) as z:
                for info in z.infolist():
                    if info.is_dir() or not info.filename.lower().endswith((".xlsm", ".xlsx")):
                        continue
                    nome = f"{a.name} > {Path(info.filename).name}"
                    # data do relatório: a da planilha dentro do zip (gerada pela PBL), não a hora em que o zip foi salvo
                    quando = dt.datetime(*info.date_time) if info.date_time[0] > 1980 else mtime
                    linhas += um(nome, lambda i=info: z.read(i), info.file_size, quando)
        except Exception as e:
            avisos.append(f"{a.name}: não consegui abrir o .zip ({type(e).__name__})")
    for x in linhas:  # comparável entre relatórios (a data da planilha pode vir com fuso)
        d = x["relatorio_data"]
        x["relatorio_data"] = d.replace(tzinfo=None) if isinstance(d, dt.datetime) else d
    return linhas, avisos


def maior_id_da_extracao(prontas):
    """Maior ID de liminar e de bloqueio na extração completa em uso (o arquivo mais novo de cada tabela) e a data dela."""
    import duckdb
    r = {}
    for tipo, tabela in ((LIMINAR, "liminares"), (BLOQUEIO, "bloqueios")):
        arqs = sorted(Path(prontas, "pbl", tabela).glob("????-??-??.parquet"))
        if not arqs:
            r[tipo] = (None, None)
            continue
        c = duckdb.connect()
        try:
            m = c.execute(f"SELECT max(TRY_CAST(id AS BIGINT)) FROM read_parquet(?)", [str(arqs[-1])]).fetchone()[0]
        finally:
            c.close()
        r[tipo] = (int(m) if m is not None else None, arqs[-1].stem)
    return r


def consolidar(pasta, prontas):
    """Lê a pasta, fica com os IDs acima da extração completa, tira duplicidades e grava a base. Devolve o resumo."""
    linhas, avisos = ler_pasta(pasta)
    limites = maior_id_da_extracao(prontas)
    df = pd.DataFrame(linhas, columns=COLUNAS)
    lidos = len(df)
    if lidos:
        df = df.sort_values(["relatorio_data", "relatorio"]).drop_duplicates(["tipo", "id"], keep="last")
    unicos = len(df)

    def acima(row):
        lim = limites.get(row["tipo"], (None, None))[0]
        return lim is None or row["id"] > lim
    if unicos:
        df = df[df.apply(acima, axis=1)]
    df = df.sort_values(["tipo", "id"]).reset_index(drop=True)
    gravar(df)
    import json
    meta = {"gerado_em": dt.datetime.now().isoformat(timespec="seconds"), "pasta": str(pasta),
            "extracao": {t: {"maior_id": v[0], "data": v[1]} for t, v in limites.items()}, "avisos": avisos[:20]}
    parcial = arq_meta().with_name(arq_meta().name + ".parcial")
    parcial.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(parcial, arq_meta())
    return {"arquivos": len(listar(pasta)), "linhas_lidas": lidos, "unicos": unicos, "novos": len(df),
            "liminares": int((df.tipo == LIMINAR).sum()), "bloqueios": int((df.tipo == BLOQUEIO).sum()),
            "extracao": {t: {"maior_id": v[0], "data": v[1]} for t, v in limites.items()}, "avisos": avisos[:20]}


def gravar(df):
    destino = arq_base()
    destino.parent.mkdir(parents=True, exist_ok=True)
    parcial = destino.with_name(destino.name + ".parcial")
    df.to_parquet(parcial, index=False)
    os.replace(parcial, destino)


def arq_meta():
    return pasta_base() / "diarios.json"


def resumo(com_lista=False):
    """O que as telas mostram: totais por tipo, dia, classificação e "atualmente com", e a extração de referência.
    com_lista=True traz também as linhas (número do processo: só para quem pode ver dados pessoais). None se não há base."""
    import json
    if not arq_base().is_file():
        return None
    try:
        meta = json.loads(arq_meta().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    df = carregar()
    tipos = []
    for tipo, rotulo in ((LIMINAR, "Liminares"), (BLOQUEIO, "Bloqueios")):
        d = df[df.tipo == tipo]
        ext = (meta.get("extracao") or {}).get(tipo) or {}
        conta = lambda col: [(str(k), int(v)) for k, v in d[col].fillna("(sem informação)").value_counts().items()]
        tipos.append({
            "tipo": tipo, "rotulo": rotulo, "n": len(d), "valor": float(d.valor_bloqueio.fillna(0).sum()),
            "extracao_data": ext.get("data"), "extracao_maior_id": ext.get("maior_id"),
            "ids": (int(d.id.min()), int(d.id.max())) if len(d) else None,
            "por_dia": sorted(((str(k), int(v)) for k, v in d.criado_em.astype("string").fillna("?").value_counts().items()),
                              reverse=True),
            "por_classificacao": conta("classificacao"), "por_com": conta("atualmente_com")[:10],
        })
    r = {"gerado_em": meta.get("gerado_em"), "avisos": meta.get("avisos", []), "tipos": tipos, "total": len(df)}
    if com_lista:
        lista = df.sort_values(["tipo", "id"]).astype(object)
        r["linhas"] = lista.where(lista.notna(), None).to_dict("records")  # NaN vira vazio na tela
    return r


def chaves():
    """Números de processo (só dígitos, 20) dos registros novos dos relatórios diários."""
    df = carregar()
    n = df.numero_processo.dropna().astype(str).str.replace(r"[^0-9]", "", regex=True)
    return set(n[n.str.len() == 20])


def carregar():
    """A base consolidada (DataFrame vazio se ainda não há)."""
    a = arq_base()
    if not a.is_file():
        return pd.DataFrame(columns=COLUNAS)
    return pd.read_parquet(a)
