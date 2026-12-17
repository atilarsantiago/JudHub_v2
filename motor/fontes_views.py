"""Tela "Fontes de dados" (só para quem tem contas.administrar_fontes): onde o motor busca cada base e de quanto em quanto
tempo confere. Toda mudança vai para o registro de auditoria."""
from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import permission_required
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.cache import never_cache

from auditoria.models import RegistroAuditoria, registrar

from . import atualizacao, fontes
from .management.commands.agendador import agendador_vivo
from .models import Conferencia, Fonte
from .projuris_api import NOME_FONTE as NOME_API
from .projuris_api import NOME_RELEITURA

pode = permission_required("contas.administrar_fontes", raise_exception=True)
CAMPOS = ["nome", "tipo", "formato", "caminho", "padrao", "intervalo_min", "ativa"]


class FonteForm(forms.ModelForm):
    class Meta:
        model = Fonte
        fields = CAMPOS
        widgets = {"caminho": forms.TextInput(attrs={"style": "width:100%"})}

    def clean_intervalo_min(self):
        v = self.cleaned_data["intervalo_min"]
        if not 5 <= v <= 7 * 24 * 60:
            raise forms.ValidationError("Use de 5 minutos a 7 dias.")
        return v

    def clean(self):
        d = super().clean()
        if d.get("formato") == Fonte.Formato.DIARIOS and d.get("tipo") != Fonte.Tipo.PBL:
            raise forms.ValidationError("Relatórios diários existem só para a PBL.")
        # duas fontes ativas do mesmo tipo e formato gravariam no mesmo lugar e uma desfaria a outra
        if d.get("ativa") and d.get("tipo") and d.get("formato"):
            outras = Fonte.objects.filter(ativa=True, tipo=d["tipo"], formato=d["formato"])
            if self.instance.pk:
                outras = outras.exclude(pk=self.instance.pk)
            if outras.exists():
                raise forms.ValidationError(f"Já há uma fonte ativa desse tipo e formato ({outras.first().nome}). "
                                            "Desative aquela ou altere o caminho dela.")
        return d

    def clean_caminho(self):
        c = self.cleaned_data["caminho"].strip().strip('"')
        if not fontes.caminho_permitido(c, self.data.get("formato")):
            raise forms.ValidationError("A fonte não pode ficar dentro da pasta de dados do FarolJud (é onde ele grava).")
        return c


def _situacao(f):
    return {c: str(getattr(f, c)) for c in CAMPOS}


@never_cache
@pode
def lista(request):
    agora = timezone.now()
    return render(request, "motor/fontes.html", {
        "fontes": Fonte.objects.all(), "agora": agora, "agendador": agendador_vivo(), "rodando": atualizacao.ler_trava(),
        # o "ocupado" do ProJuris pela API se repete de hora em hora enquanto a extração da outra frente roda: fica de fora
        "conferencias": Conferencia.objects.exclude(resultado="sem_mudanca")
                                           .exclude(fonte_nome__in=(NOME_API, NOME_RELEITURA),
                                                    resultado__in=("ocupado", "incompleto", "iniciada", "adiada"))[:30],
        "area": fontes.area_pronta(), "publicando": fontes.publicacao_pendente(),
    })


@never_cache
@pode
def editar(request, pk=None):
    fonte = get_object_or_404(Fonte, pk=pk) if pk else None
    # antes de validar: a validação do formulário já escreve os valores novos na instância
    antes = _situacao(fonte) if fonte else {}
    form = FonteForm(request.POST or None, instance=fonte)
    if request.method == "POST" and request.POST.get("acao") == "conferir" and fonte:
        fonte.proxima = timezone.now()  # o agendador confere na próxima passada (até 1 minuto)
        fonte.save(update_fields=["proxima"])
        registrar(request, RegistroAuditoria.Evento.FONTE, alvo=f"fonte {fonte.nome}", acao="pediu conferência agora")
        messages.success(request, f"{fonte.nome}: será conferida em até 1 minuto.")
        return redirect("motor:fontes")
    if request.method == "POST" and form.is_valid():
        # mudou de onde vem (caminho, padrão, tipo ou formato): confere do zero, já
        mudou_origem = fonte is not None and any(str(form.cleaned_data[c]) != antes[c]
                                                 for c in ("caminho", "padrao", "tipo", "formato"))
        f = form.save(commit=False)
        campos = list(CAMPOS)
        if fonte is None or mudou_origem:
            f.assinatura, f.proxima, f.situacao, f.erro = {}, timezone.now(), Fonte.Situacao.NOVA, ""
            campos += ["assinatura", "proxima", "situacao", "erro"]
        if fonte is None:
            f.save()
        else:
            f.save(update_fields=campos)  # não passa por cima do que o agendador grava (aguardando, assinatura...)
        registrar(request, RegistroAuditoria.Evento.FONTE, alvo=f"fonte {f.nome}",
                  acao="alterou fonte de dados" if fonte else "criou fonte de dados", antes=antes, depois=_situacao(f))
        messages.success(request, f"Fonte {f.nome} gravada.")
        return redirect("motor:fontes")
    return render(request, "motor/fonte_editar.html", {"form": form, "fonte": fonte})
