"""Gera catalogo/catalogo.html a partir de catalogo/catalogo.csv e catalogo/colunas.csv.
Uso: python3 catalogo.py
Página única, abre em qualquer navegador, sem internet. Mostra cada base (fonte, tabela, datas, linhas, origem)
e, ao clicar, as colunas com o nome original, o tipo, quanto está preenchido e um exemplo."""
import csv, os, json, html, datetime as dt
PASTA = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
C = os.path.join(PASTA, 'catalogo')
ler = lambda f: list(csv.DictReader(open(os.path.join(C, f), encoding='utf-8-sig', newline=''), delimiter=';'))
cat = ler('catalogo.csv'); col = ler('colunas.csv')
NOMES = {'projuris': 'ProJuris', 'pbl': 'PBL', 'planilha_judicializacao': 'Planilha da Judicialização',
         'deliberacao': 'Deliberações da alta gestão'}
dados = {'bases': cat, 'colunas': col, 'nomes': NOMES,
         'gerado': (dt.datetime.now(dt.timezone.utc) - dt.timedelta(hours=3)).strftime('%d/%m/%Y %H:%M')}
PAG = r'''<!DOCTYPE html><html lang="pt-BR"><head><meta charset="utf-8"><title>Catálogo das bases da Judicialização</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{font-family:Arial,Helvetica,sans-serif;margin:0;background:#f5f7fa;color:#1d2433}
header{background:#fff;border-bottom:1px solid #e3e7ee;padding:18px 28px}
.k{color:#e4572e;font-size:12px;font-weight:bold;letter-spacing:.08em;text-transform:uppercase}
h1{color:#1b3a6b;margin:4px 0 2px;font-size:24px} .sub{color:#5b6475;font-size:14px}
main{padding:20px 28px;max-width:1400px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin-bottom:16px}
.card{background:#fff;border:1px solid #e3e7ee;border-radius:8px;padding:12px 16px;min-width:160px}
.card b{display:block;font-size:22px;color:#1b3a6b} .card span{font-size:12px;color:#5b6475}
input{padding:8px 10px;border:1px solid #cfd6e2;border-radius:6px;width:320px;font-size:14px}
table{border-collapse:collapse;width:100%;background:#fff;border:1px solid #e3e7ee;border-radius:8px;font-size:13px;margin-top:10px}
th{background:#eef2f7;text-align:left;padding:7px 9px;color:#1b3a6b;position:sticky;top:0}
td{padding:6px 9px;border-top:1px solid #eef1f5;vertical-align:top}
tr.base{cursor:pointer} tr.base:hover{background:#f3f7ff}
.chip{display:inline-block;padding:1px 8px;border-radius:10px;font-size:11px;background:#e7f3f4;color:#0f7c8c}
.av{color:#a14a1c;font-size:12px} .num{text-align:right;white-space:nowrap}
.det td{background:#fafbfd} .det table{margin:4px 0 8px}
.bar{height:6px;background:#e3e7ee;border-radius:3px;width:70px;display:inline-block;vertical-align:middle;margin-right:6px}
.bar i{display:block;height:6px;background:#0f7c8c;border-radius:3px}
footer{font-size:12px;color:#5b6475;padding:0 28px 24px;max-width:1400px}
</style></head><body>
<header><div class="k">Judicialização e Liminares</div><h1>Catálogo das bases consolidadas</h1>
<div class="sub">Pasta C:\00_DADOS_JUDICIALIZACAO · gerado em <span id="g"></span>. Clique numa linha para ver as colunas.</div></header>
<main><div class="cards" id="cards"></div>
<input id="f" placeholder="Filtrar por base, tabela ou nome de coluna"> <label style="font-size:13px"><input type="checkbox" id="so" checked style="width:auto"> só a data mais recente de cada tabela</label>
<table id="t"><thead><tr><th>Sistema</th><th>Tabela</th><th>Data da base</th><th class="num">Linhas</th><th class="num">Colunas</th><th>Liga pelo processo?</th><th>Arquivo de origem</th><th class="num">Tamanho origem → pronto</th></tr></thead><tbody></tbody></table>
</main>
<footer>Como ler: "Data da base" é o dia em que a base foi extraída do sistema. "Liga pelo processo?" diz se a tabela tem o número do processo, que vira a coluna chave_processo (só os dígitos) para cruzar com as outras bases. "Preenchido" é a parte das linhas em que a coluna tem valor. Avisos em laranja mostram colunas de data ou valor em que parte dos textos não pôde ser convertida (o texto original fica numa coluna com final _texto).</footer>
<script>
const D=__DADOS__;
document.getElementById('g').textContent=D.gerado;
const fmt=n=>Number(n).toLocaleString('pt-BR');
const dbr=s=>s.split('-').reverse().join('/');
const ult={};D.bases.forEach(b=>{const k=b.fonte+'|'+b.tabela;if(!ult[k]||b.data_base>ult[k])ult[k]=b.data_base});
function cards(){const fontes={};D.bases.forEach(b=>{if(ult[b.fonte+'|'+b.tabela]!==b.data_base)return;(fontes[b.fonte]=fontes[b.fonte]||{t:0,l:0,d:''});fontes[b.fonte].t++;fontes[b.fonte].l+= +b.linhas;if(b.data_base>fontes[b.fonte].d)fontes[b.fonte].d=b.data_base});
 document.getElementById('cards').innerHTML=Object.entries(fontes).map(([f,v])=>`<div class="card"><span>${D.nomes[f]||f}</span><b>${v.t} tabelas</b><span>${fmt(v.l)} linhas · mais recente ${dbr(v.d)}</span></div>`).join('')}
function render(){const q=document.getElementById('f').value.toLowerCase(),so=document.getElementById('so').checked;
 const tb=document.querySelector('#t tbody');tb.innerHTML='';
 D.bases.slice().sort((a,b)=>(a.fonte+a.tabela).localeCompare(b.fonte+b.tabela)||b.data_base.localeCompare(a.data_base)).forEach(b=>{
  if(so&&ult[b.fonte+'|'+b.tabela]!==b.data_base)return;
  const cs=D.colunas.filter(c=>c.fonte===b.fonte&&c.tabela===b.tabela&&c.data_base===b.data_base);
  const hit=!q||(b.fonte+' '+b.tabela+' '+(D.nomes[b.fonte]||'')).toLowerCase().includes(q)||cs.some(c=>(c.coluna+' '+c.nome_original).toLowerCase().includes(q));
  if(!hit)return;
  const tr=document.createElement('tr');tr.className='base';
  tr.innerHTML=`<td>${D.nomes[b.fonte]||b.fonte}</td><td><b>${b.tabela}</b>${b.avisos?'<div class="av">'+b.avisos.split(' | ').length+' aviso(s) de conversão</div>':''}</td><td>${dbr(b.data_base)}</td><td class="num">${fmt(b.linhas)}</td><td class="num">${b.colunas}</td><td>${b.chave_processo_de?'<span class="chip">sim</span>':'não'}</td><td style="font-size:12px">${b.arquivo_origem}</td><td class="num">${b.mb_origem} MB → ${b.mb_pronto} MB</td>`;
  const det=document.createElement('tr');det.className='det';det.style.display='none';
  det.innerHTML=`<td colspan="8">${b.avisos?'<div class="av">'+b.avisos.split(' | ').join('<br>')+'</div>':''}<table><thead><tr><th>Coluna (nome na consulta)</th><th>Nome no sistema</th><th>Tipo</th><th>Preenchido</th><th>Exemplo</th></tr></thead><tbody>${cs.map(c=>`<tr${q&&(c.coluna+' '+c.nome_original).toLowerCase().includes(q)?' style="background:#fff6d6"':''}><td>${c.coluna}</td><td>${c.nome_original}</td><td>${c.tipo}</td><td><span class="bar"><i style="width:${c['preenchido_%']}%"></i></span>${String(c['preenchido_%']).replace('.',',')}%</td><td style="font-size:12px;color:#5b6475">${(c.exemplo||'').replace(/</g,'&lt;')}</td></tr>`).join('')}</tbody></table></td>`;
  tr.onclick=()=>{det.style.display=det.style.display==='none'?'':'none'};
  tb.appendChild(tr);tb.appendChild(det)})}
document.getElementById('f').oninput=render;document.getElementById('so').onchange=render;cards();render();
</script></body></html>'''
out = os.path.join(C, 'catalogo.html')
open(out + '.parcial', 'w', encoding='utf-8').write(PAG.replace('__DADOS__', json.dumps(dados, ensure_ascii=False).replace('</', '<\\/')))
os.replace(out + '.parcial', out); print('gravado', out, len(cat), 'tabelas/datas')
