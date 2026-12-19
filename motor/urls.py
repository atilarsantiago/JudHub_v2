from django.urls import path

from . import acompanhamento_views, busca_views, exportar_views, fontes_views, pbl_diarios_views, views

app_name = "motor"

urlpatterns = [
    path("painel/", views.painel_pagina, name="painel"),
    path("painel/conteudo/", views.painel_conteudo, name="painel_conteudo"),
    path("painel/baixar/", views.painel_baixar, name="painel_baixar"),
    path("atualizar/", views.atualizar, name="atualizar"),
    path("atualizar/andamento/", views.andamento, name="andamento"),
    path("atualizar/projuris-api-no-motor/", views.projuris_api_no_motor, name="projuris_api_no_motor"),
    path("atualizar/projuris-api-pausa/", views.projuris_api_pausa, name="projuris_api_pausa"),
    path("acompanhamento/", acompanhamento_views.acompanhamento, name="acompanhamento"),
    path("pbl-diarios/", pbl_diarios_views.novas, name="pbl_diarios"),
    path("acompanhamento/baixar/", acompanhamento_views.acompanhamento_baixar, name="acompanhamento_baixar"),
    path("busca/", busca_views.busca, name="busca"),
    path("ficha/<str:chave>/", busca_views.ficha, name="ficha"),
    path("exportar/", exportar_views.exportar, name="exportar"),
    path("exportar/<int:pk>/baixar/", exportar_views.baixar, name="exportar_baixar"),
    path("fontes/", fontes_views.lista, name="fontes"),
    path("fontes/nova/", fontes_views.editar, name="fonte_nova"),
    path("fontes/<int:pk>/", fontes_views.editar, name="fonte"),
]
