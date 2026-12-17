"""Versão externa SÓ COM TOTAIS do painel gerencial (aprovada pelo Atila em 12/12/2026).

Uso (precisa de Playwright + Chrome; roda no ambiente do Claude, não no computador do Atila):
  python3 externo_estatico.py ENTRADA_externa_interativa.html SAIDA.html
ENTRADA = o arquivo gerado por `gerencial.py --externo` (já sem casos, exportação, busca e textos livres).
O script abre a página com os filtros padrão (natureza Cível; seções 3 a 6 em Cível e ongoing), copia o que está
desenhado (números, barras e gráficos) e grava um HTML estático: sem dados por caso, sem scripts e sem filtros.
Os "i" de explicação continuam funcionando (são só CSS).
"""
import sys, re, os
from playwright.sync_api import sync_playwright

ent, sai = sys.argv[1], sys.argv[2]
JS = r"""() => {
  const q = s => [...document.querySelectorAll(s)];
  const data = (typeof F !== 'undefined' && F.foto) ? F.foto.split('-').reverse().join('/') : '';
  const comp = (typeof F !== 'undefined' && F.comp) ? F.comp.split('-').reverse().join('/') : '';
  // abas: fica só a escolhida, como rótulo
  q('.tabs').forEach(t => { const on = t.querySelector('button.on'); t.innerHTML = on ? '<span class="tabfix">' + on.textContent + '</span>' : ''; });
  q('button, select, input').forEach(e => e.remove());
  ['fbar', 'lbar', 'tt', 'modal'].forEach(id => { const e = document.getElementById(id); if (e) e.remove(); });
  q('script').forEach(s => s.remove());
  // gráficos se ajustam à largura da tela (celular)
  q('svg[width][height]').forEach(s => { if (!s.getAttribute('viewBox')) s.setAttribute('viewBox', '0 0 ' + s.getAttribute('width') + ' ' + s.getAttribute('height')); s.style.maxWidth = '100%'; s.style.height = 'auto'; });
  q('[onclick]').forEach(e => e.removeAttribute('onclick'));
  q('.hb, .sg, .seg div, .bin').forEach(e => { e.style.cursor = 'default'; });
  q('.how').forEach(e => { if (/Os filtros funcionam/.test(e.textContent)) e.remove(); });  // aviso da versão com filtros não vale na estática
  const b = document.createElement('div'); b.className = 'how'; b.style.margin = '10px 28px';
  b.innerHTML = '<b>Versão para leitura externa, só com totais.</b> Situação em ' + data + (comp ? ' (comparações com ' + comp + ')' : '') +
    '. Números com os filtros padrão: natureza cível; nas seções 3 a 6, liminares cíveis com cadastro a partir de 01/06/2026 (ongoing). ' +
    'Os gráficos são fixos (sem filtros nem detalhamento por caso). Passe o mouse no "i" de cada quadro para ver o que ele mede e como ler.';
  const h = document.querySelector('header'); h.parentNode.insertBefore(b, h.nextSibling);
  return '<!DOCTYPE html>\n' + document.documentElement.outerHTML;
}"""
with sync_playwright() as p:
    br = p.chromium.launch(**({'executable_path': '/usr/bin/google-chrome'} if os.path.exists('/usr/bin/google-chrome') else {}))
    pg = br.new_page(viewport={'width': 1360, 'height': 1000}); erros = []
    pg.on('pageerror', lambda e: erros.append(str(e)))
    pg.goto('file://' + ent); pg.wait_for_timeout(4000)
    assert not erros, erros
    html = pg.evaluate(JS)
    br.close()
for t in [' (escolha um período para comparar)', ' Clique para filtrar.', 'Clique para filtrar.', ' Clique num mês para filtrar.', ' Clique numa barra para filtrar.']:
    html = html.replace(t, '')
html = html.replace("b.style.margin = '10px 0'", '')
html = html.replace('<br><b>Cuidados:</b> não responde aos filtros do topo, exceto a linha "no painel, com os filtros atuais", que é igual ao primeiro indicador da seção. ', '<br><b>Cuidados:</b> ')
html = re.sub(r'(<br>)?Clique n[^<.]*\.', '', html)
html = re.sub(r'(<br>)? ?Passe o mouse (numa|para ver)[^<]*?\.', '', html)
html = re.sub(r' ?Responde aos filtros[^<]*', '', html)
for rx in [r' ?Exemplo: passe o mouse[^<]*?\.', r' ?[Pp]asse o mouse (?!no "i")(em|na|no|sobre|para)[^<]*?\.', r' ?[Ee]scolha uma área[^<]*?\.', r'[;,]? ?[Cc]lique (para|numa|num|em)[^<]*?\.', r' ?[Tt]oque nele[^<]*?\.', r' ?[Tt]oque (na|no|numa|num)[^<]*?\.']:
    html = re.sub(rx, '', html)
html = html.replace(' Para comparar ao longo do tempo, filtre Base de origem = R1 (Hapvida).', '')
html = re.sub(r'<b>Filtros\.</b>.*?(<br>|</div>)', r'\1', html, count=1, flags=re.S)
html = html.replace('</style>', '.tabfix{display:inline-block;font-size:11.5px;padding:3px 8px;border:1px solid var(--line);border-radius:6px;background:var(--navy);color:#fff}.tabs{flex-wrap:wrap}@media(max-width:700px){svg{max-width:100%;height:auto}}</style>', 1)
assert '<script' not in html and '__DADOS__' not in html
for proib in ['00_DADOS', 'brutas', 'Downloads', 'painel de auditoria', 'C:\\', 'Users', 'Pasta ']:
    assert proib not in html, 'versão externa ainda cita: ' + proib
open(sai, 'w', encoding='utf-8').write(html)
print({'saida': sai, 'kb': round(len(html) / 1024)})
