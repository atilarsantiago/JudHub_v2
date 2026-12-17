"""Atualizar os dados pela tela: roda o rodar_motor em segundo plano, um de cada vez.

Trava: o arquivo JUDHUB_PASTA_DADOS/motor/rodando.json, criado de forma exclusiva (só um consegue criar). Quem cria é o dono
da rodada; o rodar_motor apaga a trava ao terminar (com sucesso ou falha). Trava de processo que não existe mais (máquina
desligada no meio, por exemplo) é descartada sozinha.
- Pela tela: a página cria a trava com um código, inicia o rodar_motor e passa o código pela variável JUDHUB_TRAVA; o comando
  confere o código e assume a trava.
- Pela linha de comando: o próprio rodar_motor cria a trava; se outra rodada estiver em andamento, ele para.
"""
import datetime as dt
import json
import os
import secrets
import subprocess
import sys
import time
from pathlib import Path

from django.conf import settings

ESPERA_INICIO_S = 120  # trava sem processo ainda (a tela acabou de criar): vale por até 2 minutos
ILEGIVEL_S = 30
VALIDADE_S = 3 * 60 * 60  # nenhuma rodada passa de 3 horas (o motor é interrompido em 30 minutos por versão)


class JaRodando(Exception):
    pass


def arq_trava():
    return Path(settings.PASTA_DADOS) / "motor" / "rodando.json"


def processo_vivo(pid):
    if not pid:
        return False
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.OpenProcess.restype = wintypes.HANDLE
        h = k.OpenProcess(0x1000, False, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            codigo = wintypes.DWORD()
            ok = k.GetExitCodeProcess(h, ctypes.byref(codigo))
            return bool(ok) and codigo.value == 259  # STILL_ACTIVE
        finally:
            k.CloseHandle(h)
    try:
        os.kill(int(pid), 0)  # fora do Windows, o sinal 0 só confere se o processo existe
        return True
    except OSError:
        return False


def _abandonada(t, idade_s):
    """Trava sem dono: processo que não existe mais, número de processo reaproveitado pelo Windows (trava mais velha que a
    validade) ou trava criada pela tela cujo processo não subiu."""
    if idade_s > VALIDADE_S:
        return True
    if not t.get("pid"):
        return idade_s > ESPERA_INICIO_S
    return not processo_vivo(t.get("pid"))


def ler_trava():
    """A trava em vigor (dict) ou None. Só lê: quem apaga trava abandonada é _criar, com exclusão mútua."""
    a = arq_trava()
    idade = 0.0
    try:
        idade = time.time() - a.stat().st_mtime
        t = json.loads(a.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        if idade > ILEGIVEL_S:  # vazia ou corrompida há mais de meio minuto: ninguém está gravando, é sobra
            return None
        return {"usuario": "?", "desde": "", "ilegivel": True}  # sendo gravada agora: conta como em vigor
    return None if _abandonada(t, idade) else t


def _limpar_abandonada():
    """Apaga a trava abandonada com exclusão mútua (dois pedidos ao mesmo tempo não apagam a trava nova um do outro)."""
    a = arq_trava()
    mutex = a.with_name(a.name + ".mexendo")
    try:
        fd = os.open(mutex, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        try:
            if time.time() - mutex.stat().st_mtime > 60:  # sobra de um processo que morreu no meio
                mutex.unlink()
        except OSError:
            pass
        return
    os.close(fd)
    try:
        try:
            idade = time.time() - a.stat().st_mtime
        except OSError:
            return
        try:
            abandonada = _abandonada(json.loads(a.read_text(encoding="utf-8")), idade)
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            abandonada = idade > ILEGIVEL_S
        if abandonada:
            try:
                a.unlink()
            except OSError:
                pass
    finally:
        try:
            mutex.unlink()
        except OSError:
            pass


def _criar(dados):
    a = arq_trava()
    a.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(3):
        try:
            fd = os.open(a, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if ler_trava() is not None:
                raise JaRodando("Já há uma atualização dos dados em andamento.")
            _limpar_abandonada()
            time.sleep(0.2)
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(dados, f)
        return
    raise JaRodando("Já há uma atualização dos dados em andamento.")


def _gravar(dados):
    a = arq_trava()
    parcial = a.with_name(a.name + ".parcial")
    parcial.write_text(json.dumps(dados), encoding="utf-8")
    os.replace(parcial, a)


def assumir(usuario):
    """Chamado pelo rodar_motor no início. Devolve o código da trava (para soltar no fim)."""
    codigo = os.environ.get("JUDHUB_TRAVA")
    if codigo:
        t = ler_trava()
        if t is None or t.get("codigo") != codigo:
            raise JaRodando("A trava desta atualização não existe mais.")
        t["pid"] = os.getpid()
        _gravar(t)
        return codigo
    codigo = secrets.token_hex(8)
    _criar({"codigo": codigo, "pid": os.getpid(), "usuario": usuario, "desde": dt.datetime.now().isoformat(timespec="seconds")})
    return codigo


def soltar(codigo):
    try:
        t = json.loads(arq_trava().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return
    if t.get("codigo") == codigo:
        for _ in range(5):  # no Windows, a página pode estar lendo o arquivo neste instante
            try:
                arq_trava().unlink()
                return
            except FileNotFoundError:
                return
            except OSError:
                time.sleep(0.5)


# ---- pedido de atualização completa (botão "Atualizar agora" com o agendador ligado) -----------------------------------
# O botão não roda o motor direto: grava o pedido e o agendador, na passada seguinte (até 1 minuto), confere TODAS as fontes
# ativas (puxa o que mudou) e só então roda o motor em nome de quem pediu. Assim "Atualizar" usa sempre o que há de mais novo.
PEDIDO_VALIDADE_S = 3 * 60 * 60  # sobra antiga (o agendador estava parado): descartada. Agendador parado: a tela já descarta


def arq_pedido():
    return Path(settings.PASTA_DADOS) / "motor" / "pedido_atualizar.json"


def ler_pedido():
    """O pedido em aberto ({"usuario", "quando"}) ou None. Pedido velho demais é descartado."""
    a = arq_pedido()
    try:
        p = json.loads(a.read_text(encoding="utf-8"))
        quando = dt.datetime.fromisoformat(p["quando"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if (dt.datetime.now() - quando).total_seconds() > PEDIDO_VALIDADE_S:
        apagar_pedido()
        return None
    return p


def _arq_atendendo():
    return arq_pedido().with_name("pedido_atualizar.atendendo.json")


def tomar_pedido():
    """O agendador toma o pedido ANTES de iniciar a rodada (renomeia para .atendendo): um pedido nunca gera duas rodadas,
    mesmo que apagar o arquivo falhe depois. Devolve o pedido tomado ou None."""
    p = ler_pedido()
    if p is None:
        return None
    for _ in range(5):  # no Windows, a página pode estar lendo o arquivo neste instante
        try:
            os.replace(arq_pedido(), _arq_atendendo())
            return p
        except FileNotFoundError:
            return None
        except OSError:
            time.sleep(0.5)
    return None  # não conseguiu tomar: tenta na próxima passada


def devolver_pedido():
    """A rodada não começou (outra começou antes): o pedido volta a valer."""
    try:
        os.replace(_arq_atendendo(), arq_pedido())
    except OSError:
        pass


def concluir_pedido():
    _apagar(_arq_atendendo())


def pedir(usuario):
    """Grava o pedido (se já houver um em aberto, ele vale: devolve o existente)."""
    atual = ler_pedido()
    if atual:
        return atual
    p = {"usuario": usuario, "quando": dt.datetime.now().isoformat(timespec="seconds")}
    a = arq_pedido()
    a.parent.mkdir(parents=True, exist_ok=True)
    parcial = a.with_name(a.name + ".parcial")
    parcial.write_text(json.dumps(p), encoding="utf-8")
    os.replace(parcial, a)
    return p


def _apagar(a):
    for _ in range(5):  # no Windows, a página pode estar lendo o arquivo neste instante
        try:
            a.unlink()
            return
        except FileNotFoundError:
            return
        except OSError:
            time.sleep(0.5)


def apagar_pedido():
    _apagar(arq_pedido())


def iniciar(usuario):
    """Chamado pela tela: cria a trava e inicia o rodar_motor em segundo plano. JaRodando se já houver um."""
    codigo = secrets.token_hex(8)
    _criar({"codigo": codigo, "pid": None, "usuario": usuario, "desde": dt.datetime.now().isoformat(timespec="seconds")})
    try:
        pasta_log = Path(settings.PASTA_DADOS) / "motor" / "execucoes"
        pasta_log.mkdir(parents=True, exist_ok=True)
        log = open(pasta_log / f"{dt.datetime.now():%Y-%m-%d_%H%M%S}.txt", "w", encoding="utf-8")
        try:
            amb = dict(os.environ, JUDHUB_TRAVA=codigo, PYTHONIOENCODING="utf-8")
            extra = {}
            if sys.platform == "win32":  # continua rodando se o servidor da tela for reiniciado
                extra["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
            else:
                extra["start_new_session"] = True
            p = subprocess.Popen([sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "rodar_motor", f"--usuario={usuario}"],
                                 cwd=settings.BASE_DIR, env=amb, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                 **extra)
        finally:
            log.close()
    except BaseException:
        soltar(codigo)
        raise
    t = ler_trava() or {}
    if t.get("codigo") == codigo and not t.get("pid"):  # o comando ainda não assumiu: guarda o número do processo
        t["pid"] = p.pid
        _gravar(t)
    return p.pid
