from django.urls import path

from . import views

app_name = "motor"

urlpatterns = [
    path("painel/", views.painel_pagina, name="painel"),
    path("painel/conteudo/", views.painel_conteudo, name="painel_conteudo"),
    path("painel/baixar/", views.painel_baixar, name="painel_baixar"),
]
