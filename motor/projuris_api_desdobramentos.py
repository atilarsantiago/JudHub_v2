"""Desdobramentos pela API do ProJuris (DesdobramentoWS), SOMENTE LEITURA: a UF do foro dos processos novos que não têm
número único (NIP, Procon, número antigo), que a API de processos não traz.

A base guarda só os desdobramentos modificados desde um dia (o relatório de processos tem a UF dos anteriores), lidos
pelo filtro de modificação, como as requisições. Cada processo tem um só desdobramento atual (conferido em 18/12/2026,
1.988 processos que estão também no relatório: 99,1% com a mesma UF; o resto subiu para tribunal de outro estado)."""
import pandas as pd

from . import projuris_api as api
from . import projuris_api_modificados as md

S = "desdobramento"


def tem_base():
    return api.arq_base(S).is_file() and bool((md.estado().get(S) or {}).get("cobre_desde"))


def carga_inicial(registros, inicio_leitura, cobre_desde):
    return md.carga_parcial(S, registros, inicio_leitura, cobre_desde)


def uf_por_pasta():
    """{pasta: UF} do desdobramento atual de cada processo; vazio sem base. Nunca derruba quem chama: sem a UF daqui, o
    processo só fica sem UF, como antes."""
    if not tem_base():
        return {}
    try:
        d = pd.read_parquet(api.arq_base(S), columns=[api.chave(S), "pasta", "atual", "id-uf-uf"])
    except Exception:  # noqa: BLE001
        return {}
    d = d[(d["atual"] == "T") & d["id-uf-uf"].fillna("").str.fullmatch("[A-Z]{2}")]
    d = d.assign(_id=d[api.chave(S)].astype("int64"), pasta=d["pasta"].str.strip()).sort_values("_id")
    return dict(zip(d["pasta"], d["id-uf-uf"]))  # se houver dois atuais, o mais novo
