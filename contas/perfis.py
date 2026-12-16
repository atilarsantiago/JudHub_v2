"""Perfis do MVP e o que cada um pode. Mudar aqui exige PR e passa pela rotina de auditoria."""

ADMINISTRADOR = "Administrador"
ANALISTA = "Analista da Judicialização"
GESTAO = "Gestão"

PERMISSOES_POR_PERFIL = {
    ADMINISTRADOR: ["ver_paineis", "buscar_processos", "ver_dados_pessoais", "exportar", "exportar_com_nomes",
                    "carregar_bases", "ver_auditoria", "administrar_usuarios",
                    "administrar_fontes"],
    ANALISTA: ["ver_paineis", "buscar_processos", "ver_dados_pessoais", "exportar", "exportar_com_nomes",
               "carregar_bases"],
    GESTAO: ["ver_paineis", "exportar"],
}
