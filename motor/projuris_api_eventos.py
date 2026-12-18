"""Eventos (andamentos) pela API do ProJuris, SOMENTE LEITURA: só os recentes, para completar o relatório de
andamentos com o que foi cadastrado depois dele.

A tabela de eventos tem mais de 4 milhões de registros: não dá para reler inteira. A base aqui guarda só a janela
recente (eventos cadastrados desde DESDE, guardado em eventos.json), lida em ordem DECRESCENTE de ID (o mais novo
primeiro), como a extração fez:
- busca de novidades (de hora em hora, com as outras tabelas): do mais novo para trás, até alcançar o maior ID já
  guardado. Só grava se alcançar (sem buraco no meio); senão tenta de novo na próxima vez;
- releitura da janela (de madrugada, antes das outras tabelas, com prazo próprio): do mais novo para trás até
  passar do começo da janela (que anda: os últimos JANELA_DIAS); chegando lá, a janela inteira é trocada pelo que
  veio (mudanças e exclusões valem).

Os serviços ignoram o filtro por ID e respeitam a ordem; cada página começa pelo último registro da anterior. Evento
incluído durante a leitura empurra a lista para baixo: a página seguinte repete registros já lidos, que são pulados
até o último lido. Se a página seguinte não alcançar o último lido (exclusão no meio), a leitura para sem gravar.
"""
import datetime as dt
import json
import os
import time

import pandas as pd

from . import projuris_api as api

S = "evento"
ARQ_ESTADO = "eventos.json"
MAX_PAGINAS_NOVOS = 120  # por busca de novidades (de hora em hora entram ~100 eventos: 2 a 3 páginas)
MAX_PAGINAS_JANELA = 2000  # releitura da janela (100 mil eventos): para antes, pelo prazo
JANELA_DIAS = 10  # a janela anda: só os eventos cadastrados nos últimos 10 dias (~3 mil por dia, ~600 páginas)
PRAZO_JANELA_S = 45 * 60  # releitura da janela, de madrugada (a 2,6 s por página)


def arq_estado():
    return api.pasta() / ARQ_ESTADO


def estado():
    try:
        return json.loads(arq_estado().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _gravar_estado(**k):
    d = estado()
    d.update(k)
    api.pasta().mkdir(parents=True, exist_ok=True)
    tmp = arq_estado().with_name(ARQ_ESTADO + ".parcial")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.replace(tmp, arq_estado())


def tem_base():
    return api.arq_base(S).is_file() and bool(estado().get("desde"))


def _cad(regs):
    """Dia de cadastro (AAAA-MM-DD) de cada registro, ou '' se não vier."""
    return [str(r.get("data-cadastro", ""))[:10] for r in regs]


def importar_extracao():
    """Carga inicial: os eventos recentes da extração (lidos do mais novo para trás até o corte de data). A janela
    começa no primeiro dia inteiro que ela tem."""
    d = api._estado("evento-recentes")
    if not (d and d.get("fim")):
        return {"servico": S, "importado": False, "motivo": "a extração dos eventos recentes não terminou"}
    ocupado = api.extracao_rodando()
    if ocupado:
        return {"servico": S, "importado": False, "motivo": f"a extração está rodando ({ocupado})"}
    csv = api.pasta_extracao() / "evento-recentes.csv"
    est = api.pasta_extracao() / "estado_evento-recentes.json"
    if not csv.is_file() or csv.stat().st_mtime < est.stat().st_mtime:
        return {"servico": S, "importado": False, "motivo": "falta o CSV dos eventos recentes"}
    campos = list(api.CAMPOS[S])
    df = pd.read_csv(csv, sep=";", dtype=str, encoding="utf-8-sig", keep_default_na=False,
                     usecols=lambda c: c in campos).reindex(columns=campos)
    if not len(df):
        return {"servico": S, "importado": False, "motivo": "o CSV dos eventos recentes está vazio"}
    for c in campos:
        df[c] = df[c].map(api._conserta, na_action="ignore")
    df = df.astype("string")
    menor = pd.to_datetime(df["data-cadastro"], errors="coerce").min()
    if pd.isna(menor):
        return {"servico": S, "importado": False, "motivo": "eventos sem data de cadastro"}
    desde = (menor.normalize() + pd.Timedelta(days=1)).date().isoformat()  # o 1º dia da extração pode estar pela metade
    api._pegar_trava("FarolJud (importando eventos)")
    try:
        base = api.upsert(S, api.carregar(S), df, prevalece="base")
        base = base[base["data-cadastro"].fillna("").str[:10] >= desde].reset_index(drop=True)
        api._gravar(S, base)
        _gravar_estado(desde=desde)
    finally:
        api._soltar_trava()
    return {"servico": S, "importado": True, "registros": len(base), "desde": desde, "maior_id": api.maior_id(S, base)}


class _Leitura:
    """Leitura em ordem decrescente de ID, emendando as páginas (cada uma começa pelo último registro da anterior)."""

    def __init__(self, cli, renovar=True):
        self.cli, self.renovar = cli, renovar
        self.k = api.chave(S)
        self.lidos, self.start, self.anterior, self.paginas, self.esperado = {}, 0, None, 0, None

    def proxima(self):
        """Lê a próxima página; devolve os pares (registro, ID) novos dela, em ordem decrescente; self.fim no fim da
        tabela. DadosInconsistentes se a tabela mudou de um jeito que deixaria buraco."""
        while True:
            if self.renovar:
                api._renovar_trava()
            regs = self.cli.pagina(S, start=self.start, decrescente=True)
            self.paginas += 1
            if self.cli.ultimo_total is not None:
                self.esperado = self.cli.ultimo_total
            ids = [int(r[self.k]) for r in regs if str(r.get(self.k, "")).isdigit()]
            if len(ids) != len(regs):
                raise api.DadosInconsistentes("evento: registro sem ID; parei")
            if any(b >= a for a, b in zip(ids, ids[1:])):
                raise api.DadosInconsistentes("evento: o ProJuris não devolveu os eventos em ordem decrescente de ID")
            self.fim = len(regs) < api.POR_PAGINA
            if self.anterior is None:
                novos = list(zip(regs, ids))
            elif self.anterior in ids:
                j = ids.index(self.anterior)  # j > 0: entraram eventos novos no topo e a lista desceu
                novos = list(zip(regs[j + 1:], ids[j + 1:]))
            elif ids and ids[-1] > self.anterior and not self.fim:
                self.start += len(regs) - 1  # entrou mais que uma página de novos: a lista desceu toda; anda
                continue
            else:
                raise api.DadosInconsistentes("evento: a página não emenda com a anterior (evento apagado no meio da "
                                              "leitura); parei sem gravar (a próxima vez lê de novo)")
            for r_, i in novos:
                self.lidos[i] = r_
            if ids:
                self.anterior = ids[-1]
                self.start += len(regs) - 1  # a próxima página começa pelo último desta
            return novos


def _ler(cli, para, max_paginas, prazo_fim=None, livre=None):
    """Lê do mais novo para trás até para(registros_da_pagina) dizer que basta. Devolve (lidos, alcançou, páginas)."""
    leitura = _Leitura(cli)
    while leitura.paginas < max_paginas:
        if prazo_fim is not None and time.monotonic() > prazo_fim:
            return leitura, False
        if livre:
            livre()
        novos = leitura.proxima()
        if para([r for r, _ in novos], [i for _, i in novos]):
            return leitura, True
        if leitura.fim:
            # fim da tabela só se a própria resposta confirmar (posição + registros = total): página curta no meio
            # não conta como ter chegado (deixaria buraco)
            return leitura, bool(cli.ultimo_total) and leitura.start + 1 >= cli.ultimo_total
    return leitura, False


def buscar_novos(cli, prazo_fim=None, livre=None, max_paginas=MAX_PAGINAS_NOVOS):
    """Novidades: do mais novo até o maior ID guardado. Só grava se alcançar (sem buraco)."""
    base = api.carregar(S)
    antes, ultimo = len(base), api.maior_id(S, base)
    leitura, alcancou = _ler(cli, lambda regs, ids: any(i <= ultimo for i in ids), max_paginas, prazo_fim, livre)
    novos = [r for i, r in leitura.lidos.items() if i > ultimo]
    if alcancou and novos:
        base = api.upsert(S, base, novos)
        api._gravar(S, base)
    return {"antes": antes, "recebidos": len(novos) if alcancou else 0, "esperados": leitura.esperado,
            "depois": len(base), "paginas": leitura.paginas, "maior_id": api.maior_id(S, base), "completo": alcancou,
            "diferenca_total": None,
            **({} if alcancou else {"aviso": "não alcancei o último evento guardado: tento de novo na próxima vez"})}


def reler_janela(cli, prazo_fim=None, livre=None, max_paginas=MAX_PAGINAS_JANELA):
    """A janela inteira (eventos cadastrados desde DESDE), do mais novo para trás. Chegando ao começo da janela,
    troca a base pelo que veio (mudanças e exclusões valem); senão não grava nada (na madrugada seguinte de novo)."""
    desde = max(estado().get("desde") or "", (dt.date.today() - dt.timedelta(days=JANELA_DIAS)).isoformat())
    base = api.carregar(S)
    antes = 0 if base is None else len(base)
    # para na página em que todos já são de antes da janela (um evento de ID menor cadastrado depois não fica de fora)
    leitura, alcancou = _ler(cli, lambda regs, ids: bool(regs) and all(d and d < desde for d in _cad(regs)),
                             max_paginas, prazo_fim, livre)
    r = {"lidos": len(leitura.lidos), "paginas": leitura.paginas, "esperados": leitura.esperado, "antes": antes,
         "retomada": False, "completo": False, "fim_da_tabela": False, "desde": desde}
    if not alcancou:
        r["aviso"] = "não cheguei ao começo da janela: nada trocado (de novo na madrugada seguinte)"
        return r
    novos = pd.DataFrame(list(leitura.lidos.values()), columns=list(api.CAMPOS[S])).astype("string")
    novos = novos[novos["data-cadastro"].fillna("").str[:10] >= desde]
    # só conta como "sumiu" o que era da janela (os de antes do começo novo saem por a janela ter andado)
    na_janela = base if base is None else base[base["data-cadastro"].fillna("").str[:10] >= desde]
    sumiriam = 0 if base is None else len(set(na_janela[api.chave(S)]) - set(novos[api.chave(S)]))
    if antes and sumiriam > max(20, len(na_janela) // 50):
        r["aviso"] = f"a releitura tiraria {sumiriam} de {antes} eventos: não troquei (conferir no ProJuris)"
        return r
    nova = api.upsert(S, None, novos)
    r["mudados"] = api._mudancas(S, base, novos)
    api._gravar(S, nova)
    _gravar_estado(desde=desde)
    r.update(depois=len(nova), completo=True, apagados=sumiriam)
    api._gravar_releitura(S, dt.datetime.now().isoformat(timespec="seconds"))
    return r
