"""ProJuris pela API (web service SOAP), SOMENTE LEITURA: IniciarSessao, LazyLista paginada, EncerrarSessao.

Fase 1 (este módulo): base própria do FarolJud, à parte, em JUDHUB_PASTA_DADOS/projuris_api/<servico>.parquet.
- carga inicial: importa a extração completa feita pela outra frente (C:\\JudHub\\dados\\projuris\\extracao\\<servico>.csv),
  só das tabelas que ela terminou, sem duplicidade (um registro por chave);
- incremental (de hora em hora e antes de cada rodada): os serviços IGNORAM o filtro por ID (teste ao vivo de 17/12/2026);
  lê em ordem crescente a partir da posição guardada (cursor.json), emendando as páginas, e faz upsert pela chave;
- releitura completa (de madrugada, uma vez por dia, em outro processo): traz as mudanças em registros antigos e tira
  da base o que foi apagado no ProJuris;
- conferência: compara as contagens com as bases prontas do ProJuris que o motor usa.
O motor NÃO lê esta base ainda: as prontas seguem valendo até a conferência bater número a número (e com o OK do Átila).

Regras do ProJuris (guia da API, dez/2026): uma sessão por usuário (duas se derrubam: PJ002), até 50 registros por
página, resposta "Consulta não retornou registros." é lista vazia, Fault pode vir com HTTP 200, o servidor corta em ~40 s.
Protocolo combinado com a outra frente (a extração completa, extrair_projuris.py):
- ela grava projuris/extraindo.json {pid, inicio, etapa} enquanto roda: o FarolJud não chama a API se o pid estiver vivo
  (nem se houver processo extrair_projuris vivo);
- o FarolJud grava projuris_api/sessao.json enquanto usa a API (renova a hora a cada página e apaga ao terminar, também
  em erro): antes de cada página ela confere esse arquivo, encerra a sessão dela e espera; parado há mais de 2 h conta
  como abandonado;
- para pedir a vez à extração (uma janela para o FarolJud), crie projuris/parar_extracao.flag: ela para no fim da página
  e sai; depois é preciso relançá-la (quem cuida da extração faz isso). O FarolJud NÃO cria esse arquivo sozinho: a
  releitura e o incremental só usam o ProJuris quando a extração não está rodando.
Usuário e senha vêm do arquivo de configuração (PROJURIS_*); nunca vão para log, registro ou tela.
"""
import datetime as dt
import json
import os
import random
import re
import ssl
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import escape

import pandas as pd
from django.conf import settings

NS = "http://webservices.projurisweb.virtuem.com.br"
ENV = "http://schemas.xmlsoap.org/soap/envelope/"
POR_PAGINA = 50
META = {"by", "key", "filtro", "total", "where", "alias", "paginate", "start", "dir", "limit", "sort", "multipleid"}

# serviço: (endpoint, ctx do filtro, campo do filtro/ordem, elemento do pedido)
SERVICOS = {
    "garantia": ("GarantiaWS", "PR", "ID_PROCESSO_GARANTIA", "garantia"),
    "liberacao-garantia": ("LiberacaoGarantiaWS", "PR", "ID_PROCESSO_GARANTIA_LIBERACAO", "liberacao-garantia"),
    "quitacao": ("QuitacaoWS", "PR", "ID_PROCESSO_QUITACAO", "quitacao"),
    "lancamento": ("LancamentoWS", "PR", "ID_PROCESSO_LANCAMENTO", "lancamento"),
    "requisicao-garantia": ("RequisicaoGarantiaWS", "RQ", "ID_REQUISICAO_GARANTIA", "requisicao-garantia"),
    "requisicao-quitacao": ("RequisicaoQuitacaoWS", "RQ", "ID_REQUISICAO_QUITACAO", "requisicao-quitacao"),
    "requisicao-lancamento": ("RequisicaoLancamentoWS", "RQ", "ID_REQUISICAO_LANCAMENTO", "requisicao-lancamento"),
    "processo": ("ProcessoWS", "PR", "ID_PROCESSO", "processo"),
    "evento": ("EventoProcessoWS", "PR", "ID_PROCESSO_EVENTO", "evento-processo"),
    "requisicao": ("RequisicaoWS", "RQ", "ID_REQUISICAO", "requisicao"),
    "desdobramento": ("DesdobramentoWS", "PR", "ID_PROCESSO_DESDOBRAMENTO", "desdobramento"),
}
# serviços que entram só depois da carga inicial própria (sem ela, ficam de fora da busca e da releitura, sem travar
# os outros) e que, na releitura, usam só o tempo que sobra dos financeiros (a leitura continua na madrugada seguinte)
OPCIONAIS = {"processo", "evento", "requisicao", "desdobramento"}
# lidos do mais novo para trás, só a janela recente (projuris_api_eventos): fora dos laços em ordem crescente
DECRESCENTES = {"evento"}
# a base só tem as modificadas desde um dia (projuris_api_requisicoes, projuris_api_desdobramentos): novas e mudadas vêm
# pelo filtro de modificação na busca de hora em hora e na madrugada; nunca são lidas inteiras nem comparadas com o
# total da tabela
PARCIAIS = {"requisicao", "desdobramento"}
# as tabelas que o motor usa: na releitura de madrugada vêm antes e repartem o tempo todo entre elas (medido em
# 18/12/2026: ~2,6 s por página de 50; garantia e liberação, 180 mil registros, cabem numa madrugada; as cinco
# financeiras juntas, não)
PRIORIDADE = {"garantia", "liberacao-garantia"}
SEGUNDO_PLANO = {"processo"}
# campos guardados (o registro de processo tem 566; o resto não é usado e não cabe na memória)
CAMPOS = {"processo": (
    "id-processo", "pasta", "pasta-anterior-custom", "serial-import", "status", "numero-sem-mascara",
    "numero-processo-atual-num-ori", "id-tipo-acao-tipo-acao", "id-natureza-natureza", "cod-associado-custom",
    "data-cadastro", "ultima-modificacao", "data-encerramento", "data-receb-liminar-custom", "id-empresa-custom-nome",
    "id-gestao-escritorio-nome", "id-unidade-organizacional-cent", "id-periodicidade-custom-nome",
    "id-status-liminar-custom-nome", "id-tipo-civel-custom-nome", "id-tipo-liminar-custom-nome", "valor-multa-custom",
    "valor-maximo-multa-custom", "valor-perda-remota-atual", "valor-possivel-atual", "valor-provavel-atual",
    "valor-pedido-atual", "valor-referencia", "id-vertical-custom-nome", "id-causa-raiz-nome", "id-causa-raiz-dois-nome",
    "id-causa-raiz-tres-nome", "id-setor-nome", "id-area-escritorio-nome", "id-assunto-custom-nome", "diagnostico-custom",
    "medicamento-procediment-custom", "id-encerramento-encerramento", "id-procedimento-procedimento",
    "tem-aplicacao-multa-custom", "bloquear", "polo-acao-custom", "id-economia-custom-nome", "id-distribuicao-integracao",
    "nome-autor-principal", "adverso-principal-esocial", "cliente-principal-esocial", "doc-adverso-principal"),
    "evento": (
    "id-processo-evento", "pasta", "id-evento-evento", "data", "data-cadastro", "ultima-modificacao", "cumprido",
    "relevante", "listar-andamento", "atual", "proximo", "fase-rule", "id-usuario-cadastro-nome",
    "id-usuario-cumprimento-nome", "data-cumprimento", "nomes-advogados-responsaveis", "id-responsavel-custom-nome",
    "id-resultado-custom-nome", "id-evento-disparado-evento", "data-id-evento", "valid-fund-cust",
    "id-status-fundamento-cus-nom", "id-objeto-fundamento-cus-nom", "dat-analis-fundam", "evento-peticionamento",
    "id-publicacao-id-publicacao", "evento-classificacao"),
    "requisicao": (  # as usadas em projuris_api_requisicoes.TABELAS
    "id-requisicao", "ultima-modificacao", "numero-requisicao", "id-tipo-requisicao-titulo", "data-cadastro",
    "pasta-detail", "id-processo-req-num-des-atu", "status", "data-historico-atual-rule",
    "id-unidade-organizacional-nome", "titulo", "instrucao", "contarazao", "data-efetiva", "data-lan", "data-doc",
    "nr-documento", "referencia", "moeda", "valor", "valor-ordem-mf", "id-obrigacao-custom-nome", "data-lanca-financ",
    "registro-sap-financ"),
    "desdobramento": ("id-processo-desdobramento", "ultima-modificacao", "pasta", "atual", "id-uf-uf")}
# a base pronta que cada serviço corresponde (para a conferência de contagens)
PRONTAS = {"garantia": "garantias", "liberacao-garantia": "liberacoes", "quitacao": "quitacoes", "processo": "processos"}


class ApiIndisponivel(Exception):
    """Não é hora de chamar a API (a extração da outra frente está rodando) ou falta configuração."""


RENOVAR_S = 40 * 60  # sessão mais velha que isto que recebe PJ002: expirou; entra de novo (ver Cliente.pagina)


class FalhaApi(Exception):
    pass


class DadosInconsistentes(FalhaApi):
    """A resposta de um serviço não faz sentido (sem ID, fora de ordem, tabela vazia): esse serviço para e os outros
    seguem (falha de rede ou de sessão para tudo)."""


def chave(servico):
    """Nome da coluna-chave no XML/CSV: ID_PROCESSO_GARANTIA -> id-processo-garantia."""
    return SERVICOS[servico][2].lower().replace("_", "-")


def pasta():
    return Path(settings.PASTA_DADOS) / "projuris_api"


def pasta_extracao():
    return Path(settings.PASTA_DADOS) / "projuris" / "extracao"


def arq_base(servico):
    return pasta() / f"{servico}.parquet"


def _limpa(txt, segredos=()):
    for s in segredos:
        if s:
            txt = txt.replace(s, "***")
    txt = re.sub(r"https?://[^\s'\"<>]+", "<endereco>", txt)
    return re.sub(r"[0-9a-fA-F-]{20,}", "***", txt)[:200]


# ---- trava: uma sessão por usuário no ProJuris ---------------------------------------------------------------------------

def extracao_rodando():
    """Descrição do que está usando o ProJuris agora (a extração da outra frente), ou None. Na dúvida (um processo Python
    cuja linha de comando não dá para ler), considera ocupado: derrubar a sessão da outra frente custa horas."""
    try:
        import psutil
    except ImportError:
        return "não foi possível conferir os processos (psutil ausente)"
    # protocolo combinado com a outra frente: enquanto roda, ela grava projuris/extraindo.json {pid, inicio, etapa}
    trava = Path(settings.PASTA_DADOS) / "projuris" / "extraindo.json"
    if trava.exists():
        try:
            d = json.loads(trava.read_text(encoding="utf-8"))
            pid = int(d.get("pid"))
        except (OSError, ValueError, TypeError):
            return "trava da extração ilegível (extraindo.json)"
        if psutil.pid_exists(pid):
            return f"extração do ProJuris em andamento (extraindo.json, processo {pid}, etapa {d.get('etapa', '?')})"
        # pid morto: trava órfã; segue conferindo os processos
    for p in psutil.process_iter(["name", "cmdline"]):
        try:
            nome = (p.info.get("name") or "").lower()
            cmd = p.info.get("cmdline")
        except Exception:
            continue
        if p.pid == os.getpid():
            continue
        if cmd is None and nome.startswith("python"):
            return f"processo Python que não consegui conferir ({p.pid})"
        if "extrair_projuris" in " ".join(cmd or []):
            return f"extração do ProJuris em andamento (processo {p.pid})"
    return None


MARGEM = 10  # releitura abaixo do maior ID guardado (pega ID antigo gravado tarde; o resto fica para a releitura diária)


def arq_cursor():
    return pasta() / "cursor.json"


def _cursores():
    """Por serviço: a posição (na ordem crescente da tabela do ProJuris) do maior ID guardado e quando foi lida."""
    try:
        return json.loads(arq_cursor().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _gravar_cursor(servico, pos, quando):
    cur = _cursores()
    cur[servico] = {"pos": int(pos), "quando": quando}
    pasta().mkdir(parents=True, exist_ok=True)
    tmp = arq_cursor().with_name("cursor.json.parcial")
    tmp.write_text(json.dumps(cur), encoding="utf-8")
    os.replace(tmp, arq_cursor())


def arq_sessao():
    return pasta() / "sessao.json"


# ---- pausa (botão "Pausar ProJuris" na tela Atualizar) ------------------------------------------------------------------
# Enquanto pausado, o FarolJud não chama o ProJuris por nenhum caminho (busca de hora em hora, antes da rodada, Atualizar,
# releitura de madrugada, comandos): a conferência fica no Cliente (criação, entrar, cada página) e no livre() de cada
# busca, então uma releitura já em andamento para na página seguinte e encerra a sessão. O resto do FarolJud segue.

FATIA_ESPERA_S = 5  # espera entre tentativas conferida a cada 5 s (pausa ou extração da outra frente)


def arq_pausa():
    return pasta() / "pausa.json"


def pausa():
    """{"por", "desde"} se o ProJuris está pausado; senão None. Arquivo ilegível conta como pausado (na dúvida, não chama)."""
    a = arq_pausa()
    if not a.exists():
        return None
    try:
        d = json.loads(a.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"por": "?", "desde": "", "ilegivel": True}
    if not isinstance(d, dict):
        return {"por": "?", "desde": "", "ilegivel": True}
    return d if d.get("pausado", True) else None


def pausar(pausado, quem):
    pasta().mkdir(parents=True, exist_ok=True)
    tmp = arq_pausa().with_name(f"pausa.json.{os.getpid()}_{random.randrange(10**9)}.parcial")  # dois cliques juntos
    tmp.write_text(json.dumps({"pausado": bool(pausado), "por": quem, "desde": dt.datetime.now().isoformat(timespec="seconds")},
                              ensure_ascii=False), encoding="utf-8")
    for tentativa in range(10):  # no Windows, trocar o arquivo falha enquanto outro processo o lê: tenta de novo
        try:
            os.replace(tmp, arq_pausa())
            return
        except PermissionError:
            if tentativa == 9:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.1)


def _nao_pausado():
    p = pausa()
    if p:
        raise ApiIndisponivel(f"ProJuris pausado na tela Atualizar (por {p.get('por', '?')} em {str(p.get('desde', ''))[:16]})")


def _inicio(pid):
    try:
        import psutil
        return psutil.Process(pid).create_time()
    except Exception:
        return None


def _trava_viva(d):
    """A trava gravada é de um processo que ainda existe (mesmo número E mesma hora de início)?"""
    try:
        pid, criado = int(d["pid"]), float(d["criado"])
    except (KeyError, TypeError, ValueError):
        return False
    ini = _inicio(pid)
    return ini is not None and abs(ini - criado) < 2


QUEM_DESDOBRAMENTOS = "desdobramentos que faltam"  # leitura longa que cede a vez em segundos


def arq_espera():
    return pasta() / "sessao.espera"


def esperando_a_trava():
    """Outra busca está esperando a leitura longa soltar a trava (sinal dos últimos 60 s)."""
    try:
        return time.time() - arq_espera().stat().st_mtime < 60
    except OSError:
        return False


def _pegar_trava(quem):
    """Uma consulta do FarolJud ao ProJuris por vez (criação exclusiva do arquivo). A outra frente pode conferir este
    arquivo para não entrar ao mesmo tempo. Trava de processo que já morreu é descartada."""
    pasta().mkdir(parents=True, exist_ok=True)
    a = arq_sessao()
    dados = json.dumps({"pid": os.getpid(), "criado": _inicio(os.getpid()), "quem": quem,
                        "desde": dt.datetime.now().isoformat(timespec="seconds")})
    ate, tentativas = time.monotonic() + 30, 2
    while tentativas:
        tentativas -= 1
        try:
            fd = os.open(a, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                d = json.loads(a.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                d = {}
            if _trava_viva(d):
                if d.get("quem") == QUEM_DESDOBRAMENTOS and quem != QUEM_DESDOBRAMENTOS and time.monotonic() < ate:
                    arq_espera().touch()  # pede a vez; a leitura sai em segundos
                    time.sleep(1)
                    tentativas = 2
                    continue
                raise ApiIndisponivel(f"outra consulta do FarolJud ao ProJuris em andamento (processo {d.get('pid')})")
            try:
                a.unlink()  # trava de processo que já morreu
            except OSError:
                pass
            continue
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(dados)
        if quem != QUEM_DESDOBRAMENTOS:
            arq_espera().unlink(missing_ok=True)
        return
    raise ApiIndisponivel("não consegui pegar a trava do ProJuris")


def _renovar_trava():
    """A outra frente considera abandonado um sessao.json parado há mais de 2 h: renova a hora enquanto usa a API."""
    try:
        os.utime(arq_sessao())
    except OSError:
        pass


def _soltar_trava():
    """Solta só a trava deste processo."""
    try:
        d = json.loads(arq_sessao().read_text(encoding="utf-8"))
        if int(d.get("pid", -1)) == os.getpid():
            arq_sessao().unlink()
    except (OSError, ValueError, TypeError):
        pass


# ---- cliente SOAP ---------------------------------------------------------------------------------------------------------

class Cliente:
    def __init__(self, endereco=None, usuario=None, senha=None, abrir=urllib.request.urlopen, dormir=time.sleep):
        self.base = (endereco or os.environ.get("PROJURIS_ENDERECO", "")).rstrip("/")
        self._usuario = usuario if usuario is not None else os.environ.get("PROJURIS_USUARIO", "")
        self._senha = senha if senha is not None else os.environ.get("PROJURIS_SENHA", "")
        import sys
        if abrir is urllib.request.urlopen and sys.argv[1:2] == ["test"]:
            raise ApiIndisponivel("os testes nunca chamam o ProJuris de verdade")
        _nao_pausado()
        if self.base and not self.base.lower().startswith("https://"):
            raise ApiIndisponivel("PROJURIS_ENDERECO precisa começar com https://")
        if not (self.base and self._usuario and self._senha):
            raise ApiIndisponivel("faltam PROJURIS_ENDERECO, PROJURIS_USUARIO ou PROJURIS_SENHA na configuração")
        self._abrir, self._dormir = abrir, dormir
        self.sessao = None
        self.chamadas = 0
        self.curto = False  # True (agendador): sem esperas longas; 503/520/524 e rede insistente = desiste já
        self.antes_de_repetir = None  # conferência antes de cada nova tentativa (a extração da outra frente começou?)
        self.ultimo_total = None
        self.desde, self.renovacoes = time.monotonic(), 0

    def _chama(self, ws, corpo, repetir_fora_do_ar=True):
        env = (f'<soapenv:Envelope xmlns:soapenv="{ENV}" xmlns:impl="{NS}"><soapenv:Header/>'
               f'<soapenv:Body>{corpo}</soapenv:Body></soapenv:Envelope>')
        req = urllib.request.Request(f"{self.base}/{ws}", data=env.encode("utf-8"),
                                     headers={"Content-Type": "text/xml; charset=utf-8", "SOAPAction": '""'})
        # curto (antes da rodada do motor): uma tentativa só; o que falhar fica para a próxima vez
        rede, cf, fora = ([], [], []) if self.curto else ([2, 4, 8, 16, 32], [20, 40], [1200, 1200])
        while True:
            self.chamadas += 1
            try:
                with self._abrir(req, timeout=45 if self.curto else 90, context=ssl.create_default_context()) as resp:
                    xml, status = resp.read(), 200
            except urllib.error.HTTPError as e:
                status, xml = e.code, e.read()
            except Exception as e:  # rede, tempo esgotado
                status, xml = type(e).__name__, b""
            if b"Fault" in xml or status == 200 or (isinstance(status, int) and status < 500 and status not in (408, 429)):
                break
            fila = fora if status == 503 else cf if status in (520, 524) else rede
            if not fila or (status == 503 and not repetir_fora_do_ar):
                raise FalhaApi(f"rede/HTTP {status}: desisti depois de {self.chamadas} chamada(s)")
            espera = fila.pop(0) + random.uniform(0, 1)
            while espera > 0:  # em fatias: na espera (até 40 min no 503) a outra frente pode ter começado, ou o
                fatia = min(FATIA_ESPERA_S, espera)  # ProJuris pode ter sido pausado na tela: não espera à toa nem entra por cima
                self._dormir(fatia)
                espera -= fatia
                if self.antes_de_repetir:
                    self.antes_de_repetir()
        try:
            root = ET.fromstring(xml)
        except ET.ParseError:
            try:  # o ProJuris responde em ISO-8859-1, às vezes sem declarar no cabeçalho do XML
                root = ET.fromstring(xml.decode("iso-8859-1"))
            except ET.ParseError:
                raise FalhaApi(f"resposta que não é XML (HTTP {status})") from None
        falha = root.find(f".//{{{ENV}}}Fault")
        if falha is not None:
            txt = " ".join(t.strip() for t in falha.itertext() if t.strip())
            if "retornou registros" in txt:  # "Consulta não retornou registros" (às vezes com o acento trocado)
                return None
            codigos = ",".join(sorted(set(re.findall(r"PJ\d+", txt))))
            raise FalhaApi(f"{codigos or 'Fault'}: {_limpa(txt, (self._usuario, self._senha))}")
        return root.find(f".//{{{ENV}}}Body")

    @staticmethod
    def _local(tag):
        return tag.split("}")[-1]

    def entrar(self):
        _nao_pausado()
        corpo = ("<impl:IniciarSessaoRequest><usuario>%s</usuario><senha>%s</senha></impl:IniciarSessaoRequest>"
                 % (escape(self._usuario), escape(self._senha)))
        body = self._chama("ProcessoWS", corpo, repetir_fora_do_ar=False)  # login: no 503 desiste (não espera 40 min)
        self.sessao = next((e.text for e in (body.iter() if body is not None else []) if self._local(e.tag) == "session"
                            and e.text), None)
        if not self.sessao:
            raise FalhaApi("o ProJuris não devolveu a sessão")
        self.desde = time.monotonic()

    def sair(self):
        if not self.sessao:
            return
        self.antes_de_repetir = None  # ao sair, nada de esperar nem de conferir de novo: só tenta encerrar
        try:
            self._chama("ProcessoWS", f"<impl:EncerrarSessaoRequest><session>{escape(self.sessao)}</session>"
                                      "</impl:EncerrarSessaoRequest>", repetir_fora_do_ar=False)
        except Exception:
            pass  # PJ002 ao fechar sessão já fechada, ou fora do ar: não é erro (a sessão expira no ProJuris)
        self.sessao = None

    def pagina(self, servico, start=0, decrescente=False, ordenar=None, limite=None, mod_desde=None, inteiro=False):
        """Uma página (até 50) da tabela inteira, em ordem crescente de ID, a partir da posição start.
        Teste ao vivo (17/12/2026): os serviços financeiros IGNORAM o filtro por ID (como os eventos), mas respeitam a
        ordem; o <total> é o da tabela inteira e vem dentro de cada registro.
        mod_desde (datetime.date): só os modificados desse dia em diante (o <total> passa a ser o deles). Teste ao vivo
        (18/12/2026): o filtro por ULTIMA_MODIFICACAO vale sem o ctx, com a data em DD/MM/AAAA, e ">" exclui o dia.
        inteiro: todos os campos, e não só os de CAMPOS."""
        _nao_pausado()  # pausado no meio de uma busca: para aqui (o trecho deste serviço vem de novo na próxima busca)
        self.ultimo_total = None
        ws, ctx, campo, el = SERVICOS[servico]
        filtro = '{gA:[{c:{ctx:"%s",o:">",f:"%s",v1:"0",vc:"0"}}]}' % (ctx, campo)
        if mod_desde is not None:
            vespera = (mod_desde - dt.timedelta(days=1)).strftime("%d/%m/%Y")
            filtro = '{gA:[{c:{f:"ULTIMA_MODIFICACAO",o:">",v1:"%s",vc:"%s"}}]}' % (vespera, vespera)
        pedido = (f"<impl:LazyListaRequest><{el}><dir>{'DESC' if decrescente else 'ASC'}</dir>"
                  f"<sort>{ordenar or campo}</sort><filtro>{escape(filtro)}</filtro><paginate>true</paginate>"
                  f"<start>{start}</start><limit>{limite or POR_PAGINA}</limit></{el}></impl:LazyListaRequest>")
        try:
            body = self._chama(ws, f"<impl:session>{escape(self.sessao)}</impl:session>" + pedido)
        except FalhaApi as e:
            # PJ002 com a sessão velha: a sessão do ProJuris expira (~1 h; a releitura de 18/12 caiu aos 67 min).
            # Entra de novo UMA vez e repete a página, só se a sessão tiver mais de RENOVAR_S e a extração da outra
            # frente não estiver rodando (PJ002 também é a outra sessão do mesmo usuário: aí não entra por cima)
            if "PJ002" not in str(e).split(":", 1)[0].split(",") or time.monotonic() - self.desde < RENOVAR_S:
                raise
            if self.antes_de_repetir:
                self.antes_de_repetir()
            self.entrar()
            self.renovacoes += 1
            body = self._chama(ws, f"<impl:session>{escape(self.sessao)}</impl:session>" + pedido)
        if body is None or len(body) == 0:
            return []
        resp = list(body)[0]
        regs = [e for e in resp if self._local(e.tag).endswith("-response")]  # um registro só vem igual: lista de um
        total = next((e.text for e in resp.iter() if self._local(e.tag) == "total" and e.text and e.text.strip().isdigit()),
                     None)  # total da tabela (repetido em cada registro)
        self.ultimo_total = int(total) if total else None
        regs = [{self._local(c.tag): (c.text or "").strip() for c in r if len(c) == 0 and self._local(c.tag) not in META}
                for r in regs]
        if servico in CAMPOS and not inteiro:
            regs = [{k: r.get(k, "") for k in CAMPOS[servico]} for r in regs]
        return regs


# ---- base própria: carga inicial, upsert e incremental -----------------------------------------------------------------

# releitura inteira (a que tira os apagados) só no sábado e no domingo; nos outros dias, as mudanças vêm pela ordem de
# última modificação (projuris_api_modificados), em minutos
DIAS_RELEITURA_INTEIRA = (5, 6)
PRAZO_MODIFICADOS_S = 90 * 60
SUFIXO_MODIFICADOS = " (modificados)"


def _modificados(cli, servicos, resumo, prazo_fim, livre, para_busca=False, com_processo=True):
    """As mudanças por ordem de última modificação de cada tabela com base (as do motor primeiro, depois processo, depois os PARCIAIS).
    Erros ficam por tabela; rede/extração param as seguintes. com_processo: também os processos e os PARCIAIS (que não estão em
    'servicos', lidos à parte) — só no pedido sem nomes e fora da busca de hora em hora."""
    from . import projuris_api_modificados as md
    alvo = [s for s in md.SERVICOS if arq_base(s).is_file()
            and ((s in servicos and s != "processo") or ((s == "processo" or s in PARCIAIS) and com_processo))]
    alvo.sort(key=lambda x: (x not in PRIORIDADE, x in PARCIAIS, x == "processo"))  # falha num parcial não tira os processos da vez
    for s in alvo:
        nome = s + SUFIXO_MODIFICADOS
        if prazo_fim is not None and time.monotonic() > prazo_fim:
            resumo[nome] = {"recebidos": 0, "completo": False, "aviso": "sem tempo: na próxima vez"}
            continue
        try:
            r = md.buscar(cli, s, prazo_fim=prazo_fim, livre=livre, com_amostra=not para_busca)
            if r is not None:  # None: a tabela não tem datas de modificação (fica com a releitura inteira)
                resumo[nome] = {**r, "recebidos": r.get("mudados", 0)}
        except DadosInconsistentes as e:
            resumo[nome] = {"recebidos": 0, "completo": False, "erro": str(e)[:300]}
        except (FalhaApi, ApiIndisponivel) as e:
            opc = para_busca or s in OPCIONAIS  # processo e parciais: os últimos da fila; a falha fica com eles
            resumo[nome] = {"recebidos": 0, "completo": False, "erro" if opc else "aviso": str(e)[:300]}
            if not opc:
                e.resumo = resumo
                raise
            return False
        except Exception as e:  # noqa: BLE001 — erro daqui (disco, arquivo): fica nesta tabela, as outras seguem
            resumo[nome] = {"recebidos": 0, "completo": False, "erro": f"{type(e).__name__}: {e}"[:300]}
    return True


def opcional(nome):
    """Entrada do resumo que não segura o resultado geral da busca de hora em hora."""
    return nome in OPCIONAIS or nome.endswith(SUFIXO_MODIFICADOS)


def _eventos_no_pedido(servicos):
    """Os eventos entram na busca/releitura sem nome pedido (todos) se já tiverem carga, ou se pedidos pelo nome."""
    from . import projuris_api_eventos as ev
    return ev.tem_base() and (not servicos or ev.S in servicos)


def _com_base():
    """Os serviços de sempre e os opcionais que já têm carga inicial."""
    return [s for s in SERVICOS if s not in DECRESCENTES and (s not in OPCIONAIS or arq_base(s).is_file())]


def _linhas(servico):
    """Quantos registros a base tem (sem carregar a tabela)."""
    a = arq_base(servico)
    if not a.is_file():
        return 0
    import pyarrow.parquet as pq
    return pq.ParquetFile(a).metadata.num_rows


class _Lidos:
    """Registros lidos na releitura, por ID, guardados em blocos de tabela (centenas de milhares de registros como
    dicionários não cabem na memória)."""
    BLOCO = 20000

    def __init__(self):
        self._ids, self._buf, self._blocos = set(), [], []

    def __setitem__(self, i, r):
        self._ids.add(i)
        self._buf.append(r)
        if len(self._buf) >= self.BLOCO:
            self._fecha()

    def _fecha(self):
        if self._buf:
            self._blocos.append(pd.DataFrame(self._buf).astype("string"))
            self._buf = []

    def __len__(self):
        return len(self._ids)

    def __iter__(self):
        return iter(self._ids)

    def quadro(self):
        self._fecha()
        df = pd.concat(self._blocos, ignore_index=True) if self._blocos else pd.DataFrame()
        self._blocos = []  # só o quadro fica na memória
        return df


def carregar(servico):
    a = arq_base(servico)
    return pd.read_parquet(a) if a.is_file() else None


def _gravar(servico, df):
    pasta().mkdir(parents=True, exist_ok=True)
    destino = arq_base(servico)
    parcial = destino.with_name(destino.name + ".parcial")
    df.to_parquet(parcial, index=False)
    os.replace(parcial, destino)


def upsert(servico, base, novos, prevalece="novos"):
    """Junta os registros à base: um registro por chave. prevalece="novos": vale o que veio agora (API);
    "base": vale o que já estava (reimportar o CSV antigo não desfaz o que a API trouxe)."""
    k = chave(servico)
    novos = pd.DataFrame(novos).astype("string") if not isinstance(novos, pd.DataFrame) else novos.astype("string")
    if k not in novos.columns:
        if len(novos):
            raise FalhaApi(f"{servico}: registros sem a coluna-chave {k}")
        return base
    novos = novos[novos[k].fillna("").str.fullmatch(r"[0-9]+")]
    novos = novos.drop_duplicates(k, keep="last")
    junta = novos if base is None else pd.concat([base.astype("string"), novos], ignore_index=True)
    junta = junta.drop_duplicates(k, keep="last" if prevalece == "novos" else "first")
    junta = junta.assign(_n=junta[k].astype("int64")).sort_values("_n").drop(columns="_n").reset_index(drop=True)
    return junta


def maior_id(servico, base=None):
    base = carregar(servico) if base is None else base
    if base is None or not len(base):
        return 0
    return int(base[chave(servico)].astype("int64").max())


def _estado(servico):
    try:
        return json.loads((pasta_extracao() / f"estado_{servico}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def extracao_concluida(servico):
    """A extração completa da outra frente terminou este serviço (estado_<servico>.json com fim=true)?"""
    d = _estado(servico)
    return bool(d and d.get("fim"))


_TROCADO = re.compile("[\u00c2-\u00f4][\u0080-\u00bf]{1,3}")


def _conserta(v):
    """Texto da extração com acento trocado (UTF-8 lido como Latin-1, "Ã§" no lugar de "ç"): volta ao certo trecho a
    trecho (o texto pode ter também travessão ou outro caractere que não é Latin-1); o resto fica igual."""
    if not isinstance(v, str) or not v:
        return v

    def um(m):
        try:
            return m.group(0).encode("latin-1").decode("utf-8")
        except UnicodeError:
            return m.group(0)
    return _TROCADO.sub(um, v)


def _importar_processo():
    """Carga inicial dos processos: a extração leu a tabela em dois trechos (processo.parcial, em ordem crescente até
    um ID, e processo-recentes, todos os IDs acima dele): os dois juntos são a tabela inteira. Só com o trecho recente
    terminado e a extração parada. Guarda só os campos de CAMPOS, com o acento consertado."""
    import gzip
    s = "processo"
    d = _estado("processo-recentes")
    if not (d and d.get("fim")):
        return {"servico": s, "importado": False, "motivo": "a extração dos processos recentes não terminou"}
    ocupado = extracao_rodando()
    if ocupado:
        return {"servico": s, "importado": False, "motivo": f"a extração está rodando ({ocupado})"}
    parcial = pasta_extracao() / "processo.parcial.jsonl.gz"
    csv = pasta_extracao() / "processo-recentes.csv"
    est = pasta_extracao() / "estado_processo-recentes.json"
    if not parcial.is_file() or not csv.is_file() or csv.stat().st_mtime < est.stat().st_mtime:
        return {"servico": s, "importado": False, "motivo": "faltam os arquivos da extração dos processos"}
    campos = list(CAMPOS[s])
    _pegar_trava("FarolJud (importando processo)")
    try:
        linhas = []
        with gzip.open(parcial, "rt", encoding="utf-8") as f:
            for linha in f:
                r = json.loads(linha)
                linhas.append([r.get(c, "") for c in campos])
        a = pd.DataFrame(linhas, columns=campos).astype("string")
        del linhas
        b = pd.read_csv(csv, sep=";", dtype=str, encoding="utf-8-sig", keep_default_na=False,
                        usecols=lambda c: c in campos).reindex(columns=campos).astype("string")
        total = d.get("total")
        # o trecho recente foi lido do ID mais alto para baixo durante dias: processo apagado ou repetido no meio
        # mexe um pouco na contagem (a releitura acerta depois); diferença grande = arquivo incompleto
        if isinstance(total, int) and abs(len(b) - total) > max(50, total // 200):
            return {"servico": s, "importado": False,
                    "motivo": f"o CSV dos recentes tem {len(b)} linhas e o ProJuris informou {total}: não importei"}
        # os dois trechos têm de emendar: o parcial vai até o corte (v1) e os recentes são todos acima dele
        k = chave(s)
        ida = pd.to_numeric(a[k], errors="coerce")
        idb = pd.to_numeric(b[k], errors="coerce")
        corte = pd.to_numeric(d.get("v1"), errors="coerce")
        if ida.isna().any() or idb.isna().any() or not len(a) or not len(b):
            return {"servico": s, "importado": False, "motivo": "há registro sem ID na extração: não importei"}
        if pd.isna(corte) or ida.max() < corte or idb.min() <= corte:
            return {"servico": s, "importado": False,
                    "motivo": f"os dois trechos não emendam (parcial até {int(ida.max())}, recentes desde "
                              f"{int(idb.min())}, corte {d.get('v1')}): não importei"}
        tot_tabela = (_estado("processo") or {}).get("total")
        n = int((ida <= corte).sum()) + len(b)
        if isinstance(tot_tabela, int) and abs(n - tot_tabela) > max(50, tot_tabela // 200):
            return {"servico": s, "importado": False,
                    "motivo": f"os dois trechos somam {n} processos e a tabela tem {tot_tabela}: não importei"}
        df = pd.concat([a[ida <= corte], b], ignore_index=True)
        del a, b
        for c in campos:
            df[c] = df[c].map(_conserta, na_action="ignore").astype("string")
        lidas = len(df)
        if not arq_base(s).is_file():  # base nova, da extração: as passadas de antes não valem para ela
            from . import projuris_api_modificados as md
            md.esquecer(s)
        base = upsert(s, carregar(s), df, prevalece="base")  # o que já veio pela API (mais novo) fica
        _gravar(s, base)
        _gravar_cursor(s, max(0, len(base) - 1), "")
    finally:
        _soltar_trava()
    return {"servico": s, "importado": True, "linhas_extracao": lidas, "registros": len(base),
            "repetidos_na_extracao": lidas - len(base), "maior_id": maior_id(s, base)}


def importar_extracao(servico):
    """Carga inicial a partir do CSV da extração completa (só lê a pasta da outra frente). Devolve o resumo.
    Só importa um CSV terminado: extração parada, estado com fim=true, CSV gravado depois do estado e com o total que o
    ProJuris informou."""
    if servico == "processo":
        return _importar_processo()
    if servico == "evento":
        from . import projuris_api_eventos
        return projuris_api_eventos.importar_extracao()
    d = _estado(servico)
    if not (d and d.get("fim")):
        return {"servico": servico, "importado": False, "motivo": "a extração completa deste serviço não terminou"}
    ocupado = extracao_rodando()
    if ocupado:  # o CSV final é reescrito depois de o estado dizer fim=true: pode estar pela metade
        return {"servico": servico, "importado": False, "motivo": f"a extração está rodando ({ocupado})"}
    csv = pasta_extracao() / f"{servico}.csv"
    est = pasta_extracao() / f"estado_{servico}.json"
    if not csv.is_file() or csv.stat().st_mtime < est.stat().st_mtime:
        return {"servico": servico, "importado": False, "motivo": "o CSV final ainda não foi gravado depois do estado"}
    _pegar_trava(f"FarolJud (importando {servico})")
    try:
        df = pd.read_csv(csv, sep=";", dtype=str, encoding="utf-8-sig", keep_default_na=False)
        lidas = len(df)
        total = d.get("total")
        if isinstance(total, int) and lidas != total:
            return {"servico": servico, "importado": False,
                    "motivo": f"o CSV tem {lidas} linhas e o ProJuris informou {total}: não importei"}
        base = upsert(servico, carregar(servico), df, prevalece="base")  # o que já veio pela API (mais novo) fica
        _gravar(servico, base)
        # a extração completa é a tabela inteira em ordem crescente: o maior ID dela está na posição lidas-1
        _gravar_cursor(servico, max(0, lidas - 1), "")
        from . import projuris_api_modificados as md
        if servico in md.SERVICOS:
            md.registrar_carga(servico)  # o começo da extração; as passadas recomeçam de antes dele
    finally:
        _soltar_trava()
    return {"servico": servico, "importado": True, "linhas_csv": lidas, "registros": len(base),
            "repetidos_no_csv": lidas - int(df[chave(servico)].nunique()), "maior_id": maior_id(servico, base)}


def incremental(servicos=None, cliente=None, max_paginas=200, prazo_s=None, curto=False):
    """Busca no ProJuris o que é novo (ID acima do maior guardado) e junta à base. Recusa se a extração da outra frente
    estiver rodando (confere antes de entrar e antes de cada página). Devolve o resumo por serviço.
    Os serviços ignoram o filtro por ID: a busca anda em ordem crescente a partir da posição do maior ID guardado,
    emendando as páginas (cada uma começa pelo último registro da anterior) e grava o trecho contínuo que leu.
    Limite desta fase: só registros NOVOS; mudança em registro antigo (liberada, pago, estornado) e exclusão não chegam
    por aqui (a diferença com o total da tabela aparece em diferenca_total). PENDENTE: releitura completa diária
    (de madrugada), gravando por chave, para trazer as mudanças. Por isso o motor ainda não usa esta base.
    prazo_s: tempo máximo, dividido entre os serviços (confere antes de cada página); o trecho emendado é gravado e a
    próxima vez continua dali.
    curto: sem as esperas longas do guia (503 de 20 min etc.): desiste e tenta na próxima vez."""
    com_eventos = _eventos_no_pedido(servicos)
    com_modificados = True
    servicos = [s for s in (servicos or _com_base()) if s not in DECRESCENTES]
    from . import projuris_api_modificados as md
    # processos: os novos também têm data de modificação, então o filtro por ela traz novos e mudados (a busca em ordem
    # de ID, lá no fim da tabela de 306 mil, passou a estourar o tempo em 18/12/2026 e levava os eventos junto)
    pelo_filtro = [s for s in servicos if md.pelo_filtro(s)]
    servicos = [s for s in servicos if s not in pelo_filtro]
    fim = time.monotonic() + prazo_s if prazo_s else None
    sem_base = [s for s in servicos if not arq_base(s).is_file()]
    if sem_base:
        raise ApiIndisponivel("sem carga inicial (importe a extração completa antes): " + ", ".join(sem_base))

    def livre():
        _nao_pausado()
        ocupado = extracao_rodando()
        if ocupado:
            raise ApiIndisponivel(f"não chamei o ProJuris: {ocupado}")
    livre()
    cli = cliente or Cliente()  # sem configuração: recusa antes de criar a trava (que faria a outra frente ceder)
    cli.curto = cli.curto or curto
    _pegar_trava("FarolJud (incremental da API)")
    resumo = {}
    try:
        cli.antes_de_repetir = livre
        livre()
        cli.entrar()
        cursores = _cursores()
        # rodízio: o mais atrasado antes; os opcionais (processo) por último, com o tempo que sobrar
        servicos = sorted(servicos, key=lambda x: (x in OPCIONAIS, cursores.get(x, {}).get("quando", "")))
        for i_s, s in enumerate(servicos):
            if fim is not None and time.monotonic() > fim:
                resumo[s] = {"antes": None, "recebidos": 0, "esperados": None, "depois": None, "paginas": 0,
                             "maior_id": None, "completo": False, "diferenca_total": None}  # sem tempo: na próxima vez
                continue
            try:
                k = chave(s)
                # só a coluna-chave (a base inteira de processos ocupa mais de 1 GB; ela só é lida se vier novidade)
                ids_base = pd.read_parquet(arq_base(s), columns=[k])[k].astype("int64")
                antes, ultimo = len(ids_base), (int(ids_base.max()) if len(ids_base) else 0)
                na_base = set(ids_base)
                del ids_base
                # o tempo que resta é dividido entre os serviços que faltam (um atrasado não come o tempo de todos)
                faltam = sum(1 for x in servicos[i_s:] if x not in OPCIONAIS)
                fim_s = (None if fim is None else fim if s in OPCIONAIS else
                         time.monotonic() + max(0.0, fim - time.monotonic()) / max(1, faltam))
                # começa pouco antes da posição do maior ID guardado (guardada da última vez; sem ela, estimada pela base)
                pos = cursores.get(s, {}).get("pos")
                start = max(0, (pos if pos is not None else antes - 1) - MARGEM)
                novos, esperado, alcancou, anterior, paginas, recuos = {}, None, False, None, 0, 0
                pos_ultimo = pos_recuo = None  # posição do maior ID guardado/recebido, para a próxima vez
                while paginas < max_paginas:
                    if fim_s is not None and time.monotonic() > fim_s:
                        break  # sem tempo: o que já emendou fica gravado; o resto na próxima vez
                    livre()
                    _renovar_trava()
                    regs = cli.pagina(s, start=start)
                    paginas += 1
                    if cli.ultimo_total is not None:
                        esperado = cli.ultimo_total
                    ids = [int(r[k]) for r in regs if str(r.get(k, "")).isdigit()]
                    if len(ids) != len(regs):
                        raise DadosInconsistentes(f"{s}: registro sem ID; parei")
                    if any(b <= a for a, b in zip(ids, ids[1:])):
                        raise DadosInconsistentes(f"{s}: o ProJuris não devolveu os registros em ordem crescente de ID; parei para "
                                       "não pular registros")
                    if anterior is None:
                        # 1ª página: tem de começar no maior ID guardado ou antes dele; senão (apagados lá), recua em passos
                        # que dobram (50, 100, 200...): acha a posição em poucas páginas mesmo com muitos apagados
                        if start > 0 and (not ids or ids[0] > ultimo):
                            recuos += 1
                            if recuos > 25:
                                raise DadosInconsistentes(f"{s}: não achei a posição do maior ID guardado; parei")
                            start = max(0, start - POR_PAGINA * 2 ** (recuos - 1))
                            pos_recuo = start + MARGEM  # se o tempo acabar aqui, a próxima vez recomeça deste ponto
                            continue
                        if not ids and antes:
                            raise DadosInconsistentes(f"{s}: o ProJuris devolveu a tabela vazia e a base tem {antes} registros; parei")
                    elif not ids or ids[0] != anterior:
                        # a página seguinte tem de começar pelo último da anterior (sobreposição de 1): se não, a tabela
                        # mudou no meio (inclusão ou exclusão abaixo) e poderia pular registro; o que já emendou é contínuo
                        break
                    for j, (r_, i) in enumerate(zip(regs, ids)):
                        if i > ultimo or i not in na_base:  # inclui o ID antigo que ainda não estava aqui (gravação tardia)
                            novos[i] = r_
                        pos_ultimo = start + j  # posição do último lido (a próxima vez começa pouco antes dele)
                    if len(regs) < POR_PAGINA:
                        alcancou = True  # fim da tabela
                        break
                    anterior, start = ids[-1], start + POR_PAGINA - 1
                depois, maior = antes, ultimo
                if novos:  # tudo emendado: contínuo desde o maior ID guardado, sem buraco (mesmo sem chegar ao fim)
                    base = upsert(s, carregar(s), list(novos.values()))
                    _gravar(s, base)
                    depois, maior = len(base), maior_id(s, base)
                    del base
                if pos_ultimo is not None or pos_recuo is not None:
                    _gravar_cursor(s, pos_ultimo if pos_ultimo is not None else pos_recuo,
                                   dt.datetime.now().isoformat(timespec="seconds"))
                resumo[s] = {"antes": antes, "recebidos": len(novos), "esperados": esperado, "depois": depois,
                             "paginas": paginas, "maior_id": maior, "completo": alcancou,
                             # base x total da tabela no ProJuris: a mais = registro apagado lá; faltando = conferir
                             "diferenca_total": (depois - esperado) if alcancou and esperado is not None else None}
            except DadosInconsistentes as e:
                # este serviço para (nada dele é gravado nesta vez); os outros seguem. Marca a vez dele no rodízio para
                # não ficar sempre em primeiro bloqueando os demais.
                resumo[s] = {"antes": None, "recebidos": 0, "esperados": None, "depois": None, "paginas": 0,
                             "maior_id": None, "completo": False, "diferenca_total": None, "erro": str(e)[:300]}
                pos = cursores.get(s, {}).get("pos")
                _gravar_cursor(s, pos if pos is not None else max(0, _linhas(s) - 1),
                               dt.datetime.now().isoformat(timespec="seconds"))
            except (FalhaApi, ApiIndisponivel) as e:
                if s not in OPCIONAIS:
                    raise  # rede, sessão ou a extração começou: para tudo
                # num opcional (o último da fila), a falha fica com ele: o que as tabelas de sempre trouxeram vale
                resumo[s] = {"antes": None, "recebidos": 0, "esperados": None, "depois": None, "paginas": 0,
                             "maior_id": None, "completo": False, "diferenca_total": None, "erro": str(e)[:300]}
                com_eventos = com_modificados = False  # rede ou extração: não chama mais o ProJuris nesta vez
                break
        if com_modificados:  # as mudanças em registros antigos (as do motor), com o tempo que sobrar
            # rede ou extração no meio delas: não chama mais o ProJuris nesta vez
            com_modificados = _modificados(cli, servicos, resumo, fim, livre, para_busca=True, com_processo=False)
            com_eventos = com_modificados and com_eventos
        if com_eventos:  # os eventos (opcional) por último: uma falha deles não segura as outras
            from . import projuris_api_eventos as ev
            try:
                if fim is not None and time.monotonic() > fim:
                    resumo[ev.S] = {"antes": None, "recebidos": 0, "esperados": None, "depois": None, "paginas": 0,
                                    "maior_id": None, "completo": False, "diferenca_total": None}
                else:
                    resumo[ev.S] = ev.buscar_novos(cli, prazo_fim=fim, livre=livre)
            except Exception as e:  # noqa: BLE001 — opcional: a falha (da API ou daqui) fica com os eventos
                resumo[ev.S] = {"antes": None, "recebidos": 0, "esperados": None, "depois": None, "paginas": 0,
                                "maior_id": None, "completo": False, "diferenca_total": None,
                                "erro": f"{type(e).__name__}: {e}"[:300]}
        for s in pelo_filtro:  # por último, com o tempo que sobrar: o que não der continua na próxima vez
            vazio = {"antes": None, "recebidos": 0, "esperados": None, "depois": None, "paginas": 0, "maior_id": None,
                     "completo": False, "diferenca_total": None}
            try:
                if not com_modificados or (fim is not None and time.monotonic() > fim
                                           and (s not in PARCIAIS or prazo_s < PRAZO_S)):
                    resumo[s] = vazio
                    continue
                # os PARCIAIS têm um tempo só deles na busca de hora em hora: com o que sobra dos processos (segundos), as
                # ~500 requisições que mudam por hora não caberiam e a base iria ficando para trás
                fim_s = fim if s not in PARCIAIS or prazo_s is None or prazo_s < PRAZO_S else \
                    max(fim, time.monotonic() + PRAZO_PARCIAIS_S)
                r = md.buscar(cli, s, prazo_fim=fim_s, livre=livre, com_amostra=False)
                resumo[s] = {**vazio, **r, "recebidos": r["mudados"], "depois": _linhas(s)}
            except Exception as e:  # noqa: BLE001 — opcional: a falha fica com ele
                resumo[s] = {**vazio, "erro": f"{type(e).__name__}: {e}"[:300]}
    finally:
        try:
            cli.sair()
        finally:
            _soltar_trava()  # sempre: a outra frente espera este arquivo sumir
    return resumo


def releitura(servicos=None, cliente=None, prazo_s=None, inteira=None):
    """Relê as tabelas inteiras (de madrugada, uma vez por dia): traz as mudanças em registros antigos (liberada, paga,
    estornada) que a busca de novidades não vê, e tira da base o que foi apagado no ProJuris.
    Lê em ordem crescente desde o início. Cada página tem de começar num ID que já foi lido (ou antes): se começar
    depois, a tabela andou para cima (apagado abaixo) e a leitura recua uma página, sem pular nada. Inclusões abaixo da
    posição (ID antigo gravado tarde) podem ficar para a releitura seguinte.
    Só com a tabela lida até o fim a base é trocada pelo que veio (inclusive sem os apagados). Sem chegar ao fim (tempo,
    falha), o que veio é juntado por chave (as mudanças valem) e nada é apagado.
    Recusa se a extração da outra frente estiver rodando; segura a trava (sessao.json) o tempo todo.
    Os de SEGUNDO_PLANO (processo) vêm por último e usam só o tempo que sobrar."""
    if servicos and set(servicos) <= PARCIAIS:
        raise ApiIndisponivel("não há releitura inteira de " + ", ".join(servicos) + ": as mudanças vêm pela busca")
    com_eventos = _eventos_no_pedido(servicos)
    pedido_padrao = not servicos
    if inteira is None:  # pedida pelo nome ou no fim de semana; nos outros dias, só as mudanças por modificação
        inteira = bool(servicos) or dt.date.today().weekday() in DIAS_RELEITURA_INTEIRA
    servicos = [s for s in (servicos or _com_base()) if s not in DECRESCENTES and s not in PARCIAIS]
    fim = time.monotonic() + prazo_s if prazo_s else None
    from django.utils import timezone as _tz
    _ini = _tz.localtime()
    # começou de madrugada: para também pela hora do dia (FIM_RELEITURA), mesmo se o notebook dormiu no meio
    _fim_hora = (_ini.replace(hour=FIM_RELEITURA.hour, minute=FIM_RELEITURA.minute, second=0, microsecond=0)
                 if INICIO_RELEITURA <= _ini.time() < FIM_RELEITURA else None)

    def passou():
        return (fim is not None and time.monotonic() > fim) or (_fim_hora is not None and _tz.localtime() >= _fim_hora)
    sem_base = [s for s in servicos if not arq_base(s).is_file()]
    if sem_base:
        raise ApiIndisponivel("sem carga inicial (importe a extração completa antes): " + ", ".join(sem_base))

    def livre():
        _nao_pausado()
        ocupado = extracao_rodando()
        if ocupado:
            raise ApiIndisponivel(f"não chamei o ProJuris: {ocupado}")

    def livre_no_prazo():  # nas esperas de nova tentativa (ProJuris fora do ar): o prazo também vale
        livre()
        if passou():
            raise ApiIndisponivel("acabou o prazo da releitura (continua na próxima)")
    livre()
    cli = cliente or Cliente()
    _pegar_trava(QUEM_RELEITURA)
    resumo = {}
    try:
        cli.antes_de_repetir = livre_no_prazo
        livre()
        cli.entrar()
        feitas = _releituras()
        # primeiro as que o motor usa (PRIORIDADE), depois as outras, por fim as de segundo plano; em cada grupo, a
        # relida há mais tempo antes
        grupo = lambda x: 0 if x in PRIORIDADE else (2 if x in SEGUNDO_PLANO else 1)  # noqa: E731
        servicos = sorted(servicos, key=lambda x: (grupo(x), feitas.get(x, {}).get("quando", "")))
        tamanho = {}
        for x in list(servicos):
            try:
                tamanho[x] = max(1, _linhas(x))
            except Exception as e:  # noqa: BLE001 — base ilegível da de segundo plano: as outras seguem
                if x not in SEGUNDO_PLANO:
                    raise
                resumo[x] = {"lidos": 0, "completo": False, "erro": f"base ilegível: {type(e).__name__}: {e}"[:300]}
                servicos.remove(x)

        def eventos():
            # a janela dos eventos (opcional), por último, com prazo próprio curto (uns 10 dias, ~25 min): uma falha
            # dela fica com ela (não muda o resultado das outras nem a conferência da madrugada)
            from . import projuris_api_eventos as ev
            limite = time.monotonic() + ev.PRAZO_JANELA_S
            try:
                resumo[ev.S] = ev.reler_janela(cli, prazo_fim=limite if fim is None else min(fim, limite),
                                               livre=livre_no_prazo)
            except DadosInconsistentes as e:
                resumo[ev.S] = {"lidos": 0, "completo": False, "erro": str(e)[:300]}
            except (FalhaApi, ApiIndisponivel) as e:
                resumo[ev.S] = {"lidos": 0, "completo": False, "aviso": str(e)[:300]}
            except Exception as e:  # noqa: BLE001
                resumo[ev.S] = {"lidos": 0, "completo": False, "erro": f"{type(e).__name__}: {e}"[:300]}
        # no fim de semana, sem os processos (~28 s por página): o tempo fica para a releitura inteira das do motor
        # na leitura inteira (fim de semana ou pedida), as tabelas relidas não passam antes pelas modificações: o tempo
        # é todo dela, para caber numa madrugada só (só assim os apagados saem)
        mod_ok = _modificados(cli, [] if inteira else servicos, resumo,
                              None if fim is None else min(fim, time.monotonic() + PRAZO_MODIFICADOS_S),
                              livre_no_prazo, com_processo=False)
        if com_eventos and not inteira and mod_ok:  # rede ou extração no meio das passadas: não chama mais
            eventos()  # depois das do motor: uma falha dos eventos (opcional) não as segura
        if pedido_padrao and not inteira and mod_ok:  # processo por último: uma falha dele não leva os eventos
            _modificados(cli, [], resumo, None if fim is None else min(fim, time.monotonic() + PRAZO_MODIFICADOS_S),
                         livre_no_prazo, com_processo=True)
        # na leitura inteira automática, os processos vêm só pelas modificações (no fim): lê-los inteiros leva mais de 12 h,
        # nunca caberia numa madrugada e tomaria o tempo dos eventos. Pelo nome ("reler processo"), são lidos inteiros
        processo_no_fim = bool(inteira and pedido_padrao and "processo" in servicos and _pelo_filtro("processo"))
        if processo_no_fim:
            servicos = [x for x in servicos if x != "processo"]
        if not inteira:
            servicos = []  # dia de semana: as mudanças vieram pela ordem de modificação; a leitura inteira é no fim de semana
        for i_s, s in enumerate(servicos):
            k = chave(s)
            lidos, start, anterior, paginas, recuos, alcancou, esperado = _Lidos(), 0, None, 0, 0, False, None
            retomar = feitas.get(s, {}).get("retomar")  # a releitura anterior não chegou ao fim: continua de onde parou
            try:
                start, anterior = (int(retomar["start"]), int(retomar["anterior"])) if retomar else (0, None)
            except (TypeError, KeyError, ValueError):
                retomar, start, anterior = None, 0, None  # ponto de retomada ilegível: do início
            do_inicio = not retomar  # só uma leitura do início ao fim numa vez só pode apagar
            # o tempo que resta é dividido pelo tamanho das tabelas que faltam DO MESMO GRUPO: as que o motor usa
            # repartem o tempo todo entre elas; as outras, o que sobrar; as de segundo plano, o resto
            resto = sum(tamanho[x] for x in servicos[i_s:] if grupo(x) == grupo(s))
            fim_s = (None if fim is None or s in SEGUNDO_PLANO else
                     time.monotonic() + max(0.0, fim - time.monotonic()) * tamanho[s] / max(1, resto))
            falha = None
            try:
                while True:
                    if (fim_s is not None and time.monotonic() > fim_s) or passou():
                        break
                    livre()
                    _renovar_trava()
                    regs = cli.pagina(s, start=start)
                    paginas += 1
                    if cli.ultimo_total is not None:
                        esperado = cli.ultimo_total
                    ids = [int(r[k]) for r in regs if str(r.get(k, "")).isdigit()]
                    if len(ids) != len(regs):
                        raise DadosInconsistentes(f"{s}: registro sem ID; parei")
                    if any(b <= a for a, b in zip(ids, ids[1:])):
                        raise DadosInconsistentes(f"{s}: o ProJuris não devolveu os registros em ordem crescente de ID")
                    if anterior is not None and (not ids or ids[0] > anterior):
                        # a página não alcança o último lido: a tabela andou para cima (apagados abaixo); recua
                        recuos += 1
                        if recuos > 1000 or start == 0:
                            raise DadosInconsistentes(f"{s}: a tabela mudou demais durante a releitura; parei")
                        start = max(0, start - POR_PAGINA)
                        continue
                    for r_, i in zip(regs, ids):
                        if anterior is None or i > anterior:
                            lidos[i] = r_
                    if len(regs) < POR_PAGINA:
                        # fim da tabela só se a própria resposta confirmar: posição + registros = total informado
                        alcancou = cli.ultimo_total is not None and start + len(regs) == cli.ultimo_total
                        if not alcancou:
                            resumo.setdefault(s, {})["aviso"] = (f"página curta sem bater com o total ({start}+{len(regs)}"
                                                                 f" x {cli.ultimo_total}): juntei sem apagar")
                            start = None  # resposta suspeita: a próxima releitura recomeça do início
                        break
                    anterior, start = ids[-1], start + POR_PAGINA - 1
            except DadosInconsistentes as e:
                resumo[s] = {"lidos": len(lidos), "completo": False, "erro": str(e)[:300]}
                alcancou = False
                start = None  # a próxima releitura desta tabela recomeça do início
            except (FalhaApi, ApiIndisponivel) as e:
                falha = e  # rede, sessão ou a extração começou: junta o que leu, guarda de onde continuar e para tudo
            agora_txt = dt.datetime.now().isoformat(timespec="seconds")
            try:
                base = carregar(s)
            except Exception as e:  # noqa: BLE001
                if s not in SEGUNDO_PLANO:
                    raise
                resumo[s] = {"lidos": len(lidos), "completo": False, "erro": f"base ilegível: {type(e).__name__}: {e}"[:300]}
                continue
            antes = 0 if base is None else len(base)
            r = resumo.setdefault(s, {})
            r.update(lidos=len(lidos), paginas=paginas, esperados=esperado, antes=antes, retomada=not do_inicio)
            velhos = set() if base is None else set(base[k].astype("int64"))
            if alcancou and do_inicio and (not lidos and antes or len(velhos - set(lidos)) > max(5, antes // 100)):
                # vazia, ou mais de 1% sumiria de uma vez: não confio na leitura; junta sem apagar e avisa
                r["aviso"] = (f"a releitura apagaria {len(velhos - set(lidos))} de {antes} registros: juntei sem apagar"
                              " (conferir no ProJuris)")
                alcancou, start = False, None  # e a próxima recomeça do início
            # não chegou ao fim: a próxima releitura continua daqui (chega ao fim em alguns dias, mesmo sem tempo)
            continuar = None if alcancou or start is None or anterior is None else {"start": start, "anterior": anterior}
            if lidos:
                novos = lidos.quadro()
                if alcancou and do_inicio:
                    ids_lidos = set(lidos)
                    mudou = _mudancas(s, base, novos)
                    nova = upsert(s, None, novos)  # a tabela inteira como está agora (sem os apagados lá)
                    so_base = [c for c in (base.columns if base is not None else []) if c not in nova.columns]
                    if so_base:  # coluna que só a carga inicial tinha: fica, pela chave
                        nova = nova.merge(base[[k] + so_base].astype("string"), on=k, how="left")
                    r.update(apagados=len(velhos - ids_lidos), novos=len(ids_lidos - velhos), mudados=mudou)
                    _gravar(s, nova)
                    _gravar_cursor(s, max(0, len(lidos) - 1), agora_txt)
                    r.update(diferenca_total=(len(nova) - esperado) if esperado is not None else None)
                else:
                    r.update(mudados=_mudancas(s, base, novos))
                    nova = upsert(s, base, novos)  # parcial ou continuação: as mudanças valem, nada é apagado
                    so_base = [c for c in (base.columns if base is not None else []) if c not in novos.columns]
                    if so_base:  # coluna que só a carga inicial tinha: o valor dela fica, pela chave
                        nova = nova.drop(columns=so_base).merge(base[[k] + so_base].astype("string"), on=k, how="left")
                    _gravar(s, nova)
                r.update(depois=len(nova))
            r.update(completo=bool(alcancou and do_inicio), fim_da_tabela=bool(alcancou), continua_amanha=bool(continuar))
            # sem nenhuma página lida (acabou o tempo antes, ou falha logo na 1ª) a vez dela não passa: o "quando" fica
            if paginas:
                _gravar_releitura(s, agora_txt, continuar)
            elif continuar != retomar:
                _gravar_releitura(s, feitas.get(s, {}).get("quando", ""), continuar)
            if r.get("fim_da_tabela") and not r.get("completo") and r.get("retomada"):
                r["aviso"] = r.get("aviso") or ("tabela grande: lida em mais de uma madrugada; o que foi apagado lá "
                                                "só sai daqui numa leitura inteira")
            if falha is not None and s in SEGUNDO_PLANO and pedido_padrao:
                r["aviso"] = str(falha)[:300]  # a última da fila e lenta no fim da tabela: não leva os eventos junto
            elif falha is not None:
                falha.resumo = resumo
                raise falha
        if com_eventos and inteira and (fim is None or time.monotonic() < fim):
            eventos()  # no fim de semana, a janela dos eventos fica para depois da leitura inteira (o tempo que sobrar)
        if processo_no_fim and (fim is None or time.monotonic() < fim):
            _modificados(cli, [], resumo, None if fim is None else min(fim, time.monotonic() + PRAZO_MODIFICADOS_S),
                         livre_no_prazo, com_processo=True)
    except Exception as e:
        if not getattr(e, "resumo", None):
            e.resumo = resumo  # o que já foi relido e gravado antes do erro vale: vai no registro
        raise
    finally:
        try:
            cli.sair()
        finally:
            _soltar_trava()
    return resumo


def _pelo_filtro(s):
    from . import projuris_api_modificados as md
    return md.pelo_filtro(s)


def arq_releituras():
    return pasta() / "releituras.json"


def _releituras():
    try:
        d = json.loads(arq_releituras().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {k: v for k, v in d.items() if isinstance(v, dict)} if isinstance(d, dict) else {}


def _gravar_releitura(servico, quando, retomar=None):
    d = _releituras()
    d[servico] = {"quando": quando, "retomar": retomar}
    pasta().mkdir(parents=True, exist_ok=True)
    tmp = arq_releituras().with_name("releituras.json.parcial")
    tmp.write_text(json.dumps(d), encoding="utf-8")
    os.replace(tmp, arq_releituras())


def _mudancas(servico, base, novos):
    """Quantos registros que já existiam vieram diferentes (alguma coluna mudou)."""
    if base is None or not len(novos):
        return 0
    k = chave(servico)
    cols = [c for c in novos.columns if c in base.columns]
    a = base[cols].astype("string").fillna("").set_index(k)
    b = novos[cols].astype("string").fillna("").set_index(k)
    comum = a.index.intersection(b.index)
    if not len(comum):
        return 0
    a, b = a.loc[comum].sort_index(), b.loc[comum].sort_index()
    a = a[~a.index.duplicated()]
    b = b[~b.index.duplicated()]
    return int((a != b).any(axis=1).sum())


def conferir_com_prontas(prontas):
    """Contagens da base da API x bases prontas do ProJuris (as que o motor usa). Só contagens: a conferência número a
    número (valores por processo) vem antes de o motor passar a usar a API."""
    import duckdb
    out = {}
    for s, tabela in PRONTAS.items():
        base = None if not arq_base(s).is_file() else range(_linhas(s))  # só a contagem
        arqs = sorted(Path(prontas, "projuris", tabela).glob("????-??-??.parquet"))
        n_pr = None
        if arqs:
            c = duckdb.connect()
            try:
                n_pr = c.execute("SELECT count(*) FROM read_parquet(?)", [str(arqs[-1])]).fetchone()[0]
            finally:
                c.close()
        n_api = None if base is None else len(base)
        out[s] = {"api": n_api, "prontas": n_pr, "prontas_data": arqs[-1].stem if arqs else None,
                  "diferenca": None if n_api is None or n_pr is None else n_api - n_pr}
    return out


# ---- no Atualizar e no agendador -----------------------------------------------------------------------------------------

NOME_FONTE = "ProJuris (API)"
INTERVALO_MIN = 60  # fora dos pedidos, o agendador busca o incremental de hora em hora
PAGINAS_POR_VEZ = 40  # por serviço, a cada vez (o resto vem na vez seguinte): a passada do agendador não fica presa
PRAZO_S = 120  # busca de hora em hora: no máximo ~2 min (mais uma chamada em curso)
PRAZO_PARCIAIS_S = 120  # e até mais isto para cada um dos PARCIAIS (medido em 18/12/2026: ~3 s por página de 50)
PRAZO_ANTES_DA_RODADA_S = 45  # antes de uma rodada: curto; o que faltar vem na busca de hora em hora


def pode_substituir_prontas():
    """A base da API só substitui as prontas do ProJuris no motor quando a conferência por processo bater (e com o OK
    do Átila). Até lá, o motor segue com as prontas."""
    return False, "a conferência por processo com as prontas ainda não foi feita"


def tem_carga_inicial():
    return all(arq_base(s).is_file() for s in SERVICOS if s not in OPCIONAIS)


def atualizar_antes_do_motor(cliente=None, max_paginas=PAGINAS_POR_VEZ, prazo_s=PRAZO_S):
    """Busca o incremental antes de uma rodada do motor. Nunca impede a rodada: ProJuris ocupado (a extração da outra
    frente) ou fora do ar vira aviso e o motor segue com a última base. Registra a conferência e devolve-a."""
    from .models import Conferencia
    if not tem_carga_inicial() or pausa():
        return None  # sem carga inicial (o comando projuris_api importar faz a carga) ou pausado: nada a fazer
    try:
        r = incremental(cliente=cliente, max_paginas=max_paginas, prazo_s=prazo_s, curto=True)
        recebidos = sum(v["recebidos"] for v in r.values())
        erros = {s: v["erro"] for s, v in r.items() if v.get("erro")}
        # o resultado geral é o das tabelas de sempre: o motor usa garantias e liberações por ele; os opcionais
        # (processo) valem por serviço (detalhe["servicos"]) e não seguram o resto
        principais = {s: v for s, v in r.items() if not opcional(s)}
        if any(not opcional(s) for s in erros):
            resultado = "erro"  # o que os outros serviços trouxeram já está gravado
        elif not all(v["completo"] for v in principais.values()):
            resultado = "incompleto"  # acabou o tempo: o resto vem na próxima vez
        else:
            resultado = "atualizada" if recebidos else "sem_mudanca"
        detalhe = {"recebidos": recebidos, "servicos": {s: {k: v.get(k) for k in ("recebidos", "depois", "completo",
                                                                                 "diferenca_total", "erro", "aviso")
                                                        if k != "aviso" or v.get(k)}
                                                       for s, v in r.items()}}
        if erros:
            detalhe["erro"] = "; ".join(erros.values())[:300]
        dif = {s: v["diferenca_total"] for s, v in r.items() if v.get("diferenca_total")}
        if dif:
            detalhe["diferenca_total"] = dif  # aviso na tela: a base não bate com o total do ProJuris
    except ApiIndisponivel as e:
        sem_config = "PROJURIS_" in str(e) or "https" in str(e)
        resultado, detalhe = ("sem_config" if sem_config else "ocupado"), {"motivo": str(e)[:300]}
    except Exception as e:  # FalhaApi, rede, disco: vira aviso; a rodada segue com a última base
        resultado, detalhe = "erro", {"erro": f"{type(e).__name__}: {e}"[:300]}
    return Conferencia.objects.create(fonte_nome=NOME_FONTE, resultado=resultado, detalhe=detalhe)


def buscou_ha_pouco():
    """Houve busca há pouco (qualquer resultado nos últimos 10 min, ou erro nos últimos 15): antes de uma rodada, não busca
    de novo. O motor não espera um ProJuris lento ou travado; a busca de hora em hora segue tentando."""
    from django.utils import timezone

    from .models import Conferencia
    u = Conferencia.objects.filter(fonte_nome=NOME_FONTE).order_by("-quando").first()
    if u is None:
        return False
    idade = timezone.now() - u.quando
    return idade < dt.timedelta(minutes=10) or (u.resultado == "erro" and idade < dt.timedelta(minutes=15))


NOME_RELEITURA = "ProJuris (API): releitura"
# Releitura de madrugada (hora local): começa entre 01:30 e 04:00 e termina até 04:50 (o que não der, continua na noite
# seguinte), para a rodada das 05:00 já sair com ela. A extração da outra frente não roda entre 01:30 e 05:30 (combinado).
INICIO_RELEITURA, ULTIMO_INICIO_RELEITURA, FIM_RELEITURA = dt.time(1, 30), dt.time(4, 0), dt.time(4, 50)
HORAS_RELEITURA = (1, 4)  # (só para textos antigos) horas cheias da janela de início
PRAZO_RELEITURA_S = 3 * 3600


QUEM_RELEITURA = "FarolJud (releitura completa)"


def releitura_em_curso():
    """A releitura completa está segurando o ProJuris agora (sessao.json de um processo vivo)?"""
    try:
        d = json.loads(arq_sessao().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(d, dict) and d.get("quem") == QUEM_RELEITURA and _trava_viva(d)


def prazo_releitura(agora=None):
    """Segundos que a releitura pode usar: até FIM_RELEITURA de hoje (se ainda não passou), no máximo PRAZO_RELEITURA_S."""
    from django.utils import timezone
    agora = timezone.localtime(agora or timezone.now())
    fim = agora.replace(hour=FIM_RELEITURA.hour, minute=FIM_RELEITURA.minute, second=0, microsecond=0)
    if agora.time() < INICIO_RELEITURA or agora >= fim:
        return PRAZO_RELEITURA_S  # fora da madrugada (comando à mão): o prazo de sempre
    return max(60, min(PRAZO_RELEITURA_S, int((fim - agora).total_seconds())))


def releitura_pendente(agora=None):
    """De madrugada, com a releitura do dia ainda não começada: None (nada a fazer), "" (pode começar) ou o motivo de
    não poder agora (a extração da outra frente ou outra consulta usando o ProJuris). O motivo vai para a tela."""
    from django.utils import timezone

    from .models import Conferencia
    if not tem_carga_inicial() or pausa():  # pausado: nem tenta (nem registra adiamento)
        return None
    agora = agora or timezone.now()
    if not (INICIO_RELEITURA <= timezone.localtime(agora).time() < ULTIMO_INICIO_RELEITURA):
        return None
    ultima = Conferencia.objects.filter(fonte_nome=NOME_RELEITURA).exclude(resultado="adiada").order_by("-quando").first()
    if ultima is not None and ultima.quando > agora - dt.timedelta(hours=20):
        return None
    rodando = extracao_rodando()
    if rodando is not None:
        return f"a extração do ProJuris (outra frente) estava rodando ({rodando})"[:300]
    try:
        d = json.loads(arq_sessao().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        d = None
    if d and _trava_viva(d):
        return "outra consulta estava usando o ProJuris"
    return ""


def releitura_devida(agora=None):
    """A releitura completa do dia ainda não começou e é madrugada (e o ProJuris está livre)."""
    return releitura_pendente(agora) == ""


def registrar_releitura_adiada(motivo, agora=None):
    """Guarda (uma linha por madrugada) que a releitura não pôde começar e por quê: a tela Atualizar avisa."""
    from django.utils import timezone

    from .models import Conferencia
    agora = agora or timezone.now()
    c = Conferencia.objects.filter(fonte_nome=NOME_RELEITURA, resultado="adiada",
                                   quando__gt=agora - dt.timedelta(hours=20)).order_by("-quando").first()
    if c is None:
        return Conferencia.objects.create(fonte_nome=NOME_RELEITURA, resultado="adiada",
                                          detalhe={"motivo": motivo, "tentativas": 1,
                                                   "ultima_tentativa": timezone.localtime(agora).strftime("%H:%M")})
    c.detalhe = {"motivo": motivo, "tentativas": int(c.detalhe.get("tentativas", 0)) + 1,
                 "ultima_tentativa": timezone.localtime(agora).strftime("%H:%M")}
    c.save(update_fields=["detalhe"])
    return c


def iniciar_releitura():
    """Começa a releitura em outro processo (leva de minutos a horas: a passada do agendador não fica presa). Registra o
    início antes, para não começar duas no mesmo dia."""
    import subprocess
    import sys

    from .models import Conferencia
    marca = Conferencia.objects.create(fonte_nome=NOME_RELEITURA, resultado="iniciada", detalhe={})
    try:
        pasta_log = pasta() / "releituras"
        pasta_log.mkdir(parents=True, exist_ok=True)
        log = open(pasta_log / f"{dt.datetime.now():%Y-%m-%d_%H%M%S}.txt", "w", encoding="utf-8")
    except BaseException:
        marca.delete()  # não começou: a próxima passada tenta de novo
        raise
    try:
        extra = {}
        if sys.platform == "win32":
            extra["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        else:
            extra["start_new_session"] = True
        p = subprocess.Popen([sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "projuris_api", "reler"],
                             cwd=settings.BASE_DIR, env=dict(os.environ, PYTHONIOENCODING="utf-8"), stdout=log,
                             stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **extra)
    except BaseException:
        marca.delete()
        raise
    finally:
        log.close()
    return p.pid


def reler_e_registrar(cliente=None, prazo_s=None, servicos=None, inteira=None):
    """A releitura com o registro na tela (Conferencia). Ocupado/fora do ar: aviso; tenta na madrugada seguinte."""
    from .models import Conferencia
    if prazo_s is None:
        prazo_s = prazo_releitura()  # de madrugada: termina até FIM_RELEITURA, antes da rodada das 05:00
    try:
        r = releitura(servicos, cliente=cliente, prazo_s=prazo_s, inteira=inteira)
        erros = {s: v["erro"] for s, v in r.items() if v.get("erro")}
        # o resultado geral é o das tabelas financeiras (inteiras ou pelas modificações); processo e eventos valem
        # por serviço (detalhe["servicos"]) e não seguram o resto
        principal = lambda s: s not in OPCIONAIS and not s.startswith("processo")  # noqa: E731
        if servicos:  # pedidas pelo nome: o resultado é o delas
            principal = lambda s: s in servicos  # noqa: E731
        principais = [v for s, v in r.items() if principal(s)]
        resultado = ("erro" if any(principal(s) for s in erros) else
                     ("atualizada" if principais and all(v.get("completo") for v in principais) else "incompleto"))
        detalhe = {"servicos": r}
        if erros:
            detalhe["erro"] = "; ".join(erros.values())[:300]
    except ApiIndisponivel as e:
        resultado, detalhe = "ocupado", {"motivo": str(e)[:300]}
        if getattr(e, "resumo", None):
            detalhe["servicos"] = e.resumo  # o que já foi relido antes de parar continua valendo
    except Exception as e:
        resultado, detalhe = "erro", {"erro": f"{type(e).__name__}: {e}"[:300]}
        if getattr(e, "resumo", None):
            detalhe["servicos"] = e.resumo
    return Conferencia.objects.create(fonte_nome=NOME_RELEITURA, resultado=resultado, detalhe=detalhe)


def incremental_devido(agora=None):
    from django.utils import timezone

    from .models import Conferencia
    if not tem_carga_inicial() or pausa():
        return False
    ultima = Conferencia.objects.filter(fonte_nome=NOME_FONTE).order_by("-quando").first()
    agora = agora or timezone.now()
    return ultima is None or ultima.quando < agora - dt.timedelta(minutes=INTERVALO_MIN)


def situacao():
    """Para as telas: a última busca do incremental, se a base substitui as prontas e por quê."""
    from django.utils import timezone

    from .models import Conferencia
    ultima = Conferencia.objects.filter(fonte_nome=NOME_FONTE).order_by("-quando").first()
    usa, motivo = pode_substituir_prontas()
    ok = Conferencia.objects.filter(fonte_nome=NOME_FONTE, resultado__in=("atualizada", "sem_mudanca")) \
        .order_by("-quando").first()
    releitura_ = Conferencia.objects.filter(fonte_nome=NOME_RELEITURA).exclude(resultado__in=("iniciada", "adiada")) \
        .order_by("-quando").first()
    depois = {"quando__gt": releitura_.quando} if releitura_ else {}
    # não começou por estar o ProJuris ocupado (a extração da outra frente): aviso, não silêncio
    # começou e não deixou resultado: rodando agora, ou o processo parou (reinício da máquina, falha ao subir)
    iniciada = Conferencia.objects.filter(fonte_nome=NOME_RELEITURA, resultado="iniciada", **depois) \
        .order_by("-quando").first()
    if iniciada is not None:
        depois = {"quando__gt": iniciada.quando}  # já começou: o aviso de adiada anterior não vale mais
    adiada = Conferencia.objects.filter(fonte_nome=NOME_RELEITURA, resultado="adiada", **depois) \
        .order_by("-quando").first()
    parou = iniciada is not None and iniciada.quando < timezone.now() - dt.timedelta(seconds=PRAZO_RELEITURA_S + 3600)
    return {"carga_inicial": tem_carga_inicial(), "pausa": pausa(), "ultima": ultima, "ultima_ok": ok, "usa_no_motor": usa,
            "motivo": motivo, "releitura": releitura_, "releitura_adiada": adiada, "releitura_iniciada": iniciada,
            "releitura_parou": parou, "releitura_hora_fim": ULTIMO_INICIO_RELEITURA.strftime("%H:%M")}
