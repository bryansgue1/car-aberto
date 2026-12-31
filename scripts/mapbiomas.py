"""Validated deforestation alerts from MapBiomas Alerta inside each CAR record of one state.

MapBiomas Alerta checks every alert against before/after high-resolution images and publishes a
report (laudo) per alert, weekly, for all biomes; the alerts are what many lenders and prosecutors
cite. Source: the public GeoServer behind the MapBiomas Alerta platform map
(maps.alerta.mapbiomas.org, layer mapbiomas-alertas:dashboard-alerts), data under CC BY 4.0. The CSV
output carries full-precision WKT; WFS 1.0.0 keeps longitude/latitude order. The layer has no state
field, so the request is the state's bounding box and the crossing does the rest.

Area inside a record: exact intersection on the ellipsoid. An alert counts if it overlaps the record
by at least MIN_HA or covers at least half of itself there (alerts start at about 0.3 ha).

Accuracy check: MapBiomas crosses every alert with the CAR itself (rural_properties_list, with the
intersection area). Comparing their pairs (alert, record) and areas with ours measures how well our
crossing reproduces an independent one; written to <data_dir>/precisao/mapbiomas_<uf>.json. Their
CAR copy is older than ours (records rectified or replaced since differ), so disagreement bounds our
error from above.

Usage: mapbiomas.py <uf> <snap.parquet> <data_dir>  ->  <data_dir>/mapbiomas/<uf>.parquet
"""
import json
import os
import sys
from datetime import date
from pathlib import Path

import duckdb

sys.path.insert(0, os.path.dirname(__file__))
from socioambiental import paged, poligono, read_csv_wfs  # noqa: E402

WFS = "https://maps.alerta.mapbiomas.org/geoserver/ows"
CAMADA = "mapbiomas-alertas:dashboard-alerts"
CAMPOS = "alert_code,detected_at,published_at,area_ha,deforestation_classes,rural_properties_list,geom"
MIN_HA = 0.1
MIN_FRAC = 0.5
PAGE = 5000


def main(uf, snap, data):
    uf = uf.lower()
    raw = Path(data, "raw_mapbiomas", uf)
    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("LOAD spatial; SET geometry_always_xy = true; SET threads = 2;")
    x0, y0, x1, y1 = con.execute(f"""SELECT ST_XMin(e), ST_YMin(e), ST_XMax(e), ST_YMax(e)
                                     FROM (SELECT ST_Extent_Agg(geom) AS e FROM read_parquet('{snap}'))""").fetchall()[0]
    url = lambda off: (f"{WFS}?service=WFS&version=1.0.0&request=GetFeature&typeName={CAMADA}"
                       f"&propertyName={CAMPOS}&maxFeatures={PAGE}&startIndex={off}&sortBy=alert_code"
                       f"&outputFormat=csv&BBOX={x0},{y0},{x1},{y1}")
    paged(url, PAGE, raw, "mba", lambda rows: rows, ext="csv")

    con.execute(f"""
        CREATE TABLE alerta AS
        SELECT alert_code::BIGINT AS codigo, left(detected_at, 10)::DATE AS detectado,
               left(published_at, 10)::DATE AS publicado,
               list_transform(string_split(trim(deforestation_classes, '{{}}'), ','), lambda c: trim(c, '"')) AS classes,
               {poligono("ST_GeomFromText(geom)")} AS geom
        FROM {read_csv_wfs(f'{raw}/mba_*.csv')} WHERE geom IS NOT NULL AND geom <> ''""")
    con.execute(f"CREATE TABLE im AS SELECT cod_imovel, {poligono('geom')} AS geom FROM read_parquet('{snap}') "
                "WHERE status_imovel <> 'CA'")
    out = Path(data, "mapbiomas"); out.mkdir(parents=True, exist_ok=True)
    con.execute(f"""
        COPY (
          WITH x AS (
            SELECT i.cod_imovel, a.codigo, a.detectado, a.publicado, a.classes,
                   ST_Area_Spheroid(ST_Intersection(i.geom, a.geom)) / 1e4 AS ha, ST_Area_Spheroid(a.geom) / 1e4 AS ha_alerta
            FROM im i JOIN alerta a ON ST_Intersects(i.geom, a.geom))
          SELECT cod_imovel, count(*) AS mba_n, round(sum(ha), 2) AS mba_ha, max(detectado) AS mba_ultimo,
                 -- detection after the rural-credit (31/07/2019) and EUDR (31/12/2020) cut-offs
                 round(coalesce(sum(ha) FILTER (WHERE detectado > DATE '2019-07-31'), 0), 2) AS mba_pos2019_ha,
                 round(coalesce(sum(ha) FILTER (WHERE detectado > DATE '2020-12-31'), 0), 2) AS mba_pos_eudr_ha,
                 list({{'codigo': codigo, 'detectado': detectado, 'publicado': publicado, 'classes': classes,
                        'ha': round(ha, 2)}} ORDER BY detectado DESC) AS mba
          FROM x WHERE ha >= {MIN_HA} OR ha >= {MIN_FRAC} * ha_alerta GROUP BY 1)
        TO '{out}/{uf}.parquet.tmp' (FORMAT parquet)""")
    print(con.execute(f"SELECT count(*), round(sum(mba_ha)), max(mba_ultimo) FROM read_parquet('{out}/{uf}.parquet.tmp')").fetchall(),
          "alerts in bbox:", con.execute("SELECT count(*) FROM alerta").fetchall()[0][0], flush=True)
    os.replace(f"{out}/{uf}.parquet.tmp", f"{out}/{uf}.parquet")
    precisao(con, uf, raw, snap, data)


def precisao(con, uf, raw, snap, data):
    """Agreement between our alert x record pairs and the ones MapBiomas publishes."""
    con.execute(f"""
        CREATE TABLE deles AS
        SELECT alert_code::BIGINT AS codigo, p->>'$.code' AS cod_imovel, (p->>'$.intersection_area')::DOUBLE AS ha
        FROM (SELECT alert_code, unnest(CAST(rural_properties_list AS JSON[])) AS p
              FROM {read_csv_wfs(f'{raw}/mba_*.csv')}
              WHERE rural_properties_list IS NOT NULL AND rural_properties_list NOT IN ('', '[]'))
        WHERE p->>'$.code' LIKE '{uf.upper()}-%'""")
    con.execute(f"CREATE TABLE ativos AS SELECT cod_imovel, dat_criacao::DATE AS versao FROM read_parquet('{snap}') "
                "WHERE status_imovel <> 'CA'")
    con.execute(f"""
        CREATE TABLE nossos AS
        SELECT cod_imovel, m.codigo, m.ha, m.publicado, a.versao
        FROM (SELECT cod_imovel, unnest(mba) AS m FROM read_parquet('{data}/mapbiomas/{uf}.parquet')) JOIN ativos a USING (cod_imovel)""")
    r = con.execute(f"""
        WITH d AS (SELECT * FROM deles WHERE ha >= {MIN_HA}),
             d_ativos AS (SELECT * FROM d SEMI JOIN ativos USING (cod_imovel)),
             par AS (SELECT d.ha AS ha_deles, n.ha AS ha_nosso FROM d_ativos d JOIN nossos n USING (cod_imovel, codigo))
        SELECT (SELECT count(*) FROM d) AS pares_mapbiomas,
               (SELECT count(*) FROM d_ativos) AS pares_mapbiomas_com_imovel_ativo_hoje,
               (SELECT count(*) FROM par) AS pares_que_tambem_achamos,
               (SELECT count(*) FROM nossos) AS pares_nossos,
               (SELECT count(*) FROM nossos n SEMI JOIN deles d USING (cod_imovel, codigo)) AS pares_nossos_confirmados,
               -- the fair subset: overlap of at least 1 ha, record version older than the alert's publication
               (SELECT count(*) FROM nossos WHERE ha >= 1 AND versao <= publicado) AS pares_nossos_comparaveis,
               (SELECT count(*) FROM nossos n SEMI JOIN deles d USING (cod_imovel, codigo)
                WHERE n.ha >= 1 AND n.versao <= n.publicado) AS pares_nossos_comparaveis_confirmados,
               (SELECT median(abs(ha_nosso - ha_deles) / nullif(ha_deles, 0)) FROM par) AS diferenca_area_mediana,
               (SELECT corr(ha_nosso, ha_deles) FROM par) AS correlacao_area,
               (SELECT round(100 * avg((abs(ha_nosso - ha_deles) <= greatest(0.1, 0.05 * ha_deles))::INT), 1) FROM par)
                 AS pct_area_dentro_de_5pct
    """).fetchall()[0]
    k = ["pares_mapbiomas", "pares_mapbiomas_com_imovel_ativo_hoje", "pares_que_tambem_achamos", "pares_nossos",
         "pares_nossos_confirmados", "pares_nossos_comparaveis", "pares_nossos_comparaveis_confirmados", "diferenca_area_mediana", "correlacao_area", "pct_area_dentro_de_5pct"]
    res = dict(zip(k, r))
    res["revocacao_pct"] = round(100 * res["pares_que_tambem_achamos"] / res["pares_mapbiomas_com_imovel_ativo_hoje"], 1) \
        if res["pares_mapbiomas_com_imovel_ativo_hoje"] else None
    res["precisao_pct"] = round(100 * res["pares_nossos_confirmados"] / res["pares_nossos"], 1) if res["pares_nossos"] else None
    res["precisao_comparavel_pct"] = (round(100 * res["pares_nossos_comparaveis_confirmados"] / res["pares_nossos_comparaveis"], 1)
                                      if res["pares_nossos_comparaveis"] else None)
    res["diferenca_area_mediana"] = round(100 * (res["diferenca_area_mediana"] or 0), 2)
    res["correlacao_area"] = round(res["correlacao_area"] or 0, 4)
    res.update(uf=uf.upper(), fonte="MapBiomas Alerta, rural_properties_list (cruzamento feito pelo MapBiomas)",
               calculado_em=str(date.today()))
    Path(data, "precisao").mkdir(exist_ok=True)
    Path(data, "precisao", f"mapbiomas_{uf}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    print(json.dumps(res, ensure_ascii=False), flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
