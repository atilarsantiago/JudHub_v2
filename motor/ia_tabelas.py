"""Tabelas por processo para IA no painel interno (ia_proc_A e ia_proc_B), como o gerencial.py original com --processos.

Passos, todos em subprocesso e na pasta temporária da rodada (a memória do notebook é curta):
1. o motor da rodada (interno) gravou pp.pkl (DUMP_PROC) e h.pkl (tabela de liminares _H) em PASTA/;
2. processos_por_base.py (cópia adaptada do montar.py da consolidação) monta X.pkl e meta.pkl: lista única de processos x
   bases (ProJuris, PBL, planilha, Kanban, Acervo, Pulso, deliberação);
3. ia_processos.py (cópia exata, motor/nucleo) monta as tabelas A e B e o resumo .json. Ele procura as requisições do ProJuris
   em ../prontas/projuris/requisicoes a partir da pasta do script: a cópia roda de PASTA/codigo, com a requisição mais nova
   das bases da rodada copiada em PASTA/prontas/projuris/requisicoes.
Os marcadores do modelo são preenchidos como no gerencial.py original. Só para a versão interna (quem vê dados pessoais).
"""
import base64
import datetime as dt
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

from django.conf import settings
from django.core.management.base import CommandError

from . import execucao as ex

AQUI = Path(__file__).resolve().parent
MONTAR = AQUI / "processos_por_base.py"
IA_PROCESSOS = ex.NUCLEO / "ia_processos.py"
# o mesmo texto que o gerencial.py original monta para __IA_BASES__
NOMES = {"projuris/processos": "ProJuris (processos)", "projuris/andamentos": "ProJuris (andamentos)",
         "projuris/garantias": "ProJuris (garantias)", "projuris/liberacoes": "ProJuris (liberações)",
         "projuris/movimentacao_financeira": "ProJuris (movimentação judicial)", "pbl/processos": "PBL",
         "planilha": "planilha da Judicialização", "deliberacao": "deliberação da alta gestão"}
PULSO_CASOS = "casos-abertos-completo.csv"
PULSO_OBRIGACOES = "base-obrigacoes-????-??-??-????.csv"  # só o nome padrão da exportação (cópia "(1)" etc. fica de fora)
NOME_OBRIGACOES = re.compile(r"base-obrigacoes-\d{4}-\d{2}-\d{2}-\d{4}\.csv")  # o mesmo filtro do processos_por_base.py
LIMITE_SEGUNDOS = 15 * 60  # por etapa (a rodada fica com a trava enquanto isso)


class SemTabelas(CommandError):  # CommandError: a mensagem vai inteira para o registro (ex.descrever_falha)
    pass


def pasta_pulso() -> Path:
    return Path(getattr(settings, "PASTA_PULSO", None) or Path(settings.PASTA_DADOS) / "pulso")


def situacao_pulso(pasta=None):
    """{"pasta", "ok", "casos", "obrigacoes", "data"}: as duas exportações do Pulso que a lista usa (a de obrigações
    pela mais nova, pela data no nome). Sem as duas, a lista de processos sai sem o Pulso."""
    p = Path(pasta or pasta_pulso())
    casos = p / PULSO_CASOS
    def data_ok(nome):
        try:
            return bool(dt.date.fromisoformat(nome[16:26]))
        except ValueError:
            return False
    obr = sorted(x for x in p.glob(PULSO_OBRIGACOES) if NOME_OBRIGACOES.fullmatch(x.name) and data_ok(x.name))
    s = {"pasta": str(p), "casos": None, "obrigacoes": None, "data": None, "ok": False}
    if casos.is_file():
        s["casos"] = {"arquivo": casos.name, "alterado_em": dt.datetime.fromtimestamp(casos.stat().st_mtime).strftime("%d/%m/%Y %H:%M")}
    if obr:
        s["obrigacoes"] = {"arquivo": obr[-1].name}
        s["data"] = obr[-1].name[16:26]  # base-obrigacoes-AAAA-MM-DD-hhmm.csv
    try:
        dt.date.fromisoformat(s["data"] or "")
    except ValueError:
        s["data"] = None
    s["ok"] = bool(s["casos"] and s["obrigacoes"] and s["data"])
    return s


def _rodar(comando, cwd, tmp):
    amb = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE")) and k.upper() not in ex.VARIAVEIS_DO_MOTOR}
    # PYTHONUTF8: arquivos em UTF-8 como no Linux, onde os originais rodam (sem isso o Windows grava o .json em cp1252)
    amb.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONHASHSEED": "0", "PYTHONUTF8": "1",
                "JUDHUB_MOTOR_TMP": str(Path(tmp) / "duckdb_ia")})
    Path(amb["JUDHUB_MOTOR_TMP"]).mkdir(parents=True, exist_ok=True)
    try:
        r = subprocess.run(comando, cwd=cwd, env=amb, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=LIMITE_SEGUNDOS)
    except subprocess.TimeoutExpired:
        raise SemTabelas(f"{Path(comando[2]).name} passou de {LIMITE_SEGUNDOS // 60} minutos e foi interrompido")
    if r.returncode != 0:
        # a saída pode trazer valores das bases: vai para um arquivo em C:\JudHub\dados, nunca para o registro
        pasta_err = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "motor" / "erros")
        pasta_err.mkdir(parents=True, exist_ok=True)
        arq = pasta_err / f"{ex.carimbo()}_{os.getpid()}_ia.txt"
        arq.write_text((r.stderr or "") + "\n--- saída ---\n" + (r.stdout or ""), encoding="utf-8")
        raise SemTabelas(f"{Path(comando[2]).name} falhou (código {r.returncode}); detalhes em {arq}")
    return r.stdout


def gerar(prontas, pasta, tmp, pulso=None):
    """Monta as tabelas em PASTA (que já tem pp.pkl e h.pkl do motor). Devolve {"marcadores": {...}, "resumo": {...}}."""
    pasta = ex.pasta_gravavel(pasta)
    for a in ("pp.pkl", "h.pkl"):
        if not (pasta / a).is_file():
            raise SemTabelas(f"o motor não gravou {a}")
    sp = situacao_pulso(pulso)
    pu = sp["pasta"] if sp["ok"] else "-"
    _rodar([sys.executable, "-B", str(MONTAR), str(prontas), pu, str(pasta / "h.pkl"), str(ex.SCRIPT_APP), str(pasta)],
           pasta, tmp)
    # cópia exata do ia_processos.py rodando de PASTA/codigo, com as requisições da rodada em PASTA/prontas
    cod = pasta / "codigo"
    cod.mkdir(exist_ok=True)
    shutil.copyfile(IA_PROCESSOS, cod / "ia_processos.py")
    req = sorted((Path(prontas) / "projuris" / "requisicoes").glob("????-??-??.parquet"))
    if req:
        dest = pasta / "prontas" / "projuris" / "requisicoes"
        dest.mkdir(parents=True, exist_ok=True)
        if (dest / req[-1].name).exists():  # sobra de uma tentativa anterior nesta pasta temporária
            (dest / req[-1].name).unlink()
        shutil.copy2(req[-1], dest / req[-1].name)  # cópia (não link): nada muda na pasta das bases, nem metadado
    saida = pasta / "ia_proc.csv.gz"
    impresso = _rodar([sys.executable, "-B", str(cod / "ia_processos.py"), str(pasta / "pp.pkl"), str(pasta / "X.pkl"),
                       str(saida)], cod, tmp)
    m = json.loads((pasta / "ia_proc.csv.gz.json").read_text(encoding="utf-8"))
    bases = "; ".join(f"{v} de {dt.datetime.strptime(m['bases'][k], '%Y-%m-%d').strftime('%d/%m/%Y')}"
                      for k, v in NOMES.items() if k in m["bases"])
    if m.get("datas_lista", {}).get("Pulso"):
        bases += f"; Pulso de {dt.datetime.strptime(m['datas_lista']['Pulso'], '%Y-%m-%d').strftime('%d/%m/%Y')}"
    else:  # sem exportação do Pulso na pasta da fonte: a lista sai sem ele (colunas do Pulso vazias)
        bases += "; Pulso: sem exportação nesta rodada (colunas pulso, pulso_caso_aberto e pulso_etapa não informadas)"
    marc = {"__IA_A__": base64.b64encode((pasta / "ia_proc_A.csv.gz").read_bytes()).decode(),
            "__IA_B__": base64.b64encode((pasta / "ia_proc_B.csv.gz").read_bytes()).decode(),
            "__IA_NA__": f"{m['A']['linhas']:,}".replace(",", "."), "__IA_NB__": f"{m['B']['linhas']:,}".replace(",", "."),
            "__IA_BASES__": bases}
    resumo = {"linhas_A": m["A"]["linhas"], "linhas_B": m["B"]["linhas"], "pulso": sp["data"] if sp["ok"] else None,
              "requisicoes": m["bases"].get("projuris/requisicoes"),
              "escritorio": next((x for x in impresso.splitlines() if x.startswith("requisições ao escritório")), "")}
    return {"marcadores": marc, "resumo": resumo}
