"""Busca de processos e ficha do processo (permissão buscar_processos). Leem a base de consulta da última rodada do motor."""
import datetime as dt
import re

from django.contrib.auth.decorators import permission_required
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache

from auditoria.models import RegistroAuditoria, registrar

from . import consulta, ficha_banco, painel

MSG_TERMO = ("Digite o número do processo (com ou sem pontuação), a pasta ou parte do número: só números, "
             "com pelo menos 3 dígitos. Nomes não são aceitos na busca.")


def _rodada():
    pasta = painel.ultima_rodada()
    return pasta if pasta is not None and (pasta / consulta.ARQUIVO).is_file() else None


LIMITE = 50
PAPEIS = {"desdobramento": "desdobramento", "origem": "número de origem", "PBL": "número na PBL", "planilha": "número na planilha"}


@never_cache
@permission_required("contas.buscar_processos", raise_exception=True)
def busca(request):
    termo = (request.GET.get("q") or "").strip()
    ctx = {"termo": termo, "resultados": None}
    pasta = _rodada()
    if pasta is None:
        ctx["sem_rodada"] = True
    elif termo:
        if not consulta.termo_valido(termo):
            ctx["erro"] = MSG_TERMO
        else:
            con = consulta.abrir(pasta)
            try:
                res, mais = consulta.buscar(con, termo, LIMITE)
                outros = ficha_banco.pastas_do_numero(consulta.so_digitos(termo))
                res = consulta.por_outro_numero(con, outros["achados"] if outros else [], res)
            finally:
                con.close()
            mais, res = mais or len(res) > LIMITE or bool(outros and outros["cortado"] and not any(r["exato"] for r in res)), res[:LIMITE]
            ctx.update(resultados=[_linha_resultado(r) for r in res], mais=mais, sem_outros=outros is None, parcial=bool(outros and outros["parcial"]),
                       abre_ficha=request.user.has_perm("contas.ver_dados_pessoais"))
            # só os dígitos digitados (número ou pasta), nunca nome
            registrar(request, RegistroAuditoria.Evento.BUSCA, termo=consulta.so_digitos(termo), resultados=len(res),
                      rodada=pasta.name, **({"sem_outros_numeros": True} if outros is None else {}))
    return render(request, "motor/busca.html", ctx)


def _linha_resultado(r):
    fontes = [n for n, k in (("ProJuris", "projuris"), ("PBL", "pbl"), ("planilha", "planilha"), ("painel", "motor")) if r[k]]
    # número montado pelos dígitos, nunca o texto digitado no ProJuris (às vezes traz o nome da parte)
    return {"chave": r["chave"], "numero": _mascara(r["chave"]), "pastas": r["pastas"] or "", "fontes": ", ".join(fontes),
            "por": f"{PAPEIS.get(r['por']['papel'], 'outro número')} {_mascara(r['por']['numero'])}, da pasta {r['por']['pasta']}"
            + (" (ligação a conferir)" if str(r["por"]["como_ligou"] or "").startswith("universo") else "") if r.get("por") else ""}


def _mascara(chave):
    """Número no padrão do Conselho Nacional de Justiça (NNNNNNN-DD.AAAA.J.TR.OOOO) quando tem 20 dígitos."""
    if chave and len(chave) == 20:
        return f"{chave[:7]}-{chave[7:9]}.{chave[9:13]}.{chave[13]}.{chave[14:16]}.{chave[16:]}"
    return chave


# ----------------------------------------------------------------------------------------------------------------------
# Ficha

def _fmt(v, tipo=""):
    if v is None or v == "" or (isinstance(v, float) and v != v):
        return ""
    if isinstance(v, (dt.datetime, dt.date)):
        return v.strftime("%d/%m/%Y")
    if tipo == "data" and isinstance(v, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}.*", v):
        return f"{v[8:10]}/{v[5:7]}/{v[:4]}"
    if tipo == "data" and isinstance(v, (str, int, float)) and re.fullmatch(r"\d{5}(\.\d+)?", str(v)):
        # número de série do Excel (algumas abas da planilha vêm assim)
        return (dt.date(1899, 12, 30) + dt.timedelta(days=int(float(v)))).strftime("%d/%m/%Y")
    if tipo == "reais":
        try:
            n = float(v)
        except (TypeError, ValueError):
            return str(v)
        return "R$ " + f"{n:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")
    if tipo == "num" and isinstance(v, (int, float)):
        return f"{v:,.0f}".replace(",", ".")
    return str(v)


# Segunda barreira (a ficha já exige ver_dados_pessoais): o que apareceria para quem NÃO tem a permissão: lista fechada de campos de categoria, data e valor. Qualquer outro campo
# (nomes, saúde, juízo, pendências, observações, setor, motivos, objeto digitado...) só com a permissão. Campo novo fica
# escondido até entrar aqui.
SEM_DADOS_PESSOAIS = {
    # ProJuris
    "pasta", "natureza", "status", "fase_atual", "situacao", "uf_foro", "municipio_foro", "area", "tipo_de_acao", "assunto",
    "polo_da_acao", "data_de_cadastro", "data_recebimento_liminar", "status_da_liminar", "tipo_de_liminar", "valor_da_causa",
    "valor_da_multa", "periodicidade_da_multa", "escritorio", "data_encerramento_no_projuris",
    "quando", "evento", "realizado", "garantia", "tipo_de_bloqueio", "bloqueio_classificacao", "valor_da_garantia", "liberada",
    "valor_liberado", "data_liberacao",
    # motor (mesmos campos do painel)
    "liminar_n", "coorte", "tipo", "obj", "dec", "idade", "desf", "jint", "jpar", "dcump", "jreq", "pet", "bloq", "reit",
    "pstatus", "pcom", "area1", "dev", "parado", "pult", "prazo", "lsit", "laba", "etapa", "falta",
    # PBL
    "numeroliminar", "datarecebimentoliminar", "prazocumprimentohoras", "prazofinalparacumprimento", "statusoperacional",
    "atualmentecom", "ultimaetapaconcluida", "tiposolicitacao", "liminarencerrada", "numerobloqueio", "databloqueio",
    "valorbloqueioassistencial", "valorbloqueionaoassistencial", "bloqueioencerrado", "uf", "statusinatividade",
    # planilha
    "aba", "data_do_input", "bloq_ou_liminar", "data_da_liminar", "tipo_de_classificacao", "data_fatal",
    "data_da_conclusao_envio_para_jc", "valor_do_bloqueio", "categoria", "classificacao", "etapa_esteira", "fila_kanban",
}
assert not (SEM_DADOS_PESSOAIS & consulta.PESSOAIS)
# campos digitados que deveriam ser só número (pasta, número da liminar): sem a permissão, só aparecem se forem só número
SO_NUMERO = {"pasta", "numeroliminar", "numerobloqueio"}


def _mostra(k, pessoais):
    return pessoais or k in SEM_DADOS_PESSOAIS


def _valor(lin, k, tipo, pessoais):
    v = _fmt(lin.get(k), tipo)
    if not pessoais:
        if k == "uf" and len(v) > 2:  # estado digitado como texto livre na planilha
            return ""
        if k in SO_NUMERO and not re.fullmatch(r"[\d.\-/ ]*", v):
            return ""
    return v


def _tabela(titulo, linhas, colunas, pessoais, vazio="Nada encontrado nesta fonte."):
    cols = [(k, rot, tipo) for k, rot, tipo in colunas if _mostra(k, pessoais)]
    return {"titulo": titulo, "colunas": [c[1] for c in cols], "vazio": vazio,
            "linhas": [[_valor(lin, k, tipo, pessoais) for k, _, tipo in cols] for lin in linhas]}


def _campos(lin, colunas, pessoais):
    return [(rot, _valor(lin, k, tipo, pessoais)) for k, rot, tipo in colunas if _mostra(k, pessoais)]


PROCESSO = [("numero", "Número", ""), ("pasta", "Pasta", ""), ("natureza", "Natureza", ""), ("status", "Posição", ""),
            ("fase_atual", "Fase", ""), ("situacao", "Situação", ""), ("uf_foro", "Estado do foro", ""),
            ("municipio_foro", "Município do foro", ""), ("juizo_atual", "Juízo", ""), ("area", "Área no ProJuris", ""),
            ("tipo_de_acao", "Tipo de ação", ""), ("assunto", "Assunto", ""), ("polo_da_acao", "Polo", ""),
            ("data_de_cadastro", "Cadastro", "data"), ("data_recebimento_liminar", "Recebimento da liminar", "data"),
            ("status_da_liminar", "Liminar", ""), ("tipo_de_liminar", "Tipo de liminar", ""),
            ("ultimo_evento", "Último evento", ""), ("proximo_evento", "Próximo evento", ""),
            ("valor_da_causa", "Valor da causa", "reais"), ("valor_da_multa", "Multa", "reais"),
            ("periodicidade_da_multa", "Periodicidade da multa", ""), ("escritorio", "Escritório", ""),
            ("data_encerramento_no_projuris", "Encerramento", "data"), ("motivo_encerramento", "Motivo do encerramento", ""),
            ("autor", "Autor", ""), ("reu", "Réu", ""), ("adverso_principal", "Parte adversa principal", ""),
            ("diagnostico", "Diagnóstico", ""), ("medicamento_procedimento", "Medicamento ou procedimento", "")]
MOTOR = [("pasta", "Pasta", ""), ("liminar_n", "Liminar da pasta", ""), ("coorte", "Período", ""), ("tipo", "Tipo", ""),
         ("obj", "Objeto", ""), ("dec", "Decisão", "data"), ("idade", "Dias desde a decisão", "num"),
         ("desf", "Desfecho (ProJuris)", ""), ("jint", "Cumprimento integral", "data"), ("jpar", "Cumprimento parcial", "data"),
         ("jout", "Outro desfecho", ""), ("dcump", "Dias até o cumprimento", "num"), ("jreq", "Requisição ao escritório", ""),
         ("pet", "Petição concluída", "data"), ("bloq", "Bloqueio (ProJuris)", "reais"), ("reit", "Reiteração", ""),
         ("pstatus", "Status na PBL", ""), ("pcom", "Com quem está (PBL)", ""), ("area", "Área (PBL)", ""),
         ("area1", "Enviado à 1ª área", "data"), ("dev", "Área devolveu em", "data"), ("parado", "Dias parado (PBL)", "num"),
         ("pult", "Última movimentação (PBL)", "data"), ("prazo", "Prazo do juiz (horas)", "num"),
("pmot", "Motivo do encerramento (PBL)", ""),
         ("lsit", "Situação na planilha", ""), ("laba", "Aba da planilha", ""), ("setor", "Setor (planilha)", ""),
         ("pend", "Pendência (planilha)", ""), ("etapa", "Etapa", ""), ("falta", "O que falta", "")]
ANDAMENTOS = [("pasta", "Pasta", ""), ("quando", "Data", "data"), ("evento", "Evento", ""), ("realizado", "Realizado", ""),
              ("fase", "Fase do andamento", ""), ("situacao", "Situação", "")]
GARANTIAS = [("pasta", "Pasta", ""), ("quando", "Lançamento", "data"), ("garantia", "Garantia", ""),
             ("tipo_de_bloqueio", "Tipo de bloqueio", ""), ("bloqueio_classificacao", "Classificação", ""),
             ("status", "Status", ""), ("valor_da_garantia", "Valor", "reais"), ("liberada", "Liberada", ""),
             ("valor_liberado", "Valor liberado", "reais"), ("data_liberacao", "Liberação", "data")]
LIBERACOES = [("pasta", "Pasta", ""), ("quando", "Liberação", "data"), ("motivo_da_liberacao", "Motivo", ""),
              ("garantia", "Garantia", ""), ("tipo_de_bloqueio", "Tipo de bloqueio", ""),
              ("valor_da_garantia", "Valor da garantia", "reais"), ("valor_liberado", "Valor liberado", "reais")]
PBL_LIM = [("numeroliminar", "Liminar", ""), ("datarecebimentoliminar", "Recebimento", "data"),
           ("prazocumprimentohoras", "Prazo (horas)", ""), ("prazofinalparacumprimento", "Prazo final", "data"),
           ("statusoperacional", "Status", ""), ("atualmentecom", "Com quem está", ""),
           ("ultimaetapaconcluida", "Última etapa concluída", ""), ("tiposolicitacao", "Tipo de solicitação", ""),
           ("liminarencerrada", "Encerrada", ""), ("motivoliminarencerrada", "Motivo do encerramento", "")]
PBL_BLQ = [("numerobloqueio", "Bloqueio", ""), ("databloqueio", "Data", "data"),
           ("valorbloqueioassistencial", "Valor assistencial", "reais"),
           ("valorbloqueionaoassistencial", "Valor não assistencial", "reais"), ("statusoperacional", "Status", ""),
           ("atualmentecom", "Com quem está", ""), ("bloqueioencerrado", "Encerrado", ""),
           ("motivobloqueioencerrado", "Motivo do encerramento", "")]
PBL_PROC = [("pasta", "Pasta no ProJuris", ""), ("uf", "Estado", ""), ("statusinatividade", "Inatividade", ""),
            ("parte_adversa", "Parte adversa", "")]
PLANILHA = [("aba", "Aba", ""), ("data_do_input", "Entrada", "data"), ("bloq_ou_liminar", "Liminar ou bloqueio", ""),
            ("data_da_liminar", "Data da liminar", "data"), ("tipo_de_classificacao", "Classificação", ""), ("uf", "Estado", ""),
            ("objeto", "Objeto (texto da planilha)", ""), ("esteira_a_tratar", "Esteira (texto da planilha)", ""), ("setor_area_responsavel", "Setor", ""),
            ("tipo_de_pendencia", "Pendência", ""), ("status_do_processo", "Status do processo (planilha)", ""), ("data_fatal", "Data fatal", "data"),
            ("data_da_conclusao_envio_para_jc", "Conclusão", "data"), ("valor_do_bloqueio", "Valor do bloqueio", "reais"),
            ("parte_adversa", "Parte adversa", "")]
ACERVO = [("categoria", "Categoria", ""), ("classificacao", "Classificação", ""), ("etapa_esteira", "Etapa da esteira", ""),
          ("fila_kanban", "Fila", "")]
# banco novo (pj_*): só categorias, datas, números e valores
NUMEROS = [("pasta", "Pasta", ""), ("numero", "Número", "processo"), ("papel", "Papel", ""), ("fase", "Fase do desdobramento", ""),
           ("como_ligou", "Como foi ligado", ""), ("outras", "Observação", "")]
DINHEIRO = [("pasta", "Pasta", ""), ("origem", "Origem", ""), ("tipo", "Tipo", ""), ("data", "Data", "data"), ("valor", "Valor", "reais"),
            ("grupo", "Ligação", ""), ("como_ligou", "Como foi ligado", ""), ("obs", "Observação", "")]
LINHA = [("pasta", "Pasta", ""), ("data", "Data", "data"), ("o_que", "O que", ""), ("descricao", "Descrição", ""), ("valor", "Valor", "reais"),
         ("situacao", "Situação", "")]
REQUISICOES = [("pasta", "Pasta", ""), ("cadastrada_em", "Cadastro", "data"), ("tipo", "Tipo", ""), ("status", "Status", "")]
NOMES_FONTES = {"projuris/processos": "ProJuris (processos)", "projuris/andamentos": "ProJuris (andamentos)",
                "projuris/garantias": "ProJuris (garantias)", "projuris/liberacoes": "ProJuris (liberações)",
                "pbl/processos": "PBL", "planilha_judicializacao/acervo": "planilha (acervo)"}


def _observacao(d):
    """O que a pessoa precisa saber de um valor, em palavras."""
    r = lambda v: _fmt(v, "reais")  # noqa: E731
    partes = []
    if d["origem"] == "liberação" and d.get("garantia"):
        partes.append(f"libera {d['garantia']} de {_fmt(d['garantia_de'], 'data') or 'data não informada'}, {r(d['garantia_valor'])}")
        if d["soma"] and float(d["valor_lancado"] or 0) - float(d["valor"] or 0) >= 0.005:  # um vem exato, o outro não
            partes.append(f"lançada no ProJuris com {r(d['valor_lancado'])}, limitada ao valor da garantia")
    if d["origem"] in ficha_banco.CONFERIVEIS:
        partes.append(" · ".join(x for x in (d["classificacao"], d["tipo_bloqueio"]) if x))
    if d["origem"] == "garantia":
        partes.append(("liberada" + (f" ({r(d['valor_liberado'])})" if d["valor_liberado"] else "")) if d["liberada"]
                      else f"sem a marca de liberada, mas com {r(d['valor_liberado'])} liberado no ProJuris" if d["valor_liberado"] else "não liberada")
    if not d["soma"]:
        partes.append(f"não conta: {d['motivo_fora']}")
    elif d["origem"] in ficha_banco.CONFERIVEIS and not d["no_motor"]:
        partes.append("o painel não conta: repete outro lançamento ou é de um tipo que ele não usa")
    if d["fracao"] not in (None, 1):
        partes.append(f"parte de {r(d['valor_inteiro'])}")
    if d["data_a_conferir"]:
        partes.append("data a conferir")
    return "; ".join(x for x in partes if x)


def _do_banco(b, pessoais, rodada):
    """As partes da ficha que vêm do banco novo, prontas para a tela."""
    for n in b["numeros"]:
        n["numero"] = _mascara(n["numero"])
        n["outras"] = f"também está em outra(s) {n['qtd_pastas'] - 1} pasta(s)" if (n["qtd_pastas"] or 0) > 1 else ""
    for d in b["dinheiro"]:
        d["obs"] = _observacao(d)
        d["origem"] = ficha_banco.ORIGENS[d["origem"]]
    resumo = [{"origem": ficha_banco.ORIGENS[x["origem"]], "tipo": x["tipo"], "confere": x["origem"] in ficha_banco.CONFERIVEIS,
               "grupos": [(_fmt(x["grupos"][g][1], "reais"), x["grupos"][g][0]) for g in ficha_banco.GRUPOS],
               "painel": _fmt(x["grupos"]["painel"][1], "reais")} for x in b["resumo"]]
    quando = b["carregada_em"]
    return {"resumo": resumo, "carregada_em": quando.strftime("%d/%m/%Y %H:%M") if isinstance(quando, dt.datetime) else str(quando)[:16],
            "outra_rodada": b["rodada"] != rodada, "cortada": b["total_da_linha"] - len(b["linha"]),
            "dinheiro": _tabela("Todo o dinheiro, valor por valor", b["dinheiro"], DINHEIRO, pessoais, "Nenhum valor nesta pasta."),
            "linha": _tabela("Linha do tempo", b["linha"], LINHA, pessoais, "Nenhum andamento nem valor nesta pasta."),
            "numeros": _tabela("Números do processo", b["numeros"], NUMEROS, pessoais, "Nenhum número ligado a esta pasta."),
            "requisicoes": _tabela("Requisições", b["requisicoes"], REQUISICOES, pessoais, "Nenhuma requisição nesta pasta.")}


@never_cache
@permission_required("contas.buscar_processos", raise_exception=True)
def ficha(request, chave):
    if not request.user.has_perm("contas.ver_dados_pessoais"):
        # a ficha é por processo: até as categorias (objeto, área, tipo de solicitação) podem revelar a condição de saúde,
        # então só quem pode ver dados pessoais abre (como no painel, que para os outros só tem totais)
        raise PermissionDenied("A ficha do processo exige a permissão de ver dados pessoais.")
    if not re.fullmatch(r"\d{1,80}", chave):
        raise Http404
    pasta = _rodada()
    if pasta is None:
        return render(request, "motor/busca.html", {"sem_rodada": True, "termo": ""})
    con = consulta.abrir(pasta)
    try:
        f = consulta.ficha(con, chave)
    finally:
        con.close()
    if f is None:
        raise Http404("Processo não encontrado nas bases da última rodada.")
    banco = ficha_banco.ler(chave, f["pastas"])  # None: sem o banco novo, valem as tabelas da base de consulta
    pes = request.user.has_perm("contas.ver_dados_pessoais")
    registrar(request, RegistroAuditoria.Evento.FICHA, processo=chave, rodada=pasta.name)
    br = lambda v: "/".join(reversed(v.split("-")))  # noqa: E731
    datas = {NOMES_FONTES[k]: br(v) for k, v in f["fontes"].items() if k in NOMES_FONTES}
    if banco:  # garantias e liberações vêm das tabelas novas: a data é a delas
        for base, nome in (("pj_garantia", "ProJuris (garantias)"), ("pj_liberacao", "ProJuris (liberações)")):
            if base in banco["datas"]:
                datas[nome] = _fmt(str(banco["datas"][base])[:10], "data")
    plan = [v for k, v in f["fontes"].items() if k.startswith("planilha_judicializacao/") and k != "planilha_judicializacao/acervo"]
    if plan:
        datas["planilha (abas de casos)"] = br(max(plan))
    ctx = {
        "numero": _mascara(chave), "avisos": f["avisos"], "chave": chave, "pastas": ", ".join(f["pastas"]),
        "pessoais": pes,
        "processos": [_campos(p, PROCESSO, pes) for p in f["processos"]],
        "motor": [_campos(m, MOTOR, pes) for m in f["motor"]],
        "foto": _fmt(f["motor_meta"]["foto"], "data"), "gerado": f["motor_meta"]["gerado"],
        "banco": _do_banco(banco, pes, pasta.name) if banco else None,
        "tabelas": ([] if banco else [
            _tabela("Bloqueios e garantias (ProJuris)", f["garantias"], GARANTIAS, pes),
            _tabela("Liberações (ProJuris)", f["liberacoes"], LIBERACOES, pes)]) + [
            _tabela(f"Últimos andamentos (ProJuris, até {consulta.ANDAMENTOS_POR_PASTA} por pasta)", f["andamentos"], ANDAMENTOS, pes),
            _tabela("PBL: processo", f["pbl"], PBL_PROC, pes, "Processo não encontrado na PBL."),
            _tabela("PBL: liminares", f["pbl_liminares"], PBL_LIM, pes),
            _tabela("PBL: bloqueios", f["pbl_bloqueios"], PBL_BLQ, pes),
            _tabela("Planilha da Judicialização", f["planilha"], PLANILHA, pes, "Nenhuma linha da planilha com este número. O painel também liga pelo processo pai ou pelo número do bloqueio, por isso a situação na planilha pode aparecer acima."),
            _tabela("Planilha da Judicialização: acervo", f["acervo"], ACERVO, pes, "Processo não está no acervo."),
        ],
        "datas": sorted(datas.items()),
    }
    return render(request, "motor/ficha.html", ctx)
