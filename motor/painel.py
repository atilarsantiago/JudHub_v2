"""Monta o Painel gerencial (HTML único) a partir de uma rodada do motor, do mesmo jeito que o gerencial.py original.

- O modelo (templates/motor/gerencial_template.html) e o gerador de Excel (static/motor/gerencial_xlsx.js) são cópias
  byte a byte do original (md5 em motor/ORIGEM.md). O modelo NÃO passa pelo motor de templates do Django: é lido como
  texto e recebe os dados por troca de marcadores, como no original.
- Versão interna: dados.json da rodada, com o gerador de Excel e os blocos internos (casos, busca, exportação).
- Versão externa: dados_externo.json (o motor já tira casos identificados) e o modelo sem os blocos <!--INT--> e /*INT*/,
  sem o gerador de Excel.
"""
import base64
import gzip
import json
import re
from pathlib import Path

from django.conf import settings

AQUI = Path(__file__).resolve().parent
MODELO = AQUI / "templates" / "motor" / "gerencial_template.html"
XLSX = AQUI / "static" / "motor" / "gerencial_xlsx.js"
ARQ_INTERNO, ARQ_EXTERNO = "painel_interno.html", "painel_externo.html"
# o painel não cita pasta local nem rotina (regra do original, pedido de 13/12/2026)
PROIBIDOS = ["00_DADOS", "brutas", "atualizar.py", "gerencial.py", "Downloads", "C:\\", "Users", "OneDrive", "disco C"]


class PainelInvalido(Exception):
    pass


def montar_html(dados_json: bytes, externo: bool) -> str:
    """Mesma montagem do gerencial.py original (dados gzip + base64 em __DADOS__, Excel em __XLSX__)."""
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
    return (tpl.replace("__XLSX__", xl if not externo else "async function xlsxBook(){}").replace("__DADOS__", b)
            .replace("<!--INT-->", "").replace("<!--/INT-->", "").replace("/*INT*/", "").replace("/*/INT*/", ""))


def gravar_paineis(pasta: Path) -> None:
    """Grava painel_interno.html e painel_externo.html na pasta da rodada."""
    interno = montar_html((pasta / "dados.json").read_bytes(), externo=False)
    externo = montar_html((pasta / "dados_externo.json").read_bytes(), externo=True)
    (pasta / ARQ_INTERNO).write_text(interno, encoding="utf-8")
    (pasta / ARQ_EXTERNO).write_text(externo, encoding="utf-8")


def rodada_completa(pasta: Path) -> bool:
    return all((pasta / n).is_file() for n in ("resumo.json", ARQ_INTERNO, ARQ_EXTERNO))


def ultima_rodada():
    """Pasta da rodada completa mais recente em JUDHUB_PASTA_DADOS/motor (ou None). O nome começa pela data e hora."""
    raiz = Path(settings.PASTA_DADOS) / "motor"
    if not raiz.is_dir():
        return None
    pastas = sorted((p for p in raiz.iterdir() if p.is_dir() and p.name[:4].isdigit()), key=lambda p: p.name, reverse=True)
    return next((p for p in pastas if rodada_completa(p)), None)


def resumo(pasta: Path) -> dict:
    return json.loads((pasta / "resumo.json").read_text(encoding="utf-8"))


def datas_bases(r: dict) -> list:
    """Datas das bases principais da rodada (dd/mm/aaaa), para mostrar na tela."""
    bases = r.get("resumo_do_motor", {}).get("bases", {})

    def br(d):
        return "/".join(reversed(d.split("-"))) if d else ""
    return [("ProJuris", br(bases.get("projuris/andamentos"))), ("PBL", br(bases.get("pbl/liminares"))),
            ("planilha da Judicialização", br(bases.get("planilha")))]
