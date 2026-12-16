"""Tela de usuários do administrador, com registro de toda mudança de usuário ou perfil."""
from django.contrib import admin
from django.contrib.auth.admin import GroupAdmin, UserAdmin
from django.contrib.auth.models import Group, User

from auditoria.models import RegistroAuditoria, registrar


def _perfis(user):
    return sorted(user.groups.values_list("name", flat=True)) if user.pk else []


class _SoAdministradores:
    def has_module_permission(self, request):
        return request.user.has_perm("contas.administrar_usuarios")

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("contas.administrar_usuarios")

    def has_add_permission(self, request):
        return request.user.has_perm("contas.administrar_usuarios")

    def has_change_permission(self, request, obj=None):
        return request.user.has_perm("contas.administrar_usuarios")

    def has_delete_permission(self, request, obj=None):
        return False  # usuário não é apagado: é desativado (mantém a trilha)


admin.site.unregister(User)
admin.site.unregister(Group)


def _situacao(user):
    return {"ativo": user.is_active, "entra_na_administracao": user.is_staff,
            "administrador_tecnico": user.is_superuser, "perfis": _perfis(user)}


@admin.register(User)
class UsuarioAdmin(_SoAdministradores, UserAdmin):
    """Acesso só por perfil: sem permissões avulsas nem administrador técnico pela tela (evita acesso fora do perfil)."""
    list_display = ("username", "first_name", "last_name", "email", "is_active", "last_login")
    list_filter = ("is_active", "groups")
    fieldsets = (
        (None, {"fields": ("username", "password")}),
        ("Dados", {"fields": ("first_name", "last_name", "email")}),
        ("Acesso", {"fields": ("is_active", "is_staff", "groups")}),
        ("Datas", {"fields": ("last_login", "date_joined")}),
    )
    readonly_fields = ("last_login", "date_joined")

    # usuários são criados e alterados só na tela "Usuários" do JudHub, que tem as travas (último Administrador,
    # o próprio usuário, perfil único, senha provisória). Aqui fica só a consulta.
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def save_model(self, request, obj, form, change):
        antes = _situacao(User.objects.get(pk=obj.pk)) if change else {}
        super().save_model(request, obj, form, change)
        request._judhub_alvo = (obj, antes, change)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        obj, antes, mudou = request._judhub_alvo
        registrar(request, RegistroAuditoria.Evento.USUARIO_PERFIL, alvo=obj.get_username(),
                  acao="alterou" if mudou else "criou", antes=antes, depois=_situacao(obj))

    def user_change_password(self, request, id, form_url=""):
        resposta = super().user_change_password(request, id, form_url)
        if request.method == "POST" and resposta.status_code == 302:
            alvo = User.objects.get(pk=id)
            registrar(request, RegistroAuditoria.Evento.USUARIO_PERFIL, alvo=alvo.get_username(), acao="trocou a senha")
        return resposta


@admin.register(Group)
class PerfilAdmin(_SoAdministradores, GroupAdmin):
    def has_add_permission(self, request):
        return False  # perfis novos só por PR (contas/perfis.py)

    def has_change_permission(self, request, obj=None):
        return False  # permissões dos perfis só mudam por PR
