"""Diff two snapshots of one state and append the changes to the state's change log.

Usage: mudancas.py <old.parquet> <new.parquet> <mudancas_dir> <snapshot_date YYYY-MM-DD>
Writes <mudancas_dir>/<uf>_<date>.parquet with tipo = novo | alterado | removido.
A record is 'alterado' when any attribute or its geometry differs.
"""
import os
import sys
from pathlib import Path

import duckdb


def main(old, new, outdir, snap_date):
    Path(outdir).mkdir(parents=True, exist_ok=True)
    con = duckdb.connect()
    # Cap memory so a big state does not starve other services on the host; DuckDB spills to disk.
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("LOAD spatial;")
    uf = con.execute(f"SELECT any_value(uf) FROM read_parquet('{new}')").fetchall()[0][0].lower()
    out = f"{outdir}/{uf}_{snap_date}.parquet"
    con.execute(f"""
        COPY (
          WITH a AS (SELECT *, md5(concat_ws('|', status_imovel, condicao, tipo_imovel, area_ha,
                                             modulos_fiscais, data_atualizacao, ST_AsHEXWKB(geom))) AS h
                     FROM read_parquet('{old}')),
               b AS (SELECT *, md5(concat_ws('|', status_imovel, condicao, tipo_imovel, area_ha,
                                             modulos_fiscais, data_atualizacao, ST_AsHEXWKB(geom))) AS h
                     FROM read_parquet('{new}'))
          SELECT DATE '{snap_date}' AS data_snapshot,
                 CASE WHEN a.cod_imovel IS NULL THEN 'novo'
                      WHEN b.cod_imovel IS NULL THEN 'removido'
                      ELSE 'alterado' END AS tipo,
                 coalesce(b.cod_imovel, a.cod_imovel) AS cod_imovel,
                 coalesce(b.uf, a.uf) AS uf,
                 coalesce(b.municipio, a.municipio) AS municipio,
                 a.condicao AS condicao_antes, b.condicao AS condicao_depois,
                 a.status_imovel AS status_antes, b.status_imovel AS status_depois,
                 a.area_ha AS area_antes, b.area_ha AS area_depois
          FROM a FULL OUTER JOIN b ON a.cod_imovel = b.cod_imovel
          WHERE a.h IS DISTINCT FROM b.h
        ) TO '{out}' (FORMAT parquet, COMPRESSION zstd)
    """)
    print(con.execute(f"SELECT tipo, count(*) FROM read_parquet('{out}') GROUP BY 1 ORDER BY 1").fetchall(), "->", out)


if __name__ == "__main__":
    main(*sys.argv[1:5])
