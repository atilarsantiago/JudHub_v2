"""Foto caso a caso do dia, feita pelo próprio FarolJud (as etapas de cada liminar: PBL, planilha e o que falta).

Até 18/12/2026 o painel lia a foto pronta do painel de auditoria (historico.csv.gz), feita à mão fora do FarolJud: ela
parava no dia em que alguém a refazia. Aqui a rodada roda a mesma rotina (cópias em motor/nucleo: e1c, e2b, e3 e e4; veja
motor/ORIGEM.md) sobre as MESMAS bases da rodada, com o ProJuris da API, e junta a foto nova às fotos antigas do histórico
para o "comparar com". O histórico original nunca é alterado: o novo fica em C:\\JudHub\\dados\\foto (historico.csv.gz), com as
fotos do original, a última foto do FarolJud de um dia anterior e a de hoje.

Antes de valer, a foto passa pelas conferências do painel de auditoria (e5): se algo não bater, a rodada segue com a última
foto boa e o motivo aparece em Atualizar bases.

A leitura da planilha (a parte lenta) fica guardada em C:\\JudHub\\dados\\foto, pelo conteúdo do arquivo e pela rotina.
"""
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

from django.conf import settings

from . import execucao as ex

NOME = "Foto caso a caso no motor"
LIMITE_SEGUNDOS = 15 * 60  # por etapa (no notebook cada uma leva menos de 1 minuto)
TEXTO_LIVRE = "Texto livre (não exibido)"
MIN_CATEGORIA = 10  # pendência da planilha: só é categoria o texto que aparece em 10 ou mais liminares
INTEIROS = ("idade", "p_prazo", "p_parado", "j_dias", "dev1809")


class NaoConfere(Exception):
    """A foto nova não passou nas conferências."""


def pasta():
    return ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "foto")


def _normal(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKD", str(s)).encode("ascii", "ignore").decode().upper()).strip()


def planilha_em_uso():
    """A cópia da planilha guardada pela fonte (a mesma que virou a base da rodada): (arquivo, sha256, dia)."""
    from .models import Fonte
    achadas = []
    for f in Fonte.objects.filter(tipo="planilha", formato="planilha", ativa=True):
        a = f.assinatura or {}
        versoes = sorted((Path(settings.PASTA_DADOS) / "fontes" / str(f.pk)).glob("*/*.xlsx"), key=lambda x: x.parent.name)
        versoes = [v for v in versoes if not v.name.startswith("~$")]
        if versoes and a.get("sha256"):
            achadas.append((a.get("data_base") or "", versoes[-1], a["sha256"]))
    if not achadas:
        raise FileNotFoundError("sem cópia da planilha da Judicialização (a fonte ainda não leu o arquivo?)")
    dia, arq, sha = max(achadas, key=lambda x: x[0])
    h = hashlib.sha256()
    with open(arq, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    if h.hexdigest() != sha:
        raise NaoConfere("a cópia da planilha não é a mesma que virou a base da rodada (troca em andamento?)")
    return arq, sha, dia


def _rodar(script, argumentos, tmp, erros):
    amb = {k: v for k, v in os.environ.items()
           if not k.upper().startswith(("JUDHUB_", "DJANGO_", "DATABASE")) and k.upper() not in ex.VARIAVEIS_DO_MOTOR
           and k.upper() != "PERMITE_BASE_POSTERIOR"}
    amb.update({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONHASHSEED": "0",
                "JUDHUB_MOTOR_TMP": str(Path(tmp) / "duckdb"), "USERPROFILE": str(Path(tmp) / "home"), "HOME": str(Path(tmp) / "home")})
    try:
        r = subprocess.run([sys.executable, "-B", str(ex.NUCLEO / script), *map(str, argumentos)], cwd=tmp, env=amb, capture_output=True,
                           text=True, encoding="utf-8", errors="replace", timeout=LIMITE_SEGUNDOS)
    except subprocess.TimeoutExpired:
        raise RuntimeError(f"{script} passou de {LIMITE_SEGUNDOS // 60} minutos e foi interrompido")
    if r.returncode != 0:  # a saída pode trazer valores das bases: vai para C:\JudHub\dados, nunca para o registro
        destino = ex.pasta_gravavel(Path(settings.PASTA_DADOS) / "motor" / "erros")
        destino.mkdir(parents=True, exist_ok=True)
        arq = destino / f"{ex.carimbo()}_{os.getpid()}_{erros}.txt"
        arq.write_text((r.stderr or "") + "\n--- saída ---\n" + (r.stdout or ""), encoding="utf-8")
        raise RuntimeError(f"{script} falhou (código {r.returncode}); detalhes em {arq}")


def _chave_da_leitura(sha):
    h = hashlib.sha256(sha.encode())
    for n in ("e3_planilha.py", "comum.py"):
        h.update((ex.NUCLEO / n).read_bytes())
    return h.hexdigest()[:20]


def _planilha_guardada(chave, w):
    de = pasta() / f"planilha_{chave}"
    if not all((de / n).is_file() for n in ("planilha.pkl", "info_planilha.json")):
        return False
    for n in ("planilha.pkl", "info_planilha.json"):
        shutil.copyfile(de / n, w / n)
    return True


def _guardar_planilha(chave, w):
    """Uma leitura só fica guardada (a da planilha em uso)."""
    raiz = pasta()
    raiz.mkdir(parents=True, exist_ok=True)
    novo = raiz / f"parcial_{os.getpid()}"
    shutil.rmtree(novo, ignore_errors=True)
    novo.mkdir()
    for n in ("planilha.pkl", "info_planilha.json"):
        shutil.copyfile(w / n, novo / n)
    for velho in [*raiz.glob("planilha_*"), *(p for p in raiz.glob("parcial_*") if p != novo)]:
        shutil.rmtree(ex.pasta_gravavel(velho), ignore_errors=True)
    os.replace(novo, raiz / f"planilha_{chave}")


def casos_do_dia(prontas, w, tmp, planilha, dia_planilha, chave=None):
    """Roda e1c, e2b, e3 e e4 (dia_planilha: a data do arquivo na pasta de origem, não a da cópia). Devolve (dia da foto, datas das bases); os casos ficam em w/casos.pkl."""
    w.mkdir(parents=True, exist_ok=True)
    args = [prontas, w]
    if not (chave and _planilha_guardada(chave, w)):
        args += ["--planilha", planilha]
    _rodar("e1c_consolidado.py", args, tmp, "foto")
    if chave and len(args) > 2:
        try:
            _guardar_planilha(chave, w)
        except OSError:  # é só para ganhar tempo na próxima rodada
            pass
    _rodar("e2b_pbl_caminhos.py", [w], tmp, "foto")
    info = {n: json.loads((w / f"info_{n}.json").read_text(encoding="utf-8")) for n in ("projuris", "pbl")}
    datas = {"ProJuris": info["projuris"]["andamentos"]["ultimo_cadastro"], "PBL": info["pbl"]["ultima_passagem"][:10],
             "Planilha": dia_planilha}
    hoje = dt.date.today().isoformat()
    futuras = [f"{k} ({v})" for k, v in datas.items() if v > hoje]
    if futuras:
        raise NaoConfere("base com data no futuro: " + ", ".join(futuras))
    dia = max(datas.values())
    _rodar("e4_casos.py", [w, dia, datas["ProJuris"], datas["PBL"]], tmp, "foto")
    return dia, datas


def _categorias(h):
    """Pendência da planilha é texto livre e pode trazer dado de saúde: só fica o que é categoria (e5b)."""
    x = h[h.l_pend != ""][["lid", "l_pend"]].drop_duplicates()
    ok = set(x.assign(n=x.l_pend.map(_normal)).groupby("n").lid.nunique().loc[lambda s: s >= MIN_CATEGORIA].index)
    h["l_pend"] = h.l_pend.map(lambda v: v if v in ("", TEXTO_LIVRE) or _normal(v) in ok else TEXTO_LIVRE)
    for c in ("l_setor", "l_pend"):  # grafias diferentes do mesmo texto viram a mais usada
        s = h[h[c] != ""][c]
        mais = s.groupby(s.map(_normal)).agg(lambda v: v.value_counts().index[0])
        h[c] = h[c].map(lambda v: mais.get(_normal(v), v) if v else v)
    return h


def _ler(arq):
    import pandas as pd
    return pd.read_csv(arq, sep=";", dtype=str, keep_default_na=False)


def arq_guardada():
    return pasta() / "historico.csv.gz"


def ultima_boa(original):
    """O histórico com a última foto boa do FarolJud, se ela for mais nova que as do original; senão, None."""
    try:
        g = _ler(arq_guardada())
        o = _ler(original)
    except Exception:  # noqa: BLE001 — sem foto guardada, ou ilegível: vale o original
        return None
    if list(g.columns) != list(o.columns) or not len(g) or g.foto.max() <= o.foto.max():
        return None
    import pandas as pd
    return pd.concat([o, g[g.foto > o.foto.max()]], ignore_index=True)


def _gravar(tudo, destino):
    destino.parent.mkdir(parents=True, exist_ok=True)
    parcial = destino.with_name(destino.name + ".parcial")
    with gzip.GzipFile(parcial, "wb", mtime=0, compresslevel=6) as g:
        g.write(tudo.to_csv(sep=";", index=False).encode("utf-8"))
    os.replace(parcial, destino)
    return destino


def _guardar_foto(arq, info):
    """Guarda a foto aprovada: é ela que vale se a próxima falhar. Sem conseguir guardar, a rodada segue."""
    try:
        pasta().mkdir(parents=True, exist_ok=True)
        parcial = arq_guardada().with_name("historico.csv.gz.parcial")
        shutil.copyfile(arq, parcial)
        os.replace(parcial, arq_guardada())
        (pasta() / "foto.json").write_text(json.dumps({"data": info["data"], "bases": info["bases"]}), encoding="utf-8")
    except OSError as e:
        info["nao_guardada"] = type(e).__name__


def descartar():
    """Ao desligar a chave: a foto guardada deixa de ser a referência (fica de lado, uma só, para conferir)."""
    try:
        os.replace(arq_guardada(), pasta() / "descartada.csv.gz")
        (pasta() / "foto.json").unlink(missing_ok=True)
    except OSError:
        pass


def _bases_da_guardada():
    try:
        return json.loads((pasta() / "foto.json").read_text(encoding="utf-8")).get("bases") or {}
    except (OSError, ValueError, AttributeError):
        return {}


def juntar(antes, casos, dia, ate_original=""):
    """Fotos anteriores a 'dia' (DataFrame) + a foto nova, com as conferências do e5. Das fotos feitas aqui (depois de
    'ate_original', a última do original) fica só a mais nova de um dia anterior. Levanta NaoConfere."""
    import pandas as pd
    novo = casos.copy()
    novo.insert(0, "foto", dia)
    novo = novo.astype(str).replace({"nan": "", "None": "", "<NA>": "", "NaT": ""}).fillna("")
    for c in INTEIROS:
        novo[c] = novo[c].str.replace(r"\.0$", "", regex=True)
    erros = []
    if list(antes.columns) != list(novo.columns):
        raise NaoConfere("as colunas da foto são diferentes das do histórico")
    if antes.foto.max() > dia:
        raise NaoConfere(f"o histórico já tem foto de {antes.foto.max()}, mais nova que a das bases ({dia})")
    antes = antes[antes.foto != dia]
    daqui = sorted(f for f in antes.foto.unique() if ate_original and f > ate_original)
    antes = antes[~antes.foto.isin(daqui[:-1])]
    if novo.lid.duplicated().any():
        erros.append(f"{int(novo.lid.duplicated().sum())} liminares repetidas")
    if len(novo) < 1000:
        erros.append(f"só {len(novo)} casos: base incompleta?")
    resumo = {"casos": len(novo)}
    if len(antes):
        ult = antes.foto.max()
        a = antes[antes.foto == ult]
        sumiram = len(set(a.lid) - set(novo.lid))
        if len(novo) < 0.98 * len(a):
            erros.append(f"casos caíram de {len(a)} ({ult}) para {len(novo)}")
        if sumiram > 0.01 * len(a):
            erros.append(f"{sumiram} casos de {ult} sumiram")
        if (novo.p_id != "").mean() < (a.p_id != "").mean() - 0.05:
            erros.append(f"casos ligados à PBL caíram de {(a.p_id != '').mean():.0%} para {(novo.p_id != '').mean():.0%}")
        com = lambda x: int((x.j_desf != "Nenhum registro").sum())  # noqa: E731
        if com(novo) < 0.98 * com(a):
            erros.append(f"casos com desfecho caíram de {com(a)} para {com(novo)}")
        na_plan = lambda x: float((x.l_sit != "Não está").mean())  # noqa: E731
        if na_plan(novo) < na_plan(a) - 0.05:
            erros.append(f"casos na planilha caíram de {na_plan(a):.0%} para {na_plan(novo):.0%}")
        resumo.update(anterior=ult, casos_antes=len(a), sairam=sumiram, entraram=len(set(novo.lid) - set(a.lid)))
    if erros:
        raise NaoConfere("; ".join(erros))
    resumo["etapas"] = {k: int(v) for k, v in novo.etapa.value_counts().items()}
    tudo = pd.concat([antes, novo], ignore_index=True).sort_values(["foto", "lid"], kind="stable")
    return _categorias(tudo), resumo


def preparar_para_rodada(prontas, historico, tmp):
    """Histórico para a rodada, com a foto de hoje. Com a chave desligada, o histórico como está.
    Se a de hoje falhar, vale a última foto boa. Devolve (arquivo, info) e registra o resultado."""
    import pandas as pd
    from . import projuris_api_motor as pm
    if not pm.ligado("foto"):
        return Path(historico), {"usada": False, "motivo": "desligada"}
    w = Path(tmp) / "foto"
    destino = w / "saida" / "historico.csv.gz"
    try:
        arq, sha, dia_planilha = planilha_em_uso()
        dia, datas = casos_do_dia(prontas, w, tmp, arq, dia_planilha, chave=_chave_da_leitura(sha))
        guardada = ultima_boa(historico)  # só agora: as etapas acima precisam da memória
        velha = _bases_da_guardada().get("ProJuris", "") if guardada is not None else ""
        if datas["ProJuris"] < velha:
            raise NaoConfere(f"o ProJuris das bases ({datas['ProJuris']}) é mais antigo que o da última foto ({velha})")
        original = _ler(historico)
        tudo, resumo = juntar(original if guardada is None else guardada, pd.read_pickle(w / "casos.pkl"), dia, original.foto.max())
        _gravar(tudo, destino)
        info = {"usada": True, "data": dia, "bases": datas, **resumo}
        _guardar_foto(destino, info)
    except Exception as e:
        info = {"usada": False, "motivo": (str(e) if isinstance(e, (NaoConfere, RuntimeError, FileNotFoundError))
                                           else type(e).__name__)[:500]}
        try:
            guardada = ultima_boa(historico)
            if guardada is None:
                destino, info["data"] = Path(historico), _ler(historico).foto.max()
            else:
                _gravar(guardada, destino)
                info["data"] = guardada.foto.max()
        except Exception:  # noqa: BLE001 — sem disco, por exemplo: o original vale
            destino = Path(historico)
    finally:
        for n in ("andam", "req", "garant", "natureza", "pbl_tabelas", "pbl_L", "planilha", "casos"):
            try:
                (w / f"{n}.pkl").unlink(missing_ok=True)  # libera disco já: a rodada ainda vai gravar bastante
            except OSError:  # preso por outro programa: sai com a pasta temporária
                pass
    try:  # sem o registro (banco ocupado) a rodada segue; o resultado vai no detalhe da rodada
        from .models import Conferencia
        Conferencia.objects.create(fonte_nome=NOME, resultado="atualizada" if info["usada"] else "erro", detalhe=info)
    except Exception:
        pass
    return destino, info
