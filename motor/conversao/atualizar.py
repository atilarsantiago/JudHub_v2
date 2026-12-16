"""Converte tudo o que estiver em brutas/<DATA>/ para prontas/ e refaz o catálogo.

Uso: python3 atualizar.py DATA [--refazer] [--so TEXTO]
  DATA  AAAA-MM-DD = nome da subpasta em brutas/ (dia em que as bases foram extraídas)
  --refazer  converte de novo mesmo o que já está no catálogo
  --so       só arquivos cujo nome contém TEXTO (ex.: --so Andamentos)

Onde pôr cada arquivo (subpasta de brutas/<DATA>/) e como ele é reconhecido pelo nome:
  projuris/   "Andamentos ..." -> andamentos | "Requisicoes ..." -> requisicoes | "Garantias ..." -> garantias | "Liberacoes ..." -> liberacoes
              "Quitacoes ..." -> quitacoes | "Requisicoes financeiras ..." -> requisicoes_financeiras | "Movimentacao financeira ..." -> movimentacao_financeira | "Fluxo financeiro ..." -> fluxo_financeiro (módulo Requisições)
              "... 177 campos ..." ou "Projuris Base completa liminares ..." -> processos
              Arquivo com "incremental" no nome: é juntado (juntar_projuris.py) com a base completa mais recente
              de datas anteriores em brutas/; se na mesma data houver a completa da mesma tabela, vale a completa.
  pbl/        .zip com um xlsx por tabela (LiminaresWorkflow.xlsx ...) ou o .xlsx único antigo (uma aba por tabela)
  planilha_judicializacao/   .xlsx: cada aba vira aba_<nome> (layout antigo). Layout operacional (V7, com abas ESTEIRA GERAL /
              Base kanban alimentação): abas de esteira -> esteira_<aba> (cabeçalho na linha 2), kanban, acervo
  deliberacao/  "Base Geral ..." -> aba_<nome> | "Deliberações Alta Gestão - DDMMAAAA" -> diaria_* (data do nome)
Cada chamada do computador tem limite de 3 minutos: se houver muitas bases, rodar com --so por partes
(andamentos completa leva ~45 s; junção do incremental ~70 s).
"""
import sys, os, re, csv, json, glob, subprocess, argparse, zipfile, unicodedata
AQUI = os.path.dirname(os.path.abspath(__file__)); PASTA = os.path.dirname(AQUI)
BRUTAS = os.path.join(PASTA, 'brutas'); PY = sys.executable
TMP = os.path.expanduser('~/conv_tmp'); os.makedirs(TMP, exist_ok=True)
sys.path.insert(0, AQUI)
from converter import abas_xlsx, nome as nome_col

def sem_acento(s): return unicodedata.normalize('NFKD', s).encode('ascii', 'ignore').decode().lower()

def ja_feito(origem, fonte):
    f = os.path.join(PASTA, 'catalogo', 'catalogo.csv')
    if not os.path.exists(f): return False
    tam = round(os.path.getsize(origem) / 1e6, 1); base = os.path.basename(origem)
    for r in csv.DictReader(open(f, encoding='utf-8-sig', newline=''), delimiter=';'):
        o = r['arquivo_origem']
        if r['fonte'] == fonte and (o == base or o.startswith(base + ' ')) and float(r['mb_origem']) == tam: return True
    return False

def roda(args):
    p = subprocess.run([PY, os.path.join(AQUI, 'converter.py')] + args, capture_output=True, text=True)
    for l in p.stdout.splitlines():
        try:
            d = json.loads(l); print(f"  ok {d['fonte']}/{d['tabela']} {d['data_base']}: {d['linhas']:,} linhas, {d['segundos']} s".replace(',', '.'))
        except ValueError: print('  ', l[:200])
    if p.returncode: print('  ERRO:', p.stderr.strip().splitlines()[-1][:400]); return False
    return True

def tabela_projuris(n):
    n = sem_acento(n)
    if '177 campos' in n or 'base completa liminares' in n: return 'processos'
    if n.startswith('requisicoes financeiras'): return 'requisicoes_financeiras'
    if n.startswith('conciliacao garantias'): return 'conciliacao_garantias'
    if n.startswith('movimentacao financeira'): return 'movimentacao_financeira'
    if n.startswith('fluxo financeiro'): return 'fluxo_financeiro'
    for k in ['andamentos', 'requisicoes', 'garantias', 'liberacoes', 'quitacoes']:
        if n.startswith(k): return k
    return None

def completa_anterior(tab, data):
    cands = []
    for d in sorted(os.listdir(BRUTAS)):
        if d >= data: continue
        for f in glob.glob(os.path.join(BRUTAS, d, 'projuris', '*.csv')):
            if tabela_projuris(os.path.basename(f)) == tab and 'incremental' not in f.lower(): cands.append(f)
    return cands[-1] if cands else None

PBL = {'liminares': ['LiminaresWorkflow', 'Liminares_Workflow'], 'bloqueios': ['BloqueiosWorkflow', 'Bloqueios_Workflow'],
       'transacoes': ['TransacoesWorkflow', 'Transacoes_Workflow'], 'transacoes_peticoes': ['TransacoesPeticoesWorkflow', 'Transacoes_Peticoes_Workflow'],
       'dados_pre_cadastro': ['DadosPreCadastroWorkflow', 'DadosPreCadastro'], 'finalizacoes': ['FinalizacoesWorkflow', 'Finalizacao_Workflow'],
       'cotacoes_negociacoes': ['CotacoesNegociacoesWorkflow', 'CotacoesNegociacoes_Worklow'], 'contatos': ['ContatosWorkflow', 'Contatos'],
       'autorizacoes': ['AutorizacoesWorkflow'], 'analises': ['AnalisesWorkflow'], 'agendamento_implantacoes': ['AgendamentoImplantacoesWorkflow'],
       'agendamento_consultas': ['AgendamentoConsultasWorkflow'], 'processos': ['ProcessosWorkflow'], 'peticoes': ['PeticoesWorkflow'],
       'medidas': ['MedidasWorkflow']}
def tabela_pbl(n):
    n = os.path.splitext(os.path.basename(n))[0]
    return next((t for t, ns in PBL.items() if n in ns), None)

ESTEIRAS = {'distribuicao', 'medprev', 'cirurgia', 'homecare', 'tea', 'hotline', 'oncologia', 'esteira geral', 'campanhas', 'nao assistencial'}

def main():
    ap = argparse.ArgumentParser(); ap.add_argument('data'); ap.add_argument('--refazer', action='store_true'); ap.add_argument('--so', default='')
    a = ap.parse_args(); raiz = os.path.join(BRUTAS, a.data)
    assert os.path.isdir(raiz), f'não existe {raiz}'
    for fonte in sorted(os.listdir(raiz)):
        for f in sorted(glob.glob(os.path.join(raiz, fonte, '*'))):
            b = os.path.basename(f)
            if a.so and a.so.lower() not in b.lower(): continue
            if not a.refazer and ja_feito(f, fonte): print('já convertido:', fonte, b); continue
            print(fonte, '<-', b)
            if fonte == 'projuris':
                tab = tabela_projuris(b)
                if not tab: print('  ignorado (nome não reconhecido)'); continue
                if 'incremental' in b.lower():
                    mesmas = [g for g in glob.glob(os.path.join(raiz, 'projuris', '*.csv')) if tabela_projuris(os.path.basename(g)) == tab and 'incremental' not in g.lower()]
                    if mesmas: print('  ignorado: a completa da mesma data vale mais'); continue
                    comp = completa_anterior(tab, a.data); assert comp, f'sem base completa anterior de {tab}'
                    junt = os.path.join(TMP, f'{tab}_juntada.csv')
                    print('  juntando com', os.path.relpath(comp, PASTA))
                    p = subprocess.run([PY, os.path.join(AQUI, 'juntar_projuris.py'), tab, comp, f, junt], capture_output=True, text=True)
                    if p.returncode: print('  ERRO na junção:', p.stderr[-400:]); continue
                    print('  ', p.stdout.strip()[-300:])
                    ok = roda([junt, 'projuris', tab, a.data])
                    os.remove(junt)
                    # o catálogo deve apontar para o incremental (é o arquivo que está em brutas)
                    if ok: marca_origem(tab, a.data, f, comp)
                else:
                    roda([f, 'projuris', tab, a.data])
            elif fonte == 'pbl':
                if b.lower().endswith('.zip'):
                    Z = zipfile.ZipFile(f)
                    for m in Z.namelist():
                        t = tabela_pbl(m)
                        if t and m.lower().endswith('.xlsx'):
                            roda([f, 'pbl', t, a.data, '--zip-membro', os.path.basename(m)])
                elif b.lower().endswith('.xlsx'):
                    for aba, _ in abas_xlsx(zipfile.ZipFile(f)):
                        t = tabela_pbl(aba)
                        if t: roda([f, 'pbl', t, a.data, '--aba', aba])
            elif fonte == 'planilha_judicializacao':
                abas = [x for x, _ in abas_xlsx(zipfile.ZipFile(f))]
                if any(sem_acento(x).strip() in ('esteira geral', 'base kanban alimentacao') for x in abas):
                    # layout operacional (V7, 15/12): abas de esteira com cabeçalho na linha 2 -> esteira_<aba>; kanban e acervo com cabeçalho na linha 1.
                    # Abas de pessoas, alocação, listas e de-para não entram (nomes de pessoas; só domínio).
                    for x in abas:
                        n = sem_acento(x).strip()
                        if n in ESTEIRAS: roda([f, fonte, ('' if n.startswith('esteira') else 'esteira_') + nome_col(n, 0), a.data, '--aba', x, '--linha-cabecalho', '2'])
                        elif n == 'base kanban alimentacao': roda([f, fonte, 'kanban', a.data, '--aba', x])
                        elif n == 'acervo': roda([f, fonte, 'acervo', a.data, '--aba', x])
                else:
                    roda([f, fonte, 'aba', a.data])
            elif fonte == 'deliberacao':
                m = re.search(r'(\d{2})(\d{2})(\d{4})', b)
                if 'base geral' in sem_acento(b): roda([f, fonte, 'aba', a.data])
                elif m:
                    d = f'{m.group(3)}-{m.group(2)}-{m.group(1)}'
                    for aba, _ in abas_xlsx(zipfile.ZipFile(f)):
                        n = sem_acento(aba)
                        t = 'diaria_liminares' if 'limin' in n and 'retorno' not in n else 'diaria_bloqueios' if 'bloq' in n and 'retorno' not in n \
                            else 'diaria_retornos_liminares' if 'retorno' in n and 'limin' in n else 'diaria_retornos_bloqueios' if 'retorno' in n else None
                        if t: roda([f, fonte, t, d, '--aba', aba])
            else:
                print('  pasta sem regra:', fonte)
    subprocess.run([PY, os.path.join(AQUI, 'catalogo.py')])

def marca_origem(tab, data, inc, comp):
    f = os.path.join(PASTA, 'catalogo', 'catalogo.csv')
    rows = list(csv.DictReader(open(f, encoding='utf-8-sig', newline=''), delimiter=';'))
    for r in rows:
        if r['fonte'] == 'projuris' and r['tabela'] == tab and r['data_base'] == data:
            r['arquivo_origem'] = f"{os.path.basename(inc)} (juntado com {os.path.relpath(comp, BRUTAS)})"
            r['mb_origem'] = str(round(os.path.getsize(inc) / 1e6, 1))
    w = csv.DictWriter(open(f + '.parcial', 'w', encoding='utf-8-sig', newline=''), rows[0].keys(), delimiter=';'); w.writeheader(); w.writerows(rows)
    os.replace(f + '.parcial', f)

if __name__ == '__main__':
    main()
