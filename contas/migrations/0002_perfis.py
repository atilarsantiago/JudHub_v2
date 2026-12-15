"""Cria os 3 perfis do MVP com as permissões de contas/perfis.py."""
from django.contrib.auth.management import create_permissions
from django.db import migrations


def criar_perfis(apps, schema_editor):
    for config in apps.get_app_configs():
        config.models_module = True
        create_permissions(config, apps=apps, verbosity=0)
        config.models_module = None
    from contas.perfis import PERMISSOES_POR_PERFIL
    Group = apps.get_model("auth", "Group")
    Permission = apps.get_model("auth", "Permission")
    for nome, codigos in PERMISSOES_POR_PERFIL.items():
        grupo, _ = Group.objects.get_or_create(name=nome)
        grupo.permissions.set(Permission.objects.filter(content_type__app_label="contas", codename__in=codigos))


class Migration(migrations.Migration):
    dependencies = [
        ("contas", "0001_initial"),
        ("auth", "0012_alter_user_first_name_max_length"),
        ("contenttypes", "0002_remove_content_type_name"),
    ]
    operations = [migrations.RunPython(criar_perfis, migrations.RunPython.noop)]
