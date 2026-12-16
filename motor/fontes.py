"""Conferência das fontes de dados (usada pelo agendador e pelo botão "Conferir agora").

Onde grava (tudo dentro de C:\\JudHub\\dados; as fontes só são LIDAS):
- fontes\\<id>\\<data_hora>\\<arquivo>: a cópia de cada versão nova de uma planilha (guardada por DIAS_GUARDAR dias);
- consolidacao\\: a área de trabalho, com a mesma estrutura da consolidação (codigo, brutas, prontas, catalogo). As rotinas de
  conversão (motor/conversao, cópias exatas da consolidação) rodam ali, sem mudar nada nelas, então a conversão é a mesma;
- consolidacao\\prontas\\pronta.json: marca que a área tem as bases prontas e o motor passa a ler dali.

Uma conferência:
1. acha o arquivo (ou a lista de arquivos, em pasta de bases prontas) e compara tamanho e data com a última cópia;
2. se mudou, espera o arquivo ficar estável (OneDrive sincronizando ou alguém salvando) e confere o hash;
3. se o conteúdo mudou, copia e converte (planilha) ou copia os arquivos novos (bases prontas) e marca a fonte como
   aguardando rodada do motor. Sem mudança: só registra.
O agendador faz isso com a trava do motor (motor/rodando.json): nunca converte durante uma rodada, nem roda durante uma conversão.
"""
import datetime as dt
import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from . import execucao as ex
from .models import Conferencia, Fonte

CONVERSAO = Path(__file__).resolve().parent / "conversao"
ROTINAS = ("converter.py", "atualizar.py", "catalogo.py", "juntar_projuris.py")
DIAS_GUARDAR = 7
ESPERA_ESTAVEL_S = 5
LIMITE_CONVERSAO_S = 20 * 60
SISTEMA_DO_TIPO = {Fonte.Tipo.PLANILHA: "planilha_judicializacao", Fonte.Tipo.PROJURIS: "projuris", Fonte.Tipo.PBL: "pbl",
                   Fonte.Tipo.DELIBERACAO: "deliberacao", Fonte.Tipo.PULSO: "pulso"}


class FonteIndisponivel(Exception):
    pass


def area():
    return ex.pasta_gravavel(Path(settings.AREA_FONTES))


def _sha256(p, bloco=1 << 20):
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(bloco), b""):
            h.update(b)
    return h.hexdigest()


def _estat(p):
    s = p.stat()
    return {"tamanho": s.st_size, "mtime_ns": s.st_mtime_ns}


def _ignorar(nome):
    # arquivos temporários do Office (~$...) e de sincronização
    return nome.startswith(("~$", ".~", "~")) or nome.lower().endswith((".tmp", ".partial", ".crdownload"))


def achar_arquivo(fonte):
    """Planilha: o próprio arquivo, ou o mais recente da pasta que case com o padrão."""
    p = Path(fonte.caminho)
    if p.is_file():
        return p
    if p.is_dir():
        padrao = (fonte.padrao or "*.xlsx").replace("\\", "/")
        cands = [x for x in p.glob(padrao) if x.is_file() and not _ignorar(x.name)]
        if not cands:
            raise FonteIndisponivel(f"nenhum arquivo com o padrão {padrao} na pasta")
        return max(cands, key=lambda x: (x.stat().st_mtime_ns, x.name))
    raise FonteIndisponivel("caminho não encontrado (pasta não sincronizada ou sem acesso?)")


def listar_prontas(fonte):
    """Bases prontas: (caminho relativo, tamanho, data) de cada .parquet da pasta (com as subpastas)."""
    p = Path(fonte.caminho)
    if not p.is_dir():
        raise FonteIndisponivel("pasta não encontrada")
    itens = sorted((x.relative_to(p).as_posix(), x.stat().st_size, x.stat().st_mtime_ns)
                   for x in p.rglob("*.parquet") if x.is_file() and not _ignorar(x.name))
    if not itens:
        raise FonteIndisponivel("pasta sem bases prontas (.parquet)")
    return p, itens


def preparar_area():
    """Monta a área de trabalho com as rotinas de conversão (cópias exatas; recopia se mudarem no código)."""
    a = area()
    for sub in ("codigo", "brutas", "prontas", "catalogo"):
        (a / sub).mkdir(parents=True, exist_ok=True)
    for nome in ROTINAS:
        orig, dest = CONVERSAO / nome, a / "codigo" / nome
        if not dest.is_file() or dest.read_bytes() != orig.read_bytes():
            shutil.copyfile(orig, dest)
    return a


def _registrar(fonte, resultado, arquivo="", **detalhe):
    return Conferencia.objects.create(fonte=fonte, fonte_nome=fonte.nome, resultado=resultado, arquivo=arquivo[:300],
                                      detalhe=detalhe)


def _agendar(fonte, agora):
    fonte.ultima_conferencia = agora
    fonte.proxima = agora + dt.timedelta(minutes=max(1, fonte.intervalo_min))


def conferir(fonte, esperar_s=ESPERA_ESTAVEL_S):
    """Confere uma fonte. Devolve a Conferencia registrada. Chamar com a trava do motor (o agendador faz isso)."""
    agora = timezone.now()
    try:
        if fonte.formato == Fonte.Formato.PLANILHA:
            conf = _conferir_planilha(fonte, esperar_s)
        else:
            conf = _conferir_prontas(fonte, esperar_s)
    except FonteIndisponivel as e:
        fonte.situacao, fonte.erro = Fonte.Situacao.ERRO, str(e)
        conf = _registrar(fonte, "erro", erro=str(e))
    except Exception as e:  # o erro fica na fonte e no registro; o agendador segue com as outras
        fonte.situacao, fonte.erro = Fonte.Situacao.ERRO, f"{type(e).__name__}: {e}"[:2000]
        conf = _registrar(fonte, "erro", erro=fonte.erro)
    _agendar(fonte, agora)
    if conf.resultado == "aguardando":  # tenta de novo logo (o arquivo estava mudando)
        fonte.proxima = agora + dt.timedelta(minutes=1)
    fonte.save()
    return conf


def _estavel(p, esperar_s):
    a = _estat(p)
    if esperar_s:
        time.sleep(esperar_s)
    return a == _estat(p), a


def _conferir_planilha(fonte, esperar_s):
    arq = achar_arquivo(fonte)
    ant = fonte.assinatura or {}
    est = _estat(arq)
    if ant.get("arquivo") == str(arq) and ant.get("tamanho") == est["tamanho"] and ant.get("mtime_ns") == est["mtime_ns"]:
        fonte.situacao, fonte.erro = Fonte.Situacao.SEM_MUDANCA, ""
        return _registrar(fonte, "sem_mudanca", arq.name)
    estavel, est = _estavel(arq, esperar_s)
    if not estavel:
        fonte.situacao, fonte.erro = Fonte.Situacao.AGUARDANDO, ""
        return _registrar(fonte, "aguardando", arq.name, motivo="o arquivo estava mudando (sincronizando ou sendo salvo)")
    # cópia primeiro, hash da cópia: o que converte é exatamente o que foi conferido
    carimbo = ex.carimbo()
    destino = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "fontes" / str(fonte.pk) / carimbo)
    destino.mkdir(parents=True, exist_ok=True)
    copia = destino / arq.name
    shutil.copyfile(arq, copia)
    if _estat(arq) != est:
        shutil.rmtree(destino, ignore_errors=True)
        fonte.situacao, fonte.erro = Fonte.Situacao.AGUARDANDO, ""
        return _registrar(fonte, "aguardando", arq.name, motivo="o arquivo mudou durante a cópia")
    h = _sha256(copia)
    data_base = dt.datetime.fromtimestamp(est["mtime_ns"] / 1e9).strftime("%Y-%m-%d")
    nova = {"arquivo": str(arq), **est, "sha256": h, "data_base": data_base}
    if h == ant.get("sha256") and data_base == ant.get("data_base"):
        shutil.rmtree(destino, ignore_errors=True)  # mesma planilha (só a data do arquivo mudou)
        fonte.assinatura = nova
        fonte.situacao, fonte.erro = Fonte.Situacao.SEM_MUDANCA, ""
        return _registrar(fonte, "sem_mudanca", arq.name, motivo="conteúdo igual ao da última cópia")
    tabelas = converter_planilha(fonte, copia, data_base)
    fonte.assinatura = nova
    fonte.situacao, fonte.erro = Fonte.Situacao.ATUALIZADA, ""
    fonte.ultima_mudanca = timezone.now()
    fonte.aguardando_rodada = True
    return _registrar(fonte, "atualizada", arq.name, data_base=data_base, tamanho=est["tamanho"], sha256=h[:16],
                      tabelas=tabelas, linhas=sum(t["linhas"] for t in tabelas), anterior=ant.get("data_base"))


def _ambiente(tmp_home):
    amb = {k: v for k, v in os.environ.items() if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE"))}
    amb.update({"USERPROFILE": str(tmp_home), "HOME": str(tmp_home), "PYTHONDONTWRITEBYTECODE": "1",
                "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    return amb


LINHA_OK = re.compile(r"ok (\S+)/(\S+) (\d{4}-\d{2}-\d{2}): ([\d.]+) linhas")


def converter_planilha(fonte, copia, data_base):
    """Converte a cópia com o atualizar.py da consolidação (mesmas regras, layout V7 incluído). Devolve as tabelas."""
    a = preparar_area()
    sistema = SISTEMA_DO_TIPO[fonte.tipo]
    bruta = ex.pasta_gravavel(a / "brutas" / data_base / sistema)
    if bruta.exists():
        shutil.rmtree(bruta)  # uma planilha por dia: a versão nova substitui a do mesmo dia
    bruta.mkdir(parents=True)
    shutil.copyfile(copia, bruta / copia.name)
    tmp = ex.criar_tmp("conversao")
    try:
        r = subprocess.run([sys.executable, "-B", str(a / "codigo" / "atualizar.py"), data_base, "--refazer"],
                           cwd=tmp, env=_ambiente(tmp / "home"), capture_output=True, text=True, encoding="utf-8",
                           errors="replace", timeout=LIMITE_CONVERSAO_S)
    finally:
        ex.apagar_tmp(tmp)
    saida = r.stdout or ""
    if r.returncode != 0 or "ERRO" in saida:
        arq = _guardar_erro(saida + "\n--- erros ---\n" + (r.stderr or ""))
        raise RuntimeError(f"a conversão falhou (código {r.returncode}); detalhes em {arq}")
    tabelas = [{"tabela": m.group(2), "linhas": int(m.group(4).replace(".", ""))} for m in LINHA_OK.finditer(saida)
               if m.group(1) == sistema]
    if not tabelas:
        arq = _guardar_erro(saida + "\n--- erros ---\n" + (r.stderr or ""))
        raise RuntimeError(f"a conversão não gerou nenhuma tabela (layout da planilha mudou?); detalhes em {arq}")
    marcar_area_pronta()
    return tabelas


def _guardar_erro(texto):
    # a saída da conversão pode trazer valores da planilha: vai para arquivo em C:\JudHub\dados, nunca para o registro
    pasta = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "fontes" / "erros")
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / f"{ex.carimbo()}_{os.getpid()}.txt"
    arq.write_text(texto, encoding="utf-8")
    return arq


def _conferir_prontas(fonte, esperar_s):
    raiz, itens = listar_prontas(fonte)
    ant = fonte.assinatura or {}
    resumo = hashlib.sha256(json.dumps(itens).encode()).hexdigest()
    if ant.get("lista") == resumo and ant.get("caminho") == str(raiz):
        fonte.situacao, fonte.erro = Fonte.Situacao.SEM_MUDANCA, ""
        return _registrar(fonte, "sem_mudanca", raiz.name)
    if esperar_s:
        time.sleep(esperar_s)
        if listar_prontas(fonte)[1] != itens:
            fonte.situacao, fonte.erro = Fonte.Situacao.AGUARDANDO, ""
            return _registrar(fonte, "aguardando", raiz.name, motivo="bases prontas mudando (conversão em andamento?)")
    copiados = espelhar(fonte, raiz, itens)
    fonte.assinatura = {"caminho": str(raiz), "lista": resumo, "arquivos": len(itens)}
    if copiados:
        fonte.situacao, fonte.erro = Fonte.Situacao.ATUALIZADA, ""
        fonte.ultima_mudanca = timezone.now()
        fonte.aguardando_rodada = True
        return _registrar(fonte, "atualizada", raiz.name, arquivos=len(itens), copiados=len(copiados),
                          tabelas=sorted({c.split("/")[0] for c in copiados})[:50])
    fonte.situacao, fonte.erro = Fonte.Situacao.SEM_MUDANCA, ""
    return _registrar(fonte, "sem_mudanca", raiz.name, motivo="arquivos já copiados")


def espelhar(fonte, raiz, itens):
    """Copia para a área das fontes os .parquet novos ou alterados (nunca apaga nada da área). Devolve os copiados."""
    a = preparar_area()
    sistema = SISTEMA_DO_TIPO[fonte.tipo]
    destino = ex.pasta_gravavel(a / "prontas" / sistema)
    copiados = []
    for rel, tam, mt in itens:
        alvo = destino / rel
        # já está lá, igual ou mais novo (ex.: a mesma tabela convertida agora da planilha nova): não copia por cima
        if alvo.is_file() and alvo.stat().st_mtime_ns >= mt:
            continue
        alvo.parent.mkdir(parents=True, exist_ok=True)
        parcial = alvo.with_name(alvo.name + ".parcial")
        shutil.copy2(raiz / rel, parcial)  # copy2 guarda a data: na próxima conferência não copia de novo
        os.replace(parcial, alvo)
        copiados.append(rel)
    marcar_area_pronta()
    return copiados


def marcar_area_pronta():
    """O motor passa a ler a área das fontes só quando ela tem as bases de todos os sistemas que o motor usa."""
    pr = area() / "prontas"
    faltam = [s for s in ("projuris", "pbl", "planilha_judicializacao", "deliberacao") if not any((pr / s).rglob("*.parquet"))]
    marca = pr / "pronta.json"
    if faltam:
        if marca.exists():
            marca.unlink()
        return False
    marca.write_text(json.dumps({"desde": dt.datetime.now().isoformat(timespec="seconds")}), encoding="utf-8")
    return True


def limpar_copias_antigas(agora=None):
    """Apaga cópias de planilha e brutas com mais de DIAS_GUARDAR dias (sempre fica a mais recente de cada fonte).
    Só dentro de C:\\JudHub\\dados."""
    limite = (agora or dt.datetime.now()) - dt.timedelta(days=DIAS_GUARDAR)
    apagadas = 0
    raiz = Path(settings.PASTA_DADOS) / "fontes"
    if raiz.is_dir():
        for pasta_fonte in raiz.iterdir():
            if not pasta_fonte.is_dir() or not pasta_fonte.name.isdigit():
                continue
            versoes = sorted(x for x in pasta_fonte.iterdir() if x.is_dir())
            for v in versoes[:-1]:
                if dt.datetime.fromtimestamp(v.stat().st_mtime) < limite:
                    shutil.rmtree(ex.pasta_gravavel(v), ignore_errors=True)
                    apagadas += 1
    brutas = Path(settings.AREA_FONTES) / "brutas"
    if brutas.is_dir():
        datas = sorted(x for x in brutas.iterdir() if x.is_dir() and re.fullmatch(r"\d{4}-\d{2}-\d{2}", x.name))
        for d in datas[:-1]:
            if dt.datetime.strptime(d.name, "%Y-%m-%d") < limite:
                shutil.rmtree(ex.pasta_gravavel(d), ignore_errors=True)
                apagadas += 1
    return apagadas


def caminho_permitido(caminho):
    """Uma fonte só é lida: não pode apontar para dentro de C:\\JudHub\\dados (onde o JudHub grava)."""
    p = Path(caminho).resolve()
    return not p.is_relative_to(Path(settings.PASTA_DADOS).resolve())
