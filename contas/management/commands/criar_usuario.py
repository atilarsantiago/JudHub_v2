"""Cria um usuário com um perfil. Uso: python manage.py criar_usuario LOGIN "Nome" --perfil Administrador
A senha é pedida na tela (não aparece e não fica no histórico do terminal)."""
import getpass

from django.contrib.auth.models import Group, User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from auditoria.models import RegistroAuditoria, registrar
from contas.perfis import ADMINISTRADOR, PERMISSOES_POR_PERFIL


class Command(BaseCommand):
    help = "Cria um usuário do FarolJud com um perfil"

    def add_arguments(self, parser):
        parser.add_argument("login")
        parser.add_argument("nome", nargs="?", default="")
        parser.add_argument("--perfil", required=True, choices=list(PERMISSOES_POR_PERFIL))

    def handle(self, login, nome, perfil, **opcoes):
        login = User.normalize_username(login.strip())  # mesma forma que será gravada
        if User.objects.filter(username__iexact=login).exists():
            raise CommandError(f"Já existe o usuário {login}.")
        senha = getpass.getpass("Senha (mínimo 8 caracteres): ")
        if senha != getpass.getpass("Repita a senha: "):
            raise CommandError("As senhas não conferem.")
        try:
            validate_password(senha)
        except ValidationError as e:
            raise CommandError(" ".join(e.messages))
        partes = nome.split(" ", 1)
        u = User.objects.create_user(login, password=senha, first_name=partes[0],
                                     last_name=partes[1] if len(partes) > 1 else "")
        u.groups.add(Group.objects.get(name=perfil))
        if perfil == ADMINISTRADOR:
            u.is_staff = True  # entra na tela de administração
            u.save(update_fields=["is_staff"])
        registrar(None, RegistroAuditoria.Evento.USUARIO_PERFIL, usuario_nome="(terminal)",
                  alvo=login, acao="criou", depois={"perfis": [perfil], "ativo": True})
        self.stdout.write(self.style.SUCCESS(f"Usuário {login} criado com o perfil {perfil}."))
