"""Roda um gerencial_dados.py (cópia ou original) com ordem fixa nos resultados. Usado SEMPRE: no rodar_motor e no teste de ouro.

Uso: python -B determinista.py SCRIPT SAIDA.json HISTORICO.csv.gz

O motor pede ao DuckDB 4 núcleos e "preserve_insertion_order=false". Com isso, consultas sem ORDER BY (por exemplo
SELECT DISTINCT evento) devolvem as linhas numa ordem diferente a cada rodada. Os totais conferidos não mudaram, mas as listas e os
códigos dos dicionários mudam de posição, e a comparação chave por chave acusa diferenças que não existem.
Em toda rodada (rodar_motor e teste de ouro), logo depois desse SET, este invólucro troca para 1 núcleo e preserve_insertion_order=true. Os dois
lados (cópia e original) rodam com o mesmo invólucro. As regras e o script não mudam: só a execução fica determinística.
PYTHONHASHSEED=0 (definido por quem chama) fixa a ordem dos conjuntos do Python.
"""
import os
import pickle
import runpy
import sys

import duckdb

_conectar = duckdb.connect
_trocas = []  # conexões em que o invólucro já trocou para 1 núcleo


class _Conexao:
    def __init__(self, con):
        self._con = con

    def execute(self, sql, *args, **kwargs):
        r = self._con.execute(sql, *args, **kwargs)
        if isinstance(sql, str) and "SET threads" in sql:
            self._con.execute("SET threads=1; SET preserve_insertion_order=true")
            _trocas.append(id(self._con))
        return r

    def __getattr__(self, nome):
        return getattr(self._con, nome)


def _conectar_fixo(*args, **kwargs):
    return _Conexao(_conectar(*args, **kwargs))


if __name__ == "__main__":
    script = sys.argv[1]
    sys.argv = [script] + sys.argv[2:]
    duckdb.connect = _conectar_fixo
    g = runpy.run_path(script, run_name="__main__")
    if os.environ.get("JUDHUB_DUMP_H") and "_H" in g:  # tabela de liminares da rodada, para a lista de processos x bases
        parcial = os.environ["JUDHUB_DUMP_H"] + ".parcial"
        try:  # (processos_por_base.py lê o _H, como o original lia do cube_src); se falhar, só as tabelas para IA ficam de fora
            with open(parcial, "wb") as f:
                pickle.dump({"_H": g["_H"]}, f)
            os.replace(parcial, os.environ["JUDHUB_DUMP_H"])  # nunca fica um h.pkl pela metade
        except Exception as e:
            try:
                os.remove(parcial)
            except OSError:
                pass
            sys.stderr.write(f"determinista.py: não gravei a tabela _H ({type(e).__name__}); o painel sai sem as tabelas para IA.\n")
    if os.environ.get("JUDHUB_DUMP_DINHEIRO"):  # banco do dinheiro (motor/banco_dinheiro.py): os lançamentos como o motor os classificou
        parcial = os.environ["JUDHUB_DUMP_DINHEIRO"] + ".parcial"
        try:
            with open(parcial, "wb") as f:
                pickle.dump({k: g[k] for k in ("_MV", "_LQ0", "gb_df", "_bxm", "_pg", "CORTE", "F", "_PRC", "_MF", "_B", "_BG") if k in g}, f)
            os.replace(parcial, os.environ["JUDHUB_DUMP_DINHEIRO"])
        except Exception as e:
            try:
                os.remove(parcial)
            except OSError:
                pass
            sys.stderr.write(f"determinista.py: não gravei os lançamentos de dinheiro ({type(e).__name__}); a rodada segue sem o banco do dinheiro.\n")
    if not _trocas:  # o motor não fez o SET esperado: a rodada não provou ser de 1 núcleo
        sys.stderr.write("determinista.py: o motor não pediu 'SET threads'; a rodada não foi determinística.\n")
        sys.exit(3)
