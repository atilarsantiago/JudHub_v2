"""Completa os desdobramentos pela API (somente leitura), para a base relacional (base_projuris).

A extração completa da outra frente leu a tabela em ordem crescente de ID e parou no meio. Aqui vem o resto, do ID mais alto
para baixo, até encontrar o maior ID que ela já trouxe: assim os mais novos chegam primeiro e as duas partes se emendam.
- usa a trava de sessão do FarolJud (sessao.json) em fatias curtas e cede a vez ao botão Atualizar, à busca de hora em hora,
  à pausa da tela, à outra frente e à janela da madrugada; até 4 páginas ao mesmo tempo, na mesma sessão;
- guarda só os campos de CAMPOS, em projuris_api/desdobramentos/parte_NNNNN.jsonl.gz (cada parte só aparece inteira);
- a tabela muda durante a leitura: cada página começa no último registro da anterior e só vale se emendar com ela; se não
  emendar (registro criado ou apagado no meio), volta e lê de novo. Repetição pode haver: quem usa tira pelo ID;
- retoma de onde parou (estado.json). Terminada a leitura, chamar de novo lê só os criados depois dela.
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
PASSO = api.POR_PAGINA - 1  # cada página repete o último registro da anterior: é assim que se sabe que emendam
RECUO = 100  # quando não emenda, volta estas linhas, e o dobro a cada nova tentativa
RECUOS = 10  # recuos seguidos sem passar do último lido: parar e avisar
MARGEM = 50  # ao ler os criados depois, volta estes IDs: registro gravado com atraso fica um pouco abaixo do topo
QUEM = api.QUEM_DESDOBRAMENTOS
FOLGA_BUSCA = dt.timedelta(minutes=2)  # sai antes de a busca de hora em hora vencer, para ela achar a trava livre
SILENCIO = (dt.time(1, 20), dt.time(5, 40))  # releitura e rodada das 05:00
ESPERA_S = 20
FALHAS_SEGUIDAS = 12


def pasta():
    return api.pasta() / "desdobramentos"


def partes():
    return sorted(pasta().glob("parte_*.jsonl.gz"))


def estado():
    """{} só se a leitura nunca começou. Arquivo que não abre (em troca, no Windows) é tentado de novo e depois dá erro: tomar
    isso por vazio recomeçaria do zero, por cima das partes gravadas."""
    for tentativa in range(20):
        try:
            return json.loads((pasta() / "estado.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except (OSError, ValueError):
            if tentativa == 19:
                raise
            time.sleep(0.1)


def _gravar_estado(e):
    tmp = pasta() / "estado.json.parcial"
    tmp.write_text(json.dumps(e), encoding="utf-8")
    for tentativa in range(20):  # no Windows, trocar o arquivo falha enquanto outro processo o lê
        try:
            return os.replace(tmp, pasta() / "estado.json")
        except PermissionError:
            if tentativa == 19:
                raise
            time.sleep(0.1)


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
    from django.utils import timezone

    from .management.commands.agendador import agendador_vivo
    h = (agora or dt.datetime.now()).time()
    if SILENCIO[0] <= h < SILENCIO[1]:
        return "janela da madrugada"
    if api.pausa():
        return "ProJuris pausado na tela"
    if atualizacao.ler_pedido():
        return "atualização pedida no botão"
    if api.incremental_devido(timezone.now() + FOLGA_BUSCA) and atualizacao.ler_trava() is None and agendador_vivo():
        return "busca de hora em hora"
    if api.esperando_a_trava():
        return "outra busca do FarolJud"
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


def _nao_renova():
    raise api.FalhaApi("a sessão do ProJuris caiu: a próxima fatia entra de novo")


def _lote(cli, ex, start):
    """PARALELO páginas, cada uma começando no último registro da anterior: [(linhas, total)]. Cada uma com a sua cópia do
    cliente, na mesma sessão; nenhuma cópia abre outra sessão (as quatro se derrubariam)."""
    def uma(i):
        c = copy.copy(cli)
        c.entrar = _nao_renova
        regs = c.pagina(S, start + i * PASSO, decrescente=True, inteiro=True)
        return regs, c.ultimo_total
    return list(ex.map(uma, range(PARALELO)))


def _ids(regs):
    try:
        ids = [int(r["id-processo-desdobramento"]) for r in regs]
    except (KeyError, TypeError, ValueError):
        raise api.DadosInconsistentes("desdobramento sem ID; parei")
    if any(a <= b for a, b in zip(ids, ids[1:])):
        raise api.DadosInconsistentes("desdobramentos fora da ordem decrescente")
    return ids


def fatia(cli, e, prazo_s=FATIA_S, dizer=print):
    """Uma sessão: lê até o prazo, até ter de ceder a vez ou até o fim. Grava o que leu também se der erro.
    No estado, start é a posição do último registro lido e menor_id o ID dele: a próxima página tem de começar nele ou acima."""
    fim, pendentes, lotes, novo = time.monotonic() + prazo_s, [], 0, dict(e)
    try:
        with ThreadPoolExecutor(PARALELO) as ex:
            while time.monotonic() < fim and not novo.get("fim") and not ceder():
                for regs, total in _lote(cli, ex, novo["start"]):
                    ids, menor = _ids(regs), novo.get("menor_id")
                    if not ids or (menor and ids[0] < menor and novo["start"] > 0):
                        # nada aqui, ou começa abaixo do último lido: pode haver registro no meio que ninguém leu
                        recuos = novo["recuos"] = novo.get("recuos", 0) + 1
                        if recuos > RECUOS or (not ids and novo["start"] == 0):
                            raise api.DadosInconsistentes("a página não emenda com a anterior; parei")
                        novo["start"] = max(0, novo["start"] - RECUO * 2 ** (recuos - 1))
                        break
                    if not menor or ids[-1] < menor:  # só zera quando avança: reler o já lido não conta
                        novo["recuos"] = 0
                    pendentes += regs
                    novo.update(start=novo["start"] + len(ids) - 1, total=total or novo.get("total"),
                                menor_id=min(menor or ids[-1], ids[-1]), topo=max(novo.get("topo", 0), ids[0]))
                    if ids[-1] <= e["ate_id"] or (total and novo["start"] + 1 >= total and len(ids) < api.POR_PAGINA):
                        novo.update(fim=True, completo_ate=max(novo["topo"], e["ate_id"]), em=f"{dt.datetime.now():%Y-%m-%d %H:%M}")
                        break
                    if len(ids) < api.POR_PAGINA:  # página curta: as seguintes foram pedidas na posição errada
                        break
                api._renovar_trava()
                lotes += 1
                if lotes % LOTES_POR_PARTE == 0 and not novo.get("fim"):
                    _guardar(pendentes, novo)
                    pendentes = []
    finally:
        _guardar(pendentes, novo)
        e.clear()
        e.update(novo)
        dizer(f"{dt.datetime.now():%d/%m %H:%M} lidos {e['start']} de cima para baixo; a tabela tem {e.get('total')}")
    return e


def _livre():
    motivo = ceder()
    if motivo:
        raise api.ApiIndisponivel(f"cedi a vez: {motivo}")


def completar(cliente=api.Cliente, dormir=time.sleep, dizer=print, prazo_s=None):
    """Lê tudo o que falta, cedendo a vez quando preciso; se já terminou antes, lê os criados depois. Devolve o estado final."""
    pasta().mkdir(parents=True, exist_ok=True)
    e = estado()
    if "ate_id" not in e or e.get("fim"):
        e = {"start": 0, "fim": False, "ate_id": max(0, e["completo_ate"] - MARGEM) if e.get("completo_ate") else _maior_da_extracao(), "partes": e.get("partes", 0),
             **{k: e[k] for k in ("completo_ate", "em") if k in e}}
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
            api._pegar_trava(QUEM)
        except api.ApiIndisponivel:
            dormir(ESPERA_S)
            continue
        cli, antes = None, 0
        try:
            if ceder():  # a outra frente pode ter começado enquanto a trava era pega
                continue
            e = estado()  # outra chamada deste comando pode ter avançado enquanto esta esperava
            if e.get("fim"):
                break
            antes = e.get("start", 0)
            cli = cliente()
            cli.curto, cli.antes_de_repetir = True, _livre  # nada de esperar 20 minutos com a sessão na mão
            cli.entrar()
            fatia(cli, e, dizer=dizer)
            falhas = 0
        except (api.FalhaApi, api.ApiIndisponivel) as erro:
            if ceder():  # parou para dar a vez: não é falha
                continue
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
        dormir(min(60 * falhas, 600) if falhas else 3)  # entre fatias, quem estiver esperando a trava entra
    return e
