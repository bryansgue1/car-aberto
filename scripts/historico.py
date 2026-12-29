"""Summarise the Sicar history layer (one row per past version) into one row per record.

Usage: historico.py <raw_dir> <layer> <out.parquet> [<versions_out.parquet>]
  primeira_inscricao  earliest version date: the real registration date (the main layer
                      only carries the date of the current version)
  n_versoes_anteriores number of superseded versions, i.e. rectifications sent
The optional second output keeps one row per (cod_imovel, version date): the monthly
timeline of registrations and rectifications is built from it.
"""
import glob
import os
import sys

import duckdb

# read_json reserves twice maximum_object_size per reader: size it to the largest page.
FEATS = """SELECT unnest(features, recursive := false) AS f
           FROM read_json('{raw_dir}/{layer}_*.json', maximum_object_size = {maior},
                          columns = {{'features': 'JSON[]'}})"""


def main(raw_dir, layer, out, versions_out=None):
    maior = max(os.path.getsize(f) for f in glob.glob(f"{raw_dir}/{layer}_*.json")) + (1 << 20)
    con = duckdb.connect()
    # Cap memory so a big state does not starve other services on the host; DuckDB spills to disk.
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("SET threads = 2")  # each JSON reader reserves twice the largest page up front
    con.execute(f"""
        COPY (
          WITH v AS ({FEATS.format(raw_dir=raw_dir, layer=layer, maior=maior)})
          SELECT f->>'$.properties.cod_imovel' AS cod_imovel,
                 min((f->>'$.properties.dat_criacao')::TIMESTAMPTZ) AS primeira_inscricao,
                 count(DISTINCT f->>'$.properties.dat_criacao') AS n_versoes_anteriores
          FROM v GROUP BY 1
        ) TO '{out}' (FORMAT parquet, COMPRESSION zstd)
    """)
    print(con.execute(f"SELECT count(*), sum(n_versoes_anteriores), max(n_versoes_anteriores) FROM read_parquet('{out}')").fetchall())
    if versions_out:
        con.execute(f"""
            COPY (
              WITH v AS ({FEATS.format(raw_dir=raw_dir, layer=layer, maior=maior)})
              SELECT DISTINCT f->>'$.properties.cod_imovel' AS cod_imovel,
                     (f->>'$.properties.dat_criacao')::TIMESTAMPTZ AS versao
              FROM v
            ) TO '{versions_out}' (FORMAT parquet, COMPRESSION zstd)
        """)


if __name__ == "__main__":
    main(*sys.argv[1:5])
