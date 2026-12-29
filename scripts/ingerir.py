"""Build one state's snapshot: raw WFS GeoJSON pages -> Hilbert-sorted GeoParquet.

Usage: ingerir.py <raw_dir> <layer> <out.parquet>
"""
import glob
import os
import sys
import tempfile

import duckdb


def main(raw_dir, layer, out):
    # A database file next to the output, not in memory: the table goes to disk and the
    # memory limit holds for states several times the server's RAM.
    with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(out))) as tmp:
        ingerir(raw_dir, layer, out, duckdb.connect(os.path.join(tmp, "ingest.duckdb")))


def ingerir(raw_dir, layer, out, con):
    # Cap memory so a big state does not starve other services on the host; DuckDB spills to disk.
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("INSTALL spatial; LOAD spatial; SET preserve_insertion_order = false;")
    # One page (~5 MB of GeoJSON) at a time into typed columns on disk: reading every page at
    # once held the raw JSON of the whole state in memory and failed on the big states.
    pages = sorted(glob.glob(f"{raw_dir}/{layer}_*.json"))
    if not pages:
        raise SystemExit(f"no pages in {raw_dir}")
    for n, page in enumerate(pages):
        # read_json reserves twice maximum_object_size up front: size it to this page.
        sql = f"""
            SELECT
                feat->>'$.properties.cod_imovel'                      AS cod_imovel,
                feat->>'$.properties.uf'                              AS uf,
                feat->>'$.properties.municipio'                       AS municipio,
                (feat->>'$.properties.cod_municipio_ibge')::INTEGER   AS cod_municipio_ibge,
                feat->>'$.properties.status_imovel'                   AS status_imovel,
                feat->>'$.properties.condicao'                        AS condicao,
                feat->>'$.properties.tipo_imovel'                     AS tipo_imovel,
                (feat->>'$.properties.area')::DOUBLE                  AS area_ha,
                (feat->>'$.properties.m_fiscal')::DOUBLE              AS modulos_fiscais,
                (feat->>'$.properties.dat_criacao')::TIMESTAMPTZ      AS dat_criacao,
                (feat->>'$.properties.data_atualizacao')::TIMESTAMPTZ AS data_atualizacao,
                ST_GeomFromGeoJSON(feat->'$.geometry')                AS geom
            FROM (SELECT unnest(features, recursive := false) AS feat
                  FROM read_json('{page}', maximum_object_size = {os.path.getsize(page) + (1 << 20)},
                                 columns = {{'features': 'JSON[]'}}))"""
        con.execute(f"CREATE TABLE imoveis AS {sql}" if n == 0 else f"INSERT INTO imoveis {sql}")
    dup = con.execute("SELECT count(*) - count(DISTINCT cod_imovel) FROM imoveis").fetchall()[0][0]
    if dup:
        # Paging by startIndex over a live table can repeat rows; keep the latest update.
        con.execute("""
            CREATE OR REPLACE TABLE imoveis AS
            SELECT * FROM imoveis
            QUALIFY row_number() OVER (PARTITION BY cod_imovel
                                       ORDER BY data_atualizacao DESC NULLS LAST) = 1
        """)
    con.execute("""
        ALTER TABLE imoveis ADD COLUMN xmin DOUBLE; ALTER TABLE imoveis ADD COLUMN ymin DOUBLE;
        ALTER TABLE imoveis ADD COLUMN xmax DOUBLE; ALTER TABLE imoveis ADD COLUMN ymax DOUBLE;
        UPDATE imoveis SET xmin = ST_XMin(geom), ymin = ST_YMin(geom),
                           xmax = ST_XMax(geom), ymax = ST_YMax(geom);
    """)
    con.execute(f"""
        COPY (SELECT * FROM imoveis
              ORDER BY ST_Hilbert(geom, (SELECT ST_Extent(ST_Extent_Agg(geom)) FROM imoveis)))
        TO '{out}' (FORMAT parquet, COMPRESSION zstd, ROW_GROUP_SIZE 10000)
    """)
    n = con.execute("SELECT count(*) FROM imoveis").fetchall()[0][0]
    print(f"{n} imoveis ({dup} duplicates removed) -> {out}")


if __name__ == "__main__":
    main(*sys.argv[1:4])
