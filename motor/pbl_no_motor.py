"""PBL na rodada do motor: a extração completa mais os relatórios diários (regra da consolidação, cópia exata).

A PBL não tem API. A extração completa chega de tempos em tempos; no meio, os relatórios diários de novas liminares e
novos bloqueios chegam por e-mail (zips) na caixa de entrada da fonte "PBL – relatórios diários"
(C:\\JudHub\\dados\\pbl_diarios). A cada rodada, numa cópia das bases da rodada (links; nada muda na área das fontes), o
FarolJud roda a cópia exata de pbl_diarios.py da consolidação (motor/nucleo/pbl_diarios.py), que grava
pbl/{liminares,bloqueios,processos}/DATA.parquet = extração completa + só os IDs acima do maior ID dela (o relatório mais
novo vale, pela data gravada na planilha), sem dados pessoais, e registra DATA em pbl/diarios.json. O motor
(gerencial_dados.py, também da consolidação) lê esse registro: DATA soma os registros novos nos totais, mas não é foto
completa (fica fora do estoque por área e das fotos de prazo).
DATA = dia do relatório mais novo da caixa de entrada (dia em que chegou). Sem relatório mais novo que a extração
completa, nada é somado. Se algo falhar, a rodada segue com as bases como estão e o motivo vai para o detalhe da rodada.
"""
import datetime as dt
import json
import shutil
import sys
from pathlib import Path

from django.conf import settings

from . import execucao as ex
from . import ia_tabelas
from .projuris_api_motor import _ligar_arvore

SCRIPT = Path(settings.BASE_DIR) / "motor" / "nucleo" / "pbl_diarios.py"
TABELAS = ("liminares", "bloqueios", "processos")


def caixa_de_entrada():
    """Pasta da fonte "PBL – relatórios diários" (ativa), ou None."""
    from .models import Fonte
    f = Fonte.objects.filter(formato=Fonte.Formato.DIARIOS, tipo=Fonte.Tipo.PBL, ativa=True).order_by("nome").first()
    return Path(f.caminho) if f is not None and f.caminho else None


QUIETO_S = 120  # arquivo mexido há menos que isto pode estar sendo gravado (download, OneDrive): fica para a próxima rodada


def _e_relatorio(nome):
    n = Path(nome).name.lower()
    return n.endswith(".xlsm") and not n.startswith("~") and ("novas liminares" in n or "novos bloqueios" in n)


def _xlsm_ok(dados):
    """A planilha abre e tem o que o script lê: aba "Base Completa" e a data gravada (docProps/core.xml)."""
    import io
    import zipfile
    try:
        with zipfile.ZipFile(io.BytesIO(dados)) as x:
            x.read("docProps/core.xml")
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(dados), read_only=True)
        try:
            ws = wb["Base Completa"]
            next(ws.iter_rows(values_only=True, max_row=1))
        finally:
            wb.close()
        return True
    except Exception:
        return False


def relatorios(caixa, agora=None, desde=None):
    """Relatórios bons da caixa de entrada: [(arquivo, [planilhas de relatório que abrem])], e quantos foram deixados de fora.
    Vale zip com "novas liminares"/"novos bloqueios" .xlsm dentro e esse .xlsm solto. Planilha que não abre (estragada,
    ainda sendo gravada, arquivo de trava "~$", maior que o limite da tela) fica de fora sem derrubar as outras.
    desde (AAAA-MM-DD): arquivo de antes desse dia nem é aberto (é anterior à extração completa: nada dele seria somado)."""
    from .pbl_diarios import MAX_BYTES
    import time
    import zipfile
    agora = time.time() if agora is None else agora
    out, fora = [], 0
    for a in sorted(Path(caixa).iterdir()):
        if not a.is_file() or a.name.startswith("~"):
            continue
        e_zip = a.suffix.lower() == ".zip"
        if not e_zip and not _e_relatorio(a.name):
            continue
        if desde and dt.date.fromtimestamp(a.stat().st_mtime).isoformat() < desde:
            continue
        if abs(agora - a.stat().st_mtime) < QUIETO_S or a.stat().st_size > MAX_BYTES:  # data bem no futuro não segura; uns segundos à frente (o relógio do disco) ainda é "acabou de chegar"
            fora += 1
            continue
        try:
            if e_zip:
                with zipfile.ZipFile(a) as z:
                    nomes = [n for n in z.namelist() if _e_relatorio(n)]
                    bons = [n for n in nomes if _xlsm_ok(z.read(n))]
            else:
                nomes = [a.name]
                bons = nomes if _xlsm_ok(a.read_bytes()) else []
        except Exception:  # zip estragado, com senha, compressão desconhecida...: só ele fica de fora
            fora += 1
            continue
        fora += len(nomes) - len(bons)
        if bons:
            out.append((a, bons))
    return out, fora


def _entrada(rel, pasta):
    """Pasta só com os relatórios bons, como o script da consolidação lê (zips): cada zip refeito só com as planilhas que
    abrem (mesmo nome e data interna), e cada .xlsm solto num zip próprio."""
    import os
    import zipfile
    pasta.mkdir(parents=True, exist_ok=True)
    for i, (a, bons) in enumerate(rel):
        z = pasta / (f"{i:03d}_{a.name}" if a.suffix.lower() == ".zip" else f"{i:03d}_solto_{a.stem}.zip")
        with zipfile.ZipFile(z, "w", zipfile.ZIP_DEFLATED) as zz:
            if a.suffix.lower() == ".zip":
                with zipfile.ZipFile(a) as orig:
                    for n in bons:
                        zz.writestr(orig.getinfo(n), orig.read(n))
            else:
                zz.write(a, a.name)
        os.utime(z, (a.stat().st_atime, a.stat().st_mtime))
    return pasta


def _registro(pr_pbl):
    """Datas já montadas com relatórios diários (pbl/diarios.json). Arquivo que existe e não se lê: erro (a etapa não
    soma nada), nunca "nenhuma data montada", que faria uma data montada passar por extração completa."""
    a = Path(pr_pbl) / "diarios.json"
    if not a.is_file():
        return {}
    bruto = a.read_bytes()
    for cod in ("utf-8", "cp1252"):
        try:
            d = json.loads(bruto.decode(cod))
            break
        except ValueError:
            continue
    else:
        raise ValueError("pbl/diarios.json das bases não se lê")
    if not isinstance(d, dict):
        raise ValueError("pbl/diarios.json das bases não é um registro de datas")
    return d


def preparar_para_rodada(prontas, tmp, caixa=None):
    """Bases para a rodada com os relatórios diários somados. Devolve (pasta, info)."""
    info = {"usada": False}
    destino = Path(tmp) / "prontas_pbl"
    try:
        caixa = Path(caixa) if caixa else caixa_de_entrada()
        if caixa is None or not caixa.is_dir():
            info["motivo"] = "sem a caixa de entrada dos relatórios diários (fonte desligada?)"
            return prontas, info
        reg = _registro(Path(prontas) / "pbl")
        completas = [a.stem for a in (Path(prontas) / "pbl" / "liminares").glob("????-??-??.parquet") if a.stem not in reg]
        if not completas:
            info["motivo"] = "a extração completa da PBL não está nas bases"
            return prontas, info
        rel, fora = relatorios(caixa, desde=max(completas))
        if fora:
            info["relatorios_fora"] = fora  # estragados ou ainda sendo gravados: ficam para a próxima rodada
        if not rel:
            info["motivo"] = "nenhum relatório diário na caixa de entrada desde a extração completa"
            return prontas, info
        data = max(dt.date.fromtimestamp(a.stat().st_mtime) for a, _ in rel).isoformat()
        if data <= max(completas):
            info["motivo"] = f"a extração completa ({max(completas)}) é do dia do relatório diário mais novo ou mais nova"
            return prontas, info
        _ligar_arvore(prontas, destino)
        if reg:  # regravado só com ASCII a partir do registro já lido (o original pode estar em cp1252); nunca link
            dj0 = destino / "pbl" / "diarios.json"
            if dj0.exists():
                dj0.unlink()
            dj0.write_text(json.dumps(reg, ensure_ascii=True, indent=1), encoding="ascii")
        for t in TABELAS:
            alvo = destino / "pbl" / t / f"{data}.parquet"
            if alvo.exists():
                alvo.unlink()  # é um link para a área: o script nunca grava por cima do arquivo de lá
        cod = Path(tmp) / "pbl_diarios_codigo"
        cod.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(SCRIPT, cod / "pbl_diarios.py")
        entrada = _entrada(rel, Path(tmp) / "pbl_diarios_entrada")
        saida = _rodar([sys.executable, "-B", str(cod / "pbl_diarios.py"), str(entrada), data], cod, tmp, destino)
        dj = destino / "pbl" / "diarios.json"
        if dj.is_file():  # o motor lê este arquivo sem escolher codificação: regravado só com ASCII (nomes com acento viram \u)
            dj.write_text(json.dumps(json.loads(dj.read_text(encoding="utf-8")), ensure_ascii=True, indent=1), encoding="ascii")
        linha = [x for x in saida.splitlines() if x.startswith("{")]
        r = json.loads(linha[-1]) if linha else {}
        info.update(usada=True, relatorios_fora=fora, data=data, **{k: v for k, v in r.items() if k != "zips"}, relatorios=len(r.get("zips", [])))
        return destino, info
    except Exception as e:
        shutil.rmtree(destino, ignore_errors=True)
        return prontas, {"usada": False, "motivo": f"{type(e).__name__}: {e}"[:500]}


def _rodar(comando, cwd, tmp, prontas):
    import os
    import subprocess
    amb = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE")) and k.upper() not in ex.VARIAVEIS_DO_MOTOR}
    amb.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
                "JUDHUB_MOTOR_PRONTAS": str(prontas)})
    try:
        r = subprocess.run(comando, cwd=cwd, env=amb, capture_output=True, text=True, encoding="utf-8", errors="replace",
                           timeout=ia_tabelas.LIMITE_SEGUNDOS)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"pbl_diarios.py passou de {ia_tabelas.LIMITE_SEGUNDOS // 60} minutos e foi interrompido")
    if r.returncode != 0:
        # a saída pode trazer valores dos relatórios: vai para um arquivo em C:\JudHub\dados, nunca para o registro
        pasta_err = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "motor" / "erros")
        pasta_err.mkdir(parents=True, exist_ok=True)
        arq = pasta_err / f"{ex.carimbo()}_{os.getpid()}_pbl_diarios.txt"
        arq.write_text((r.stderr or "") + "\n--- saída ---\n" + (r.stdout or ""), encoding="utf-8")
        raise RuntimeError(f"pbl_diarios.py falhou (código {r.returncode}); detalhes em {arq}")
    return r.stdout
