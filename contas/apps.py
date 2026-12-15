from django.apps import AppConfig


class ContasConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "contas"
    verbose_name = "Contas e perfis"

    def ready(self):
        from . import sinais  # noqa: F401  (liga os registros de entrada, saída e senha errada)
