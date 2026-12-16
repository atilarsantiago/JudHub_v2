"""juntar_projuris (cópia do e0 do painel de auditoria): junta um relatorio incremental do ProJuris com a base completa, sem duplicar.
Uso: python3 juntar_projuris.py TIPO COMPLETA INCREMENTAL SAIDA
TIPO = andamentos | requisicoes | garantias
Regra: entram todas as linhas do incremental (a versao mais nova). Cada linha do incremental tira da base
completa UMA linha com a mesma chave (a mais parecida, coluna a coluna); se a chave nao existe, a linha e nova.
Assim, eventos repetidos com a mesma chave que nao mudaram continuam na base.
Chave: requisicoes = Numero Requisicao; andamentos e garantias (sem identificador preenchido) =
Pasta + Evento/Garantia + Data(s) + Data de cadastro + Cadastrado Por.
O relatorio filtrado do ProJuris devolve alguns campos em MAIUSCULAS (ex.: Status "EM ANDAMENTO",
"EXECUTADA"); a chave ignora maiusculas e esses valores voltam a grafia da base completa.
Limite: linha apagada no ProJuris nao aparece no incremental e continua na base (baixar a completa de tempos em tempos).
Grava SAIDA e SAIDA.json (contagens). Nunca altera os arquivos de entrada."""
import csv, sys, json, os, time
csv.field_size_limit(10**9)
tipo, comp, inc, out = sys.argv[1:5]
if os.path.abspath(out) in (os.path.abspath(comp), os.path.abspath(inc)):
    sys.exit('SAIDA nao pode ser um dos arquivos de entrada')
COL = {'andamentos': ['Pasta', 'Evento', 'Data', 'Data de cadastro', 'Cadastrado Por'],
       'requisicoes': ['Número Requisição'],
       'garantias': ['Pasta', 'Garantia', 'Data de cadastro', 'Cadastrado Por']}[tipo]
def abre(p):
    fh = open(p, encoding='utf-8-sig', newline='')
    r = csv.reader(fh, delimiter=';'); return fh, r, next(r)
t = time.time()
fh, r, hi = abre(inc)
idx = [hi.index(c) for c in COL]
linhas_inc = list(r); fh.close()
U = lambda x: tuple(x[i].upper() for i in idx)
chaves = {U(x) for x in linhas_inc}
# valores todo em maiusculas no incremental: candidatos a voltar a grafia da completa
alvo = {}
for x in linhas_inc:
    for i, v in enumerate(x):
        if v and v == v.upper() and v != v.lower(): alvo.setdefault(i, set()).add(v)
alvo = {i: vs for i, vs in alvo.items() if len(vs) <= 300 and i not in idx}  # so campos de categoria
grafia = {i: {} for i in alvo}
if tipo == 'requisicoes' and any(not k[0] for k in chaves):
    sys.exit('incremental com linha sem identificador')
pendentes = {}  # chave -> linhas da completa com essa chave (decididas no fim)
fh, r, hc = abre(comp)
if hc != hi: sys.exit('colunas diferentes entre completa e incremental')
tmp = out + '.parcial'
n_comp = n_fora = 0
with open(tmp, 'w', encoding='utf-8-sig', newline='') as fo:
    w = csv.writer(fo, delimiter=';', quoting=csv.QUOTE_MINIMAL)
    w.writerow(hc)
    for x in r:
        n_comp += 1
        for i, vs in alvo.items():
            v = x[i]
            if v and v != v.upper() and v.upper() in vs: grafia[i].setdefault(v.upper(), v)
        k = U(x)
        if k in chaves: pendentes.setdefault(k, []).append(x); continue
        w.writerow(x)
    n_grafia = 0
    for y in linhas_inc:
        for i, m in grafia.items():
            if y[i] in m: y[i] = m[y[i]]; n_grafia += 1
    for y in linhas_inc:
        c = pendentes.get(U(y))
        if c:
            j = max(range(len(c)), key=lambda j: sum(a.upper() == b.upper() for a, b in zip(c[j], y)))
            c.pop(j); n_fora += 1
    for c in pendentes.values(): w.writerows(c)
    w.writerows(linhas_inc)
fh.close()
os.replace(tmp, out)
info = dict(tipo=tipo, completa=os.path.basename(comp), incremental=os.path.basename(inc),
            linhas_completa=n_comp, linhas_incremental=len(linhas_inc), substituidas=n_fora,
            novas=len(linhas_inc) - n_fora, linhas_saida=n_comp - n_fora + len(linhas_inc),
            valores_grafia_corrigida=n_grafia,
            colunas_grafia={hc[i]: len(m) for i, m in grafia.items() if m}, chave=COL, segundos=round(time.time() - t, 1))
json.dump(info, open(out + '.json', 'w'), ensure_ascii=False, indent=1)
print(json.dumps(info, ensure_ascii=False))
