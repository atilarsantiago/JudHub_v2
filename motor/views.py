"""Telas do motor: Painel gerencial (versão interna ou externa, conforme o perfil), download do HTML e atualização dos dados."""
import datetime as dt
import re

from django.contrib.auth.decorators import permission_required
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.clickjacking import xframe_options_sameorigin

from auditoria.models import RegistroAuditoria, registrar

from . import atualizacao, base_projuris, mudancas, painel


def _versao(user):
    """Quem pode ver dados pessoais vê a versão interna; os demais (Gestão), a externa SÓ COM TOTAIS (sem dados por caso)."""
    return "interna" if user.has_perm("contas.ver_dados_pessoais") else "externa"


def _arquivo(pasta, versao):
    """Arquivo da versão; a externa é conferida na hora de servir (nunca vai com scripts ou dados por caso)."""
    arq = pasta / (painel.ARQ_INTERNO if versao == "interna" else painel.ARQ_EXTERNO)
    if versao == "externa" and painel.problema_da_externa(arq.read_text(encoding="utf-8")):
        raise PermissionDenied("A versão externa desta rodada não passou na conferência. Peça uma nova atualização dos dados.")
    return arq


@never_cache
@permission_required("contas.ver_paineis", raise_exception=True)
def painel_pagina(request):
    pasta = painel.ultima_rodada()
    contexto = {"versao": _versao(request.user), "rodada": None, "andamento": andamento_agora()}
    if pasta is not None:
        r = painel.resumo(pasta)
        contexto.update(rodada=pasta.name, mudancas=mudancas.para_tela(pasta), datas_bases=painel.datas_bases(r),
                        gerado=r.get("resumo_do_motor", {}).get("gerado", ""))
    return render(request, "motor/painel.html", contexto)


@never_cache
@xframe_options_sameorigin
@permission_required("contas.ver_paineis", raise_exception=True)
def painel_conteudo(request):
    """O HTML do painel em si (aberto dentro da página do JudHub). Sem rodada pronta, a página explica o que fazer."""
    pasta = painel.rodada_pedida(request.GET.get("rodada"))
    if pasta is None:
        return render(request, "motor/sem_rodada.html", status=404)
    resposta = FileResponse(open(_arquivo(pasta, _versao(request.user)), "rb"), content_type="text/html; charset=utf-8")
    # isolado também quando aberto direto no navegador (fora do quadro): sem acesso à sessão do JudHub
    resposta["Content-Security-Policy"] = "sandbox allow-scripts allow-downloads allow-popups"
    return resposta


@never_cache
@permission_required("contas.ver_paineis", raise_exception=True)
@permission_required("contas.exportar", raise_exception=True)
def painel_baixar(request):
    """Baixa o mesmo arquivo da versão que a pessoa vê. Fica registrado como exportação."""
    pasta = painel.rodada_pedida(request.GET.get("rodada"))
    if pasta is None:
        return render(request, "motor/sem_rodada.html", status=404)
    versao = _versao(request.user)
    if versao == "interna" and not request.user.has_perm("contas.exportar_com_nomes"):
        # a versão interna tem textos livres que podem ter nome de pessoa: só com a permissão de exportar com nomes
        raise PermissionDenied("Seu perfil não pode exportar o painel com casos identificados.")
    arq = _arquivo(pasta, versao)
    data = painel.resumo(pasta).get("resumo_do_motor", {}).get("bases", {}).get("projuris/andamentos", "")
    nome = f"Painel gerencial da Judicialização{' - versão externa só com totais' if versao == 'externa' else ''}" \
           f"{' - ' + data if data else ''}.html"
    resposta = FileResponse(open(arq, "rb"), as_attachment=True, filename=nome, content_type="text/html; charset=utf-8")
    registrar(request, RegistroAuditoria.Evento.EXPORTACAO, relatorio="painel gerencial", versao=versao, rodada=pasta.name)
    return resposta


# ----------------------------------------------------------------------------------------------------------------------
# Atualizar os dados (permissão carregar_bases)

def andamento_agora():
    """Atualização pedida ou rodando agora e a última rodada pronta (para o aviso do Início e do painel)."""
    from .management.commands.agendador import agendador_vivo
    trava = atualizacao.ler_trava()
    # agendador parado (ou antigo): o pedido não seria atendido
    pedido = atualizacao.ler_pedido() if (agendador_vivo() or {}).get("atende_pedidos") else None
    if trava and "conferindo" in str(trava.get("usuario", "")):
        trava = None
    pasta = painel.ultima_rodada()
    fase = "rodando" if trava else "pedido" if pedido else ""
    # o painel sai alguns segundos antes do fim da rodada (falta carregar o banco e a comparação)
    if trava and pasta is not None and pasta.name[:17] >= re.sub(r"[:]", "", str(trava.get("desde") or "9")).replace("T", "_")[:17]:
        fase = "terminando"
    hora = str((trava or {}).get("desde") or (pedido or {}).get("quando") or "")[11:16]
    texto = {"rodando": f"Atualização em andamento{', começou às ' + hora if hora else ''}. Em geral leva até 25 minutos; até lá, vale o painel anterior.",
             "terminando": "Painel novo quase pronto: terminando a comparação com o anterior.",
             "pedido": f"Atualização pedida às {hora}: buscando os dados novos antes de refazer o painel."}.get(fase, "")
    d = {"fase": fase, "texto": texto, "rodada": "", "pronto_em": "", "pronto_dia": ""}
    if pasta is not None:
        fim = str(painel.resumo(pasta).get("concluida_em", ""))
        d.update(rodada=pasta.name, pronto_em=fim[11:16], pronto_dia=f"{fim[8:10]}/{fim[5:7]}" if fim else "")
    return d


@never_cache
@permission_required("contas.ver_paineis", raise_exception=True)
def andamento(request):
    return JsonResponse(andamento_agora())


def situacao_dos_dados():
    """Data das bases e da última rodada pronta, para a página inicial e a de atualização."""
    pasta = painel.ultima_rodada()
    if pasta is None:
        return {"rodada": None}
    r = painel.resumo(pasta)
    concluida = r.get("concluida_em", "")
    return {"rodada": pasta.name, "datas_bases": painel.datas_bases(r), "gerado": r.get("resumo_do_motor", {}).get("gerado", ""),
            "tabelas_ia": r.get("tabelas_ia"), "mudancas": mudancas.para_tela(pasta), "base_projuris": base_projuris.para_tela(pasta),
            "concluida": dt.datetime.fromisoformat(concluida) if concluida else None}


def _ultima_tentativa():
    reg = RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.RODADA_MOTOR,
                                           detalhe__comando="rodar_motor").order_by("-quando", "-id").first()
    if reg is None:
        return None
    return {"quando": reg.quando, "quem": reg.usuario_nome, "resultado": reg.detalhe.get("resultado"),
            "erro": reg.detalhe.get("erro", ""), "duracao": reg.detalhe.get("duracao_s")}


@never_cache
@permission_required("contas.carregar_bases", raise_exception=True)
def atualizar(request):
    aviso = None
    if request.method == "POST":
        from .management.commands.agendador import agendador_vivo
        trava = atualizacao.ler_trava()
        if trava and "conferindo" not in str(trava.get("usuario", "")):
            aviso = "Já há uma atualização em andamento."
        elif (agendador_vivo() or {}).get("atende_pedidos"):
            # atualização completa: o agendador confere todas as fontes e depois roda o motor em nome de quem pediu
            from .models import Fonte
            from django.utils import timezone
            atualizacao.pedir(request.user.get_username())
            Fonte.objects.filter(ativa=True).update(proxima=timezone.now())
            return redirect("motor:atualizar")
        else:
            atualizacao.apagar_pedido()  # pedido de quando o agendador estava ligado: sem ele, não seria atendido
            try:  # atualização automática desligada: roda o motor com as bases como estão (a página avisa)
                atualizacao.iniciar(request.user.get_username())
                return redirect("motor:atualizar")
            except atualizacao.JaRodando as e:
                aviso = str(e)
    from .management.commands.agendador import agendador_vivo
    trava = atualizacao.ler_trava()
    conferindo = bool(trava) and "conferindo" in str(trava.get("usuario", ""))
    vivo = agendador_vivo()
    ligado = vivo is not None
    pedidos = bool((vivo or {}).get("atende_pedidos"))
    return render(request, "motor/atualizar.html", {
        "rodando": None if conferindo else trava, "conferindo": conferindo,
        "pedido": atualizacao.ler_pedido() if pedidos else None,  # agendador parado (ou antigo): não seria atendido
        "agendador": ligado, "aviso": aviso, "ultima": _ultima_tentativa(), "projuris_api": _situacao_api(),
        "pulso": _situacao_pulso(), "rotina": _situacao_rotina(), "andamento": andamento_agora(),
        **situacao_dos_dados()})


def _situacao_rotina():
    from .management.commands.agendador import situacao_rotina
    try:
        return situacao_rotina()
    except Exception:  # a tela de atualização não depende disso
        return None


def _situacao_pulso():
    from . import ia_tabelas
    try:
        return ia_tabelas.situacao_pulso()
    except Exception:  # a tela de atualização não depende disso
        return None


def _situacao_api():
    from . import projuris_api, projuris_api_motor
    try:
        s = projuris_api.situacao()
        s["no_motor"] = projuris_api_motor.situacao_no_motor()
        return s
    except Exception:  # a tela de atualização não depende disso
        return None


@never_cache
@permission_required("contas.administrar_fontes", raise_exception=True)
def projuris_api_pausa(request):
    """Pausa ou retoma toda chamada do FarolJud ao ProJuris (busca de hora em hora, antes da rodada, Atualizar e releitura
    de madrugada). O resto do FarolJud (planilha, PBL, motor) segue; o motor usa a última base."""
    from auditoria.models import RegistroAuditoria, registrar

    from . import projuris_api
    if request.method == "POST" and request.POST.get("pausar") in ("1", "0"):
        pausar = request.POST["pausar"] == "1"
        projuris_api.pausar(pausar, request.user.get_username())
        registrar(request, RegistroAuditoria.Evento.FONTE, acao="projuris_api_pausa", pausado=pausar)
    return redirect("motor:atualizar")


@never_cache
@permission_required("contas.administrar_fontes", raise_exception=True)
def projuris_api_no_motor(request):
    """Liga ou desliga o uso da base da API do ProJuris (garantias e liberações) no motor. Vale a partir da próxima
    rodada; a cada rodada a conversão é conferida com as prontas e, se falhar, o motor usa as prontas."""
    from auditoria.models import RegistroAuditoria, registrar

    from . import projuris_api_motor
    parte = request.POST.get("parte") if request.POST.get("parte") in ("processos", "andamentos", "requisicoes", "foto") else "financeiro"
    if request.method == "POST" and request.POST.get("ligar") in ("1", "0"):
        ligar = request.POST["ligar"] == "1"
        projuris_api_motor.ligar(ligar, request.user.get_username(), parte)
        registrar(request, RegistroAuditoria.Evento.FONTE, acao="projuris_api_no_motor", ligado=ligar, parte=parte)
    return redirect("motor:atualizar")
