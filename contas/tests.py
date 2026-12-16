"""Testes de login, bloqueio, perfis e registro de auditoria (não usam dados de processos)."""
import secrets
from django.contrib.auth.models import Group, User
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.test import TestCase, override_settings
from django.urls import reverse

from auditoria.models import RegistroAuditoria, RegistroImutavel
from contas.perfis import ADMINISTRADOR, ANALISTA, GESTAO

SENHA = "t" + secrets.token_urlsafe(12)  # gerada a cada rodada: nenhuma senha escrita no código
ERRADA = "e" + secrets.token_urlsafe(12)
NOVA = "n" + secrets.token_urlsafe(12)


def _usuario(login, perfil):
    u = User.objects.create_user(login, password=SENHA)
    u.groups.add(Group.objects.get(name=perfil))
    return u


class LoginTest(TestCase):
    def test_pagina_inicial_exige_login(self):
        r = self.client.get(reverse("inicio"))
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("contas:entrar"), r["Location"])

    def test_admin_login_passa_pela_mesma_tela(self):
        r = self.client.get("/administracao/login/")
        self.assertEqual(r.status_code, 302)
        self.assertIn(reverse("contas:entrar"), r["Location"])

    def test_entrar_e_registrar(self):
        _usuario("ana", GESTAO)
        r = self.client.post(reverse("contas:entrar"), {"username": "ana", "password": SENHA})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(RegistroAuditoria.objects.filter(evento="entrada", usuario_nome="ana").exists())

    def test_senha_minimo_8(self):
        with self.assertRaises(ValidationError):
            validate_password("abc1234")
        validate_password("abcdefgh")  # só letras serve
        validate_password("12345678")  # só números serve (decisão: sem outras exigências)

    @override_settings(CONTAS_MAX_TENTATIVAS=5, CONTAS_MINUTOS_BLOQUEIO=15)
    def test_bloqueio_depois_de_5_erros(self):
        _usuario("bia", GESTAO)
        for _ in range(5):
            self.client.post(reverse("contas:entrar"), {"username": "bia", "password": ERRADA})
        # com a senha certa, continua bloqueado
        r = self.client.post(reverse("contas:entrar"), {"username": "bia", "password": SENHA})
        self.assertEqual(r.status_code, 200)
        self.assertFalse("_auth_user_id" in self.client.session)
        self.assertTrue(RegistroAuditoria.objects.filter(evento="bloqueio", usuario_nome="bia").exists())

    def test_erro_some_depois_de_acertar(self):
        _usuario("caio", GESTAO)
        for _ in range(4):
            self.client.post(reverse("contas:entrar"), {"username": "caio", "password": ERRADA})
        r = self.client.post(reverse("contas:entrar"), {"username": "caio", "password": SENHA})
        self.assertEqual(r.status_code, 302)


class PerfisTest(TestCase):
    def test_permissoes(self):
        adm, ana, ges = _usuario("a1", ADMINISTRADOR), _usuario("a2", ANALISTA), _usuario("a3", GESTAO)
        self.assertTrue(adm.has_perm("contas.ver_auditoria"))
        self.assertFalse(ana.has_perm("contas.ver_auditoria"))
        self.assertTrue(ana.has_perm("contas.ver_dados_pessoais"))
        self.assertFalse(ges.has_perm("contas.ver_dados_pessoais"))
        self.assertFalse(ges.has_perm("contas.carregar_bases"))
        self.assertFalse(ges.has_perm("contas.exportar_com_nomes"))

    def test_gestao_nao_entra_na_administracao(self):
        u = _usuario("g1", GESTAO)
        u.is_staff = True
        u.save()
        self.client.force_login(u)
        r = self.client.get("/administracao/auth/user/")
        self.assertEqual(r.status_code, 403)

    def test_logado_sem_acesso_a_administracao_nao_entra_em_loop(self):
        u = _usuario("g2", ANALISTA)  # sem is_staff
        self.client.force_login(u)
        r = self.client.get("/administracao/", follow=True)
        self.assertEqual(r.status_code, 403)
        self.assertLess(len(r.redirect_chain), 3)
        self.assertNotContains(self.client.get(reverse("inicio")), reverse("admin:index"))

    def test_403_em_portugues_com_rodape(self):
        self.client.force_login(_usuario("g3", GESTAO))
        r = self.client.get("/administracao/login/")
        self.assertEqual(r.status_code, 403)
        self.assertContains(r, "Acesso negado", status_code=403)
        self.assertContains(r, "Uso interno", status_code=403)

    def test_administrador_logado_vai_para_administracao(self):
        u = _usuario("ad1", ADMINISTRADOR)
        u.is_staff = True
        u.save()
        self.client.force_login(u)
        r = self.client.get("/administracao/login/?next=/administracao/")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(r["Location"], "/administracao/")
        r = self.client.get("/administracao/login/?next=https://exemplo.invalido/")
        self.assertEqual(r["Location"], reverse("admin:index"))

    def test_next_para_o_proprio_login_nao_da_erro(self):
        self.client.force_login(_usuario("g4", GESTAO))
        r = self.client.get(reverse("contas:entrar") + "?next=" + reverse("contas:entrar"))
        self.assertEqual(r.status_code, 302)

    def test_paginas_de_erro_em_portugues(self):
        from django.test import Client
        r = Client(enforce_csrf_checks=True).post(reverse("contas:entrar"), {"username": "x", "password": "y"})
        self.assertContains(r, "A página expirou", status_code=403)
        self.assertContains(r, "Uso interno", status_code=403)
        self.client.force_login(_usuario("g5", GESTAO))
        r = self.client.get("/nao-existe/")
        self.assertContains(r, "Página não encontrada", status_code=404)

    def test_admin_login_mantem_destino(self):
        r = self.client.get("/administracao/login/?next=/administracao/")
        self.assertEqual(r.status_code, 302)
        self.assertTrue(r["Location"].endswith(reverse("contas:entrar") + "?next=/administracao/"))


class AuditoriaTest(TestCase):
    def test_registro_nao_altera_nem_apaga(self):
        reg = RegistroAuditoria.objects.create(usuario_nome="x", evento="busca")
        reg.detalhe = {"mudou": True}
        with self.assertRaises(RegistroImutavel):
            reg.save()
        with self.assertRaises(RegistroImutavel):
            reg.delete()
        with self.assertRaises(RegistroImutavel):
            RegistroAuditoria.objects.all().delete()
        with self.assertRaises(RegistroImutavel):
            RegistroAuditoria.objects.update(usuario_nome="y")


class CorrecoesDaAuditoriaTest(TestCase):
    @override_settings(CONTAS_MAX_TENTATIVAS=5, CONTAS_MINUTOS_BLOQUEIO=15)
    def test_bloqueio_vale_para_formas_unicode_equivalentes(self):
        _usuario("bia", GESTAO)
        for _ in range(5):
            self.client.post(reverse("contas:entrar"), {"username": "bia", "password": ERRADA})
        r = self.client.post(reverse("contas:entrar"), {"username": "ｂia", "password": SENHA})
        self.assertEqual(r.status_code, 200)
        self.assertFalse("_auth_user_id" in self.client.session)

    def test_banco_recusa_alterar_registro(self):
        from django.db import connection, transaction
        RegistroAuditoria.objects.create(usuario_nome="x", evento="busca")
        with self.assertRaises(Exception), transaction.atomic(), connection.cursor() as c:
            c.execute("UPDATE auditoria_registroauditoria SET usuario_nome='y'")
        with self.assertRaises(Exception), transaction.atomic(), connection.cursor() as c:
            c.execute("DELETE FROM auditoria_registroauditoria")

    def test_administrador_ve_auditoria_no_menu_e_troca_de_senha_registrada(self):
        adm = _usuario("adm", ADMINISTRADOR)
        adm.is_staff = True
        adm.save()
        alvo = _usuario("alvo", GESTAO)
        self.client.force_login(adm)
        r = self.client.get("/administracao/")
        self.assertContains(r, "Registros de auditoria")
        # a administração do Django só consulta; a senha é redefinida na tela "Usuários", com registro
        r = self.client.post(f"/administracao/auth/user/{alvo.pk}/password/",
                             {"password1": NOVA, "password2": NOVA, "usable_password": "true"})
        self.assertEqual(r.status_code, 403)
        r = self.client.post(reverse("contas:usuario", args=[alvo.pk]), {"acao": "senha", "senha": NOVA, "senha2": NOVA})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(RegistroAuditoria.objects.filter(evento="usuario_perfil",
                                                         detalhe__acao="redefiniu a senha (provisória)").exists())


# ----------------------------------------------------------------------------------------------------------------------
# Tela "Usuários", "Trocar minha senha" e "Esqueci minha senha"
from unittest import mock  # noqa: E402

from contas.models import SenhaProvisoria  # noqa: E402

SENHA_NOVA = "Prov-" + secrets.token_urlsafe(12)


class UsuariosTelaTest(TestCase):
    def setUp(self):
        self.admin = _usuario("u_admin", ADMINISTRADOR)
        self.admin.is_staff = True
        self.admin.save()
        self.client.force_login(self.admin)

    def _eventos(self):
        return list(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.USUARIO_PERFIL).order_by("id"))

    def test_so_administrador_ve_e_usa(self):
        for perfil in (ANALISTA, GESTAO):
            self.client.force_login(_usuario("u_" + perfil[:5].lower(), perfil))
            self.assertEqual(self.client.get(reverse("contas:usuarios")).status_code, 403)
            self.assertEqual(self.client.post(reverse("contas:usuario_novo"), {}).status_code, 403)
            self.assertEqual(self.client.post(reverse("contas:usuario", args=[self.admin.pk]), {"acao": "desativar"}).status_code, 403)
            self.assertNotContains(self.client.get(reverse("inicio")), reverse("contas:usuarios"))
        self.client.force_login(self.admin)
        r = self.client.get(reverse("contas:usuarios"))
        self.assertContains(r, "u_admin")
        self.assertContains(self.client.get(reverse("contas:usuario_novo")), "Senha provisória")
        outro = _usuario("u_visto", GESTAO)
        self.assertContains(self.client.get(reverse("contas:usuario", args=[outro.pk])), "Redefinir a senha")
        self.assertContains(self.client.get(reverse("contas:usuario", args=[self.admin.pk])), "Trocar minha senha")
        self.assertContains(self.client.get(reverse("contas:trocar_senha")), "Trocar a senha")
        self.assertContains(self.client.get(reverse("inicio")), reverse("contas:usuarios"))

    def test_cria_usuario_com_senha_provisoria_sem_registrar_a_senha(self):
        r = self.client.post(reverse("contas:usuario_novo"), {"login": "fulano", "nome": "Fulano de Tal", "perfil": GESTAO,
                                                              "senha": SENHA_NOVA, "senha2": SENHA_NOVA})
        self.assertRedirects(r, reverse("contas:usuarios"))
        u = User.objects.get(username="fulano")
        self.assertTrue(u.check_password(SENHA_NOVA))
        self.assertEqual(list(u.groups.values_list("name", flat=True)), [GESTAO])
        self.assertFalse(u.is_staff)
        self.assertEqual((u.first_name, u.last_name), ("Fulano", "de Tal"))
        self.assertTrue(SenhaProvisoria.objects.filter(usuario=u).exists())
        ev = self._eventos()[-1]
        self.assertEqual((ev.detalhe["alvo"], ev.detalhe["acao"]), ("fulano", "criou"))
        todos = str([e.detalhe for e in RegistroAuditoria.objects.all()])
        self.assertNotIn(SENHA_NOVA, todos)
        # aviso opcional na página inicial do novo usuário, que continua usando o sistema normalmente
        self.client.force_login(u)
        r = self.client.get(reverse("inicio"))
        self.assertContains(r, "senha provisória")
        self.assertNotEqual(self.client.get(reverse("motor:painel")).status_code, 302)  # não é levado à troca

    def test_recusa_login_repetido_senhas_diferentes_e_senha_fraca(self):
        _usuario("ciclano", GESTAO)
        base = {"nome": "X Y", "perfil": GESTAO}
        for dados in ({"login": "CICLANO", "senha": SENHA_NOVA, "senha2": SENHA_NOVA},
                      {"login": "beltrano", "senha": SENHA_NOVA, "senha2": SENHA_NOVA + "x"},
                      {"login": "beltrano", "senha": SENHA_NOVA[:7], "senha2": SENHA_NOVA[:7]},
                      {"login": "com espaco", "senha": SENHA_NOVA, "senha2": SENHA_NOVA}):
            r = self.client.post(reverse("contas:usuario_novo"), {**base, **dados})
            self.assertEqual(r.status_code, 200, dados["login"])
        self.assertFalse(User.objects.filter(username__in=["beltrano", "com espaco"]).exists())

    def test_ativar_desativar_trocar_perfil_e_redefinir_senha(self):
        u = _usuario("alvo", GESTAO)
        url = reverse("contas:usuario", args=[u.pk])
        self.client.post(url, {"acao": "desativar"})
        u.refresh_from_db()
        self.assertFalse(u.is_active)
        self.client.post(url, {"acao": "ativar"})
        self.client.post(url, {"acao": "perfil", "perfil": ADMINISTRADOR})
        u.refresh_from_db()
        self.assertTrue(u.is_active)
        self.assertTrue(u.is_staff)
        self.assertEqual(list(u.groups.values_list("name", flat=True)), [ADMINISTRADOR])
        self.client.post(url, {"acao": "perfil", "perfil": ANALISTA})
        u.refresh_from_db()
        self.assertFalse(u.is_staff)
        self.client.post(url, {"acao": "senha", "senha": SENHA_NOVA, "senha2": SENHA_NOVA})
        u.refresh_from_db()
        self.assertTrue(u.check_password(SENHA_NOVA))
        self.assertTrue(SenhaProvisoria.objects.filter(usuario=u).exists())
        acoes = [e.detalhe["acao"] for e in self._eventos()]
        self.assertEqual(acoes, ["desativou", "ativou", f"trocou o perfil para {ADMINISTRADOR}",
                                 f"trocou o perfil para {ANALISTA}", "redefiniu a senha (provisória)"])
        self.assertNotIn(SENHA_NOVA, str([e.detalhe for e in RegistroAuditoria.objects.all()]))
        self.client.post(url, {"acao": "perfil", "perfil": "Superusuário"})
        u.refresh_from_db()
        self.assertEqual(list(u.groups.values_list("name", flat=True)), [ANALISTA])

    def test_nao_desativa_a_si_mesmo_nem_tira_o_ultimo_administrador(self):
        url = reverse("contas:usuario", args=[self.admin.pk])
        self.client.post(url, {"acao": "desativar"})
        self.client.post(url, {"acao": "perfil", "perfil": GESTAO})
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.is_active)
        self.assertEqual(list(self.admin.groups.values_list("name", flat=True)), [ADMINISTRADOR])
        # outro administrador: o último ativo também não sai, mesmo mexido por terceiro
        outro = _usuario("u_admin2", ADMINISTRADOR)
        self.client.force_login(outro)
        self.client.post(url, {"acao": "desativar"})  # ainda há outro (u_admin2): pode
        self.admin.refresh_from_db()
        self.assertFalse(self.admin.is_active)
        self.client.force_login(outro)
        r = self.client.post(reverse("contas:usuario", args=[outro.pk]), {"acao": "desativar"})
        outro.refresh_from_db()
        self.assertTrue(outro.is_active)
        self.assertEqual(self._eventos()[-1].detalhe["acao"], "desativou")  # a recusa não gera registro
        # quem mexe não é o próprio nem Administrador (permissão dada direto): o último Administrador ativo fica
        from django.contrib.auth.models import Permission
        operador = _usuario("u_operador", GESTAO)
        operador.user_permissions.add(Permission.objects.get(codename="administrar_usuarios"))
        self.client.force_login(operador)
        url_outro = reverse("contas:usuario", args=[outro.pk])
        self.client.post(url_outro, {"acao": "desativar"})
        self.client.post(url_outro, {"acao": "perfil", "perfil": GESTAO})
        outro.refresh_from_db()
        self.assertTrue(outro.is_active)
        self.assertEqual(list(outro.groups.values_list("name", flat=True)), [ADMINISTRADOR])
        self.assertEqual(self._eventos()[-1].detalhe["acao"], "desativou")

    def test_trocar_minha_senha_para_todo_usuario(self):
        u = _usuario("comum", GESTAO)
        u.set_password(SENHA_NOVA)
        u.save()
        SenhaProvisoria.marcar(u)
        self.client.force_login(u)
        nova = "Minha-" + secrets.token_urlsafe(12)
        r = self.client.post(reverse("contas:trocar_senha"), {"old_password": "errada", "new_password1": nova, "new_password2": nova})
        self.assertEqual(r.status_code, 200)
        r = self.client.post(reverse("contas:trocar_senha"), {"old_password": SENHA_NOVA, "new_password1": nova, "new_password2": nova})
        self.assertRedirects(r, reverse("inicio"), fetch_redirect_response=False)
        u.refresh_from_db()
        self.assertTrue(u.check_password(nova))
        self.assertFalse(SenhaProvisoria.objects.filter(usuario=u).exists())
        self.assertEqual(self.client.get(reverse("inicio")).status_code, 200)  # continua logado
        self.assertEqual(self._eventos()[-1].detalhe["acao"], "trocou a própria senha")
        self.assertNotIn(nova, str([e.detalhe for e in RegistroAuditoria.objects.all()]))


class EsqueciSenhaTest(TestCase):
    def test_publica_com_e_sem_contato(self):
        self.assertContains(self.client.get(reverse("contas:entrar")), reverse("contas:esqueci_senha"))
        with mock.patch.dict("os.environ", {"JUDHUB_CONTATO_SENHA": ""}):
            r = self.client.get(reverse("contas:esqueci_senha"))
        self.assertContains(r, "fale pessoalmente com o administrador")
        self.assertNotContains(r, "mailto:")
        contato = "suporte@exemplo.invalid"
        with mock.patch.dict("os.environ", {"JUDHUB_CONTATO_SENHA": contato}):
            r = self.client.get(reverse("contas:esqueci_senha"))
        self.assertContains(r, f"mailto:{contato}")


class UsuariosTravasTest(TestCase):
    def setUp(self):
        self.admin = _usuario("t_admin", ADMINISTRADOR)
        self.admin.is_staff = True
        self.admin.save()
        self.client.force_login(self.admin)

    def test_conta_tecnica_e_propria_senha_nao_mudam_pela_tela(self):
        tecnico = User.objects.create_superuser("t_tecnico", password=SENHA)
        url = reverse("contas:usuario", args=[tecnico.pk])
        for dados in ({"acao": "senha", "senha": SENHA_NOVA, "senha2": SENHA_NOVA}, {"acao": "desativar"},
                      {"acao": "perfil", "perfil": GESTAO}):
            self.client.post(url, dados)
        tecnico.refresh_from_db()
        self.assertTrue(tecnico.check_password(SENHA) and tecnico.is_active and tecnico.is_superuser)
        self.client.post(reverse("contas:usuario", args=[self.admin.pk]),
                         {"acao": "senha", "senha": SENHA_NOVA, "senha2": SENHA_NOVA})
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password(SENHA))
        self.assertFalse(SenhaProvisoria.objects.filter(usuario=self.admin).exists())

    def test_nome_longo_nao_quebra(self):
        r = self.client.post(reverse("contas:usuario_novo"), {"login": "longo", "nome": "A" * 151, "perfil": GESTAO,
                                                              "senha": SENHA_NOVA, "senha2": SENHA_NOVA})
        self.assertEqual(r.status_code, 200)
        self.assertFalse(User.objects.filter(username="longo").exists())

    def test_administracao_do_django_so_consulta_usuarios(self):
        alvo = _usuario("t_alvo", GESTAO)
        self.assertEqual(self.client.get(reverse("admin:auth_user_changelist")).status_code, 200)
        self.assertEqual(self.client.get(reverse("admin:auth_user_add")).status_code, 403)
        self.client.post(reverse("admin:auth_user_change", args=[alvo.pk]),
                         {"username": "t_alvo", "is_active": "", "is_staff": "on"})
        self.client.post(reverse("admin:auth_user_password_change", args=[alvo.pk]),
                         {"password1": SENHA_NOVA, "password2": SENHA_NOVA})
        alvo.refresh_from_db()
        self.assertTrue(alvo.is_active and not alvo.is_staff and alvo.check_password(SENHA))

    @override_settings(CONTAS_MAX_TENTATIVAS=3, CONTAS_MINUTOS_BLOQUEIO=15)
    def test_trocar_senha_bloqueia_apos_erros(self):
        nova = "Minha-" + secrets.token_urlsafe(12)
        for _ in range(3):
            self.client.post(reverse("contas:trocar_senha"), {"old_password": ERRADA, "new_password1": nova,
                                                              "new_password2": nova})
        r = self.client.post(reverse("contas:trocar_senha"), {"old_password": SENHA, "new_password1": nova,
                                                              "new_password2": nova})
        self.assertContains(r, "Muitas senhas erradas")
        self.admin.refresh_from_db()
        self.assertTrue(self.admin.check_password(SENHA))
        self.assertTrue(RegistroAuditoria.objects.filter(evento=RegistroAuditoria.Evento.BLOQUEIO,
                                                         usuario_nome="t_admin").exists())

    def test_mensagem_de_senha_trocada_aparece_no_inicio(self):
        nova = "Minha-" + secrets.token_urlsafe(12)
        r = self.client.post(reverse("contas:trocar_senha"), {"old_password": SENHA, "new_password1": nova,
                                                              "new_password2": nova}, follow=True)
        self.assertContains(r, "Senha trocada.")

    def test_login_com_letras_largas_conta_como_o_mesmo(self):
        _usuario("ana", GESTAO)
        r = self.client.post(reverse("contas:usuario_novo"), {"login": "\uff21\uff2e\uff21", "nome": "Ana B",
                                                              "perfil": GESTAO, "senha": SENHA_NOVA, "senha2": SENHA_NOVA})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(User.objects.filter(username__iexact="ana").count(), 1)
