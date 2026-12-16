"""Conferência das fontes de dados (usada pelo agendador e pelo botão "Conferir agora").

Onde grava (tudo dentro de C:\\JudHub\\dados; as fontes só são LIDAS):
- fontes\\<id>\\<data_hora>\\<arquivo>: a cópia de cada versão nova de uma planilha (guardada por DIAS_GUARDAR dias);
- consolidacao\\preparo\\: onde a planilha é convertida, com a mesma estrutura da consolidação (codigo, brutas, prontas,
  catalogo). As rotinas de conversão (motor/conversao, cópias exatas da consolidação) rodam ali, sem mudar nada nelas;
- consolidacao\\prontas\\: as bases que o motor lê. Só recebe um conjunto inteiro (conversão que falha não publica nada),
  com publicando.json durante a cópia (o motor não roda enquanto ele existir) e controle.json (de onde veio cada arquivo);
- consolidacao\\prontas\\pronta.json: marca que a área tem as bases de todos os sistemas e o motor passa a ler dali;
- fontes\\removidos\\: bases que saíram da origem (arquivadas, não apagadas).

Uma conferência:
1. acha o arquivo (ou a lista de arquivos, em pasta de bases prontas) e compara tamanho e data com a última cópia;
2. se mudou, espera o arquivo ficar estável (OneDrive sincronizando ou alguém salvando) e confere o hash;
3. se o conteúdo mudou, copia e converte (planilha) ou copia os arquivos novos (bases prontas) e marca a fonte como
   aguardando rodada do motor. Sem mudança: só registra.
O agendador faz isso com a trava do motor (motor/rodando.json): nunca converte durante uma rodada, nem roda durante uma conversão.
"""
import datetime as dt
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
QUIETO_PRONTAS_S = 10 * 60  # pasta de bases prontas: só copia se nada mudou nos últimos 10 minutos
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
    """Monta a área das fontes (prontas e catálogo publicados; o motor lê o prontas)."""
    a = area()
    for sub in ("prontas", "catalogo"):
        (a / sub).mkdir(parents=True, exist_ok=True)
    return a


def _registrar(fonte, resultado, arquivo="", **detalhe):
    return Conferencia.objects.create(fonte=fonte, fonte_nome=fonte.nome, resultado=resultado, arquivo=arquivo[:300],
                                      detalhe=detalhe)


def _agendar(fonte, agora):
    fonte.ultima_conferencia = agora
    fonte.proxima = agora + dt.timedelta(minutes=max(1, fonte.intervalo_min))


# ---- publicação na área (o motor nunca lê um conjunto pela metade) -----------------------------------------------------
# Enquanto o JudHub copia bases para consolidacao\prontas, fica lá o publicando.json. O motor se recusa a rodar enquanto ele
# existir (execucao.pasta_prontas). Ele só sai depois que a conferência terminou e ficou gravada; se o agendador parar no
# meio (máquina desligada, processo morto), na próxima passada a fonte é conferida de novo do zero.

def arq_publicando():
    return Path(settings.AREA_FONTES) / "prontas" / "publicando.json"


def publicacao_pendente():
    try:
        return json.loads(arq_publicando().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"fonte": None}


def _gravar_json(p, dados):
    parcial = p.with_name(p.name + ".parcial")
    parcial.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    os.replace(parcial, p)


def _iniciar_publicacao(fonte):
    a = preparar_area()
    _gravar_json(ex.pasta_gravavel(a / "prontas" / "publicando.json"),
                 {"fonte": fonte.pk, "nome": fonte.nome, "desde": dt.datetime.now().isoformat(timespec="seconds")})


def concluir_publicacao(fonte):
    p = publicacao_pendente()
    if p is not None and p.get("fonte") == fonte.pk:
        arq_publicando().unlink(missing_ok=True)


def _arq_controle():
    return ex.pasta_gravavel(area() / "prontas" / "controle.json")


def _ler_controle():
    """O que está na área e de onde veio: 'convertidos' (gerados pela conversão do JudHub: a cópia de bases prontas não
    passa por cima) e 'espelhados' (copiados de uma pasta de bases prontas, com tamanho e data da origem)."""
    try:
        c = json.loads(_arq_controle().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        c = {}
    return {"convertidos": set(c.get("convertidos", [])), "espelhados": dict(c.get("espelhados", {}))}


def _gravar_controle(c):
    _gravar_json(_arq_controle(), {"convertidos": sorted(c["convertidos"]), "espelhados": c["espelhados"]})


def _copiar(origem, alvo):
    alvo.parent.mkdir(parents=True, exist_ok=True)
    parcial = alvo.with_name(alvo.name + ".parcial")
    shutil.copy2(origem, parcial)
    os.replace(parcial, alvo)


def _arquivar(arq, rel):
    """Base que saiu da origem: vai para dados\\fontes\\removidos (guardada DIAS_GUARDAR dias), não é apagada."""
    destino = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "fontes" / "removidos" / ex.carimbo() / rel)
    destino.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(arq), str(destino))


CAMPOS_DO_AGENDADOR = ["situacao", "erro", "assinatura", "ultima_conferencia", "ultima_mudanca", "proxima",
                       "aguardando_rodada"]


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
    # o administrador pode ter trocado o caminho durante a conferência: então o que foi conferido não vale para o novo
    atual = Fonte.objects.filter(pk=fonte.pk).values("caminho", "padrao").first()
    if atual and (atual["caminho"], atual["padrao"]) != (fonte.caminho, fonte.padrao):
        fonte.assinatura, fonte.proxima = {}, timezone.now()
    # só os campos do agendador: o que o administrador mudou nesse meio tempo (nome, intervalo, ativa...) fica
    fonte.save(update_fields=CAMPOS_DO_AGENDADOR)
    concluir_publicacao(fonte)
    return conf


def _estavel(p, esperar_s):
    a = _estat(p)
    if esperar_s:
        time.sleep(esperar_s)
    return a == _estat(p), a


# ---- planilha ----------------------------------------------------------------------------------------------------------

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
    try:
        tabelas, preparo = converter_planilha(fonte, copia, data_base)
    except BaseException:
        shutil.rmtree(destino, ignore_errors=True)  # cópia que não converteu não fica ocupando disco
        raise
    try:
        publicar_conversao(fonte, preparo)
    finally:
        shutil.rmtree(preparo, ignore_errors=True)
    fonte.assinatura = nova
    fonte.situacao, fonte.erro = Fonte.Situacao.ATUALIZADA, ""
    fonte.ultima_mudanca = timezone.now()
    fonte.aguardando_rodada = True
    return _registrar(fonte, "atualizada", arq.name, data_base=data_base, tamanho=est["tamanho"], sha256=h[:16],
                      tabelas=tabelas, linhas=sum(t["linhas"] for t in tabelas), anterior=ant.get("data_base"))


def _ambiente(tmp_home):
    amb = {k: v for k, v in os.environ.items() if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE"))}
    amb.update({"USERPROFILE": str(tmp_home), "HOME": str(tmp_home), "TEMP": str(tmp_home), "TMP": str(tmp_home),
                "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"})
    return amb


LINHA_OK = re.compile(r"ok (\S+)/(\S+) (\d{4}-\d{2}-\d{2}): ([\d.]+) linhas")


def _encerrar_arvore(proc):
    """No Windows, matar o atualizar.py não mata os converter.py que ele abriu: encerra a árvore inteira."""
    subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True)
    try:
        proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()


def converter_planilha(fonte, copia, data_base):
    """Converte a cópia com o atualizar.py da consolidação (mesmas regras, layout V7 incluído) numa área de preparo
    separada (consolidacao\\preparo). Nada vai para as bases que o motor lê aqui: só publicar_conversao faz isso, depois
    que tudo converteu. Devolve (tabelas, pasta de preparo)."""
    a = preparar_area()
    sistema = SISTEMA_DO_TIPO[fonte.tipo]
    preparo = ex.pasta_gravavel(a / "preparo")
    shutil.rmtree(preparo, ignore_errors=True)  # sobra de uma conversão interrompida
    for sub in ("codigo", "prontas", "catalogo"):
        (preparo / sub).mkdir(parents=True, exist_ok=True)
    for nome in ROTINAS:
        shutil.copyfile(CONVERSAO / nome, preparo / "codigo" / nome)
    bruta = preparo / "brutas" / data_base / sistema
    bruta.mkdir(parents=True)
    shutil.copyfile(copia, bruta / copia.name)
    tmp = ex.criar_tmp("conversao")
    try:
        proc = subprocess.Popen([sys.executable, "-B", str(preparo / "codigo" / "atualizar.py"), data_base, "--refazer"],
                                cwd=tmp, env=_ambiente(tmp / "home"), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, encoding="utf-8", errors="replace")
        try:
            saida, erros = proc.communicate(timeout=LIMITE_CONVERSAO_S)
        except subprocess.TimeoutExpired:
            _encerrar_arvore(proc)
            raise RuntimeError(f"a conversão passou de {LIMITE_CONVERSAO_S // 60} minutos e foi interrompida")
    finally:
        ex.apagar_tmp(tmp)
    saida = saida or ""
    if proc.returncode != 0 or "ERRO" in saida:
        arq = _guardar_erro(saida + "\n--- erros ---\n" + (erros or ""))
        raise RuntimeError(f"a conversão falhou (código {proc.returncode}); detalhes em {arq}")
    tabelas = [{"tabela": m.group(2), "linhas": int(m.group(4).replace(".", ""))} for m in LINHA_OK.finditer(saida)
               if m.group(1) == sistema]
    gerados = list((preparo / "prontas" / sistema).rglob("*.parquet"))
    if not tabelas or len(gerados) != len(tabelas):
        arq = _guardar_erro(saida + "\n--- erros ---\n" + (erros or ""))
        raise RuntimeError(f"a conversão não gerou as tabelas esperadas ({len(gerados)} arquivos, {len(tabelas)} "
                           f"tabelas; layout da planilha mudou?); detalhes em {arq}")
    return tabelas, preparo


def publicar_conversao(fonte, preparo):
    """Leva para as bases que o motor lê tudo o que a conversão gerou, com a marca de publicação durante a cópia."""
    sistema = SISTEMA_DO_TIPO[fonte.tipo]
    origem = preparo / "prontas" / sistema
    destino = ex.pasta_gravavel(area() / "prontas" / sistema)
    _iniciar_publicacao(fonte)
    ctrl = _ler_controle()
    for arq in sorted(origem.rglob("*.parquet")):
        rel = arq.relative_to(origem).as_posix()
        _copiar(arq, destino / rel)
        chave = f"{sistema}/{rel}"
        ctrl["convertidos"].add(chave)
        ctrl["espelhados"].pop(chave, None)
    _gravar_controle(ctrl)
    marcar_area_pronta()


def _guardar_erro(texto):
    # a saída da conversão pode trazer valores da planilha: vai para arquivo em C:\JudHub\dados, nunca para o registro
    pasta = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "fontes" / "erros")
    pasta.mkdir(parents=True, exist_ok=True)
    arq = pasta / f"{ex.carimbo()}_{os.getpid()}.txt"
    arq.write_text(texto, encoding="utf-8")
    return arq


# ---- pasta de bases prontas --------------------------------------------------------------------------------------------

def _conferir_prontas(fonte, esperar_s):
    raiz, itens = listar_prontas(fonte)
    ant = fonte.assinatura or {}
    resumo = hashlib.sha256(json.dumps(itens).encode()).hexdigest()
    if ant.get("lista") == resumo and ant.get("caminho") == str(raiz):
        fonte.situacao, fonte.erro = Fonte.Situacao.SEM_MUDANCA, ""
        return _registrar(fonte, "sem_mudanca", raiz.name)
    if esperar_s:
        # a consolidação converte tabela por tabela, com intervalos: só copia quando a pasta ficou quieta um tempo
        recente = max(mt for _, _, mt in itens) / 1e9
        if time.time() - recente < QUIETO_PRONTAS_S:
            fonte.situacao, fonte.erro = Fonte.Situacao.AGUARDANDO, ""
            return _registrar(fonte, "aguardando", raiz.name, motivo="bases prontas mudaram há pouco (conversão em andamento?)")
        time.sleep(esperar_s)
        if listar_prontas(fonte)[1] != itens:
            fonte.situacao, fonte.erro = Fonte.Situacao.AGUARDANDO, ""
            return _registrar(fonte, "aguardando", raiz.name, motivo="bases prontas mudando (conversão em andamento?)")
    _iniciar_publicacao(fonte)
    copiados, removidos = espelhar(fonte, raiz, itens)
    fonte.assinatura = {"caminho": str(raiz), "lista": resumo, "arquivos": len(itens)}
    # sem assinatura anterior (primeira vez, ou conferência que parou no meio): conta como mudança, para o motor rodar
    if copiados or removidos or not ant.get("lista"):
        fonte.situacao, fonte.erro = Fonte.Situacao.ATUALIZADA, ""
        fonte.ultima_mudanca = timezone.now()
        fonte.aguardando_rodada = True
        return _registrar(fonte, "atualizada", raiz.name, arquivos=len(itens), copiados=len(copiados),
                          removidos=len(removidos), tabelas=sorted({c.split("/")[0] for c in copiados + removidos})[:50])
    fonte.situacao, fonte.erro = Fonte.Situacao.SEM_MUDANCA, ""
    return _registrar(fonte, "sem_mudanca", raiz.name, motivo="arquivos já copiados")


def espelhar(fonte, raiz, itens):
    """Deixa a área do sistema igual à pasta de origem: copia os .parquet novos ou alterados e arquiva os que saíram da
    origem. O que a conversão do próprio JudHub gerou fica (vale o convertido agora). Devolve (copiados, removidos)."""
    a = preparar_area()
    sistema = SISTEMA_DO_TIPO[fonte.tipo]
    destino = ex.pasta_gravavel(a / "prontas" / sistema)
    ctrl = _ler_controle()
    copiados, removidos = [], []
    presentes = set()
    for rel, tam, mt in itens:
        chave = f"{sistema}/{rel}"
        presentes.add(chave)
        if chave in ctrl["convertidos"]:
            continue
        alvo = destino / rel
        if alvo.is_file() and ctrl["espelhados"].get(chave) == [tam, mt]:
            continue
        _copiar(raiz / rel, alvo)  # copy2 guarda a data da origem
        ctrl["espelhados"][chave] = [tam, mt]
        copiados.append(rel)
    if destino.is_dir():
        for arq in sorted(destino.rglob("*.parquet")):
            rel = arq.relative_to(destino).as_posix()
            chave = f"{sistema}/{rel}"
            if chave not in presentes and chave not in ctrl["convertidos"]:
                _arquivar(arq, chave)
                ctrl["espelhados"].pop(chave, None)
                removidos.append(rel)
    _gravar_controle(ctrl)
    marcar_area_pronta()
    return copiados, removidos


def marcar_area_pronta():
    """O motor passa a ler a área das fontes só quando ela tem as bases de todos os sistemas que o motor usa."""
    pr = area() / "prontas"
    faltam = [s for s in ("projuris", "pbl", "planilha_judicializacao", "deliberacao") if not any((pr / s).rglob("*.parquet"))]
    marca = pr / "pronta.json"
    if faltam:
        if marca.exists():
            marca.unlink()
        return False
    _gravar_json(marca, {"desde": dt.datetime.now().isoformat(timespec="seconds")})
    return True


# ---- depois da rodada do motor -------------------------------------------------------------------------------------------

def rodada_concluida(inicio):
    """Chamado pelo rodar_motor quando a rodada terminou bem: as fontes que mudaram até o início dela já estão no painel.
    Fonte que mudou depois continua aguardando. Rodada que falha não chama: a fonte segue aguardando e o agendador tenta
    de novo."""
    return Fonte.objects.filter(aguardando_rodada=True, ultima_mudanca__lte=inicio).update(aguardando_rodada=False)


# ---- limpeza -----------------------------------------------------------------------------------------------------------

def limpar_copias_antigas(agora=None):
    """Apaga cópias de planilha com mais de DIAS_GUARDAR dias (sempre fica a mais recente de cada fonte), bases arquivadas
    e registros de erro de conversão antigos. Só dentro de C:\\JudHub\\dados."""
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
        for v in sorted((raiz / "removidos").glob("*")) if (raiz / "removidos").is_dir() else []:
            if v.is_dir() and dt.datetime.fromtimestamp(v.stat().st_mtime) < limite:
                shutil.rmtree(ex.pasta_gravavel(v), ignore_errors=True)
                apagadas += 1
        for e in sorted((raiz / "erros").glob("*.txt")) if (raiz / "erros").is_dir() else []:
            if dt.datetime.fromtimestamp(e.stat().st_mtime) < limite:
                ex.pasta_gravavel(e).unlink(missing_ok=True)
                apagadas += 1
    return apagadas


def caminho_permitido(caminho):
    """Uma fonte só é lida: não pode apontar para dentro de C:\\JudHub\\dados (onde o JudHub grava), nem chegar lá por um
    caminho de rede desta mesma máquina."""
    texto = str(caminho).strip()
    if texto.startswith(("\\\\", "//")):
        host = re.split(r"[\\/]", texto.lstrip("\\/"), maxsplit=1)[0].lower()
        if host in ("localhost", "127.0.0.1", "::1", ".", "?", os.environ.get("COMPUTERNAME", "").lower()) or "$" in texto:
            return False
    p = Path(texto).resolve()
    return not p.is_relative_to(Path(settings.PASTA_DADOS).resolve())
