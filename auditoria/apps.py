from django.apps import AppConfig


class AuditoriaConfig(AppConfig):
    name = "auditoria"

    def ready(self):
        from judhub import verificacoes  # noqa: F401  (regra de segredos: ganchos do git ligados)
