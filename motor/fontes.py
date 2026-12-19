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

from judhub.desempenho import FilhosEmVelocidadeNormal

from . import execucao as ex
from .models import Conferencia, Fonte

CONVERSAO = Path(__file__).resolve().parent / "conversao"
ROTINAS = ("converter.py", "atualizar.py", "catalogo.py", "juntar_projuris.py")
DIAS_GUARDAR = 7
ESPERA_ESTAVEL_S = 5
LIMITE_CONVERSAO_S = 20 * 60
SISTEMAS_DO_MOTOR = ("projuris", "pbl", "planilha_judicializacao", "deliberacao")
CONFIRMA_REMOCAO_S = 5 * 60  # base que sumiu da origem só sai da área se continuar sumida depois disso
LIMITE_REMOCAO_ARQ, LIMITE_REMOCAO_FRACAO = 20, 0.2  # sumiu mais que isso de uma vez: erro, nada sai
QUIETO_PRONTAS_S = 10 * 60  # pasta de bases prontas: só copia se nada mudou nos últimos 10 minutos
SISTEMA_DO_TIPO = {Fonte.Tipo.PLANILHA: "planilha_judicializacao", Fonte.Tipo.PROJURIS: "projuris", Fonte.Tipo.PBL: "pbl",
                   Fonte.Tipo.DELIBERACAO: "deliberacao", Fonte.Tipo.PULSO: "pulso"}


class FonteIndisponivel(Exception):
    pass


class FonteMudando(Exception):
    """A origem mudou durante a cópia: a publicação é desfeita e a fonte é conferida de novo em 1 minuto."""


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


def _datas_montadas(p):
    """Datas da PBL montadas pela consolidação com os relatórios diários (pbl/diarios.json): não são extração completa.
    O FarolJud não as copia: monta a sua na rodada, com a mesma regra e a sua caixa de entrada (motor/pbl_no_motor.py)."""
    a = Path(p) / "diarios.json"
    if not a.is_file():
        return set()
    try:
        bruto = a.read_bytes()
    except OSError as e:
        raise FonteIndisponivel(f"pbl/diarios.json não se lê agora ({type(e).__name__})")
    for cod in ("utf-8", "cp1252"):
        try:
            d = json.loads(bruto.decode(cod))
            break
        except ValueError:
            continue
    else:  # existe e não se lê: no meio da gravação a fonte espera; estragado há mais tempo vira erro visível. Nos dois
        # casos nada é copiado (uma data montada nunca passa por extração completa)
        if time.time() - a.stat().st_mtime < QUIETO_PRONTAS_S:
            raise FonteMudando("pbl/diarios.json existe mas não se lê (sendo gravado?)")
        raise FonteIndisponivel("pbl/diarios.json da consolidação está estragado (não se lê); nada da PBL é copiado até ele ser refeito")
    if not isinstance(d, dict):
        raise FonteIndisponivel("pbl/diarios.json não é um registro de datas")
    return set(d)


def listar_prontas(fonte):
    """Bases prontas: (caminho relativo, tamanho, data) de cada .parquet da pasta (com as subpastas)."""
    p = Path(fonte.caminho)
    if not p.is_dir():
        raise FonteIndisponivel("pasta não encontrada")
    montadas = _datas_montadas(p)
    itens = sorted((x.relative_to(p).as_posix(), x.stat().st_size, x.stat().st_mtime_ns)
                   for x in p.rglob("*.parquet") if x.is_file() and not _ignorar(x.name)
                   and not (x.stem in montadas and x.parent.name in ("liminares", "bloqueios", "processos")))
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
# Toda gravação nas bases que o motor lê (consolidacao\prontas) passa por uma Publicacao:
# - publicando.json fica lá do começo ao fim (o motor não roda enquanto ele existir: execucao.pasta_prontas);
# - antes de substituir ou retirar um arquivo, ele vai para consolidacao\reserva; arquivo novo fica anotado em
#   reserva\novos.json ANTES de ser criado;
# - deu certo e a conferência ficou gravada: o que estava na reserva vai para dados\fontes\removidos (7 dias) e a marca sai;
# - deu errado (erro, arquivo mudando) ou o agendador parou no meio: desfazer() apaga os novos e devolve a reserva, e a área
#   volta exatamente ao conjunto anterior, que estava inteiro. A fonte é conferida de novo do zero.

def arq_publicando():
    return Path(settings.AREA_FONTES) / "prontas" / "publicando.json"


def _reserva():
    return ex.pasta_gravavel(Path(settings.AREA_FONTES) / "reserva")


def publicacao_pendente(estrita=False):
    """A marca da publicação em andamento, ou None. Com estrita=True, erro de leitura (arquivo preso por um instante)
    sobe, para quem vai desfazer ou terminar não decidir com a marca ilegível."""
    try:
        return json.loads(arq_publicando().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except OSError:
        if estrita:
            raise
        return {"fonte": None}
    except ValueError:
        return {"fonte": None}


def _gravar_json(p, dados):
    parcial = p.with_name(p.name + ".parcial")
    parcial.write_text(json.dumps(dados, ensure_ascii=False), encoding="utf-8")
    os.replace(parcial, p)


class Publicacao:
    def __init__(self, fonte):
        if arq_publicando().exists():
            raise RuntimeError("há uma publicação anterior pendente (o agendador desfaz e confere de novo)")
        a = preparar_area()
        self.fonte_pk, self.nome = fonte.pk, fonte.nome
        self.prontas = ex.pasta_gravavel(a / "prontas")
        self.reserva = _reserva()
        shutil.rmtree(self.reserva, ignore_errors=True)
        self.reserva.mkdir(parents=True)
        self.novos, self.guardados = [], set()
        _gravar_json(self.reserva / "novos.json", self.novos)
        _gravar_json(self.prontas / "publicando.json",
                     {"fonte": fonte.pk, "nome": fonte.nome, "desde": dt.datetime.now().isoformat(timespec="seconds")})

    def _preparar(self, rel, mover):
        """Guarda a versão atual de prontas\\rel (uma vez por publicação) ou anota que o arquivo é novo."""
        alvo = self.prontas / rel
        if rel in self.guardados:
            return alvo
        if alvo.exists():
            r = self.reserva / rel
            r.parent.mkdir(parents=True, exist_ok=True)
            if mover:
                os.replace(alvo, r)  # mesmo disco: ou moveu inteiro, ou não moveu
            else:
                parcial = r.with_name(r.name + ".parcial")  # cópia pela metade nunca vira a reserva
                shutil.copy2(alvo, parcial)
                os.replace(parcial, r)
        else:
            self.novos.append(rel)
            _gravar_json(self.reserva / "novos.json", self.novos)
        self.guardados.add(rel)
        return alvo

    def substituir(self, origem, rel):
        alvo = self._preparar(rel, mover=True)
        alvo.parent.mkdir(parents=True, exist_ok=True)
        parcial = alvo.with_name(alvo.name + ".parcial")
        shutil.copy2(origem, parcial)  # copy2 guarda a data da origem
        os.replace(parcial, alvo)

    def retirar(self, rel):
        self._preparar(rel, mover=True)

    def gravar_json(self, rel, dados):
        _gravar_json(self._preparar(rel, mover=False), dados)

    def remover_marca(self, rel):
        alvo = self._preparar(rel, mover=False)
        alvo.unlink(missing_ok=True)

    def concluir(self):
        """A conferência já está gravada: a publicação vale. Primeiro marca "concluída" (daqui em diante só se termina,
        nunca se desfaz), depois leva a reserva inteira para dados\\fontes\\removidos de uma vez e libera o motor."""
        destino = _destino_removidos()
        _gravar_json(arq_publicando(), {"fonte": self.fonte_pk, "nome": self.nome, "concluida": True,
                                        "destino": str(destino)})
        _terminar_conclusao(destino)


def _destino_removidos():
    base = Path(settings.PASTA_DADOS) / "fontes" / "removidos"
    nome, n = f"{ex.carimbo()}_{os.getpid()}", 1
    while (base / nome).exists():  # duas publicações no mesmo segundo não se misturam
        nome, n = f"{ex.carimbo()}_{os.getpid()}_{n}", n + 1
    return ex.pasta_gravavel(base / nome)


def _terminar_conclusao(destino):
    """Leva a reserva para dados\\fontes\\removidos. Pode ser repetida: com a marca "concluida", só se anda para a
    frente (o que já foi levado fica lá; o resto vai agora)."""
    reserva = _reserva()
    destino = ex.pasta_gravavel(Path(destino))
    if reserva.is_dir():
        destino.parent.mkdir(parents=True, exist_ok=True)
        try:
            if destino.exists():
                raise OSError("destino já começado")
            os.replace(reserva, destino)  # a pasta inteira, de uma vez (mesmo disco)
        except OSError:  # Windows recusa renomear pasta com arquivo recém-gravado aberto (antivírus): um por um
            for f in sorted(reserva.rglob("*")):
                if f.is_file() and f.name != "novos.json":
                    d = destino / f.relative_to(reserva)
                    d.parent.mkdir(parents=True, exist_ok=True)
                    os.replace(f, d)
            shutil.rmtree(reserva, ignore_errors=True)
    arq_publicando().unlink(missing_ok=True)


def desfazer():
    """Volta a área ao conjunto anterior à publicação interrompida (idempotente) e tira a marca. Publicação já
    concluída nunca é desfeita: só termina de guardar a reserva."""
    pend = publicacao_pendente(estrita=True)
    if pend and pend.get("concluida"):
        _terminar_conclusao(pend.get("destino") or _destino_removidos())
        return
    prontas = ex.pasta_gravavel(Path(settings.AREA_FONTES) / "prontas")
    reserva = _reserva()
    try:
        novos = json.loads((reserva / "novos.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        novos = []
    for rel in novos:
        (prontas / rel).unlink(missing_ok=True)
    if reserva.is_dir():
        for p in sorted(reserva.rglob("*")):
            if p.is_file() and p.name != "novos.json":
                alvo = prontas / p.relative_to(reserva)
                alvo.parent.mkdir(parents=True, exist_ok=True)
                os.replace(p, alvo)
        shutil.rmtree(reserva, ignore_errors=True)
    if prontas.is_dir():
        for p in prontas.rglob("*.parcial"):
            p.unlink(missing_ok=True)
    arq_publicando().unlink(missing_ok=True)


def recuperar_publicacao():
    """Publicação que parou no meio (agendador morto, máquina desligada): desfaz e devolve as fontes a conferir de novo,
    do zero. Chamar com a trava do motor."""
    pend = publicacao_pendente(estrita=True)
    if pend is None:
        return []
    if pend.get("concluida"):  # já estava valendo (conferência gravada): só termina de guardar a reserva
        _terminar_conclusao(pend.get("destino") or _destino_removidos())
        return []
    desfazer()
    f = Fonte.objects.filter(pk=pend.get("fonte")).first()
    if f is None:  # marca ilegível ou de fonte que não existe mais: todas conferem de novo
        Fonte.objects.update(assinatura={})
        return list(Fonte.objects.filter(ativa=True))
    f.assinatura = {}
    f.save(update_fields=["assinatura"])
    return [f] if f.ativa else []  # desativada no meio: a área já voltou ao conjunto anterior; não publica de novo


def _ler_controle():
    """O que está na área e de onde veio: 'convertidos' (gerados pela conversão do JudHub: a cópia de bases prontas não
    passa por cima) e 'espelhados' (copiados de uma pasta de bases prontas, com tamanho e data da origem).
    Arquivo ilegível é erro (não vale como vazio: senão a cópia passaria por cima do que o JudHub converteu)."""
    p = Path(settings.AREA_FONTES) / "prontas" / "controle.json"
    try:
        c = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        c = {}
    except (OSError, ValueError) as e:
        raise RuntimeError(f"não consegui ler o controle das bases do FarolJud ({p.name}): {e}")
    return {"convertidos": set(c.get("convertidos", [])), "espelhados": dict(c.get("espelhados", {}))}


def _gravar_controle(pub, c):
    pub.gravar_json("controle.json", {"convertidos": sorted(c["convertidos"]), "espelhados": c["espelhados"]})


CAMPOS_DO_AGENDADOR = ["situacao", "erro", "assinatura", "ultima_conferencia", "ultima_mudanca", "proxima",
                       "aguardando_rodada"]


def conferir(fonte, esperar_s=ESPERA_ESTAVEL_S):
    """Confere uma fonte. Devolve a Conferencia registrada. Chamar com a trava do motor (o agendador faz isso)."""
    agora = timezone.now()
    proxima_antes = fonte.proxima
    fonte._publicacao = None
    try:
        if fonte.formato == Fonte.Formato.PLANILHA:
            conf = _conferir_planilha(fonte, esperar_s)
        elif fonte.formato == Fonte.Formato.DIARIOS:
            conf = _conferir_diarios(fonte)
        else:
            conf = _conferir_prontas(fonte, esperar_s)
    except FonteIndisponivel as e:
        fonte.situacao, fonte.erro = Fonte.Situacao.ERRO, str(e)
        conf = _registrar(fonte, "erro", erro=str(e))
    except FonteMudando as e:
        fonte.situacao, fonte.erro = Fonte.Situacao.AGUARDANDO, ""
        conf = _registrar(fonte, "aguardando", motivo=str(e))
    except Exception as e:  # o erro fica na fonte e no registro; o agendador segue com as outras
        fonte.situacao, fonte.erro = Fonte.Situacao.ERRO, f"{type(e).__name__}: {e}"[:2000]
        conf = _registrar(fonte, "erro", erro=fonte.erro)
    pub = fonte._publicacao
    if pub is not None and conf.resultado not in ("atualizada", "sem_mudanca"):
        desfazer()  # publicação que não terminou bem: a área volta ao conjunto anterior, inteiro
        fonte.aguardando_rodada = Fonte.objects.filter(pk=fonte.pk).values_list("aguardando_rodada", flat=True).first() or False
        fonte.assinatura = {}  # o que foi conferido não entrou: a próxima conferência começa do zero
        pub = None
    _agendar(fonte, agora)
    if conf.resultado == "aguardando":  # tenta de novo logo (o arquivo estava mudando)
        fonte.proxima = agora + dt.timedelta(minutes=1)
    atual = Fonte.objects.filter(pk=fonte.pk).values("caminho", "padrao", "tipo", "formato", "proxima").first()
    if atual:
        # o administrador trocou de onde vem a fonte durante a conferência: o que foi conferido não vale para a nova
        if (atual["caminho"], atual["padrao"], atual["tipo"], atual["formato"]) != (fonte.caminho, fonte.padrao,
                                                                                   fonte.tipo, fonte.formato):
            fonte.assinatura, fonte.proxima = {}, timezone.now()
        elif atual["proxima"] != proxima_antes and atual["proxima"] is not None:
            fonte.proxima = min(fonte.proxima, atual["proxima"])  # pediram "Conferir agora" durante a conferência
    # só os campos do agendador: o que o administrador mudou nesse meio tempo (nome, intervalo, ativa...) fica
    fonte.save(update_fields=CAMPOS_DO_AGENDADOR)
    if pub is not None:
        pub.concluir()  # só depois de gravada a conferência: se parar antes, o agendador desfaz e confere de novo
    return conf


def _prontas_em_uso():
    """As bases prontas que o motor leria agora (a área das fontes, se completa; senão, a consolidação)."""
    from . import execucao as ex
    area = Path(settings.AREA_FONTES) / "prontas"
    if (area / "publicando.json").exists():
        raise FonteMudando("as bases do FarolJud estão sendo atualizadas: confere de novo em seguida")
    return area if (area / "pronta.json").is_file() else ex.prontas_da_consolidacao()


def _conferir_diarios(fonte):
    """Relatórios diários da PBL: quando a lista de arquivos da pasta ou a extração completa em uso muda, refaz a base
    à parte (motor/pbl_diarios.py, tela "Novas na PBL"). Não publica nada na área do motor: a rodada lê os relatórios da
    pasta e soma os registros novos (motor/pbl_no_motor.py). Relatório novo na pasta pede rodada."""
    from . import pbl_diarios
    pasta = Path(fonte.caminho)
    if not pasta.is_dir():
        raise FonteIndisponivel(f"pasta não encontrada: {pasta}")
    prontas = _prontas_em_uso()
    lista = [[a.name, a.stat().st_size, a.stat().st_mtime_ns] for a in pbl_diarios.listar(pasta)]
    from .pbl_no_motor import QUIETO_S
    if any(abs(time.time() - m / 1e9) < QUIETO_S for _, _, m in lista):  # data bem no futuro (relógio de outra máquina) não segura  # relatório chegando: a rodada só é pedida com a pasta quieta
        raise FonteMudando("relatório diário chegando (arquivo mexido há menos de 2 minutos)")
    extracao = {t: [[str(p), p.stat().st_size, p.stat().st_mtime_ns]
                    for p in sorted(Path(prontas, "pbl", t).glob("????-??-??.parquet"))[-1:]]
                for t in ("liminares", "bloqueios")}
    assinatura = {"caminho": str(pasta), "arquivos": lista, "extracao": extracao}
    if fonte.assinatura == assinatura and pbl_diarios.arq_base().is_file():
        fonte.situacao, fonte.erro = Fonte.Situacao.SEM_MUDANCA, ""
        return _registrar(fonte, "sem_mudanca", "pbl_diarios")
    r = pbl_diarios.consolidar(pasta, prontas)
    if (fonte.assinatura or {}).get("arquivos") != lista:
        fonte.aguardando_rodada = True  # chegou (ou saiu) relatório: os totais do painel mudam
    fonte.assinatura, fonte.ultima_mudanca = assinatura, timezone.now()
    fonte.situacao = Fonte.Situacao.ATUALIZADA
    fonte.erro = ("Avisos: " + "; ".join(r["avisos"]))[:2000] if r["avisos"] else ""
    return _registrar(fonte, "atualizada", "pbl_diarios", arquivos=r["arquivos"], liminares=r["liminares"],
                      bloqueios=r["bloqueios"], extracao=r["extracao"], avisos=len(r["avisos"]))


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
            with FilhosEmVelocidadeNormal():
                saida, erros = proc.communicate(timeout=LIMITE_CONVERSAO_S)
        except subprocess.TimeoutExpired:
            _encerrar_arvore(proc)
            raise RuntimeError(f"a conversão passou de {LIMITE_CONVERSAO_S // 60} minutos e foi interrompida")
    finally:
        ex.apagar_tmp(tmp)
    saida = saida or ""
    if proc.returncode != 0 or re.search(r"(?m)^\s*ERRO\b", saida):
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
    """Leva para as bases que o motor lê tudo o que a conversão gerou (com a reserva para desfazer)."""
    sistema = SISTEMA_DO_TIPO[fonte.tipo]
    origem = preparo / "prontas" / sistema
    ctrl = _ler_controle()
    pub = fonte._publicacao = Publicacao(fonte)
    for arq in sorted(origem.rglob("*.parquet")):
        rel = arq.relative_to(origem).as_posix()
        chave = f"{sistema}/{rel}"
        pub.substituir(arq, chave)
        ctrl["convertidos"].add(chave)
        ctrl["espelhados"].pop(chave, None)
    _gravar_controle(pub, ctrl)
    marcar_area_pronta(pub)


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
    # com arquivos sumidos ainda a confirmar, confere mesmo sem mudança na lista
    if ant.get("lista") == resumo and ant.get("caminho") == str(raiz) and not ant.get("faltando"):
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
    copiados, removidos, faltando, mantidas = espelhar(fonte, raiz, itens, ant.get("faltando") or {})
    fonte.assinatura = {"caminho": str(raiz), "lista": resumo, "arquivos": len(itens), "faltando": faltando}
    extra = {"a_confirmar": len(faltando)} if faltando else {}
    if mantidas:
        extra["tabelas_mantidas"] = mantidas[:20]
    # sem assinatura anterior (primeira vez, ou conferência que parou no meio): conta como mudança, para o motor rodar
    if copiados or removidos or not ant.get("lista"):
        fonte.situacao, fonte.erro = Fonte.Situacao.ATUALIZADA, ""
        fonte.ultima_mudanca = timezone.now()
        fonte.aguardando_rodada = True
        return _registrar(fonte, "atualizada", raiz.name, arquivos=len(itens), copiados=len(copiados),
                          removidos=len(removidos), tabelas=sorted({c.split("/")[0] for c in copiados + removidos})[:50],
                          **extra)
    fonte.situacao, fonte.erro = Fonte.Situacao.SEM_MUDANCA, ""
    return _registrar(fonte, "sem_mudanca", raiz.name, motivo="arquivos já copiados", **extra)


def espelhar(fonte, raiz, itens, faltando_antes=None):
    """Deixa a área do sistema igual à pasta de origem: copia os .parquet novos ou alterados e retira os que saíram da
    origem. O que a conversão do próprio JudHub gerou fica (vale o convertido agora). Proteções contra listagem parcial
    (OneDrive sincronizando, pasta sendo movida): arquivo sumido só sai se continuar sumido depois de CONFIRMA_REMOCAO_S;
    a última base de uma tabela nunca sai; e se sumir muita coisa de uma vez, é erro e nada muda.
    Devolve (copiados, removidos, faltando a confirmar {chave: desde}, tabelas mantidas)."""
    sistema = SISTEMA_DO_TIPO[fonte.tipo]
    destino = preparar_area() / "prontas" / sistema
    ctrl = _ler_controle()
    agora = time.time()
    presentes = {f"{sistema}/{rel}".casefold() for rel, _, _ in itens}  # no Windows, maiúscula/minúscula não difere
    na_area = sorted(f"{sistema}/{a.relative_to(destino).as_posix()}" for a in destino.rglob("*.parquet")) \
        if destino.is_dir() else []
    convertidos = {c.casefold() for c in ctrl["convertidos"]}
    sumidos = [c for c in na_area if c.casefold() not in presentes and c.casefold() not in convertidos]
    faltando, confirmados = {}, []
    for c in sumidos:
        desde = float((faltando_antes or {}).get(c, agora))
        if agora - desde >= CONFIRMA_REMOCAO_S:
            confirmados.append(c)
        else:
            faltando[c] = desde
    limite = max(LIMITE_REMOCAO_ARQ, int(len(na_area) * LIMITE_REMOCAO_FRACAO))
    if len(confirmados) > limite:
        raise RuntimeError(f"sumiram {len(confirmados)} bases da origem de uma vez (de {len(na_area)}); por segurança "
                           "nada foi removido. Confira a pasta da fonte.")
    # a última base de cada tabela fica, mesmo que tenha sumido da origem
    por_tabela = {}
    for c in na_area:
        por_tabela.setdefault(c.rsplit("/", 1)[0], []).append(c)
    remover, mantidas = [], []
    for c in confirmados:
        tab = c.rsplit("/", 1)[0]
        resta = [x for x in por_tabela[tab] if x not in remover and x != c]
        if resta:
            remover.append(c)
        else:
            mantidas.append(tab)
    copiar = []
    for rel, tam, mt in itens:
        chave = f"{sistema}/{rel}"
        if chave.casefold() in convertidos:
            continue
        alvo = destino / rel
        # já copiado: o controle E o próprio arquivo da área têm o tamanho e a data da origem (copy2 guarda a data)
        if alvo.is_file() and ctrl["espelhados"].get(chave) == [tam, mt] \
                and (alvo.stat().st_size, alvo.stat().st_mtime_ns) == (tam, mt):
            continue
        copiar.append((rel, tam, mt))
    if not copiar and not remover:
        return [], [], faltando, mantidas
    pub = fonte._publicacao = Publicacao(fonte)
    copiados, removidos = [], []
    for rel, tam, mt in copiar:
        chave = f"{sistema}/{rel}"
        pub.substituir(raiz / rel, chave)
        s = (raiz / rel).stat()
        if (s.st_size, s.st_mtime_ns) != (tam, mt):
            raise FonteMudando(f"{rel} mudou durante a cópia")
        ctrl["espelhados"][chave] = [tam, mt]
        copiados.append(rel)
    for chave in remover:
        pub.retirar(chave)
        ctrl["espelhados"].pop(chave, None)
        removidos.append(chave.split("/", 1)[1])
    _gravar_controle(pub, ctrl)
    marcar_area_pronta(pub)
    return copiados, removidos, faltando, mantidas


def marcar_area_pronta(pub):
    """O motor passa a ler a área das fontes só quando ela tem as bases de todos os sistemas que o motor usa."""
    pr = area() / "prontas"
    faltam = [s for s in SISTEMAS_DO_MOTOR if not any((pr / s).rglob("*.parquet"))]
    if faltam:
        if (pr / "pronta.json").exists():
            pub.remover_marca("pronta.json")
        return False
    pub.gravar_json("pronta.json", {"desde": dt.datetime.now().isoformat(timespec="seconds")})
    return True


def area_pronta():
    """(pronta, sistemas que faltam) da área das fontes, para as telas e o agendador."""
    pr = Path(settings.AREA_FONTES) / "prontas"
    faltam = [s for s in SISTEMAS_DO_MOTOR if not any((pr / s).rglob("*.parquet"))] if pr.is_dir() else list(SISTEMAS_DO_MOTOR)
    return (pr / "pronta.json").is_file() and not faltam, faltam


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
        tmp = Path(settings.PASTA_DADOS) / "tmp"
        for t in sorted(tmp.glob("conversao_*")) if tmp.is_dir() else []:  # sobra de conversão interrompida
            if t.is_dir() and dt.datetime.fromtimestamp(t.stat().st_mtime) < (agora or dt.datetime.now()) - dt.timedelta(days=1):
                shutil.rmtree(ex.pasta_gravavel(t), ignore_errors=True)
                apagadas += 1
        for e in sorted((raiz / "erros").glob("*.txt")) if (raiz / "erros").is_dir() else []:
            if dt.datetime.fromtimestamp(e.stat().st_mtime) < limite:
                ex.pasta_gravavel(e).unlink(missing_ok=True)
                apagadas += 1
    return apagadas


RODADAS_RECENTES, DIAS_RODADAS = 6, 14
DIAS_ERROS_MOTOR = 7  # detalhes de falha do motor (dados\motor\erros): podem ter texto das bases


def limpar_rodadas_antigas(agora=None):
    """Com o agendador, o motor pode rodar várias vezes por dia (cada rodada ~200 MB em dados\\motor). Ficam: as
    RODADAS_RECENTES rodadas terminadas (com resumo.json) mais recentes, a última de cada dia dos últimos DIAS_RODADAS dias
    e sempre a que o painel serve. Rodada sem resumo.json só sai depois de 1 dia (pode estar rodando). Os detalhes de falha
    do motor (dados\\motor\\erros\\*.txt) saem depois de DIAS_ERROS_MOTOR dias. Só em dados\\motor."""
    from . import painel
    agora = agora or dt.datetime.now()
    raiz = Path(settings.PASTA_DADOS) / "motor"
    if not raiz.is_dir():
        return 0
    pastas = sorted((p for p in raiz.iterdir() if p.is_dir() and painel.NOME_RODADA.fullmatch(p.name)),
                    key=lambda p: p.name, reverse=True)
    completas = [p for p in pastas if painel.rodada_completa(p)]
    # rodada sem resumo.json não terminou (ou está rodando); a com resumo de uma versão antiga da montagem conta como
    # rodada normal para a retenção (não sai só porque o JudHub foi atualizado)
    terminadas = [p for p in pastas if (p / "resumo.json").is_file()]
    ficam = set(completas[:RODADAS_RECENTES])
    dias = {}
    ficam |= set(terminadas[:RODADAS_RECENTES])
    for p in terminadas:  # do mais recente para o mais antigo: a primeira de cada dia é a última daquele dia
        dias.setdefault(p.name[:10], p)
    limite_dia = (agora - dt.timedelta(days=DIAS_RODADAS)).strftime("%Y-%m-%d")
    ficam |= {p for d, p in dias.items() if d >= limite_dia}
    apagadas = 0
    for p in pastas:
        if p in ficam:
            continue
        if p not in terminadas and dt.datetime.fromtimestamp(p.stat().st_mtime) > agora - dt.timedelta(days=1):
            continue
        shutil.rmtree(ex.pasta_gravavel(p), ignore_errors=True)
        apagadas += 1
    limite_erros = agora - dt.timedelta(days=DIAS_ERROS_MOTOR)
    for e in sorted((raiz / "erros").glob("*.txt")) if (raiz / "erros").is_dir() else []:
        if e.is_symlink() or not e.is_file() or dt.datetime.fromtimestamp(e.stat().st_mtime) >= limite_erros:
            continue
        ex.pasta_gravavel(e.parent)
        try:
            e.unlink(missing_ok=True)  # o próprio arquivo (nunca o destino de um link)
        except OSError:
            continue  # preso por outro programa: sai na próxima passada
        apagadas += 1
    return apagadas


def caminho_permitido(caminho, formato=None):
    """Uma fonte só é lida: não pode apontar para dentro de C:\\JudHub\\dados (onde o JudHub grava), nem chegar lá por um
    caminho de rede desta mesma máquina. Exceção: os relatórios diários da PBL podem ficar na caixa de entrada
    C:\\JudHub\\dados\\pbl_diarios (e subpastas), onde o FarolJud só lê."""
    texto = str(caminho).strip()
    if texto.startswith(("\\\\", "//")):
        host = re.split(r"[\\/]", texto.lstrip("\\/"), maxsplit=1)[0].lower()
        if host in ("localhost", "127.0.0.1", "::1", ".", "?", os.environ.get("COMPUTERNAME", "").lower()) or "$" in texto:
            return False
    p = Path(texto).resolve()
    dados = Path(settings.PASTA_DADOS).resolve()
    if formato == Fonte.Formato.DIARIOS and p.is_relative_to(dados / "pbl_diarios"):
        return True
    return not p.is_relative_to(dados)
