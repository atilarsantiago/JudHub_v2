from django.contrib import admin
from django.contrib.auth.decorators import login_not_required
from django.urls import include, path

from contas import views as contas_views

admin.site.site_header = "FarolJud · administração"
admin.site.site_title = "FarolJud"

urlpatterns = [
    path("", contas_views.inicio, name="inicio"),
    path("contas/", include("contas.urls")),
    path("", include("motor.urls")),
    # a entrada da administração passa pela mesma tela de login (com bloqueio de tentativas)
    path("administracao/login/", login_not_required(contas_views.entrar_administracao)),
    path("administracao/", admin.site.urls),
]
