def grp(p):
    p=str(p).strip().upper() if isinstance(p,str) else ''
    if p in ('JURÍDICO','JURÍDICO TRIAGEM','JURÍDICO CADASTRO','JURÍDICO GESTÃO','GESTÃO','SELECIONE UMA ÁREA','ADMIN'): return 'Jurídico'
    if p.startswith('JUDICIALIZAÇÃO'): return 'Judicialização'
    if p in ('AUDITORIA','AUTORIZAÇÃO/AUDITORIA','JUNTA MÉDICA'): return 'Auditoria'
    if p=='GNMED': return 'GNMed'
    if p.startswith('CREDENCIAMENTO') or p in ('NEGOCIAÇÃO DE ATENDIMENTOS','FIDELIZAÇÃO REDE CREDENCIADA'): return 'Credenciamento'
    if p=='SUPPLY': return 'Supply'
    if p in ('TEA/MEDPREV','TERAPIA TEA'): return 'TEA'
    if p=='HOMECARE': return 'Home care'
    if p=='CONTROLE DE DELIBERAÇÕES': return 'Deliberação'
    if p in ('ONCOLOGIA','HOSPITAL','ATENDIMENTO/ACOLHIMENTO','FARMÁCIA','CASE','CLÍNICA','REDE DIAGNÓSTICO','GNHAP','FIDELIZAÇÃO REDE PRÓPRIA','CAMINT','ODONTO','BUCO MAXILO'): return 'Rede/atendimento'
    if p.startswith('CAFEX') or p in ('FATURAMENTO','CADASTRO','FINANCEIRO','NEGOCIAÇÃO COBRANÇA','CONTAS MÉDICAS','VENDAS DE SERVIÇOS') or p.startswith('RELACIONAMENTO'): return 'Não assist. (Cafex/Fat./Cad.)'
    return 'Outros'
ASSIST={'Auditoria','GNMed','Credenciamento','Supply','TEA','Home care','Rede/atendimento'}
NASSIST={'Não assist. (Cafex/Fat./Cad.)'}
JUR={'Jurídico','Judicialização'}
