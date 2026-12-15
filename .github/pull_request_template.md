<!-- Antes de enviar este texto: salve-o num arquivo e rode  python scripts/verificar_envio.py --mensagem ARQUIVO  (nada de número de processo, nome de pessoa, senha ou dado real aqui) -->

## O que muda

<!-- uma ou duas frases -->

## Rotina de auditoria (obrigatória antes do merge)

Revisão independente, só do que importa. Marque e cole o resultado.

- [ ] Envio seguro (docs/SEGREDOS.md): nenhuma senha, chave, `.env`, base, banco ou relatório no PR; ganchos ligados, sem pular os ganchos nem forçar arquivo ignorado; verificação de envio e gitleaks passaram
- [ ] Perfis: toda tela, busca e exportação nova confere o perfil no servidor; testes de perfil passam
- [ ] Números: teste de ouro passou na máquina com as bases reais (ou não se aplica); mudança proposital de total explicada aqui
- [ ] Funcional: conferido na tela, no computador e no celular quando mexe em tela
- [ ] Registros: ações novas que devem ir para o registro de auditoria estão registradas
- [ ] Erros de código: verificação do GitHub passou e não há erro evidente nas partes alteradas

Fora do escopo: estilo, nomes e preferências de escrita.

**Resultado da auditoria:** <!-- aprovado / lista do que foi corrigido -->
