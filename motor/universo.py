"""Universo da judicialização -> pastas do ProJuris (motor/universo_montar.py), para o banco do dinheiro.

O universo e os processos casados vêm da extração completa do ProJuris (JUDHUB_PASTA_DADOS/projuris/liminares e
projuris/extracao), que só é lida. A ligação é refeita só quando um desses arquivos (ou a PBL da rodada) muda; o
resultado fica em JUDHUB_PASTA_DADOS/universo/ (fora do código, nunca no GitHub). Sem os arquivos, o banco segue sem
a ligação (nenhuma tela depende dela). Não muda nenhum número do painel: o motor não lê este arquivo.
"""
import glob
import json
import os
import subprocess
import sys
from pathlib import Path

from django.conf import settings

from . import execucao as ex

MONTAR = Path(__file__).resolve().parent / "universo_montar.py"
LIMITE_SEGUNDOS = 15 * 60


def pasta_liminares():
    return Path(settings.PASTA_DADOS) / "projuris" / "liminares"


def pasta_extracao():
    return Path(settings.PASTA_DADOS) / "projuris" / "extracao"


def pasta_saida():
    return Path(settings.PASTA_DADOS) / "universo"


def _pbl(prontas):
    a = sorted(glob.glob(os.path.join(str(prontas), "pbl", "processos", "????-??-??.parquet")))
    return Path(a[-1]) if a else None


def entradas(prontas):
    """Os arquivos lidos (os que existem), na ordem dos argumentos de universo_montar.py. None sem universo ou processos."""
    li, exd = pasta_liminares(), pasta_extracao()
    u, p = li / "universo.csv", li / "processo.csv"
    if not (u.is_file() and p.is_file()):
        return None
    desd = [f for f in (exd / "desdobramento.parcial.jsonl.gz", exd / "desdobramento-busca.parcial.jsonl.gz") if f.is_file()]
    if not desd and (li / "desdobramento.csv").is_file():
        desd = [li / "desdobramento.csv"]
    pbl = _pbl(prontas)
    return {"universo": u, "processo": p, "desdobramentos": desd, "pbl": pbl}


def _identidade(ent):
    arqs = [ent["universo"], ent["processo"], *ent["desdobramentos"]] + ([ent["pbl"]] if ent["pbl"] else [])
    return [[str(a), a.stat().st_size, int(a.stat().st_mtime)] for a in arqs] + [MONTAR.stat().st_size]


def preparar(prontas, tmp):
    """Caminho do universo.parquet atualizado (refaz só se a entrada mudou), ou None sem os arquivos."""
    ent = entradas(prontas)
    if ent is None:
        return None
    saida = pasta_saida()
    arq, marca = saida / "universo.parquet", saida / "entrada.json"
    ident = _identidade(ent)
    try:
        if arq.is_file() and json.loads(marca.read_text(encoding="utf-8")) == ident:
            return arq
    except (OSError, ValueError):
        pass
    saida.mkdir(parents=True, exist_ok=True)
    novo = saida / "universo.parquet.novo"
    amb = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE")) and k.upper() not in ex.VARIAVEIS_DO_MOTOR}
    amb.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
                "JUDHUB_MOTOR_TMP": str(Path(tmp) / "duckdb_universo")})
    Path(amb["JUDHUB_MOTOR_TMP"]).mkdir(parents=True, exist_ok=True)
    r = subprocess.run([sys.executable, "-B", str(MONTAR), str(ent["universo"]), str(ent["processo"]), str(pasta_extracao()),
                        str(ent["pbl"] or ""), str(novo)], cwd=str(tmp), env=amb, capture_output=True, text=True,
                       encoding="utf-8", errors="replace", timeout=LIMITE_SEGUNDOS)
    if r.returncode != 0:
        pasta_err = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "motor" / "erros")
        pasta_err.mkdir(parents=True, exist_ok=True)
        e = pasta_err / f"{ex.carimbo()}_{os.getpid()}_universo.txt"
        e.write_text((r.stderr or "") + "\n--- saída ---\n" + (r.stdout or ""), encoding="utf-8")
        raise RuntimeError(f"universo_montar.py falhou (código {r.returncode}); detalhes em {e}")
    os.replace(novo, arq)
    os.replace(str(novo) + ".json", saida / "universo.json")
    marca.write_text(json.dumps(ident), encoding="utf-8")
    return arq
