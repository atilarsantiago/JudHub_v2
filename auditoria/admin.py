from django.contrib import admin

from .models import RegistroAuditoria


@admin.register(RegistroAuditoria)
class RegistroAuditoriaAdmin(admin.ModelAdmin):
    """Tela do administrador: só consulta, com filtros por usuário, data e evento."""
    list_display = ("quando", "usuario_nome", "evento", "externo", "origem_ip", "detalhe")
    list_filter = ("evento", "externo", "quando")
    search_fields = ("usuario_nome", "detalhe")
    date_hierarchy = "quando"
    readonly_fields = [f.name for f in RegistroAuditoria._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False

    def has_module_permission(self, request):
        return request.user.has_perm("contas.ver_auditoria")

    def has_view_permission(self, request, obj=None):
        return request.user.has_perm("contas.ver_auditoria")
