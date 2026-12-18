"""Exportação das bases (só Administrador): "Exportar só ProJuris" e "Exportar tudo", num .zip de CSV com o LEIA-ME.

- Roda em segundo plano (comando exportar_bases), uma por vez e nunca junto com uma rodada do motor (memória).
- Com dados pessoais: todas as colunas. Sem: só as colunas da lista exportar_colunas.py (revista à mão) e as que pelo
  nome são número, valor, data ou chave; dessas, só passa conteúdo com cara de número ou data. Coluna nova ou
  desconhecida fica de fora e aparece no LEIA-ME: o erro possível é faltar coluna, nunca vazar nome.
- O número do processo e a pasta ficam nas duas versões (são a chave de ligação); o LEIA-ME avisa que o número identifica
  o processo na consulta pública.
- Os pacotes ficam em PASTA_DADOS/exportacoes/farol e são apagados depois de DIAS_GUARDADOS dias.
"""
import datetime as dt
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

from django.conf import settings
from django.db import connection, transaction
from django.utils import timezone

from .exportar_colunas import COLUNAS

DIAS_GUARDADOS = 7
PARADA_MIN = 30  # sem sinal de vida por tanto tempo: o processo morreu
ESPERA_MOTOR_S = 2 * 3600
FOLGA_DISCO = 8 * 1024 ** 3

# nomes que nunca entram na versão sem dados pessoais, mesmo se parecerem número, valor ou data
PESSOAL = re.compile(r"nome|autor(?!iza)|advers|benefici|cpf|cnpj|\bdoc|documento|carteir|telefon|mail|medic|crm|oab|advog|"
                     r"respons|usuari|analista|auditor|paciente|cliente|part|reu\b|senha|agencia|conta|banco|segurado|"
                     r"salario|idade|nasc|matric|associado|nota|obs|coment|texto|hist|descri|resum|diagn|proced|"
                     r"contrato|apolice|boleto|titulo|sap|alvara|protocolo")
NUMERICA = re.compile(r"^(valor|vlr|data|dt|prazo|qtd|qtde|quantidade|total|percentual|dias|horas|ano|mes|parcela)([-_]|$)|"
                      r"^(data|valor|id)[a-z]*$|^ultima[-_]modificacao$|^id([-_][a-z]+)*$")
CHAVES = {"pasta", "pastas_projuris", "pasta_ligada", "pasta_universo", "pasta_anterior", "pasta-anterior-custom", "pasta_2", "pastaprojuris",
          "chave_processo", "processo_ligado", "numero_lido", "digitos", "numero_processo", "numeroprocessoprincipal",
          "numero-sem-mascara", "numero_atual_sem_mascara", "numeroliminar", "numerobloqueio", "numero_requisicao",
          "serial_import", "serial-import", "serial-id"}
SO_NUMERO = r"[0-9 .,:/;TZ+\-]*"
# guarda também nas colunas da lista: valor comprido ou com número de documento dentro (texto digitado no lugar da
# categoria) sai em branco
MAIOR_CATEGORIA = 120
COM_DOCUMENTO = r"\d{9,}|\d{3}\.\d{3}\.\d{3}"


class JaExportando(Exception):
    pass


def pasta_saida():
    return Path(settings.PASTA_DADOS) / "exportacoes" / "farol"


def escolher(colunas, com_pessoais, lista=None):
    """[(coluna, "tudo" | "categoria" | "numero")] que entram e [coluna] que ficam de fora. colunas: [(nome, tipo do DuckDB)]."""
    if com_pessoais:
        return [(c, "tudo") for c, _ in colunas], []
    lista = COLUNAS if lista is None else lista
    entram, fora = [], []
    for c, tipo in colunas:
        texto = tipo.upper().startswith(("VARCHAR", "TEXT", "STRING", "BLOB", "JSON", "STRUCT", "MAP")) or "[" in tipo
        if c in lista:
            entram.append((c, "categoria" if texto else "tudo"))
        elif c in CHAVES:
            entram.append((c, "numero"))
        elif len(c) > 45 or PESSOAL.search(c.lower()):
            fora.append(c)
        elif NUMERICA.search(c.lower()):
            entram.append((c, "numero" if texto else "tudo"))
        elif tipo.upper() in ("BOOLEAN", "DATE") or tipo.upper().startswith("TIMESTAMP"):
            entram.append((c, "tudo"))
        else:
            fora.append(c)
    return entram, fora


def _ultimo(pasta):
    arqs = sorted(pasta.glob("????-??-??.parquet"))
    return arqs[-1] if arqs else None


API = {"processo": "processos", "evento": "andamentos recentes", "garantia": "garantias", "liberacao-garantia": "liberações",
       "quitacao": "quitações", "lancamento": "lançamentos", "requisicao-garantia": "requisições de garantia",
       "requisicao-lancamento": "requisições de lançamento", "requisicao-quitacao": "requisições de quitação"}
PASTAS = {"projuris": "ProJuris (relatório)", "pbl": "PBL", "planilha_judicializacao": "Planilha da Judicialização",
          "deliberacao": "Deliberação da alta gestão"}
TABELAS_FAROL = {"dados_dinheiro": "lançamentos de dinheiro do FarolJud, com a ligação ao processo",
                 "dados_dinheiro_pasta": "ligação de cada lançamento com as pastas",
                 "dados_liminar": "liminares do FarolJud", "dados_processo": "processos x bases do FarolJud",
                 "dados_universo": "universo de processos e como cada um foi achado"}


def bases(tipo):
    """[{nome, descricao, data, caminho | tabela}] do pacote, com os arquivos que existem agora."""
    from . import execucao as ex
    from . import ia_tabelas
    from . import projuris_api as api
    saida = []
    for s, d in API.items():
        a = api.arq_base(s)
        if a.is_file():
            quando = dt.datetime.fromtimestamp(a.stat().st_mtime).strftime("%d/%m/%Y %H:%M")
            saida.append({"nome": f"projuris_api/{s}.csv", "descricao": f"{d}, pela API do ProJuris", "data": quando, "caminho": a})
    prontas = ex.pasta_prontas()
    for sistema, rotulo in PASTAS.items():
        if tipo == "projuris" and sistema != "projuris":
            continue
        raiz = prontas / sistema
        for p in sorted(x for x in raiz.iterdir() if x.is_dir()) if raiz.is_dir() else []:
            a = _ultimo(p)
            if a:
                d = "/".join(reversed(a.name[:10].split("-")))
                pasta = "projuris_relatorios" if sistema == "projuris" else sistema
                saida.append({"nome": f"{pasta}/{p.name}.csv", "descricao": f"{rotulo}: {p.name.replace('_', ' ')}",
                              "data": d, "caminho": a})
    if tipo == "projuris":
        return saida
    pulso, s = ia_tabelas.pasta_pulso(), ia_tabelas.situacao_pulso()
    for chave in ("casos", "obrigacoes"):
        if s.get(chave):
            a = pulso / s[chave]["arquivo"]
            saida.append({"nome": f"pulso/{chave}.csv", "descricao": f"Pulso: {chave}", "data": s.get("data") or "", "caminho": a})
    existentes = set(connection.introspection.table_names())
    for t, d in TABELAS_FAROL.items():
        if t in existentes:
            saida.append({"nome": f"faroljud/{t}.csv", "descricao": d, "data": "última rodada", "tabela": t})
    return saida


def _i(nome):
    return '"' + nome.replace('"', '""') + '"'


def _t(v):
    return "'" + str(v).replace("'", "''") + "'"


def _expressao(coluna, modo):
    if modo == "tudo":
        return _i(coluna)
    texto = f"CAST({_i(coluna)} AS VARCHAR)"
    if modo == "categoria":
        return (f"CASE WHEN length({texto}) <= {MAIOR_CATEGORIA} AND NOT regexp_matches({texto}, {_t(COM_DOCUMENTO)}) "
                f"THEN {texto} END AS {_i(coluna)}")
    return f"CASE WHEN regexp_full_match({texto}, {_t(SO_NUMERO)}) THEN {texto} END AS {_i(coluna)}"


def _tabela_para_parquet(tabela, destino, por_vez=50000):
    """Tabela do banco do FarolJud para um parquet de trabalho, aos pedaços (sem trazer tudo para a memória)."""
    import pandas as pd
    import pyarrow as pa
    import pyarrow.parquet as pq
    if tabela not in TABELAS_FAROL:
        raise ValueError(tabela)
    escritor = None
    with transaction.atomic(), connection.cursor() as c:
        c.execute(f"SELECT * FROM {connection.ops.quote_name(tabela)} LIMIT 0")
        cols = [d[0] for d in c.description]
        esquema = pa.schema([(x, pa.string()) for x in cols])
        c.execute(f"SELECT * FROM {connection.ops.quote_name(tabela)}")
        try:
            escritor = pq.ParquetWriter(destino, esquema)
            while True:
                linhas = c.fetchmany(por_vez)
                if not linhas:
                    break
                df = pd.DataFrame(linhas, columns=cols, dtype=object)
                escritor.write_table(pa.table({x: pa.array([None if v is None or v != v else str(v) for v in df[x]], pa.string())
                                               for x in cols}, schema=esquema))
        finally:
            if escritor:
                escritor.close()


def _uma(base, com_pessoais, lista, tmp, pacote):
    """Uma base para dentro do zip. Devolve (linhas, colunas que ficaram de fora)."""
    import duckdb
    origem = tmp / ("origem" + (Path(base["caminho"]).suffix if base.get("caminho") else ".parquet"))
    csv = tmp / "saida.csv"
    for a in (origem, csv):
        a.unlink(missing_ok=True)
    if base.get("tabela"):
        _tabela_para_parquet(base["tabela"], origem)
    else:  # cópia de trabalho: o arquivo em uso não fica aberto enquanto a conversão roda
        shutil.copyfile(base["caminho"], origem)
    c = duckdb.connect()
    try:
        c.execute("SET memory_limit = '1200MB'")
        c.execute("SET threads = 2")
        c.execute("SET preserve_insertion_order = true")
        c.execute(f"SET temp_directory = {_t((tmp / 'duck').as_posix())}")
        fonte = f"read_parquet({_t(origem.as_posix())})" if origem.suffix == ".parquet" else \
            f"read_csv({_t(origem.as_posix())}, all_varchar = true, header = true, sample_size = -1)"
        colunas = [(r[0], r[1]) for r in c.execute(f"DESCRIBE SELECT * FROM {fonte}").fetchall()]
        entram, fora = escolher(colunas, com_pessoais, lista)
        if not entram:
            return None, fora
        sel = ", ".join(_expressao(x, m) for x, m in entram)
        n = c.execute(f"COPY (SELECT {sel} FROM {fonte}) TO {_t(csv.as_posix())} (FORMAT CSV, HEADER, DELIMITER ';')").fetchone()[0]
    finally:
        c.close()
        origem.unlink(missing_ok=True)
    with pacote.open(base["nome"], "w", force_zip64=True) as z, open(csv, "rb") as f:
        z.write(b"\xef\xbb\xbf")  # o Excel reconhece os acentos
        shutil.copyfileobj(f, z, 1 << 20)
    csv.unlink(missing_ok=True)
    return int(n), fora


def leia_me(exp, feitas, quando):
    com = exp.com_pessoais
    t = ["Bases do FarolJud: " + ("só ProJuris" if exp.tipo == "projuris" else "tudo"),
         f"Gerado em {quando:%d/%m/%Y %H:%M} por {exp.usuario_nome}. Uso interno. "
         + ("CONTÉM DADOS PESSOAIS E DE SAÚDE: repasse só a quem precisa deles para o trabalho e apague quando terminar."
            if com else "Sem nomes, documentos, dados de saúde nem textos livres."), "",
         "Arquivos CSV em UTF-8, separados por ponto e vírgula. Acima de 1 milhão de linhas o Excel corta: use o Power Query "
         "ou o Power BI.",
         "As bases se ligam pela pasta do ProJuris e pelo número do processo (só os dígitos).",
         "O número do processo identifica o caso na consulta pública do tribunal, mesmo sem o nome." if not com else "", "",
         "projuris_api: o que a API do ProJuris trouxe, com a hora da última mudança do arquivo. O 'evento' só tem os andamentos recentes."]
    if exp.tipo == "projuris" or any(f["nome"].startswith("projuris_relatorios/") for f in feitas):
        t.append("projuris_relatorios: o último relatório extraído de cada tabela, na data indicada.")
    t += ["", "Arquivo | conteúdo | data da base | linhas"]
    t += [f"{f['nome']} | {f['descricao']} | {f['data']} | {f['linhas']:,}".replace(",", ".") for f in feitas if f["linhas"] is not None]
    vazias = [f for f in feitas if f["linhas"] is None]
    if vazias:
        t += ["", "Fora deste pacote (nenhuma coluna liberada): " + ", ".join(f["nome"] for f in vazias)]
    if not com:
        t += ["", "Colunas deixadas de fora nesta versão (quantidade por arquivo):"]
        t += [f"{f['nome']}: {len(f['fora'])}" for f in feitas if f["fora"]]
    return "\r\n".join(t) + "\r\n"


def limpar_vencidos(agora=None):
    """Apaga os pacotes com mais de DIAS_GUARDADOS dias (só os que esta tela gerou: pelo registro e dentro da pasta dela)."""
    from .models import Exportacao
    agora = agora or timezone.now()
    for e in Exportacao.objects.filter(situacao="pronta", concluida_em__lt=agora - dt.timedelta(days=DIAS_GUARDADOS)):
        a = caminho(e)
        try:
            if a:
                a.unlink(missing_ok=True)
        except OSError:
            continue  # sendo baixado agora: na próxima vez
        e.situacao = "vencida"
        e.save(update_fields=["situacao"])


def marcar_paradas(agora=None):
    from .models import Exportacao
    agora = agora or timezone.now()
    Exportacao.objects.filter(situacao__in=("fila", "gerando"), sinal_em__lt=agora - dt.timedelta(minutes=PARADA_MIN)) \
        .update(situacao="erro", erro="a geração parou no meio (o processo foi encerrado)")


def caminho(exp):
    """Arquivo pronto da exportação, ou None. O nome vem do banco e só vale dentro da pasta das exportações."""
    if not exp.arquivo or Path(exp.arquivo).name != exp.arquivo:
        return None
    a = pasta_saida() / exp.arquivo
    return a if a.is_file() else None


def pedir(tipo, com_pessoais, usuario):
    """Cria o pedido e inicia a geração em segundo plano. JaExportando se houver outra em andamento."""
    from .models import Exportacao
    marcar_paradas()
    limpar_vencidos()
    if tipo not in ("projuris", "tudo"):
        raise ValueError(tipo)
    from django.db import IntegrityError
    try:
        with transaction.atomic():
            exp = Exportacao.objects.create(tipo=tipo, com_pessoais=com_pessoais, usuario=usuario,
                                            usuario_nome=usuario.get_username())
    except IntegrityError:  # a trava é do banco (uma só em andamento): dois cliques juntos não geram duas
        raise JaExportando("Já há uma exportação em andamento. Espere terminar.") from None
    try:
        _iniciar(exp)
    except Exception as e:
        exp.situacao, exp.erro = "erro", f"não consegui iniciar: {type(e).__name__}"
        exp.save(update_fields=["situacao", "erro"])
        raise
    return exp


def _iniciar(exp):
    pasta_log = Path(settings.PASTA_DADOS) / "exportacoes" / "registro"
    pasta_log.mkdir(parents=True, exist_ok=True)
    extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS} \
        if sys.platform == "win32" else {"start_new_session": True}
    with open(pasta_log / f"exportacao_{exp.pk}.txt", "w", encoding="utf-8") as log:
        subprocess.Popen([sys.executable, str(Path(settings.BASE_DIR) / "manage.py"), "exportar_bases", str(exp.pk)],
                         cwd=settings.BASE_DIR, env=dict(os.environ, PYTHONIOENCODING="utf-8", OPENBLAS_NUM_THREADS="1"),
                         stdout=log, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **extra)


def _sinal(exp, **k):
    from .models import Exportacao
    for c, v in k.items():
        setattr(exp, c, v)
    exp.sinal_em = timezone.now()
    # só enquanto está em andamento: um pedido já dado como parado não volta
    return Exportacao.objects.filter(pk=exp.pk, situacao__in=("fila", "gerando")).update(sinal_em=exp.sinal_em, **k)


def esperar_motor(exp, dormir=time.sleep):
    from . import atualizacao
    fim = time.monotonic() + ESPERA_MOTOR_S
    while atualizacao.ler_trava():
        if time.monotonic() > fim:
            raise RuntimeError("uma atualização do motor não terminou em 2 horas")
        _sinal(exp, andamento="esperando a atualização do motor terminar")
        dormir(15)


def gerar(exp):
    """Gera o pacote do pedido (chamado pelo comando exportar_bases)."""
    saida = pasta_saida()
    saida.mkdir(parents=True, exist_ok=True)
    tmp = saida / f"trabalho_{exp.pk}"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    parcial = None
    try:
        esperar_motor(exp)
        if shutil.disk_usage(saida).free < FOLGA_DISCO:
            raise RuntimeError("pouco espaço em disco (são precisos 8 GB livres)")
        agora = timezone.localtime()
        nome = (f"FarolJud_{'ProJuris' if exp.tipo == 'projuris' else 'tudo'}_{agora:%Y-%m-%d_%H%M%S}_{exp.pk}_"
                f"{'com' if exp.com_pessoais else 'sem'}-dados-pessoais.zip")
        parcial = tmp / nome
        lista, feitas, todas = COLUNAS, [], bases(exp.tipo)
        if not todas:
            raise RuntimeError("nenhuma base encontrada")
        with zipfile.ZipFile(parcial, "w", zipfile.ZIP_DEFLATED, compresslevel=3, allowZip64=True) as z:
            for i, b in enumerate(todas, 1):
                if not _sinal(exp, situacao="gerando", andamento=f"{i} de {len(todas)}: {b['nome']}"):
                    raise RuntimeError("o pedido foi encerrado")
                n, fora = _uma(b, exp.com_pessoais, lista, tmp, z)
                feitas.append({"nome": b["nome"], "descricao": b["descricao"], "data": b["data"], "linhas": n, "fora": fora})
            z.writestr("LEIA-ME.txt", "\ufeff" + leia_me(exp, feitas, agora))
        tamanho = parcial.stat().st_size
        os.replace(parcial, saida / nome)
        _sinal(exp, situacao="pronta", arquivo=nome, tamanho=tamanho, concluida_em=timezone.now(), andamento="",
               tabelas=[{k: f[k] for k in ("nome", "data", "linhas")} for f in feitas])
        exp.refresh_from_db()
        if exp.situacao != "pronta":
            (saida / nome).unlink(missing_ok=True)  # dado como parado no meio: o arquivo não fica sem registro
    except Exception as e:
        # sem o texto da exceção do DuckDB (pode citar o conteúdo de uma linha)
        msg = str(e) if type(e) is RuntimeError else f"erro ao gerar ({type(e).__name__}) em {exp.andamento or 'início'}"
        _sinal(exp, situacao="erro", erro=msg[:300])
        raise
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    return exp
