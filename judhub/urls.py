from django.contrib import admin
from django.contrib.auth.decorators import login_not_required
from django.urls import include, path
from django.views.generic import RedirectView

from contas import views as contas_views

admin.site.site_header = "JudHub · administração"
admin.site.site_title = "JudHub"

urlpatterns = [
    path("", contas_views.inicio, name="inicio"),
    path("contas/", include("contas.urls")),
    # a entrada da administração passa pela mesma tela de login (com bloqueio de tentativas)
    path("administracao/login/", login_not_required(RedirectView.as_view(pattern_name="contas:entrar", query_string=True))),
    path("administracao/", admin.site.urls),
]
