"""Exportação das bases (só Administrador): "Exportar só ProJuris" e "Exportar tudo", num .zip de CSV com o LEIA-ME.

- Roda em segundo plano (comando exportar_bases), uma por vez. Espera a rodada do motor terminar antes de cada tabela.
- Com dados pessoais: todas as colunas, como estão nas bases. Sem: só as colunas das listas de exportar_colunas.py, e
  delas só o conteúdo com cara do que a coluna deve ter (data, número, pasta); nas categorias, só valor que se repete e
  não fala de saúde nem traz documento, telefone ou e-mail. As planilhas separadas por doença ou tratamento não entram: só
  de estar nelas o processo já diria o tratamento. O que ficou de fora é contado no LEIA-ME.
- O número do processo e a pasta ficam nas duas versões (são a chave de ligação); o LEIA-ME avisa que o número identifica
  o processo na consulta pública.
- Os pacotes ficam em PASTA_DADOS/exportacoes/farol e são apagados depois de DIAS_GUARDADOS dias (o agendador confere a
  cada hora), assim como o que sobrar de uma geração interrompida.
"""
import csv as csv_py
import datetime as dt
import os
import re
import shutil
import subprocess
import sys
import time
import unicodedata
import zipfile
from pathlib import Path

from django.conf import settings
from django.db import IntegrityError, connection, transaction
from django.utils import timezone

from . import exportar_colunas as colunas_livres

DIAS_GUARDADOS = 7
PARADA_MIN = 30  # sem sinal de vida por tanto tempo: o processo morreu
ESPERA_MOTOR_S = 2 * 3600
FOLGA_DISCO = 8 * 1024 ** 3
FILA_PARADA_MIN = 5  # o processo nem começou
MIN_REPETE = 10  # valor de categoria que aparece menos que isto na tabela pode ser texto digitado
MAX_VALORES = 3000  # categoria com mais valores diferentes que isto não é categoria: a coluna fica de fora
RETIRADO = "(retirado)"
# condição de saúde ou tratamento (sem acento, minúsculo): no valor de uma categoria ou no nome de uma tabela
SAUDE = re.compile(r"terap|\btea\b|_tea\b|autis|cirurg|opme|onco|home ?care|medicament|medicac|quimio|radio(?!dif)|internac|internad|"
                   r"\bleito|\buti\b|matern|\bpartos?\b|gestac|gestante|gravid|buco|maxilo|neuro|multidisc|enferm|diagnos|tratamento|"
                   r"medprev|\bobito|\bexames?\b|protese|ortese|farmac|laborat|fono|fisio|psico|psiq|transplant|dialis|"
                   r"contraindic|domicil|nutri|dieta|doenc|patolog|deficien|cancer|tumor|reabilit|insulin|bariatr|"
                   r"procedimento (medic|cirur)|consulta(s)? (medic|com)|saude mental|alta complexidade")


class JaExportando(Exception):
    pass


def pasta_saida():
    return Path(settings.PASTA_DADOS) / "exportacoes" / "farol"


def simples(nome):
    """'Nº do processo' -> 'n_do_processo' (os cabeçalhos do Pulso)."""
    return re.sub(r"[^a-z0-9]+", "_", sem_acento(nome)).strip("_")


def sem_acento(v):
    # 'º' e 'ª' saem, como os acentos
    return unicodedata.normalize("NFD", str(v).lower()).encode("ascii", "ignore").decode()


def escolher(colunas, com_pessoais):
    """[(coluna, modo)] que entram e [coluna] que ficam de fora. colunas: [(nome, tipo do DuckDB)]. Modo "tudo": como
    está; os outros: ver _expressao."""
    if com_pessoais:
        return [(c, "tudo") for c, _ in colunas], []
    listas = {"chave": colunas_livres.CHAVES, "codigo": colunas_livres.CODIGOS, "id": colunas_livres.IDS,
              "data": colunas_livres.DATAS, "numero": colunas_livres.NUMEROS, "categoria": colunas_livres.CATEGORIAS}
    entram, fora = [], []
    for c, _ in colunas:
        modo = next((m for m, lista in listas.items() if c in lista or simples(c) in lista), None)
        if modo:
            entram.append((c, modo))
        else:
            fora.append(c)
    return entram, fora


def valores_liberados(contagem):
    """Dos valores de uma categoria ({valor: quantas vezes}), os que podem sair sem dados pessoais."""
    livres = []
    for v, n in contagem.items():
        t = str(v).strip()
        pode = not t or (n >= MIN_REPETE and len(t) <= 120 and "@" not in t
                         and not re.search(r"\d{8,}", re.sub(r"[\s().\-/]", "", re.sub(r"\b\d\d/\d\d/\d{4}\b", "", t))) and not SAUDE.search(sem_acento(t)))
        if pode:
            livres.append(v)
    return livres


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


def bases(tipo, com_pessoais=True):
    """([{nome, descricao, data, caminho | tabela}] do pacote, com os arquivos que existem agora, [nomes que não entram])."""
    from . import execucao as ex
    from . import ia_tabelas
    from . import projuris_api as api
    saida, retidas = [], []
    for s, d in API.items():
        a = api.arq_base(s)
        if a.is_file():
            saida.append({"nome": f"projuris_api/{s}.csv", "descricao": f"{d}, pela API do ProJuris", "data": None, "caminho": a})
    prontas = ex.pasta_prontas()
    for sistema, rotulo in PASTAS.items():
        if tipo == "projuris" and sistema != "projuris":
            continue
        raiz = prontas / sistema
        for p in sorted(x for x in raiz.iterdir() if x.is_dir()) if raiz.is_dir() else []:
            a = _ultimo(p)
            if not a:
                continue
            nome = f"{'projuris_relatorios' if sistema == 'projuris' else sistema}/{p.name}.csv"
            if not com_pessoais and SAUDE.search(p.name.replace("_", " ")):
                retidas.append(nome)
                continue
            saida.append({"nome": nome, "descricao": f"{rotulo}: {p.name.replace('_', ' ')}",
                          "data": "/".join(reversed(a.name[:10].split("-"))), "caminho": a})
    if tipo == "projuris":
        return saida, retidas
    pulso, s = ia_tabelas.pasta_pulso(), ia_tabelas.situacao_pulso()
    if s.get("casos"):
        saida.append({"nome": "pulso/casos.csv", "descricao": "Pulso: casos", "data": None, "caminho": pulso / s["casos"]["arquivo"]})
    if s.get("obrigacoes"):
        saida.append({"nome": "pulso/obrigacoes.csv", "descricao": "Pulso: obrigações",
                      "data": "/".join(reversed(s["data"].split("-"))) if s.get("data") else None,
                      "caminho": pulso / s["obrigacoes"]["arquivo"]})
    existentes = set(connection.introspection.table_names())
    for t, d in TABELAS_FAROL.items():
        if t in existentes:
            saida.append({"nome": f"faroljud/{t}.csv", "descricao": d, "data": None, "tabela": t})
    return saida, retidas


def _atual(base):
    """A mesma base, no arquivo mais novo da pasta (uma publicação pode ter trocado o arquivo durante a geração)."""
    a = base.get("caminho")
    if a and re.fullmatch(r"\d{4}-\d\d-\d\d\.parquet", Path(a).name):
        novo = _ultimo(Path(a).parent)
        if novo:
            return {**base, "caminho": novo, "data": "/".join(reversed(novo.name[:10].split("-")))}
    return base


def _i(nome):
    return '"' + nome.replace('"', '""') + '"'


def _t(v):
    return "'" + str(v).replace("'", "''") + "'"


DATA = r"^\s*(\d{4}-\d{2}(-\d{2}([ T]\d{2}:\d{2}(:\d{2})?)?)?|\d{2}/\d{2}/\d{4}( \d{2}:\d{2}(:\d{2})?)?)"
CPF = r"\d{3}\.\d{3}\.\d{3}[-/ ]?\d{2}"


# CPF escrito pela metade (9+2) e telefone (5+4), com hífen
COM_HIFEN = r"(^|[^0-9])(\d{9}-\d{2}|\d{4,5}-\d{4})($|[^0-9])"


def _tem_cpf(t):
    """SQL: algum grupo isolado de 11 algarismos de t tem os dígitos verificadores de um CPF (o mesmo tamanho aparece em
    número antigo de processo, que segue saindo)."""
    def digito(n):
        soma = " + ".join(f"try_cast(substr(x, {i}, 1) AS INT) * {n + 1 - i}" for i in range(1, n))
        return f"((({soma}) * 10) % 11) % 10 = try_cast(substr(x, {n}, 1) AS INT)"
    return (f"len(list_filter(string_split_regex({t}, '[^0-9]+'), "
            f"lambda x: length(x) = 11 AND {digito(10)} AND {digito(11)})) > 0")


def _expressao(coluna, modo, livres=None):
    """O que sai de uma coluna (SQL do DuckDB), sem nome. Conteúdo que não é o esperado sai vazio (nas categorias, RETIRADO)."""
    t = f"CAST({_i(coluna)} AS VARCHAR)"
    if modo == "tudo":
        return _i(coluna)
    if modo == "data":
        return f"nullif(regexp_extract({t}, {_t(DATA)}, 1), '')"
    if modo == "numero":
        n = f"trim(regexp_replace({t}, '^\\s*R\\$', ''))"
        return f"CASE WHEN regexp_full_match({n}, '-?[0-9][0-9.,]{{0,24}}(e[-+]?[0-9]+)?') AND NOT regexp_matches({n}, {_t(CPF)}) AND NOT regexp_full_match({n}, '[0-9]{{11}}([.]0*)?') THEN {n} END"
    if modo == "id":
        return f"CASE WHEN regexp_full_match({t}, '[0-9]{{1,18}}(\\.0|-[0-9]{{1,6}})?') AND NOT regexp_matches({t}, {_t(COM_HIFEN)}) AND NOT {_tem_cpf(t)} THEN {t} END"
    if modo == "codigo":
        return f"CASE WHEN regexp_full_match({t}, '[A-Z]{{1,6}}(-[0-9]{{1,10}}){{1,3}}') THEN {t} END"
    if modo == "chave":
        # número de processo ou pasta; pasta com 11 algarismos seguidos pode ser CPF digitado no lugar
        cpf = CPF + (r"|(^|[^0-9])\d{11}($|[^0-9])" if simples(coluna).startswith("pasta") else "")
        return f"CASE WHEN regexp_full_match({t}, '[0-9 .,;/\\-]*') AND NOT regexp_matches({t}, {_t(cpf + '|' + COM_HIFEN)}) AND NOT {_tem_cpf(t)} THEN {t} END"
    if modo == "categoria":
        lista = ", ".join(_t(v) for v in livres) or "NULL"
        return f"CASE WHEN {t} IS NULL THEN NULL WHEN {t} IN ({lista}) THEN {t} ELSE {_t(RETIRADO)} END"
    raise ValueError(modo)


def _sem_formula(expr, tipo):
    """Texto que o Excel leria como fórmula leva um apóstrofo na frente (dito no LEIA-ME)."""
    return f"CASE WHEN starts_with({expr}, '=') OR starts_with({expr}, '@') THEN chr(39) || {expr} ELSE {expr} END" \
        if tipo.upper() == "VARCHAR" else expr


def _com_virgula(expr, tipo):
    """Número guardado como número sai com vírgula, como nas colunas de texto do ProJuris: com ponto, o Excel em português
    o leria como texto e ele ficaria fora da soma."""
    return f"replace(CAST({expr} AS VARCHAR), '.', ',')" if re.match("DOUBLE|FLOAT|REAL|DECIMAL", tipo.upper()) else expr


def _tabela_para_parquet(tabela, destino, por_vez=20000):
    """Tabela do banco do FarolJud para um parquet de trabalho, aos pedaços (cursor do lado do servidor no PostgreSQL).
    Devolve de que rodada ela é: lida depois da primeira consulta à tabela, que segura a troca até o fim da transação."""
    import pyarrow as pa
    import pyarrow.parquet as pq
    if tabela not in TABELAS_FAROL:
        raise ValueError(tabela)
    with transaction.atomic():
        with connection.cursor() as c:
            c.execute(f"SELECT * FROM {connection.ops.quote_name(tabela)} LIMIT 0")
            cols = [d[0] for d in c.description]
            quando = "última rodada"
            if "dados_rodada" in connection.introspection.table_names(c):
                c.execute("SELECT rodada FROM dados_rodada")
                r = c.fetchone()
                if r and r[0]:
                    quando = f"rodada {str(r[0])[:17]}"
        esquema = pa.schema([(x, pa.string()) for x in cols])
        with connection.chunked_cursor() as c, pq.ParquetWriter(destino, esquema) as escritor:
            c.execute(f"SELECT * FROM {connection.ops.quote_name(tabela)}")
            while linhas := c.fetchmany(por_vez):
                escritor.write_table(pa.table([pa.array([None if v is None or v != v else str(v) for v in col], pa.string())
                                               for col in zip(*linhas)], schema=esquema))
    return quando


def _copiar(origem, destino):
    """Cópia de trabalho (o arquivo em uso não fica aberto enquanto a conversão roda) e a data do que foi copiado."""
    for _ in range(5):
        antes = origem.stat()
        shutil.copyfile(origem, destino)
        depois = origem.stat()
        if (antes.st_mtime_ns, antes.st_size) == (depois.st_mtime_ns, depois.st_size) and destino.stat().st_size == depois.st_size:
            return dt.datetime.fromtimestamp(depois.st_mtime).strftime("%d/%m/%Y %H:%M")
    raise RuntimeError("uma base não parou de mudar durante a cópia")


def _colunas_do_csv(arq):
    """(separador, quantidade de colunas) do cabeçalho."""
    with open(arq, encoding="utf-8-sig", newline="") as f:
        linha = f.readline()
    sep = max(";,\t", key=linha.count)
    return sep, len(next(csv_py.reader([linha], delimiter=sep)))


def _uma(base, com_pessoais, tmp, pacote):
    """Uma base para dentro do zip. Devolve {linhas, data, fora: [colunas], retirados: {coluna: quantidade}}."""
    import duckdb
    origem = tmp / ("origem" + (Path(base["caminho"]).suffix if base.get("caminho") else ".parquet"))
    csv = tmp / "saida.csv"
    for a in (origem, csv):
        a.unlink(missing_ok=True)
    quando = None
    if base.get("tabela"):
        quando = _tabela_para_parquet(base["tabela"], origem)
    else:
        quando = _copiar(Path(base["caminho"]), origem)
    r = {"linhas": None, "data": base["data"] or quando or "", "fora": [], "retirados": {}}
    c = duckdb.connect()
    try:
        c.execute("SET memory_limit = '800MB'")
        c.execute("SET threads = 2")
        c.execute("SET preserve_insertion_order = true")
        c.execute(f"SET temp_directory = {_t((tmp / 'duck').as_posix())}")
        if origem.suffix == ".parquet":
            fonte = f"read_parquet({_t(origem.as_posix())})"
        else:
            sep, n_cols = _colunas_do_csv(origem)
            fonte = (f"read_csv({_t(origem.as_posix())}, all_varchar = true, header = true, delim = {_t(sep)}, quote = '\"', "
                     "escape = '\"', comment = '', sample_size = -1)")
        colunas = [(x[0], x[1]) for x in c.execute(f"DESCRIBE SELECT * FROM {fonte}").fetchall()]
        if origem.suffix != ".parquet" and len(colunas) != n_cols:
            raise RuntimeError(f"{base['nome']}: o arquivo de origem não pôde ser lido por inteiro")
        entram, r["fora"] = escolher(colunas, com_pessoais)
        livres = {}
        for x, modo in list(entram):
            if modo != "categoria":
                continue
            dist = c.execute(f"SELECT CAST({_i(x)} AS VARCHAR), count(*) FROM {fonte} WHERE {_i(x)} IS NOT NULL "
                             f"GROUP BY 1 LIMIT {MAX_VALORES + 1}").fetchall()
            if len(dist) > MAX_VALORES:
                entram.remove((x, modo))
                r["fora"].append(x)
                continue
            livres[x] = valores_liberados(dict(dist))
            n = sum(q for v, q in dist) - sum(q for v, q in dist if v in set(livres[x]))
            if n:
                r["retirados"][x] = n
        if not entram:
            return r
        exprs = {x: _expressao(x, m, livres.get(x)) for x, m in entram}
        conferir = [(x, m) for x, m in entram if m not in ("tudo", "categoria")]
        if conferir:
            soma = ", ".join(f"count(*) FILTER (WHERE trim(CAST({_i(x)} AS VARCHAR)) <> '' AND ({exprs[x]}) IS NULL)"
                             for x, _ in conferir)
            for (x, _), n in zip(conferir, c.execute(f"SELECT {soma} FROM {fonte}").fetchone()):
                if n:
                    r["retirados"][x] = n
        tipos = dict(colunas)
        saem = {x: _sem_formula(exprs[x], tipos[x]) if m == "tudo" else exprs[x] for x, m in entram}
        sel = ", ".join(f"{_com_virgula(saem[x], tipos[x]) if m in ('tudo', 'numero') else saem[x]} AS {_i(x)}" for x, m in entram)
        r["linhas"] = int(c.execute(f"COPY (SELECT {sel} FROM {fonte}) TO {_t(csv.as_posix())} "
                                    "(FORMAT CSV, HEADER, DELIMITER ';')").fetchone()[0])
    finally:
        c.close()
        origem.unlink(missing_ok=True)
    with pacote.open(base["nome"], "w", force_zip64=True) as z, open(csv, "rb") as f:
        z.write(b"\xef\xbb\xbf")  # o Excel reconhece os acentos
        shutil.copyfileobj(f, z, 1 << 20)
    csv.unlink(missing_ok=True)
    return r


def _milhar(n):
    return f"{n:,}".replace(",", ".")


def leia_me(exp, feitas, retidas, quando):
    com = exp.com_pessoais
    t = ["Bases do FarolJud: " + ("só ProJuris" if exp.tipo == "projuris" else "tudo"),
         f"Gerado em {quando:%d/%m/%Y %H:%M} por {exp.usuario_nome}. Uso interno. "
         + ("CONTÉM DADOS PESSOAIS E DE SAÚDE: repasse só a quem precisa deles para o trabalho e apague quando terminar."
            if com else "Sem as colunas de nomes, documentos, saúde e textos livres. O que falava de saúde nas outras colunas sai por "
                 "uma lista de palavras: antes de mandar para fora da empresa, confira à mão."), "",
         "Arquivos CSV em UTF-8, separados por ponto e vírgula. Acima de 1 milhão de linhas o Excel corta: use o Power Query "
         "ou o Power BI.",
         "As bases se ligam pela pasta do ProJuris e pelo número do processo (só os algarismos). Ao importar, marque o número "
         "do processo como texto: como número, o Excel perde os últimos algarismos.",
         "Valores com vírgula nos centavos" + ("; nos arquivos projuris_api, com ponto, como o ProJuris envia." if any(
             f["nome"].startswith("projuris_api/") for f in feitas) else ".")]
    if com:
        t.append("Texto que começa com = ou @ leva um apóstrofo na frente, para o Excel não tratar como fórmula.")
    else:
        t.append("O número do processo identifica o caso na consulta pública do tribunal, mesmo sem o nome.")
        t.append(f"{RETIRADO}: valor que falava de saúde, podia identificar alguém ou aparecia poucas vezes.")
    if any(f["nome"].startswith("projuris_api/") for f in feitas):
        t += ["", "projuris_api: o que a API do ProJuris trouxe, com a hora da última mudança do arquivo. 'evento' só tem os "
              "andamentos recentes."]
    if any(f["nome"].startswith("projuris_relatorios/") for f in feitas):
        t.append("projuris_relatorios: o último relatório extraído de cada tabela, na data indicada.")
    t += ["", "Arquivo | conteúdo | data da base | linhas"]
    t += [f"{f['nome']} | {f['descricao']} | {f['data']} | {_milhar(f['linhas'])}" for f in feitas if f["linhas"] is not None]
    vazias = [f["nome"] for f in feitas if f["linhas"] is None]
    if not com:
        if retidas:
            t += ["", "Planilhas que não entram nesta versão, porque o nome delas já diz o tratamento: " + ", ".join(retidas)]
        if vazias:
            t += ["", "Sem nenhuma coluna liberada nesta versão: " + ", ".join(vazias)]
        # só a quantidade: alguns cabeçalhos da planilha trazem texto com dados do caso
        t += ["", "Colunas que não entram nesta versão, por arquivo: "
              + "; ".join(f"{f['nome']} {len(f['fora'])}" for f in feitas if f["fora"])]
        t += ["", "Valores retirados das colunas que entram (não confundir com dado que falta na base):"]
        t += [f"{f['nome']}: " + ", ".join(f"{c} {_milhar(n)}" for c, n in f["retirados"].items())
              for f in feitas if f["retirados"] and f["linhas"] is not None]
    return "\r\n".join(t) + "\r\n"


def varrer_restos():
    """Apaga o que sobrou de gerações interrompidas (queda de energia, processo encerrado): as pastas de trabalho e os
    pacotes com o nome desta tela que nenhum pedido em andamento ou pronto reconhece. Nada além disso."""
    from .models import Exportacao
    if not pasta_saida().is_dir():
        return
    vivos = {e.pk: e for e in Exportacao.objects.filter(situacao__in=("fila", "gerando", "pronta"))}
    for a in pasta_saida().iterdir():
        trabalho, pacote = re.fullmatch(r"trabalho_(\d+)", a.name), NOME_PACOTE.fullmatch(a.name)
        e = vivos.get(int((trabalho or pacote).group(1))) if trabalho or pacote else None
        if trabalho and a.is_dir() and (e is None or e.situacao == "pronta"):
            shutil.rmtree(a, ignore_errors=True)
        elif pacote and a.is_file() and (e is None or (e.situacao == "pronta" and e.arquivo != a.name)):
            try:
                a.unlink()
            except OSError:
                pass  # aberto agora: na próxima vez


NOME_PACOTE = re.compile(r"FarolJud_(?:ProJuris|tudo)_\d{4}-\d{2}-\d{2}_\d{6}_(\d+)_(?:com|sem)-dados-pessoais\.zip")


def arrumar():
    """Uma vez por hora (agendador) e a cada visita à tela: encerra as paradas, apaga as vencidas e os restos."""
    marcar_paradas()
    limpar_vencidos()
    varrer_restos()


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
    for situacao, minutos in (("fila", FILA_PARADA_MIN), ("gerando", PARADA_MIN)):
        Exportacao.objects.filter(situacao=situacao, sinal_em__lt=agora - dt.timedelta(minutes=minutos)) \
            .update(situacao="erro", erro="a geração parou no meio (o processo foi encerrado)")


def vencida(exp):
    return exp.concluida_em is None or exp.concluida_em < timezone.now() - dt.timedelta(days=DIAS_GUARDADOS)


def caminho(exp):
    """Arquivo pronto da exportação, ou None. O nome vem do banco e só vale dentro da pasta das exportações."""
    if not exp.arquivo or Path(exp.arquivo).name != exp.arquivo:
        return None
    a = pasta_saida() / exp.arquivo
    return a if a.is_file() else None


def pedir(tipo, com_pessoais, usuario, antes=lambda exp: None):
    """Cria o pedido e inicia a geração em segundo plano. JaExportando se houver outra em andamento. antes(exp): o
    registro de auditoria, feito antes de a geração começar (sem ele, não há exportação)."""
    from .models import Exportacao
    if tipo not in Exportacao.Tipo.values:
        raise ValueError(tipo)
    arrumar()
    try:
        with transaction.atomic():
            exp = Exportacao.objects.create(tipo=tipo, com_pessoais=com_pessoais, usuario=usuario,
                                            usuario_nome=usuario.get_username())
    except IntegrityError:  # a trava é do banco (uma só em andamento): dois cliques juntos não geram duas
        raise JaExportando("Já há uma exportação em andamento. Espere terminar.") from None
    try:
        antes(exp)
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
    """Espera a rodada do motor (memória) e a publicação de bases novas (conjunto pela metade) terminarem."""
    from . import atualizacao, fontes
    fim = time.monotonic() + ESPERA_MOTOR_S
    antes = exp.andamento
    while atualizacao.ler_trava() or fontes.arq_publicando().exists():
        if time.monotonic() > fim:
            raise RuntimeError("uma atualização do motor não terminou em 2 horas")
        if not _sinal(exp, andamento="esperando a atualização do motor terminar"):
            raise RuntimeError("o pedido foi encerrado")
        dormir(15)
    if exp.andamento != antes:
        _sinal(exp, andamento=antes)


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
        feitas, (todas, retidas) = [], bases(exp.tipo, exp.com_pessoais)
        if not todas:
            raise RuntimeError("nenhuma base encontrada")
        with zipfile.ZipFile(parcial, "w", zipfile.ZIP_DEFLATED, compresslevel=3, allowZip64=True) as z:
            for i, b in enumerate(todas, 1):
                if not _sinal(exp, situacao="gerando", andamento=f"{i} de {len(todas)}: {b['nome']}"):
                    raise RuntimeError("o pedido foi encerrado")
                esperar_motor(exp)  # uma rodada que começou no meio
                b = _atual(b)
                feitas.append({"nome": b["nome"], "descricao": b["descricao"], **_uma(b, exp.com_pessoais, tmp, z)})
            z.writestr("LEIA-ME.txt", "\ufeff" + leia_me(exp, feitas, retidas, agora))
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
