"""Environmental themes each CAR record declared in Sicar: Legal Reserve, native vegetation,
consolidated area, Permanent Preservation Areas (APP) and the APP strip to be restored.

Source: Sicar's public-consultation WFS (consulta.car.gov.br, workspace consulta_publica), one
layer per theme for all Brazil, filtered by state. Only cod_imovel and the geometry are asked for;
each page is stored as Parquet (WKB) and a rerun resumes from the pages on disk.

Per record (areas geodesic on WGS84, ST_Area_Spheroid; overlapping polygons of one theme are
unioned first, so a hectare counts once):
  rl_ha               Legal Reserve declared (proposed, registered, or approved but not registered)
  vegetacao_nativa_ha native vegetation remnant
  consolidada_ha      consolidated rural area (use before 22/07/2008, Lei 12.651 art. 3 IV)
  app_ha              every APP layer
  app_recompor_ha     the app_escadinha_* layers: the APP strip in consolidated areas that the
                      law requires restoring (art. 61-A), drawn by Sicar itself
  rl_deficit_min_ha   lower bound of the Legal Reserve shortfall, only where the minimum is a single
                      number: outside the Legal Amazon the minimum is 20 % of the property (art. 12 II).
                      Records up to 4 fiscal modules keep the vegetation they had on 22/07/2008
                      (art. 67), so they get no figure. Art. 15 lets APP count toward the reserve:
                      the bound subtracts all declared APP, so a positive value is a shortfall under
                      any reading. Inside the Legal Amazon the minimum (80, 35 or 20 %) depends on
                      the vegetation type, which no public layer gives per record: no figure.

Usage: temas.py <uf> <snap.parquet> <data_dir>  ->  <data_dir>/temas/<uf>.parquet
"""
import json
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import duckdb

from socioambiental import poligono

WFS = "https://consulta.car.gov.br/geoserver/consulta_publica/wfs"
APP = ["app_area_altitude_superior_1800", "app_area_declividade_maior_45", "app_area_topo_morro",
       "app_banhado", "app_borda_chapada", "app_lago_natural", "app_manguezal", "app_nascente_olho_dagua",
       "app_reservatorio_artificial_decorrente_barramento", "app_reservatorio_geracao_energia_ate_24_08_2001",
       "app_restinga", "app_rio_10_a_50", "app_rio_200_a_600", "app_rio_50_a_200", "app_rio_acima_600",
       "app_rio_ate_10", "app_vereda"]
ESCADINHA = ["app_escadinha_lago_natural", "app_escadinha_nascente_olho_dagua", "app_escadinha_rio_10_a_50",
             "app_escadinha_rio_200_a_600", "app_escadinha_rio_50_a_200", "app_escadinha_rio_acima_600",
             "app_escadinha_rio_ate_10", "app_escadinha_vereda"]
TEMAS = {  # output column -> Sicar layers unioned into it
    "rl": ["arl_proposta", "arl_averbada", "arl_aprovada_nao_averbada"],
    "vegetacao_nativa": ["vegetacao_nativa"],
    "consolidada": ["area_consolidada"],
    "app": APP + ESCADINHA,
    "app_recompor": ESCADINHA,
}
AMAZONIA_LEGAL = {"AC", "AM", "AP", "PA", "RO", "RR", "MT", "TO", "MA"}  # Lei 12.651 art. 3 I
RL_MIN_FORA = 0.20
PAGE = 2000


def baixar(uf, layer, raw):
    """All pages of one layer for one state, as Parquet files layer_NNNN.parquet."""
    done = sorted(raw.glob(f"{layer}_*.parquet"))
    con = duckdb.connect()
    con.execute("LOAD spatial;")
    if done and con.execute(f"SELECT count(*) FROM '{done[-1]}'").fetchall()[0][0] < PAGE:
        return
    n = len(done)
    while True:
        q = {"service": "WFS", "version": "2.0.0", "request": "GetFeature", "typeNames": f"consulta_publica:{layer}",
             "CQL_FILTER": f"uf='{uf}'", "propertyName": "cod_imovel,geom", "outputFormat": "application/json",
             "srsName": "urn:ogc:def:crs:OGC:1.3:CRS84", "count": PAGE, "startIndex": n * PAGE}
        for tentativa in range(8):
            r = subprocess.run(["curl", "-s", "-m", "300", "-A", "car-aberto/0.2", f"{WFS}?{urllib.parse.urlencode(q)}"],
                               capture_output=True)
            try:
                if r.returncode:
                    raise RuntimeError(f"curl exit {r.returncode}")
                feats = json.loads(r.stdout)["features"]
                break
            except (RuntimeError, json.JSONDecodeError, KeyError) as e:
                espera = min(300, 15 * 2 ** tentativa)
                print(f"{layer} page {n}: {str(e)[:100]}; retry in {espera}s", flush=True)
                time.sleep(espera)
        else:
            raise SystemExit(f"{layer}: gave up at page {n}")
        tmp = raw / f"{layer}_{n:04d}.json"
        tmp.write_text("\n".join(json.dumps({"c": f["properties"]["cod_imovel"], "g": json.dumps(f["geometry"])})
                                 for f in feats if f.get("geometry")))
        con.execute(f"""COPY (SELECT c AS cod_imovel, ST_GeomFromGeoJSON(g) AS geom
                              FROM read_json('{tmp}', format = 'newline_delimited',
                                             columns = {{'c': 'VARCHAR', 'g': 'VARCHAR'}},
                                             maximum_object_size = 64000000))
                        TO '{raw / f"{layer}_{n:04d}.parquet"}' (FORMAT parquet)""")
        tmp.unlink()
        print(layer, n, len(feats), flush=True)
        if len(feats) < PAGE:
            return
        n += 1
        time.sleep(2)


def main(uf, snap, data):
    # Sicar's geoserver answers only from some networks (it times out from abroad): check in 30 s
    # instead of spending an hour of retries on every layer.
    ping = subprocess.run(["curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "-m", "30", "-A", "car-aberto/0.2",
                           f"{WFS}?service=WFS&version=2.0.0&request=GetCapabilities"], capture_output=True, text=True)
    if ping.stdout != "200":
        raise SystemExit(f"temas: Sicar geoserver unreachable from here (HTTP {ping.stdout or 'none'})")
    uf = uf.upper()
    raw = Path(data, "raw_temas", uf.lower())
    raw.mkdir(parents=True, exist_ok=True)
    for layer in sorted({x for ls in TEMAS.values() for x in ls}):
        baixar(uf, layer, raw)
    con = duckdb.connect(str(raw / "temas.duckdb"))
    con.execute("LOAD spatial; SET geometry_always_xy = true;")
    cols = []
    for tema, layers in TEMAS.items():
        # An empty layer page is written with geom as BLOB (no rows to type it): leave those out.
        files = [str(f) for l in layers for f in sorted(raw.glob(f"{l}_*.parquet"))
                 if con.execute(f"SELECT count(*) FROM '{f}'").fetchall()[0][0]]
        if not files:
            con.execute(f"CREATE OR REPLACE TABLE t_{tema} AS SELECT NULL::VARCHAR AS cod_imovel, NULL::DOUBLE AS ha WHERE false")
        else:
            con.execute(f"""CREATE OR REPLACE TABLE t_{tema} AS
                SELECT cod_imovel, ST_Area_Spheroid(ST_Union_Agg(g)) / 1e4 AS ha
                -- repaired part by part: GEOS refuses to repair some whole multipolygons ("mixed-dimension")
                FROM (SELECT cod_imovel, {poligono('p')} AS g
                      FROM (SELECT cod_imovel, unnest(ST_Dump(geom)).geom AS p FROM read_parquet({files})))
                WHERE NOT ST_IsEmpty(g)
                GROUP BY cod_imovel""")
        cols.append(f"round(coalesce(t_{tema}.ha, 0), 4) AS {tema}_ha")
    joins = " ".join(f"LEFT JOIN t_{t} USING (cod_imovel)" for t in TEMAS)
    deficit = ("NULL::DOUBLE" if uf in AMAZONIA_LEGAL else
               f"""CASE WHEN s.modulos_fiscais > 4 THEN round(greatest(0, {RL_MIN_FORA} * s.area_ha
                        - coalesce(t_rl.ha, 0) - coalesce(t_app.ha, 0)), 4) END""")
    Path(data, "temas").mkdir(exist_ok=True)
    out = Path(data, "temas", f"{uf.lower()}.parquet")
    con.execute(f"""COPY (SELECT s.cod_imovel, {", ".join(cols)}, {deficit} AS rl_deficit_min_ha
                          FROM read_parquet('{snap}') s {joins}) TO '{out}.tmp' (FORMAT parquet)""")
    Path(f"{out}.tmp").rename(out)
    r = con.execute(f"""SELECT count(*), count(*) FILTER (WHERE rl_ha > 0), count(*) FILTER (WHERE app_recompor_ha > 0),
                               count(*) FILTER (WHERE rl_deficit_min_ha > 0), round(sum(rl_deficit_min_ha))
                        FROM '{out}'""").fetchall()[0]
    print(f"{uf}: {r[0]} records, {r[1]} with Legal Reserve, {r[2]} with APP to restore, "
          + (f"{r[3]} with a Legal Reserve shortfall ({r[4]} ha at least)" if uf not in AMAZONIA_LEGAL
             else "Legal Reserve shortfall not computed (Legal Amazon: the minimum depends on the vegetation type)"))


if __name__ == "__main__":
    main(*sys.argv[1:4])
