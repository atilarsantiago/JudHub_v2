from django.urls import path

from . import usuarios, views

app_name = "contas"

urlpatterns = [
    path("entrar/", views.Entrar.as_view(), name="entrar"),
    path("sair/", views.Sair.as_view(), name="sair"),
    path("esqueci-minha-senha/", usuarios.esqueci_senha, name="esqueci_senha"),
    path("trocar-minha-senha/", usuarios.trocar_senha, name="trocar_senha"),
    path("usuarios/", usuarios.lista, name="usuarios"),
    path("usuarios/novo/", usuarios.novo, name="usuario_novo"),
    path("usuarios/<int:pk>/", usuarios.editar, name="usuario"),
]
