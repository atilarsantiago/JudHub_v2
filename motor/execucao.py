"""Roda o motor gerencial (cópia em motor/nucleo ou o script original) num processo separado.

Regras de pasta: saída e temporários só dentro de JUDHUB_PASTA_DADOS (C:\\JudHub\\dados). Nada é gravado na pasta das
bases (C:\\00_DADOS_JUDICIALIZACAO), em Downloads, OneDrive ou Drive.
"""
import datetime as dt
import json
import math
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import CommandError

NUCLEO = Path(__file__).resolve().parent / "nucleo"
SCRIPT_APP = NUCLEO / "gerencial_dados.py"
DETERMINISTA = Path(__file__).resolve().parent / "determinista.py"
PROIBIDAS = ("onedrive", "google drive", "googledrive", "meu drive", "my drive", "\\downloads", "/downloads")
LIMITE_SEGUNDOS = 30 * 60
VARIAVEIS_DO_MOTOR = ("CORTE", "DUMP_PROC")  # o motor lê estas do ambiente: o JudHub nunca as repassa


def pasta_bases():
    return Path(settings.PASTA_BASES_CONSOLIDADAS)


def prontas_da_consolidacao():
    return pasta_bases() / "prontas"


def pasta_prontas():
    """Bases prontas que o motor lê: as da área das fontes (C:\\JudHub\\dados\\consolidacao\\prontas), quando o
    agendador já as montou (marca 'pronta.json'); senão, as da consolidação."""
    area = Path(settings.AREA_FONTES) / "prontas"
    if (area / "publicando.json").exists():
        # o agendador está copiando bases para a área (ou parou no meio e vai conferir de novo): conjunto incompleto
        raise CommandError("As bases do FarolJud estão sendo atualizadas pelo agendador (ou a última atualização parou no "
                           "meio e será refeita em até 1 minuto). A rodada fica para quando terminar.")
    p = area if (area / "pronta.json").is_file() else prontas_da_consolidacao()
    if not p.is_dir():
        raise CommandError(f"Pasta das bases prontas não encontrada: {p}")
    return p


def retrato_das_bases(historico=None, prontas=None):
    """Nome, tamanho e data de cada arquivo das bases prontas (e do histórico do painel de auditoria): se mudar no meio de
    uma rodada, a rodada falha."""
    raiz = Path(prontas) if prontas else pasta_prontas()
    r = sorted((str(p.relative_to(raiz)), p.stat().st_size, p.stat().st_mtime_ns) for p in raiz.rglob("*.parquet"))
    if historico is not None:
        h = Path(historico)
        r.append(("historico", h.stat().st_size, h.stat().st_mtime_ns))
    return r


def script_original():
    p = pasta_bases() / "codigo" / "gerencial_dados.py"
    if not p.is_file():
        raise CommandError(f"Script original do motor não encontrado: {p}")
    return p


def pasta_gravavel(p):
    """Confere que p fica dentro de JUDHUB_PASTA_DADOS e fora das pastas proibidas; devolve o caminho resolvido."""
    p = Path(p).resolve()
    dados = Path(settings.PASTA_DADOS).resolve()
    bases = pasta_bases().resolve()
    texto = str(p).lower()
    if not p.is_relative_to(dados):
        raise CommandError(f"Só é permitido gravar dentro de {dados} (pedido: {p})")
    if p.is_relative_to(bases) or any(x in texto for x in PROIBIDAS):
        raise CommandError(f"Pasta proibida para gravação: {p}")
    return p


def carimbo():
    return dt.datetime.now().strftime("%Y-%m-%d_%H%M%S")


def achar_historico(indicado=None):
    """Histórico do painel de auditoria: o arquivo indicado ou o historico*.csv.gz mais recente da pasta configurada."""
    alvo = Path(indicado or settings.HISTORICO_PAINEL)
    if alvo.is_file():
        return alvo
    if alvo.is_dir():
        candidatos = sorted(alvo.glob("historico*.csv.gz"), key=lambda x: x.stat().st_mtime)
        if candidatos:
            return candidatos[-1]
    raise CommandError(f"Histórico do painel de auditoria não encontrado em {alvo}")


def criar_tmp(nome):
    tmp = pasta_gravavel(Path(settings.PASTA_DADOS) / "tmp" / f"{nome}_{carimbo()}_{os.getpid()}")
    (tmp / "home").mkdir(parents=True, exist_ok=False)
    (tmp / "duckdb").mkdir()
    return tmp


def rodar(script, saida_json, historico, tmp, externo=False, prontas=None, dump_processos=None):
    """Roda um gerencial_dados.py; devolve (resumo impresso pelo motor, segundos). Levanta CommandError se falhar.
    Roda SEMPRE pelo invólucro determinista.py (1 núcleo do DuckDB, ordem fixa): o mesmo modo do teste de ouro, no
    dia a dia e no teste. Não há opção para rodar de outro jeito: consistência dos números vem antes da velocidade.
    externo=True: versão externa (o próprio motor tira casos, número de processo, pasta e textos livres).
    dump_processos (só na interna): pasta onde o motor grava a situação por processo (DUMP_PROC = pp.pkl, como o
    gerencial.py original com --processos) e a tabela de liminares _H (h.pkl), para as tabelas por processo para IA."""
    saida_json = pasta_gravavel(saida_json)
    tmp = pasta_gravavel(tmp)
    saida_json.parent.mkdir(parents=True, exist_ok=True)
    # Ambiente sem a configuração do JudHub (chave secreta, senha do banco etc. não vão para o motor)
    # CORTE e DUMP_PROC mudam o que o motor calcula ou grava: nunca vêm do ambiente de quem rodou (vale o padrão do motor)
    amb = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE")) and k.upper() not in VARIAVEIS_DO_MOTOR}
    amb.update({
        "JUDHUB_MOTOR_PRONTAS": str(prontas or pasta_prontas()),
        "JUDHUB_MOTOR_TMP": str(tmp / "duckdb"),
        # o script original usa ~/conv_tmp: a "casa" aponta para a pasta temporária do JudHub
        "USERPROFILE": str(tmp / "home"),
        "HOME": str(tmp / "home"),
        "PYTHONDONTWRITEBYTECODE": "1",  # não cria __pycache__ ao lado do script (nem na pasta das bases)
        "PYTHONIOENCODING": "utf-8",
    })
    amb["PYTHONHASHSEED"] = "0"  # ordem fixa dos conjuntos do Python
    if dump_processos is not None and not externo:  # definido aqui pelo JudHub (nunca vem do ambiente de quem rodou)
        Path(dump_processos).mkdir(parents=True, exist_ok=True)
        amb["DUMP_PROC"] = str(Path(dump_processos) / "pp.pkl")
        amb["JUDHUB_DUMP_H"] = str(Path(dump_processos) / "h.pkl")
        amb["JUDHUB_DUMP_DINHEIRO"] = str(Path(dump_processos) / "dinheiro.pkl")
    comando = [sys.executable, "-B", str(DETERMINISTA), str(script), str(saida_json), str(historico)]
    if externo:  # versão externa do motor: sem número de processo, pasta ou dados de caso que identifiquem
        comando.append("--externo")
    inicio = time.monotonic()
    try:
        r = subprocess.run(comando, cwd=tmp, env=amb,
                           capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=LIMITE_SEGUNDOS)
    except subprocess.TimeoutExpired:
        raise CommandError(f"O motor passou de {LIMITE_SEGUNDOS // 60} minutos e foi interrompido.")
    segundos = round(time.monotonic() - inicio, 1)
    if r.returncode != 0 or not saida_json.is_file():
        # A saída de erro pode trazer valores das bases: vai para um arquivo em C:\JudHub\dados, nunca para o registro.
        pasta_err = pasta_gravavel(Path(settings.PASTA_DADOS) / "motor" / "erros")
        pasta_err.mkdir(parents=True, exist_ok=True)
        arq = pasta_err / f"{carimbo()}_{os.getpid()}.txt"
        arq.write_text((r.stderr or "") + "\n--- saída ---\n" + (r.stdout or ""), encoding="utf-8")
        erro = r.stderr or ""
        if "leitura do número do processo com erro" in erro or "leitura nova perdeu" in erro:
            # conferência da leitura do número do processo (regras.confere_leitura / gerencial_dados): a rodada não vale
            raise CommandError("O motor parou na conferência da leitura do número do processo (a leitura deu resultado diferente "
                               f"do esperado). Nada foi publicado; o painel continua na rodada anterior. Detalhes em {arq}")
        raise CommandError(f"O motor falhou (código {r.returncode}). Detalhes em {arq}")
    linhas = [x for x in r.stdout.strip().splitlines() if x.startswith("{")]
    resumo = json.loads(linhas[-1]) if linhas else {}
    return resumo, segundos


def apagar_tmp(tmp):
    tmp = pasta_gravavel(tmp)
    if tmp.parent.name == "tmp":
        shutil.rmtree(tmp, ignore_errors=True)
        if tmp.exists():
            print(f"Aviso: não consegui apagar toda a pasta temporária {tmp}; apague-a à mão.", file=sys.stderr)


def bloqueios_por_quadro(dados, ano):
    """[registros, valor] do bloqueio desde 'ano' (sem condenação, todas as naturezas) em cada quadro que mostra esse
    total: o passo a passo ("como chegamos ao valor"), "Quanto custa" (listas L e LX) e a Visão total."""
    final = dados["meta"]["funil_blq"][str(ano)]["final"]
    y0 = int(dados["meta"]["y0"])
    desde, ultima = (int(ano) - y0) * 12, str(dados["meta"].get("ultima_decisao") or "")
    # "Quanto custa" vai até o mês da última decisão: na virada do mês, com garantias mais novas que os andamentos, o
    # bloqueio do mês novo fica fora dele e aqui também (a diferença vira aviso)
    ate = (int(ultima[:4]) - y0) * 12 + int(ultima[5:7]) - 1 if ultima[:4].isdigit() else None
    qc = [b for k in ("L", "LX") for r in dados[k] for b in (r[19] or []) if b[0] >= desde and (ate is None or b[0] <= ate)]
    vt = [r for r in dados["TOT"]["blq"] if r[0] >= int(ano)]
    return {"passo_a_passo": [int(final[0]), float(final[1])], "quanto_custa": [len(qc), float(sum(b[1] for b in qc))],
            "visao_total": [sum(int(r[2]) for r in vt), float(sum(r[3] for r in vt))]}


def bloqueios_diferentes(dados):
    """Lista de diferenças entre os quadros (vazia = todos iguais): mesma quantidade e mesmo valor (as listas de "Quanto custa"
    trazem cada valor arredondado para reais)."""
    saida = []
    for ano in dados["meta"]["funil_blq"]:
        q = bloqueios_por_quadro(dados, ano)
        n, v = q["passo_a_passo"]
        for k, (n2, v2) in q.items():
            if n2 != n or abs(v2 - v) > max(1.0, 0.05 * n):
                saida.append(f"bloqueios desde {ano}: {k} {n2} / {v2:.2f} x {n} / {v:.2f} no passo a passo")
    return saida


def totais(dados, historico):
    """Totais principais para conferir com o painel gerencial."""
    meta = dados.get("meta", {})
    foto = max(dados.get("C", {}) or [""])
    casos = len(dados.get("C", {}).get(foto, []))
    blq = meta.get("funil_blq", {}).get("2026", {}).get("final", [None, None])
    lib = meta.get("tot", {}).get("lib", {}).get("r", [])
    # despesamento = grupo 'p' (pago ao adverso) das liberações em 2026, sem condenação (cond = 0). O mês 0 é janeiro do
    # ano do corte (meta.y0: 2024 até 15/12/2026, 2022 desde 16/12/2026)
    m26 = (2026 - int(meta.get("y0", 2024))) * 12
    desp = sum(x[5] for x in lib if x[1] == "Cível" and x[2] == "p" and m26 <= x[0] <= m26 + 11 and x[3] == 0)
    civ = None
    try:
        import pandas as pd
        h = pd.read_csv(historico, sep=";", dtype=str, keep_default_na=False, usecols=["foto", "natureza"])
        civ = int(h[h.foto == foto].natureza.str.match("C.vel").sum())
    except Exception:  # o total Cível é só conferência; não impede o resultado
        pass
    return {
        "foto": foto,
        "casos": casos,
        "casos_civel": civ,
        "bloqueio_2026_todas_naturezas_milhoes": round(blq[1] / 1e6, 1) if blq and blq[1] is not None else None,
        "despesamento_civel_2026_milhoes": round(desp / 1e6, 1),
        "bases": meta.get("bases", {}),
    }


IGNORAR = {"/meta/gerado"}  # só o horário de geração pode diferir
# chaves que só a cópia do FarolJud grava (até que dia vão os bloqueios): no teste de ouro o original não as tem
SO_NO_FAROLJUD = {"/TOT/blq_data", "/meta/tot/blq_data"}


def md5(caminho):
    """md5 de um arquivo (para provar quais versões foram comparadas)."""
    import hashlib
    return hashlib.md5(Path(caminho).read_bytes()).hexdigest()


def descrever_falha(e):
    """Texto da falha para o registro: a mensagem só quando é nossa (CommandError); senão, só o tipo do erro."""
    if isinstance(e, CommandError):
        return str(e)[:500]
    return f"{type(e).__name__} (interrompido)" if isinstance(e, KeyboardInterrupt) else type(e).__name__


def comparar(a, b, caminho="", difs=None, limite=30):
    """Compara dois JSON (a = JudHub, b = original) chave por chave, sem tolerância nos números.
    Devolve {'total': nº de diferenças, 'itens': as primeiras 'limite' descritas}."""
    if difs is None:
        difs = {"total": 0, "itens": [], "por_bloco": {}}

    def anota(msg):
        difs["total"] += 1
        bloco = (caminho or "/").strip("/").split("/", 1)[0] or "/"
        difs["por_bloco"][bloco] = difs["por_bloco"].get(bloco, 0) + 1
        if len(difs["itens"]) < limite:
            difs["itens"].append(f"{caminho or '/'}: {msg}")

    if isinstance(a, dict) and isinstance(b, dict):
        for k in sorted(set(a) | set(b), key=str):
            if f"{caminho}/{k}" in IGNORAR and k in a and k in b:
                continue  # só o valor é ignorado; a chave tem de existir nos dois
            if k not in a:
                anota(f"chave {k!r} só no original")
            elif k not in b:
                if f"{caminho}/{k}" not in SO_NO_FAROLJUD:
                    anota(f"chave {k!r} só no FarolJud")
            else:
                comparar(a[k], b[k], f"{caminho}/{k}", difs, limite)
    elif isinstance(a, list) and isinstance(b, list):
        if len(a) != len(b):
            anota(f"tamanho diferente (FarolJud {len(a)}, original {len(b)})")
        for i, (x, y) in enumerate(zip(a, b)):
            comparar(x, y, f"{caminho}/{i}", difs, limite)
    elif isinstance(a, float) and isinstance(b, float) and math.isnan(a) and math.isnan(b):
        pass  # NaN nos dois lados é igual
    elif type(a) is not type(b) or a != b:
        anota(f"FarolJud {str(a)[:80]!r} x original {str(b)[:80]!r}")
    return difs
