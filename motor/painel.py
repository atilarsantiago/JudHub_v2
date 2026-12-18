"""Monta o Painel gerencial (HTML único) a partir de uma rodada do motor, do mesmo jeito que o gerencial.py original.

- O gerador de Excel (static/motor/gerencial_xlsx.js) é cópia byte a byte do original; o modelo
  (templates/motor/gerencial_template.html) também, salvo um texto de exemplo (md5 e motivo em motor/ORIGEM.md). O modelo NÃO passa pelo motor de templates do Django: é lido como
  texto e recebe os dados por troca de marcadores, como no original.
- Versão interna: dados.json da rodada, com o gerador de Excel e os blocos internos (casos, busca, exportação).
- Versão externa: como no original, em dois passos. (1) dados_externo.json (o motor tira número de processo, pasta e textos
  livres) no modelo sem os blocos <!--INT--> e /*INT*/ e sem o gerador de Excel: é a base interativa, que AINDA TEM uma linha
  por caso e por isso nunca é servida; fica como externo_interativo.html na pasta da rodada. (2) externo_estatico.py (cópia
  exata do original) abre essa base num navegador sem tela (Playwright + Chromium) e grava só o que está desenhado com os
  filtros padrão: totais, barras e gráficos, sem dados por caso e sem scripts. É essa versão SÓ COM TOTAIS (aprovada pelo
  Atila em 12/12/2026) que o perfil Gestão vê e baixa.
- O gzip dos dados sai com a hora zerada no cabeçalho (o original usa a hora atual): os dados embutidos são os mesmos, e o
  arquivo fica igual de uma montagem para outra.
- O filtro "Decisão de (mês)" abre no 1º mês do ano corrente (DE_JUDHUB, abaixo), com um aviso do período no topo da página.
"""
import base64
import datetime as dt
import gzip
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from django.conf import settings

from . import painel_farol

AQUI = Path(__file__).resolve().parent
MODELO = AQUI / "templates" / "motor" / "gerencial_template.html"
XLSX = AQUI / "static" / "motor" / "gerencial_xlsx.js"
ESTATICO = AQUI / "externo_estatico.py"
ARQ_INTERNO, ARQ_EXTERNO = "painel_interno.html", "painel_externo.html"
ARQ_EXTERNO_INTERATIVO = "externo_interativo.html"  # tem linhas por caso: nunca é servido
MARCA = "montagem.json"  # versão da montagem: rodadas montadas antes da versão só com totais não são servidas
VERSAO_MONTAGEM = 2
# o painel não cita pasta local nem rotina (regra do original, pedido de 13/12/2026)
PROIBIDOS = ["00_DADOS", "brutas", "atualizar.py", "gerencial.py", "Downloads", "C:\\", "Users", "OneDrive", "disco C"]


SECAO_CONSULTA = re.compile(r'<!--INT--><section id="s9">.*?</section><!--/INT-->', re.S)
LINK_CONSULTA = '<a href="#s9">Consultar processos</a>'
# Filtro "Decisão de (mês)": o modelo abre em "Desde jan/22" (de:-1); no JudHub abre no 1º mês do ano corrente, calculado no
# navegador pela data do dia (em jan/2027 vira jan/2027 sozinho). A pessoa muda no filtro se quiser; "Limpar tudo" e o ✕ do
# período voltam para "Desde jan/22", como no modelo. Vale para a interna, para a base da externa (que é desenhada com os
# filtros padrão) e para o arquivo baixado. A cópia do modelo não muda: a troca é feita aqui, na montagem.
DE_MODELO = "const F = {foto:'', comp:'', de:-1, ate:-1"
DE_JUDHUB = ("const F = {foto:'', comp:'', de:((new Date().getFullYear() - Y0) * 12 > 0 ? (new Date().getFullYear() - Y0) * 12 : -1),"
             " ate:-1")
# ... sem passar do ano da decisão mais recente dos dados (nos primeiros dias de janeiro, antes de chegar decisão do ano novo,
# abre em janeiro do ano anterior; o mês pedido não existiria na lista do filtro)
MAXM_MODELO = "MAXM = mOf(D.meta.ultima_decisao);"
MAXM_JUDHUB = MAXM_MODELO + " if (MAXM >= 0 && F.de > MAXM - MAXM % 12) F.de = MAXM - MAXM % 12;"
# Aviso do período padrão logo abaixo do cabeçalho: os títulos do modelo dizem "desde 2022" e passam a mostrar só o período do
# filtro. Fica fora da barra de filtros, então aparece também na versão só com totais da Gestão (a barra é tirada dela).
FOOT_MODELO = "$('f8').innerHTML = FOOT();"
FOOT_JUDHUB = ("if (F.de >= 0){ const pd = document.createElement('div'); pd.className = 'how'; pd.id = 'periodo_padrao';"
               " const pq = F.de === (new Date().getFullYear() - Y0) * 12 ? 'janeiro do ano corrente'"
               " : 'janeiro do ano da decisão mais recente nos dados';"
               " const pv = ' Os quadros que seguem o filtro (seções 1, 3 e 4) mostram só esse período, mesmo quando o título ou a'"
               " + ' explicação diz \"desde 2022\" ou \"desde jan/22\".';"
               " pd.style.margin = '10px 28px'; pd.innerHTML = EXT ? '<b>Período destes números: liminares decididas a partir de '"
               " + mlab(F.de) + '</b> (padrão do painel: ' + pq + '; esta versão só com totais não muda de período).' + pv"
               " : '<b>O painel abre nas liminares decididas a partir de ' + mlab(F.de) + '</b> (filtro \"Decisão de (mês)\": ' + pq"
               " + ').' + pv + ' Para ver desde 2022, escolha \"Desde jan/22\" no filtro.';"
               " const h = document.querySelector('header'); h.parentNode.insertBefore(pd, h.nextSibling); } " + FOOT_MODELO)
# Cabeçalho: o modelo traz a data em que foi escrito; aqui entra o dia da rodada, nas duas versões.
VERSAO_MODELO = "Átila Rodrigues Santiago · versão de 15/12/2026</span>"
VERSAO_JUDHUB = "Átila Rodrigues Santiago · versão de {:%d/%m/%Y}</span>"
IA_SEM_PROCESSOS = {"__IA_A__": "", "__IA_B__": "", "__IA_NA__": "0", "__IA_NB__": "0", "__IA_BASES__": ""}


class PainelInvalido(Exception):
    pass


def montar_html(dados_json: bytes, externo: bool, ia=None, data=None) -> str:
    """Mesma montagem do gerencial.py original (dados gzip + base64 em __DADOS__, Excel em __XLSX__).
    ia: marcadores das tabelas por processo para IA (ia_tabelas.gerar), só na versão interna, como o original com
    --processos; sem eles (ou na externa), os marcadores ficam vazios e a seção "Consultar processos" sai.
    data: dia da rodada, para a "versão de" do cabeçalho (sem ela, hoje)."""
    tpl = MODELO.read_text(encoding="utf-8")
    xl = XLSX.read_text(encoding="utf-8")
    b = base64.b64encode(gzip.compress(dados_json, 9, mtime=0)).decode()
    if "__DADOS__" not in tpl or "__XLSX__" not in tpl:
        raise PainelInvalido("modelo do painel sem os marcadores __DADOS__ e __XLSX__")
    if externo:
        tpl = re.sub(r"<!--INT-->.*?<!--/INT-->", "", tpl, flags=re.S)
        tpl = re.sub(r"/\*INT\*/.*?/\*/INT\*/", "", tpl, flags=re.S)
        if "painel de auditoria" in tpl:
            raise PainelInvalido("versão externa ainda cita o painel de auditoria")
    for proib in PROIBIDOS:
        if proib in tpl:
            raise PainelInvalido("o modelo do painel cita: " + proib)
    for trecho in (DE_MODELO, MAXM_MODELO, FOOT_MODELO):  # filtro "Decisão de" no ano corrente (ver DE_JUDHUB)
        if tpl.count(trecho) != 1:
            raise PainelInvalido("modelo do painel sem o trecho esperado para o filtro 'Decisão de': " + trecho[:30])
    tpl = tpl.replace(DE_MODELO, DE_JUDHUB).replace(MAXM_MODELO, MAXM_JUDHUB).replace(FOOT_MODELO, FOOT_JUDHUB)
    if tpl.count(VERSAO_MODELO) != 1 or tpl.count("versão de ") != 1:
        raise PainelInvalido("modelo do painel sem a 'versão de' esperada no cabeçalho")
    tpl = tpl.replace(VERSAO_MODELO, VERSAO_JUDHUB.format(data or dt.date.today()))
    try:  # filtros Tema e Petição pelo escritório e o Jurídico separado pelo perfil da PBL (ver painel_farol.py)
        tpl = painel_farol.aplicar(tpl, externo)
    except painel_farol.TrechoAusente as e:
        raise PainelInvalido("modelo do painel sem o trecho esperado para os filtros do FarolJud: " + str(e))
    # tabelas por processo para IA: o original só as preenche com --processos (lista única de processos x bases); sem
    # ela, põe estes valores vazios (gerencial.py). Com número de processo: nunca na versão externa.
    com_ia = bool(ia) and not externo
    if com_ia and set(ia) != set(IA_SEM_PROCESSOS):
        raise PainelInvalido("marcadores das tabelas por processo incompletos")
    for marcador, valor in (ia if com_ia else IA_SEM_PROCESSOS).items():
        tpl = tpl.replace(marcador, valor)
    if not com_ia:
        # sem as tabelas, a seção "Consultar processos" não funciona: sai do painel (o script dela não faz nada sem a
        # seção). Na versão externa ela já saiu com os blocos internos.
        tpl = SECAO_CONSULTA.sub("", tpl).replace(LINK_CONSULTA, "")
        if 'id="s9"' in tpl or 'href="#s9"' in tpl:
            raise PainelInvalido("a seção 'Consultar processos' continua no painel")
    return (tpl.replace("__XLSX__", xl if not externo else "async function xlsxBook(){}").replace("__DADOS__", b)
            .replace("<!--INT-->", "").replace("<!--/INT-->", "").replace("/*INT*/", "").replace("/*/INT*/", ""))


def gravar_paineis(pasta: Path, tmp: Path, ia=None) -> None:
    """Grava painel_interno.html (com as tabelas por processo para IA, se houver) e painel_externo.html (só com totais)."""
    data = data_da_rodada(pasta)
    interno = montar_html((pasta / "dados.json").read_bytes(), externo=False, ia=ia, data=data)
    _gravar(pasta / ARQ_INTERNO, interno)
    interativo = pasta / ARQ_EXTERNO_INTERATIVO
    _gravar(interativo, montar_html((pasta / "dados_externo.json").read_bytes(), externo=True, data=data))
    gerar_estatico(interativo, pasta / ARQ_EXTERNO, tmp)
    (pasta / MARCA).write_text(json.dumps({"versao_montagem": VERSAO_MONTAGEM}), encoding="utf-8")


def data_da_rodada(pasta: Path) -> dt.date:
    """O dia em que a rodada começou, pelo nome da pasta (AAAA-MM-DD_HHMMSS_n)."""
    try:
        return dt.datetime.strptime(pasta.name[:17], "%Y-%m-%d_%H%M%S").date()
    except ValueError:
        raise PainelInvalido("pasta da rodada sem a data no nome: " + pasta.name) from None


def _gravar(arq: Path, texto: str) -> None:
    parcial = arq.with_name(arq.name + ".parcial")
    parcial.write_text(texto, encoding="utf-8", newline="\n")  # fim de linha como no original (Linux)
    os.replace(parcial, arq)


def gerar_estatico(interativo: Path, saida: Path, tmp: Path) -> None:
    """Roda o externo_estatico.py original (sem mudar nada nele) sobre a base interativa externa."""
    parcial = saida.with_name(saida.name + ".parcial")
    # o original abre 'file://' + ENTRADA: no Windows a entrada vai como /C:/... para formar file:///C:/...
    entrada = "/" + interativo.resolve().as_posix().lstrip("/")
    amb = {k: v for k, v in os.environ.items() if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE"))}
    # temporários do navegador (perfil do Chromium) dentro de C:\JudHub\dados\tmp
    amb.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "TEMP": str(tmp), "TMP": str(tmp), "TMPDIR": str(tmp)})
    r = subprocess.run([sys.executable, "-B", str(ESTATICO), entrada, str(parcial)], cwd=tmp, env=amb, capture_output=True,
                       text=True, encoding="utf-8", errors="replace", timeout=10 * 60)
    if r.returncode != 0 or not parcial.is_file():
        raise PainelInvalido(f"a versão externa só com totais não foi gerada (código {r.returncode})")
    html = parcial.read_text(encoding="utf-8")
    problema = problema_da_externa(html)
    if problema:
        parcial.unlink()
        raise PainelInvalido(problema)
    os.replace(parcial, saida)


def problema_da_externa(html: str):
    """None se o HTML é uma versão externa só com totais desenhada por inteiro; senão, o problema (texto)."""
    if "<script" in html or 'id="dados"' in html:  # mesma trava do original: nada de scripts nem dados embutidos
        return "a versão externa tem scripts ou dados embutidos"
    # o original fotografa a página depois de 4 s: se os dados ainda não tinham sido desenhados, a data e os totais saem vazios
    if not re.search(r"Situação em \d{2}/\d{2}/\d{4}", html):
        return "a versão externa saiu sem a data da situação (página fotografada antes de carregar)"
    if len(re.findall(r"R\$ \d", html)) < 10 or 'id="s1"' not in html or 'id="s6"' not in html:
        return "a versão externa saiu sem os totais (página fotografada antes de carregar)"
    return None


def rodada_completa(pasta: Path) -> bool:
    if not all((pasta / n).is_file() for n in ("resumo.json", ARQ_INTERNO, ARQ_EXTERNO, MARCA, "consulta.duckdb")):
        return False
    try:
        json.loads((pasta / "resumo.json").read_text(encoding="utf-8"))  # resumo legível
        return json.loads((pasta / MARCA).read_text(encoding="utf-8")).get("versao_montagem") == VERSAO_MONTAGEM
    except (OSError, ValueError):
        return False


NOME_RODADA = re.compile(r"\d{4}-\d{2}-\d{2}_\d{6}_\d+")


def ultima_rodada():
    """Pasta da rodada completa mais recente em JUDHUB_PASTA_DADOS/motor (ou None). O nome começa pela data e hora."""
    raiz = Path(settings.PASTA_DADOS) / "motor"
    if not raiz.is_dir():
        return None
    pastas = sorted((p for p in raiz.iterdir() if p.is_dir() and NOME_RODADA.fullmatch(p.name)), key=lambda p: p.name, reverse=True)
    return next((p for p in pastas if rodada_completa(p)), None)


def rodada_pedida(nome):
    """A rodada que a página mostrou (para o quadro e o download serem da mesma rodada); se não vale, a última."""
    if nome and NOME_RODADA.fullmatch(nome):
        p = Path(settings.PASTA_DADOS) / "motor" / nome
        if p.is_dir() and rodada_completa(p):
            return p
    return ultima_rodada()


def resumo(pasta: Path) -> dict:
    return json.loads((pasta / "resumo.json").read_text(encoding="utf-8"))


def datas_bases(r: dict) -> list:
    """Datas das bases principais da rodada (dd/mm/aaaa), para mostrar na tela."""
    bases = r.get("resumo_do_motor", {}).get("bases", {})

    def br(d):
        return "/".join(reversed(d.split("-"))) if d else ""
    return [("ProJuris", br(bases.get("projuris/andamentos"))), ("PBL", br(bases.get("pbl/liminares"))),
            ("planilha da Judicialização", br(bases.get("planilha")))]
