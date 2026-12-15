"""Roda um gerencial_dados.py (cópia ou original) com ordem fixa nos resultados, para o teste de ouro.

Uso: python -B determinista.py SCRIPT SAIDA.json HISTORICO.csv.gz

O motor pede ao DuckDB 4 núcleos e "preserve_insertion_order=false". Com isso, consultas sem ORDER BY (por exemplo
SELECT DISTINCT evento) devolvem as linhas numa ordem diferente a cada rodada. Os totais conferidos não mudaram, mas as listas e os
códigos dos dicionários mudam de posição, e a comparação chave por chave acusa diferenças que não existem.
Para o teste de ouro, logo depois desse SET, este invólucro troca para 1 núcleo e preserve_insertion_order=true. Os dois
lados (cópia e original) rodam com o mesmo invólucro. As regras e o script não mudam: só a execução fica determinística.
PYTHONHASHSEED=0 (definido por quem chama) fixa a ordem dos conjuntos do Python.
"""
import runpy
import sys

import duckdb

_conectar = duckdb.connect


class _Conexao:
    def __init__(self, con):
        self._con = con

    def execute(self, sql, *args, **kwargs):
        r = self._con.execute(sql, *args, **kwargs)
        if isinstance(sql, str) and "SET threads" in sql:
            self._con.execute("SET threads=1; SET preserve_insertion_order=true")
        return r

    def __getattr__(self, nome):
        return getattr(self._con, nome)


def _conectar_fixo(*args, **kwargs):
    return _Conexao(_conectar(*args, **kwargs))


if __name__ == "__main__":
    script = sys.argv[1]
    sys.argv = [script] + sys.argv[2:]
    duckdb.connect = _conectar_fixo
    runpy.run_path(script, run_name="__main__")
