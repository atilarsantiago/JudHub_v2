"""Tela "Usuários" (só para quem tem administrar_usuarios), "Trocar minha senha" (todo usuário) e "Esqueci minha senha"
(pública). Senhas nunca aparecem na tela nem no registro de auditoria."""
import os

from django import forms
from django.contrib import messages
from django.contrib.auth import update_session_auth_hash
from django.contrib.auth.decorators import login_not_required, permission_required
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth.models import Group, User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.cache import never_cache
from django.views.decorators.debug import sensitive_post_parameters

from auditoria.models import RegistroAuditoria, registrar

from .models import SenhaProvisoria, TentativasLogin
from .perfis import ADMINISTRADOR, PERMISSOES_POR_PERFIL

PERFIS = list(PERMISSOES_POR_PERFIL)
pode_administrar = permission_required("contas.administrar_usuarios", raise_exception=True)
# senhas digitadas nunca aparecem num relatório de erro
esconde_senhas = sensitive_post_parameters("senha", "senha2", "old_password", "new_password1", "new_password2")


def _perfil(u):
    nomes = [g.name for g in u.groups.all()]
    return nomes[0] if len(nomes) == 1 else ", ".join(sorted(nomes))


def _situacao(u):
    return {"ativo": u.is_active, "perfis": sorted(u.groups.values_list("name", flat=True)),
            "entra_na_administracao": u.is_staff}


def _admins_ativos():
    return User.objects.filter(is_active=True, groups__name=ADMINISTRADOR).distinct()


def _aplicar_perfil(u, perfil):
    u.groups.set([Group.objects.get(name=perfil)])
    u.is_staff = perfil == ADMINISTRADOR  # só o Administrador entra na tela de administração (registro de auditoria)
    u.save(update_fields=["is_staff"])


class SenhaDupla(forms.Form):
    senha = forms.CharField(label="Senha provisória", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
                            strip=False, min_length=8)
    senha2 = forms.CharField(label="Repita a senha", widget=forms.PasswordInput(attrs={"autocomplete": "new-password"}),
                             strip=False)

    def clean(self):
        d = super().clean()
        if d.get("senha") and d.get("senha") != d.get("senha2"):
            raise ValidationError("As senhas não conferem.")
        if d.get("senha"):
            try:
                validate_password(d["senha"], getattr(self, "usuario", None))
            except ValidationError as e:
                self.add_error("senha", e)
        return d


class NovoUsuario(SenhaDupla):
    login = forms.CharField(label="Login", max_length=150)
    nome = forms.CharField(label="Nome completo", max_length=150)  # cabe no nome e no sobrenome do usuário
    perfil = forms.ChoiceField(label="Perfil", choices=[(p, p) for p in PERFIS])
    field_order = ["login", "nome", "perfil", "senha", "senha2"]

    def clean_login(self):
        login = User.normalize_username(self.cleaned_data["login"].strip())  # mesma forma que será gravada
        if len(login) > 150:
            raise ValidationError("Login longo demais.")
        try:
            User.username_validator(login)
        except ValidationError:
            raise ValidationError("Use só letras, números e . @ + - _ (sem espaços).")
        if User.objects.filter(username__iexact=login).exists():
            raise ValidationError("Já existe um usuário com esse login.")
        return login


@never_cache
@pode_administrar
def lista(request):
    usuarios = User.objects.prefetch_related("groups").order_by("-is_active", "username")
    linhas = [{"u": u, "perfil": _perfil(u), "provisoria": hasattr(u, "senha_provisoria")} for u in usuarios]
    return render(request, "contas/usuarios.html", {"linhas": linhas})


@never_cache
@esconde_senhas
@pode_administrar
def novo(request):
    form = NovoUsuario(request.POST or None)
    if request.method == "POST" and form.is_valid():
        d = form.cleaned_data
        partes = d["nome"].strip().split(" ", 1)
        try:
          with transaction.atomic():
            u = User.objects.create_user(d["login"], password=d["senha"], first_name=partes[0],
                                         last_name=partes[1] if len(partes) > 1 else "")
            _aplicar_perfil(u, d["perfil"])
            SenhaProvisoria.marcar(u)
            registrar(request, RegistroAuditoria.Evento.USUARIO_PERFIL, alvo=u.username, acao="criou",
                      depois=_situacao(u))
        except IntegrityError:  # outro administrador criou o mesmo login ao mesmo tempo
            form.add_error("login", "Já existe um usuário com esse login.")
            return render(request, "contas/usuario_novo.html", {"form": form})
        messages.success(request, f"Usuário {u.username} criado. Passe a senha provisória pessoalmente.")
        return redirect("contas:usuarios")
    return render(request, "contas/usuario_novo.html", {"form": form})


@never_cache
@esconde_senhas
@pode_administrar
def editar(request, pk):
    u = get_object_or_404(User, pk=pk)
    senha_form = SenhaDupla()
    if request.method == "POST":
        acao = request.POST.get("acao")
        with transaction.atomic():
            # trava os administradores ativos: duas mudanças ao mesmo tempo não tiram o último
            list(User.objects.select_for_update().filter(groups__name=ADMINISTRADOR, is_active=True))
            u = User.objects.select_for_update().get(pk=pk)
            antes = _situacao(u)  # lido já com a trava
            erro, feito = _acao(request, u, acao)
            if not erro and feito:
                registrar(request, RegistroAuditoria.Evento.USUARIO_PERFIL, alvo=u.username, acao=feito,
                          antes=antes, depois=_situacao(u))
        if erro:
            if isinstance(erro, forms.Form):
                senha_form = erro
            else:
                messages.error(request, erro)
        else:
            messages.success(request, f"{u.username}: {feito}.")
            return redirect("contas:usuario", pk=u.pk)
    return render(request, "contas/usuario_editar.html",
                  {"alvo": u, "perfil": _perfil(u), "perfis": PERFIS, "senha_form": senha_form,
                   "provisoria": SenhaProvisoria.objects.filter(usuario=u).exists(), "eu": u.pk == request.user.pk})


def _acao(request, u, acao):
    """Devolve (erro, descrição do que foi feito). O erro pode ser um texto ou o formulário de senha com erros."""
    eu = u.pk == request.user.pk
    if u.is_superuser:
        return "Conta técnica do sistema: não é alterada por esta tela.", None
    admin_ativo = u.is_active and u.groups.filter(name=ADMINISTRADOR).exists()
    ultimo_admin = admin_ativo and _admins_ativos().exclude(pk=u.pk).count() == 0
    if acao == "desativar":
        if eu:
            return "Você não pode desativar o seu próprio usuário.", None
        if ultimo_admin:
            return "Este é o último Administrador ativo: ative ou crie outro antes.", None
        u.is_active = False
        u.save(update_fields=["is_active"])
        return None, "desativou"
    if acao == "ativar":
        u.is_active = True
        u.save(update_fields=["is_active"])
        return None, "ativou"
    if acao == "perfil":
        perfil = request.POST.get("perfil")
        if perfil not in PERFIS:
            return "Perfil inválido.", None
        if perfil != ADMINISTRADOR and (eu or ultimo_admin):
            return ("Você não pode tirar o perfil Administrador de si mesmo." if eu else
                    "Este é o último Administrador ativo: dê o perfil a outro usuário antes."), None
        _aplicar_perfil(u, perfil)
        return None, f"trocou o perfil para {perfil}"
    if acao == "senha":
        if eu:
            return 'Para a sua própria senha, use "Trocar minha senha" (no alto da página).', None
        f = SenhaDupla(request.POST)
        f.usuario = u
        if not f.is_valid():
            return f, None
        u.set_password(f.cleaned_data["senha"])
        u.save(update_fields=["password"])
        SenhaProvisoria.marcar(u)
        return None, "redefiniu a senha (provisória)"
    return "Ação desconhecida.", None


class TrocarSenhaForm(PasswordChangeForm):
    pass


@never_cache
@esconde_senhas
def trocar_senha(request):
    form = TrocarSenhaForm(request.user, request.POST or None)
    if request.method == "POST":
        # a senha atual errada conta como tentativa de login: o mesmo bloqueio temporário vale aqui
        tentativas = TentativasLogin.de(request.user.get_username())
        if tentativas.bloqueado():
            form.is_valid()
            form.errors.clear()
            form.add_error(None, "Muitas senhas erradas seguidas. Tente de novo em alguns minutos.")
            return render(request, "contas/trocar_senha.html", {"form": form})
        if not form.is_valid():
            if "old_password" in form.errors and tentativas.registrar_falha():
                registrar(request, RegistroAuditoria.Evento.BLOQUEIO, usuario_nome=request.user.get_username())
            return render(request, "contas/trocar_senha.html", {"form": form})
        TentativasLogin.limpar(request.user.get_username())
        form.save()
        update_session_auth_hash(request, form.user)  # continua logado
        SenhaProvisoria.objects.filter(usuario=request.user).delete()
        registrar(request, RegistroAuditoria.Evento.USUARIO_PERFIL, alvo=request.user.username,
                  acao="trocou a própria senha")
        messages.success(request, "Senha trocada.")
        return redirect("inicio")
    return render(request, "contas/trocar_senha.html", {"form": form})


@login_not_required
def esqueci_senha(request):
    # o contato fica no arquivo de configuração da máquina (fora do código e do GitHub)
    return render(request, "contas/esqueci_senha.html", {"contato": os.environ.get("JUDHUB_CONTATO_SENHA", "").strip()})

