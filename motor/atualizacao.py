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


def ler_trava():
    """A trava em vigor (dict) ou None. Trava abandonada é apagada."""
    a = arq_trava()
    try:
        t = json.loads(a.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        t = {}
    if processo_vivo(t.get("pid")):
        return t
    if not t.get("pid"):  # a tela acabou de criar e o processo ainda está subindo
        try:
            if time.time() - a.stat().st_mtime < ESPERA_INICIO_S:
                return t
        except FileNotFoundError:
            return None
    try:
        a.unlink()
    except FileNotFoundError:
        pass
    return None


def _criar(dados):
    a = arq_trava()
    a.parent.mkdir(parents=True, exist_ok=True)
    for _ in range(2):
        try:
            fd = os.open(a, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if ler_trava() is not None:
                raise JaRodando("Já há uma atualização dos dados em andamento.")
            continue  # trava abandonada foi apagada: tenta de novo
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
    t = ler_trava()
    if t is not None and t.get("codigo") == codigo:
        try:
            arq_trava().unlink()
        except FileNotFoundError:
            pass


def iniciar(usuario):
    """Chamado pela tela: cria a trava e inicia o rodar_motor em segundo plano. JaRodando se já houver um."""
    codigo = secrets.token_hex(8)
    _criar({"codigo": codigo, "pid": None, "usuario": usuario, "desde": dt.datetime.now().isoformat(timespec="seconds")})
    try:
        pasta_log = Path(settings.PASTA_DADOS) / "motor" / "execucoes"
        pasta_log.mkdir(parents=True, exist_ok=True)
        log = open(pasta_log / f"{dt.datetime.now():%Y-%m-%d_%H%M%S}.txt", "w", encoding="utf-8")
        amb = dict(os.environ, JUDHUB_TRAVA=codigo, PYTHONIOENCODING="utf-8")
        extra = {}
        if sys.platform == "win32":  # continua rodando se o servidor da tela for reiniciado
            extra["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        else:
            extra["start_new_session"] = True
        p = subprocess.Popen([sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "rodar_motor", "--usuario", usuario],
                             cwd=settings.BASE_DIR, env=amb, stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                             **extra)
        log.close()
    except BaseException:
        soltar(codigo)
        raise
    t = ler_trava() or {}
    if t.get("codigo") == codigo and not t.get("pid"):
        t["pid"] = p.pid
        _gravar(t)
    return p.pid
