# Regra de segredos: o que nunca vai para o GitHub

Senhas, chaves, tokens, o arquivo de configuração (`.env`), bancos, bases, planilhas, relatórios exportados e registros **nunca** vão para o GitHub. A regra é objetiva e não tem exceção por comentário.

## As travas, da primeira à última

| # | Trava | Onde age | O que faz |
| --- | --- | --- | --- |
| 1 | Configuração fora do código | na máquina | O `.env` fica em `C:\JudHub\dados\.env`, fora da pasta do código. A aplicação **se recusa a subir** se houver qualquer arquivo `.env` (ou `*.env`) em qualquer lugar da pasta do código (fora das pastas internas `.git`, `.venv`, `venv`, `node_modules` e `__pycache__`), ou se a configuração apontar para dentro dela. |
| 2 | Lista do que pode entrar (`.gitignore`) | na máquina | O git ignora **tudo**, menos os tipos de código da lista: `.py`, `.md`, `.ps1`, `.html` dentro de `templates/`, `.css` e `.js` dentro de `static/`, `requirements.txt`, os ganchos e a verificação do GitHub. Planilha, base, banco, `.env`, chave, PDF, JSON (a única exceção é `.claude/settings.json`, que só tem regras de permissão do Claude, sem segredo), texto, imagem: nenhum está na lista. Pastas chamadas `dados`, `saidas`, `exportados`, `segredos` ou `logs` ficam sempre de fora, em qualquer nível (não usar esses nomes para pastas de código). |
| 3 | Gancho antes do commit | na máquina | Roda `scripts/verificar_envio.py` nos arquivos do commit: barra tipo fora da lista, pasta de dados, arquivo de credencial, o **valor real** de cada segredo do arquivo de configuração desta máquina (com 6 caracteres ou mais) e o nome do computador (com 6 ou mais), caminho de pasta de usuário do Windows, linha com cara de senha (inclusive como valor padrão de variável e em comando de banco), chave, token, endereço com senha, número de processo ou CPF. |
| 3b | Gancho da mensagem do commit | na máquina | A mensagem de cada commit passa pela mesma conferência de conteúdo (número de processo, senha, valor real da máquina). O nome de cada arquivo também. |
| 4 | Gancho antes do envio (`git push`) | na máquina | Confere **cada commit** que vai ser enviado (arquivos, nomes e mensagem) e o nome do ramo, inclusive um segredo que foi apagado num commit seguinte (ele continuaria no histórico). |
| 5 | Ganchos obrigatórios | na máquina | A aplicação (e os testes) não sobem se os ganchos não estiverem ligados. Para ligar numa cópia nova: `python scripts/ligar_ganchos.py` (o instalador faz isso). |
| 6 | Bloqueios para o Claude (`.claude/settings.json`) | na máquina e nas sessões remotas | Os comandos diretos de `--no-verify`, `git add -f`, mudança de `core.hooksPath`, apagar os ganchos e ler o `.env` ficam bloqueados para o Claude (ele liga os ganchos só pelo `scripts/ligar_ganchos.py`); pelas ferramentas de edição, mudar o verificador, os ganchos, o `.gitignore`, a verificação do GitHub e os arquivos ligados a eles exige confirmação (a garantia final é a auditoria dobrada e a verificação com a regra do `main`). |
| 7 | Verificação do GitHub | no GitHub, em todo envio de qualquer ramo e em todo PR | Repete a verificação nos arquivos e em cada commit novo (do envio ou do PR, com mensagens e nomes), confere o título e o texto do PR (também quando são editados; lá não se conhecem os valores reais da máquina, por isso o texto do PR é conferido antes na máquina com `--mensagem`), também com a regra que já está no `main`, roda o gitleaks (detector de segredos) e avisa quando o PR mexe nas próprias travas. Regra do projeto: nunca fazer merge com a verificação vermelha. |

Não existe liberação por comentário. Se a verificação acusar algo que não é segredo, muda-se o código (por exemplo, a senha de teste é gerada na hora do teste). Mudar a própria regra só por PR com auditoria dobrada.

Para liberar um tipo de arquivo novo (por exemplo, imagens em `static/`): primeiro um PR só com a mudança da regra (`.gitignore` e `verificar_envio.py`), depois os arquivos num PR seguinte. Assim a verificação com a regra do `main` continua valendo.

## O limite, dito com clareza

No plano gratuito do GitHub, num repositório privado de conta pessoal, o GitHub **não** bloqueia o envio do lado dele. O bloqueio automático de segredos no envio só existe para repositório público ou nos planos pagos. Por isso as travas 1 a 6 agem **antes** de qualquer coisa sair da máquina, e a 7 confere depois.

Também não há proteção de ramo nesse plano: o GitHub não impede um merge com a verificação vermelha nem um envio direto ao `main`, e um PR pode mudar o próprio arquivo da verificação do GitHub. Isso fica garantido por regra do projeto (nunca merge com verificação vermelha; nada direto no `main`; PR que mexe nas travas tem auditoria dobrada), não por bloqueio técnico.

Uma pessoa com acesso ao terminal pode desligar um gancho de propósito (`git push --no-verify`); para o Claude os comandos diretos disso estão bloqueados (trava 6), e o valor real dos segredos é barrado em todo commit e envio em que os ganchos rodam. Isso é proibido: nenhum commit ou envio do JudHub usa `--no-verify`, `git add -f` ou desliga os ganchos. As travas 3 a 5 só valem nas cópias em que os ganchos foram ligados: uma cópia nova (outra máquina, sessão remota) precisa rodar `python scripts/ligar_ganchos.py` antes do primeiro commit (sem isso nem os testes rodam), e envio pelo site do GitHub (subir arquivo ou editar no navegador) não passa por elas; isso também é proibido. Nesses casos só a trava 7 age, e depois do envio. A trava 1 garante, de qualquer forma, que a senha do banco e a chave da aplicação nem estão na pasta do código.

A verificação de conteúdo procura formatos de segredo; uma senha escrita em texto livre (por exemplo, numa frase de documento) pode não ser reconhecida. Comentários de PR, issues e gists feitos pelo GitHub ou pelo `gh` não passam por nenhuma trava: não colar neles dados, números de processo ou valores da configuração. Também não são reconhecidos pelo formato: CPF sem pontuação, número de processo sem os zeros à esquerda ou na numeração antiga dos tribunais, e totais reais das bases escritos num documento. Por isso a regra principal é a 1 (segredo só existe no arquivo de configuração fora do código) e dados e resultados de bases nunca são escritos em arquivos do repositório nem em textos de PR.

## Se a verificação barrar um commit antigo

O gancho do envio confere cada commit que ainda não está no GitHub. Se o problema está num commit anterior, um commit novo de correção não basta: refaça os commits (`git reset --soft origin/main`, corrija e faça um commit só) antes de enviar.

## Se um segredo chegar ao GitHub

1. Trocar o segredo **na hora** (nova senha do banco, nova chave da aplicação, novo token). Apagar do GitHub não basta, porque cópias podem ter ficado.
2. Tirar do histórico do repositório e avisar o dono.
3. Registrar o que aconteceu no PR.

FarolJud · Uso interno · Átila Rodrigues Santiago · versão 0.2
