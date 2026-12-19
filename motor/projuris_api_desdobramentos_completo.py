"""Completa os desdobramentos pela API (somente leitura), para a base relacional (base_projuris).

A extração completa da outra frente leu a tabela em ordem crescente de ID e parou no meio. Aqui vem o resto, do ID mais alto
para baixo, até encontrar o maior ID que ela já trouxe: assim os mais novos chegam primeiro e as duas partes se emendam.
- usa a trava de sessão do FarolJud (sessao.json) em fatias curtas e cede a vez ao botão Atualizar, à busca de hora em hora,
  à pausa da tela, à outra frente e à janela da madrugada; até 4 páginas ao mesmo tempo, na mesma sessão;
- guarda só os campos de CAMPOS, em projuris_api/desdobramentos/parte_NNNNN.jsonl.gz (cada parte só aparece inteira);
- retoma de onde parou (estado.json). Registro novo no ProJuris empurra os outros para baixo: só causa repetição, e quem usa
  tira as repetições pelo ID.
"""
import copy
import datetime as dt
import gzip
import json
import os
import time
from concurrent.futures import ThreadPoolExecutor

from . import atualizacao
from . import projuris_api as api

S = "desdobramento"
CAMPOS = ("id-processo-desdobramento", "id-processo", "pasta", "numero", "numeracao-cnj", "numero-original", "id-fase-fase", "atual",
          "id-uf-uf", "data", "ultima-modificacao")
PARALELO = 4  # o máximo do guia da API
FATIA_S = 10 * 60
LOTES_POR_PARTE = 10
RECUO = 100  # ao retomar, volta estas linhas: registro apagado no ProJuris puxa os outros para cima
SILENCIO = (dt.time(1, 20), dt.time(5, 40))  # releitura e rodada das 05:00
ESPERA_S = 20
FALHAS_SEGUIDAS = 6


def pasta():
    return api.pasta() / "desdobramentos"


def partes():
    return sorted(pasta().glob("parte_*.jsonl.gz"))


def estado():
    try:
        return json.loads((pasta() / "estado.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _gravar_estado(e):
    tmp = pasta() / "estado.json.parcial"
    tmp.write_text(json.dumps(e), encoding="utf-8")
    os.replace(tmp, pasta() / "estado.json")


def _maior_da_extracao():
    """O maior ID da leitura crescente da outra frente: é onde a leitura daqui pode parar."""
    import duckdb
    arq = api.pasta_extracao() / "desdobramento.parcial.jsonl.gz"
    if not arq.is_file():
        return 0
    c = duckdb.connect()
    try:
        c.execute("SET memory_limit='500MB'; SET threads=1")
        return c.execute(f"""SELECT coalesce(max(TRY_CAST("id-processo-desdobramento" AS BIGINT)), 0) FROM read_json('{arq.as_posix()}',
            format='newline_delimited', columns={{'id-processo-desdobramento': 'VARCHAR'}}, ignore_errors=true)""").fetchone()[0]
    finally:
        c.close()


def ceder(agora=None):
    """Por que não é hora de usar o ProJuris agora, ou ''."""
    h = (agora or dt.datetime.now()).time()
    if SILENCIO[0] <= h < SILENCIO[1]:
        return "janela da madrugada"
    if api.pausa():
        return "ProJuris pausado na tela"
    if atualizacao.ler_pedido():
        return "atualização pedida no botão"
    if api.incremental_devido() and atualizacao.ler_trava() is None:
        return "busca de hora em hora"
    return api.extracao_rodando() or ""


def _guardar(linhas, e):
    """Grava a parte inteira e só depois avança o estado."""
    if linhas:
        n = e.get("partes", 0) + 1
        arq = pasta() / f"parte_{n:05d}.jsonl.gz"
        tmp = arq.with_name(arq.name + ".parcial")
        with gzip.open(tmp, "wt", encoding="utf-8") as f:
            for r in linhas:
                f.write(json.dumps({k: r.get(k, "") for k in CAMPOS}, ensure_ascii=False) + "\n")
        os.replace(tmp, arq)
        e["partes"] = n
    _gravar_estado(e)


def _lote(cli, ex, start):
    """PARALELO páginas seguidas: [(linhas, total)]. Cada uma com a sua cópia do cliente, na mesma sessão."""
    def uma(i):
        c = copy.copy(cli)
        regs = c.pagina(S, start + i * api.POR_PAGINA, decrescente=True, inteiro=True)
        return regs, c.ultimo_total
    return list(ex.map(uma, range(PARALELO)))


def fatia(cli, e, prazo_s=FATIA_S, dizer=print):
    """Uma sessão: lê até o prazo, até ter de ceder a vez ou até o fim. Grava o que leu também se der erro."""
    fim, pendentes, lotes, novo = time.monotonic() + prazo_s, [], 0, dict(e)
    novo["start"] = max(0, e.get("start", 0) - RECUO)
    try:
        with ThreadPoolExecutor(PARALELO) as ex:
            while time.monotonic() < fim and not ceder():
                anterior = None
                for regs, total in _lote(cli, ex, novo["start"]):
                    ids = [int(r["id-processo-desdobramento"]) for r in regs]
                    if any(a <= b for a, b in zip(ids, ids[1:])):
                        raise api.DadosInconsistentes("desdobramentos fora da ordem decrescente")
                    pendentes += regs
                    novo.update(start=novo["start"] + len(regs), total=total or novo.get("total"))
                    if not regs or ids[-1] <= e["ate_id"]:
                        novo["fim"] = True
                        break
                    anterior = ids[-1]
                    novo["menor_id"] = anterior
                    if len(regs) < api.POR_PAGINA:  # página curta: as seguintes foram pedidas na posição errada
                        break
                api._renovar_trava()
                lotes += 1
                if novo.get("fim"):
                    break
                if lotes % LOTES_POR_PARTE == 0:
                    _guardar(pendentes, novo)
                    pendentes = []
    finally:
        _guardar(pendentes, novo)
        e.clear()
        e.update(novo)
        dizer(f"{dt.datetime.now():%d/%m %H:%M} lidos {e['start']} de cima para baixo; a tabela tem {e.get('total')}")
    return e


def completar(cliente=api.Cliente, dormir=time.sleep, dizer=print, prazo_s=None):
    """Lê tudo o que falta, cedendo a vez quando preciso. Devolve o estado final."""
    pasta().mkdir(parents=True, exist_ok=True)
    e = estado()
    if "ate_id" not in e:
        e = {"start": 0, "fim": False, "ate_id": _maior_da_extracao(), "partes": 0}
        _gravar_estado(e)
    inicio, falhas, dito = time.monotonic(), 0, ""
    while not e.get("fim") and (prazo_s is None or time.monotonic() - inicio < prazo_s):
        motivo = ceder()
        if motivo:
            if motivo != dito:
                dizer(f"{dt.datetime.now():%d/%m %H:%M} esperando: {motivo}")
            dito = motivo
            dormir(ESPERA_S)
            continue
        dito = ""
        try:
            api._pegar_trava("desdobramentos que faltam")
        except api.ApiIndisponivel:
            dormir(ESPERA_S)
            continue
        cli, antes = None, e.get("start", 0)
        try:
            cli = cliente()
            cli.entrar()
            fatia(cli, e, dizer=dizer)
            falhas = 0
        except (api.FalhaApi, api.ApiIndisponivel) as erro:
            falhas = falhas + 1 if e.get("start", 0) <= antes else 1
            dizer(f"{dt.datetime.now():%d/%m %H:%M} falha {falhas}: {str(erro)[:150]}")
            if falhas >= FALHAS_SEGUIDAS:
                raise
        finally:
            try:
                if cli is not None:
                    cli.sair()
            finally:
                api._soltar_trava()
        dormir(60 * falhas if falhas else 3)  # entre fatias, quem estiver esperando a trava entra
    return e
