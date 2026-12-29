"""Recent deforestation alerts (DETER, INPE) inside each CAR record of one state.

PRODES is yearly (August to July) and published months later; DETER maps clearings within days,
for the Amazon and the Cerrado only. Alerts from the last JANELA_DIAS days cover the period PRODES
has not consolidated yet, which is what a lender watching a loan needs to know about.

Classes kept: clear-cut deforestation, deforestation with vegetation left, and mining. Degradation
and burn scars are left out: they are not suppression of native vegetation.

Usage: deter.py <uf> <snap.parquet> <data_dir>  ->  <data_dir>/deter/<uf>.parquet
"""
import os
import sys
import urllib.parse
from datetime import date, timedelta
from pathlib import Path

import duckdb

sys.path.insert(0, os.path.dirname(__file__))
from socioambiental import paged, poligono, read_csv_wfs, terrabrasilis_csv  # noqa: E402

CAMADAS = ["deter-amz:deter_amz", "deter-cerrado-nb:deter_cerrado"]
CLASSES = ("DESMATAMENTO_CR", "DESMATAMENTO_VEG", "MINERACAO")
JANELA_DIAS = 548  # 18 months: longer than PRODES takes to consolidate a year
MIN_HA = 1.0       # same floor as PRODES hits: less inside a record is border misalignment
PAGE = 5000


def main(uf, snap, data):
    uf = uf.lower()
    desde = date.today() - timedelta(days=JANELA_DIAS)
    raw = Path(data, "raw_deter", uf)
    classes = ",".join(f"'{c}'" for c in CLASSES)
    for layer in CAMADAS:
        cql = urllib.parse.quote(f"uf='{uf.upper()}' AND view_date>='{desde}' AND classname IN ({classes})")
        url = lambda off, layer=layer: terrabrasilis_csv(layer, off, PAGE, "gid", cql)
        paged(url, PAGE, raw, "deter_" + layer.split(":")[0], lambda rows: rows, ext="csv")

    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("LOAD spatial; SET geometry_always_xy = true; SET threads = 2;")
    con.execute(f"""
        CREATE TABLE alerta AS
        SELECT view_date::DATE AS data, classname AS classe, {poligono("ST_GeomFromText(geom)")} AS geom
        FROM {read_csv_wfs(f'{raw}/deter_*.csv')} WHERE geom IS NOT NULL AND geom <> ''""")
    con.execute(f"CREATE TABLE im AS SELECT cod_imovel, {poligono('geom')} AS geom FROM read_parquet('{snap}') WHERE status_imovel <> 'CA'")
    out = Path(data, "deter"); out.mkdir(parents=True, exist_ok=True)
    con.execute(f"""
        COPY (
          WITH x AS (
            SELECT i.cod_imovel, a.data, a.classe, ST_Area_Spheroid(ST_Intersection(i.geom, a.geom)) / 1e4 AS ha
            FROM im i JOIN alerta a ON ST_Intersects(i.geom, a.geom))
          SELECT cod_imovel, count(*) AS deter_n, round(sum(ha), 2) AS deter_ha, max(data) AS deter_ultimo,
                 list({{'data': data, 'classe': classe, 'ha': round(ha, 2)}} ORDER BY data DESC) AS deter
          FROM x WHERE ha >= 0.01 GROUP BY 1 HAVING sum(ha) >= {MIN_HA})
        TO '{out}/{uf}.parquet.tmp' (FORMAT parquet)""")
    print(con.execute(f"SELECT count(*), sum(deter_ha) FROM read_parquet('{out}/{uf}.parquet.tmp')").fetchall(),
          "alerts:", con.execute("SELECT count(*) FROM alerta").fetchone()[0], flush=True)
    os.replace(f"{out}/{uf}.parquet.tmp", f"{out}/{uf}.parquet")


if __name__ == "__main__":
    main(*sys.argv[1:4])
