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
        r = self.client.post(f"/administracao/auth/user/{alvo.pk}/password/",
                             {"password1": NOVA, "password2": NOVA, "usable_password": "true"})
        self.assertEqual(r.status_code, 302)
        self.assertTrue(RegistroAuditoria.objects.filter(evento="usuario_perfil",
                                                         detalhe__acao="trocou a senha").exists())
