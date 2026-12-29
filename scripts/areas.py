"""Cross each CAR record of one state with the protected and public lands that the
Manual de Crédito Rural (MCR 2-9, Atualização 756 of 15/05/2026) names as credit impediments.

  item 5-6   Unidade de Conservação in the CNUC (MMA)           -> conditioned: credit only if the
             activity follows the UC's Plano de Manejo (and, for public-domain UCs, only once
             land regularisation is concluded, which no public layer says)
  item 7     Terra Indígena homologada, regularizada or Reserva  -> impediment (other phases: attention)
             (FUNAI); not for applicants of the people living there
  item 8-9   quilombo land titled or partly titled               -> impediment (other phases: attention)
  item 14-15 Floresta Pública Tipo B (não destinada), CNFP (SFB) -> impediment above 15 fiscal modules;
             up to 15 it is allowed if native vegetation is kept there: conditioned

Sources, all public, fetched with the state's bounding box:
  * FUNAI        geoserver.funai.gov.br  Funai:tis_poligonais (its server omits a Sectigo
                 intermediate certificate, shipped in deploy/certs/ so TLS stays verified)
  * MMA / CNUC   geoservicos.inde.gov.br the newest MMA:cnuc_* layer listed in GetCapabilities
  * Quilombolas  INCRA's layer, as republished by Imagem (Esri Brasil) on ArcGIS Online: INCRA's
                 own download host (certificacao.incra.gov.br) has not resolved since November 2026
  * CNFP 2025    mapas.florestal.gov.br, national shapefile (230 MB), Tipo B kept; re-downloaded
                 only when the portal item changes

An overlap counts when it reaches AREA_MIN_HA or AREA_MIN_FRAC of the record: polygons drawn
independently disagree along shared borders, and a sliver there is not a property inside the area.

Usage: areas.py <uf> <snap.parquet> <data_dir>  ->  <data_dir>/areas/<uf>.parquet (per record)
                                                     and <data_dir>/areas_poligonos/<uf>.parquet
"""
import json
import os
import re
import sys
import tempfile
import urllib.parse
import zipfile
from pathlib import Path

import duckdb

sys.path.insert(0, os.path.dirname(__file__))
from socioambiental import curl, maior_pagina, paged, poligono  # noqa: E402

AREA_MIN_HA = 1.0
AREA_MIN_FRAC = 0.05
FUNAI = "https://geoserver.funai.gov.br/geoserver/Funai/ows"
FUNAI_CA = Path(__file__).parent.parent / "deploy" / "certs" / "sectigo-public-server-auth-ca-ov-r36.pem"
INDE = "https://geoservicos.inde.gov.br/geoserver/MMA/ows"
QUILOMBOS = ("https://services5.arcgis.com/qF5YxIC9zJuMN2dV/arcgis/rest/services/"
             "%C3%81reas_de_Quilombolas/FeatureServer/0/query")
CNFP_ITEM = "https://mapas.florestal.gov.br/portal/sharing/rest/content/items/2b752dfbf9254920bf8990ce363918af"
PAGE = 500


def ca_bundle(tmp):
    """System roots plus the intermediate FUNAI's server leaves out."""
    roots = next((p for p in ("/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt")
                  if os.path.exists(p)), None)
    out = Path(tmp) / "ca.pem"
    out.write_bytes((Path(roots).read_bytes() if roots else b"") + b"\n" + FUNAI_CA.read_bytes())
    return str(out)


def cnuc_layer():
    """The newest CNUC layer: names vary (cnuc_2026_03, cnuc_26_07_31), titles end in MM/YYYY."""
    caps = curl(f"{INDE}?service=WFS&version=1.1.0&request=GetCapabilities").decode("utf-8", "ignore")
    best = None
    for name, title in re.findall(r"<Name>(MMA:cnuc[^<]*)</Name>\s*<Title>([^<]*)</Title>", caps):
        m = re.search(r"(\d{2})/(\d{4})", title)
        if m:
            key = (int(m[2]), int(m[1]), "atualizado" in title.lower())
            best = max(best or (key, name), (key, name))
    if not best:
        raise SystemExit("CNUC: no layer in GetCapabilities")
    return best[1]


def wfs(base, layer, sort, bbox, raw, prefix, extra=()):
    q = {"service": "WFS", "version": "1.0.0", "request": "GetFeature", "typeName": layer,
         "outputFormat": "application/json", "srsName": "EPSG:4326", "maxFeatures": PAGE, "sortBy": sort,  # paging needs a stable order
         "bbox": ",".join(map(str, bbox)) + ",EPSG:4326"}
    url = lambda off: f"{base}?" + urllib.parse.urlencode({**q, "startIndex": off})
    paged(url, PAGE, raw, prefix, lambda d: d["features"], get=lambda u: curl(u, *extra))


def arcgis(base, bbox, raw, prefix):
    q = {"where": "1=1", "geometry": ",".join(map(str, bbox)), "geometryType": "esriGeometryEnvelope",
         "inSR": 4326, "spatialRel": "esriSpatialRelIntersects", "outFields": "*", "outSR": 4326,
         "orderByFields": "FID", "resultRecordCount": PAGE, "f": "geojson"}
    url = lambda off: f"{base}?" + urllib.parse.urlencode({**q, "resultOffset": off})
    paged(url, PAGE, raw, prefix, lambda d: d["features"])


def cnfp_tipo_b(data):
    """National Tipo B polygons, refreshed when the portal item's modified stamp changes."""
    cache = Path(data, "areas_cache"); cache.mkdir(parents=True, exist_ok=True)
    out, stamp = cache / "fpnd.parquet", cache / "fpnd.modified"
    modified = str(json.loads(curl(f"{CNFP_ITEM}?f=json"))["modified"])
    if out.exists() and stamp.exists() and stamp.read_text() == modified:
        return out
    with tempfile.TemporaryDirectory(dir=cache) as tmp:
        z = Path(tmp, "cnfp.zip")
        z.write_bytes(curl(f"{CNFP_ITEM}/data"))
        with zipfile.ZipFile(z) as zf:
            shp = next(n for n in zf.namelist() if n.lower().endswith(".shp"))
            zf.extractall(tmp)
        z.unlink()
        con = duckdb.connect()
        con.execute("LOAD spatial; SET geometry_always_xy = true;")
        con.execute(f"""COPY (SELECT nome, categoria, governo, orgao, uf, area_ha, ST_AsWKB({poligono('geom')}) AS geometry
                              FROM ST_Read('{Path(tmp, shp)}') WHERE tipo = 'TIPO B')
                        TO '{out}.tmp' (FORMAT parquet)""")
    os.replace(f"{out}.tmp", out)
    stamp.write_text(modified)
    return out


def main(uf, snap, data):
    uf = uf.lower()
    raw = Path(data, "raw_areas", uf)
    con = duckdb.connect()
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("LOAD spatial; SET geometry_always_xy = true;")
    con.execute("SET threads = 2")  # each JSON reader reserves twice the largest page up front
    con.execute(f"""CREATE TABLE im AS SELECT cod_imovel, coalesce(modulos_fiscais, 0) AS mf, {poligono('geom')} AS geom
                    FROM read_parquet('{snap}') WHERE status_imovel <> 'CA'""")
    bbox = [round(v, 4) for v in con.execute("SELECT min(xmin), min(ymin), max(xmax), max(ymax) "
                                             f"FROM read_parquet('{snap}') WHERE status_imovel <> 'CA'").fetchone()]

    with tempfile.TemporaryDirectory() as tmp:
        wfs(FUNAI, "Funai:tis_poligonais", "gid", bbox, raw, "ti", extra=("--cacert", ca_bundle(tmp)))
    wfs(INDE, cnuc_layer(), "ogc_fid", bbox, raw, "uc")
    arcgis(QUILOMBOS, bbox, raw, "quilombo")
    fpnd = cnfp_tipo_b(data)

    feats = lambda p: f"""(SELECT unnest(features, recursive := false) AS f FROM read_json('{raw}/{p}_*.json',
                           maximum_object_size = {maior_pagina(raw, f'{p}_*.json')}, columns = {{'features': 'JSON[]'}}))"""
    prop = lambda k: f"(f->>'$.properties.{k}')"
    geom = poligono("ST_GeomFromGeoJSON(f->'$.geometry')")
    # efeito: impedimento (MCR forbids), condicionado (allowed on a condition the applicant proves),
    # atencao (not an impediment, but the bank should know).
    con.execute(f"""
        CREATE TABLE areas AS
        SELECT 'terra_indigena' AS camada, {prop('terrai_nome')} AS nome,
               {prop('fase_ti')} || ', ' || lower({prop('modalidade_ti')}) AS situacao,
               CASE WHEN {prop('fase_ti')} IN ('Homologada', 'Regularizada') THEN 'impedimento' ELSE 'atencao' END AS efeito,
               {geom} AS geom
        FROM {feats('ti')} WHERE (f->>'$.geometry') IS NOT NULL AND (f->>'$.geometry') <> 'null'
        UNION ALL
        SELECT 'unidade_conservacao', {prop('nome_uc')},
               {prop('grupo')} || ', ' || {prop('esfera')} || '; plano de manejo: ' || coalesce({prop('pl_manejo')}, 'sem informação'),
               'condicionado', {geom}
        FROM {feats('uc')} WHERE (f->>'$.geometry') IS NOT NULL AND (f->>'$.geometry') <> 'null' AND coalesce({prop('situacao')}, 'Ativo') = 'Ativo'
        UNION ALL
        SELECT 'quilombola', 'Comunidade ' || array_to_string(list_transform(string_split(lower(trim({prop('nm_comunid')})), ' '),
                                                              lambda w: upper(w[1]) || w[2:]), ' '), lower(trim({prop('fase')})),
               CASE WHEN upper(trim({prop('fase')})) IN ('TITULADO', 'TITULO PARCIAL') OR {prop('st_titulad')} = 'T'
                    THEN 'impedimento' ELSE 'atencao' END, {geom}
        FROM {feats('quilombo')} WHERE (f->>'$.geometry') IS NOT NULL AND (f->>'$.geometry') <> 'null' AND upper(trim({prop('fase')})) <> 'TITULO ANULADO'
        UNION ALL
        SELECT 'floresta_publica_b', coalesce(nome, 'Floresta pública não destinada'), coalesce(governo, '') || ' ' || coalesce(orgao, ''),
               'impedimento', ST_GeomFromWKB(geometry)
        FROM read_parquet('{fpnd}')
        WHERE ST_Intersects(ST_GeomFromWKB(geometry), ST_MakeEnvelope({bbox[0]}, {bbox[1]}, {bbox[2]}, {bbox[3]}))""")
    con.execute(f"""
        CREATE TABLE x AS
        WITH o AS (
            SELECT i.cod_imovel, i.mf, a.camada, a.nome, a.situacao, a.efeito,
                   ST_Area_Spheroid(ST_Intersection(i.geom, a.geom)) / 1e4 AS ha, ST_Area_Spheroid(i.geom) / 1e4 AS ha_imovel
            FROM im i JOIN areas a ON ST_Intersects(i.geom, a.geom))
        SELECT cod_imovel, camada, nome, situacao,
               -- MCR 2-9-15 b: up to 15 fiscal modules, Tipo B land is allowed if native vegetation stays
               CASE WHEN camada = 'floresta_publica_b' AND mf <= 15 THEN 'condicionado' ELSE efeito END AS efeito,
               round(ha, 2) AS ha, round(100 * ha / nullif(ha_imovel, 0), 1) AS pct
        FROM o WHERE ha >= {AREA_MIN_HA} OR ha >= {AREA_MIN_FRAC} * ha_imovel""")
    out = Path(data, "areas"); out.mkdir(parents=True, exist_ok=True)
    con.execute(f"""
        COPY (SELECT cod_imovel,
                     list({{'camada': camada, 'nome': nome, 'situacao': situacao, 'efeito': efeito, 'ha': ha, 'pct': pct}}
                          ORDER BY efeito = 'impedimento' DESC, ha DESC) AS areas_restritas
              FROM x GROUP BY 1)
        TO '{out}/{uf}.parquet.tmp' (FORMAT parquet)""")
    # The polygons themselves, for checking a financed plot (gleba) that is not a whole record.
    pol = Path(data, "areas_poligonos"); pol.mkdir(parents=True, exist_ok=True)
    con.execute(f"COPY (SELECT camada, nome, situacao, efeito, ST_AsWKB(geom) AS geometry FROM areas) "
                f"TO '{pol}/{uf}.parquet.tmp' (FORMAT parquet)")
    print(con.execute("SELECT camada, efeito, count(DISTINCT cod_imovel) FROM x GROUP BY ALL ORDER BY ALL").fetchall(),
          flush=True)
    os.replace(f"{out}/{uf}.parquet.tmp", f"{out}/{uf}.parquet")
    os.replace(f"{pol}/{uf}.parquet.tmp", f"{pol}/{uf}.parquet")


if __name__ == "__main__":
    main(*sys.argv[1:4])
