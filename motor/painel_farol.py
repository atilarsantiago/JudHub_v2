"""Acréscimos do FarolJud ao painel (18/12/2026), aplicados na montagem (painel.montar_html), sem mudar a cópia do modelo.

Pedido do responsável pela Judicialização:
1. Filtro "Tema": TEA (tipo de demanda "TERAPIA TEA / NEURODESENVOLVIMENTO" ou "TERAPIA MULTIDISCIPLINAR (OUTROS)") ou
   Home care ("HOME CARE / INTERNAÇÃO DOMICILIAR"). Mesma regra do filtro "Tipo de demanda", só que com o grupo.
2. Filtro "Petição pelo escritório": situação da requisição mais recente ao escritório para o processo, a mesma regra das
   colunas escritorio_* da tabela por processo para IA (ia_proc_A): "Aguardando execução"; "Concluída" (Finalizada ou
   Executada); "Outra situação" (aguardando aprovação ou informações, reprovada, cancelada, em requisição); "Sem pedido".
   Só na versão interna com as tabelas por processo (o filtro some sem elas); a tabela é lida quando o filtro é usado.
3. "Onde está na PBL (área)": o grupo Jurídico separado pelo perfil com quem está na PBL ("PBL - Com quem está"):
   Jurídico - Gestão, Jurídico - Cadastro e Jurídico (outros). Judicialização e as demais áreas não mudam, e a soma é a
   mesma. Escolher "Jurídico" no quadro do estoque da PBL (que vem contado por área e não separa) pega os três.

Os dois filtros novos entram nos mesmos pontos do filtro de setor (passL e passC): o que segue o setor segue estes; os
quadros que não seguem (a mesma lista NSF do modelo) ganham o aviso "Não segue o filtro ...". Sem filtro, os números são
os mesmos do modelo (teste de ouro em motor/tests_painel_farol.py e conferência no navegador na entrega).
"""


class TrechoAusente(Exception):
    pass


PET_INTERNO = r"""const IA_TEM = () => { const el = document.getElementById('ia_proc_A'); return !!(el && el.textContent.trim() && typeof iaLoad === 'function'); };
async function petLoad(){ if (PETM) return PETM; const I = await iaLoad(), s = I.hA.indexOf('escritorio_ultima_situacao'), b = I.hA.indexOf('bases'), pp = I.hA.indexOf('pastas_projuris'), m = new Map(), mp = new Map(), mq = new Map();
  if (s < 0) throw new Error('tabela por processo sem escritorio_ultima_situacao');
  for (let i = 1; i < I.A.length; i++){ const t = I.A[i], x = t.split(';'), v = x[s], cat = v === 'Aguardando execução' ? PETS[0] : (v === 'Finalizada' || v === 'Executada') ? PETS[1] : v ? PETS[2] : PETS[3];
    m.set(t.slice(0, t.indexOf(';')).replace(/\D/g, ''), cat);
    // requisição cujo número não é o da pasta (linha "Só na requisição..."): vale para os casos dessa pasta
    const ps = pp >= 0 ? String(x[pp]).split(/[;, ]+/).filter(p => p).map(p => p.replace(/^0+/, '')) : [];
    if (v && b >= 0 && /^Só na requisição/.test(x[b])) ps.forEach(p => { const o = mp.get(p); if (!o || PRIO(cat) < PRIO(o)) mp.set(p, cat); });  // mais de uma: a mais pendente
    // pasta -> situação (a mais pendente dos processos da pasta): para as linhas sem caso (bloqueio sem liminar/antes do corte)
    ps.forEach(p => { const o = mq.get(p); if (!o || PRIO(cat) < PRIO(o)) mq.set(p, cat); }); }
  PETP = mp; PETQ = mq; PETM = m; return PETM; }
"""
# na versão externa não há tabela por processo: o filtro fica escondido
PET_EXTERNO = "const IA_TEM = () => false; async function petLoad(){ return new Map(); }\n"

AJUDA = r"""// FarolJud 18/12: a data de cada base do ProJuris. A versão externa não traz meta.bases: usa as datas da Visão total
const DPJ = k => { const b = D.meta.bases, t = D.meta.tot || D.TOT || {}, d = x => (x && (x.data || x.base)) || '';
  return b ? b['projuris/' + k] || '' : ({andamentos:d(t.lim), processos:d(t.risco), garantias:t.blq_data || '', liberacoes:d(t.lib), movimentacao_financeira:d(t.mov)})[k] || ''; };
const DATAS_PJ = () => [['andamentos', 'andamentos'], ['processos', 'processos'], ['garantias', 'garantias'], ['liberacoes', 'liberações'], ['requisicoes', 'requisições'],
  ['movimentacao_financeira', 'movimentação financeira']].filter(x => DPJ(x[0])).map(x => x[1] + ' ' + dbr(DPJ(x[0]))).join(', ');
// FarolJud 18/12: filtros "Tema" e "Petição pelo escritório"; Jurídico separado pelo perfil da PBL (motor/painel_farol.py)
const TEMAS = [['TEA', ['TERAPIA TEA / NEURODESENVOLVIMENTO', 'TERAPIA MULTIDISCIPLINAR (OUTROS)']], ['Home care', ['HOME CARE / INTERNAÇÃO DOMICILIAR']]];
const TEMA_OK = i => { const t = TEMAS.find(x => x[0] === F.tema); return !!t && t[1].includes(dv('n3', i)); };
const PETS = ['Aguardando execução', 'Concluída (finalizada ou executada)', 'Outra situação (aguardando aprovação ou informações, reprovada, cancelada ou em requisição)', 'Sem pedido ao escritório'];
let PETM = null, PETP = new Map(), PETQ = new Map(), SYNCN = 0;
const PRIO = c => [0, 2, 1, 3][PETS.indexOf(c)];  // aguardando, outra, concluída, sem pedido
// linha de bloqueio sem caso na foto (D.LX: 'F' + pasta + '-' + origem; D.L: pasta-n): pela pasta
const PET_L = r => PETQ.get(String(r[0]).replace(/^F/, '').split('-')[0].replace(/^0+/, '')) || PETS[3];
__PET__const PET = c => { const v = PETM && PETM.get(String(c[1]).replace(/\D/g, '')); if (v && v !== PETS[3]) return v;
  return PETP.get(String(c[0]).split('-')[0].replace(/^0+/, '')) || v || PETS[3]; };
// sem perfil preenchido (vazio) vai para 'Jurídico (outros)': cada barra tem o seu valor de filtro. Sem a coluna
// (versão externa: c[38] nulo em todas as fotos) fica 'Jurídico' inteiro
const AREA = c => { const a = DIC.area[c[8]]; if (a !== 'Jurídico' || c[38] == null || !DIC.pcom) return a; const p = String(dv('pcom', c[38]) || '').trim().toUpperCase();
  return !p ? 'Jurídico (outros)' : p === 'JURÍDICO GESTÃO' ? 'Jurídico - Gestão' : p === 'JURÍDICO CADASTRO' ? 'Jurídico - Cadastro' : 'Jurídico (outros)'; };
// lista do filtro de área: com perfis do Jurídico, entra antes deles "Jurídico (todos)" (valor 'Jurídico', que pega os três)
const AREA_OPTS = L => { const j = L.filter(x => String(x).startsWith('Jurídico')); if (!j.length || (j.length === 1 && j[0] === 'Jurídico')) return L;
  const k = L.findIndex(x => String(x).startsWith('Jurídico')); const r = L.filter(x => x !== 'Jurídico'); r.splice(Math.min(k, r.length), 0, ['Jurídico', 'Jurídico (todos)']); return r; };
const AREA_OK = c => { const a = AREA(c); return a === F.area || (F.area === 'Jurídico' && String(a).startsWith('Jurídico')); };
const AREA_EST = () => String(F.area).startsWith('Jurídico') ? 'Jurídico' : F.area;
function avisoTP(){ document.querySelectorAll('.ntp').forEach(x => x.remove()); const sub = !!F.area && F.area !== AREA_EST();
  const nm = [F.tema ? 'Tema' : '', F.pet ? 'Petição pelo escritório' : ''].filter(x => x).join(' e '); if (!nm && !sub) return;
  const ff = nm.includes(' e ') ? 'os filtros ' + nm : 'o filtro ' + nm;
  const add = (el, txt, junto) => { const card = el && el.closest('.card'); if (card && card.style.display !== 'none' && (junto || !card.querySelector('.ntp'))) card.querySelector('h3').insertAdjacentHTML('afterend', '<div class="ntp note" style="color:#B45309;margin:2px 0 6px">' + txt + '</div>'); };
  if (nm){ NSF.forEach(id => add($(id), id === 'c1t1' ? (EXT ? 'Este quadro mostra o todo das bases e não segue ' + ff + '.' : 'Este quadro mostra o todo das bases: só a frase "no painel, com os filtros atuais" segue ' + ff + '.') : 'Não segue ' + ff + ': este quadro mostra o total.'));
    if ($('k1')) $('k1').insertAdjacentHTML('afterend', '<div class="ntp note" style="color:#B45309;margin:4px 0 8px">Com ' + ff + ': os indicadores de liminares e bloqueios em tratativa na PBL mostram o total; os demais seguem o filtro.</div>');
    }
  if (sub){ add($('c1b'), 'O estoque da PBL vem contado por área e não separa o Jurídico pelo perfil: com "' + esc(F.area) + '" no filtro, este quadro mostra o Jurídico inteiro.', true);
    if ($('k1')) $('k1').insertAdjacentHTML('afterend', '<div class="ntp note" style="color:#B45309;margin:4px 0 8px">Com "' + esc(F.area) + '": os indicadores de liminares e bloqueios em tratativa na PBL contam o Jurídico inteiro (o estoque da PBL não separa o perfil).</div>'); } }
let PETREQ = 0;
if ($('f_pet')) $('f_pet').onchange = async e => { const v = e.target.value, id = ++PETREQ, g = SYNCN; e.target.disabled = true; let ok = true;
  try { if (v) await petLoad(); } catch(err){ console.error('petLoad', err); ok = false; } finally { e.target.disabled = false; }
  // "Limpar tudo" ou o ✕ do chip no meio da carga: vale a limpeza
  if (id !== PETREQ || g !== SYNCN) return; F.pet = ok ? v : ''; UI.pag = 0; syncSel(); renderAll(); };
"""

# (trecho do modelo, troca); cada trecho tem de aparecer uma vez só. A ordem importa: a linha do filtro de área do passC
# é trocada antes da troca geral de dv('area', ...) por AREA(...).
TROCAS = [
    ('<div><label>Tipo de demanda</label><select id="f_n3"></select></div>',
     '<div><label>Tipo de demanda</label><select id="f_n3"></select></div><div><label>Tema</label><select id="f_tema"></select></div>'
     '<div id="w_pet"><label>Petição pelo escritório</label><select id="f_pet"></select></div>'),
    ("sinal:'', lsit:''}", "sinal:'', lsit:'', tema:'', pet:''}"),
    ("if (!ig.n3 && F.n3 && dv('n3', r[6]) !== F.n3) return false;",
     "if (!ig.n3 && F.n3 && dv('n3', r[6]) !== F.n3) return false; if (F.tema && !TEMA_OK(r[6])) return false;"),
    ("if (F.area || F.etapa || F.desf || F.falta || F.sinal || F.laba || F.lsit){",
     "if (F.pet){ const cp = CBY[F.foto] && CBY[F.foto].get(r[0]); if ((cp ? PET(cp) : PET_L(r)) !== F.pet) return false; }"
     " if (F.area || F.etapa || F.desf || F.falta || F.sinal || F.laba || F.lsit){"),
    ("if ((F.n1 || F.n2 || F.n3 || F.uf || F.r12 || F.mul) && !l) return false;",
     "if ((F.n1 || F.n2 || F.n3 || F.uf || F.r12 || F.mul || F.tema) && !l) return false;"),
    ("if (F.n3 && dv('n3', l[6]) !== F.n3) return false;",
     "if (F.n3 && dv('n3', l[6]) !== F.n3) return false; if (F.tema && !TEMA_OK(l[6])) return false;"),
    ("if (!ig.area && F.area && dv('area', c[8]) !== F.area) return false;",
     "if (!ig.area && F.area && !AREA_OK(c)) return false; if (F.pet && PET(c) !== F.pet) return false;"),
    ("(!F.area || e.area === F.area)", "(!F.area || e.area === AREA_EST())"),
    ("filter(([a]) => !F.area || a === F.area)", "filter(([a]) => !F.area || a === AREA_EST())"),
    ("hbars($('c1b'), items, {sel:F.area,", "hbars($('c1b'), items, {sel:AREA_EST(),"),
    ("function syncSel(){ opts('f_foto',", "function syncSel(){ SYNCN++; opts('f_foto',"),
    ("opts('f_mul', MUL, F.mul, 'Todas');",
     "opts('f_mul', MUL, F.mul, 'Todas'); opts('f_tema', TEMAS.map(t => t[0]), F.tema, 'Todos'); opts('f_pet', PETS, F.pet, 'Todos');"
     " $('w_pet').style.display = IA_TEM() ? '' : 'none';"),
    ("opts('f_area', cnt(D.C[F.foto], c => dv('area', c[8])), F.area);",
     "opts('f_area', AREA_OPTS(cnt(D.C[F.foto], c => dv('area', c[8]))), F.area);"),
    ("CHIPN = {setor:'Setor',", "CHIPN = {tema:'Tema', pet:'Petição pelo escritório', setor:'Setor',"),
    ("'busca','etapa','desf','falta','sinal','lsit'].filter(k => F[k]).length",
     "'busca','etapa','desf','falta','sinal','lsit','tema','pet'].filter(k => F[k]).length"),
    ("'r12','mul','laba','setor','fonte'].forEach(k => $('f_' + k).onchange",
     "'r12','mul','laba','setor','fonte','tema'].forEach(k => $('f_' + k).onchange"),
    ("LOC = false; avisoSF(); }", "LOC = false; avisoSF(); avisoTP(); }"),
    # a data de cada base do ProJuris: com a API, garantias e liberações podem ser mais novas que os andamentos
    (" · situação em ' + FOTOS.map(dbr).join(' e ') + ' · gerado em '",
     " · situação das liminares em ' + dbr(FOTOS[FOTOS.length - 1]) + (FOTOS.length > 1 ? ' (comparações com ' +"
     " FOTOS.slice(0, -1).map(dbr).join(' e ') + ')' : '') + ' · datas do ProJuris: ' + DATAS_PJ() + ' · gerado em '"),
    ("'ProJuris · garantias e liberações · base de ' + dbr(D.meta.tot.lim.base)",
     "'ProJuris · garantias de ' + dbr(DPJ('garantias')) + ' · liberações de ' + dbr(DPJ('liberacoes'))"),
    ("'<tr><td><b>ProJuris</b><br><small>' + dbr(L.base) + '</small></td>",
     "'<tr><td><b>ProJuris</b><br><small>liminares: ' + dbr(L.base) + '<br>bloqueios: ' + dbr(DPJ('garantias')) + '</small></td>"),
    ("// ---------- filtros: montagem ----------", AJUDA + "// ---------- filtros: montagem ----------"),
]
# trechos que só existem na versão interna (a externa sai sem os blocos /*INT*/)
SO_INTERNA = [
    ("'Bases: ProJuris ' + dbr(B['projuris/andamentos']) + ' (processos ' + dbr(B['projuris/processos']) + ') · PBL '",
     "'Bases: ProJuris (' + DATAS_PJ() + ') · PBL '"),
]
# trocas gerais (toda ocorrência): "com quem está na PBL" passa a separar o Jurídico em todos os quadros e no Excel
GERAIS = [("dv('area', c[8])", "AREA(c)"), ("dv('area', x[8])", "AREA(x)"),
          # a multa paga e o risco da seção 1 avisam que não seguem os filtros; passam a contar também os dois novos
          ("F.n1 || F.n2 || F.n3 || F.mul", "F.n1 || F.n2 || F.n3 || F.mul || F.tema || F.pet")]


def aplicar(tpl: str, externo: bool = False) -> str:
    for velho, novo in TROCAS + ([] if externo else SO_INTERNA):
        novo = novo.replace("__PET__", PET_EXTERNO if externo else PET_INTERNO)
        if tpl.count(velho) != 1:
            raise TrechoAusente(velho[:50])
        tpl = tpl.replace(velho, novo)
    for velho, novo in GERAIS:
        if velho not in tpl:
            raise TrechoAusente(velho)
        tpl = tpl.replace(velho, novo)
    return tpl
