"""Cross each CAR record with public enforcement and deforestation data.

Sources (all public, fetched politely, one connection, paged):
  * IBAMA embargoes   pamgia.ibama.gov.br  01_Publicacoes_Bases/adm_embargos_ibama_a
  * ICMBio embargoes  pamgia.ibama.gov.br  01_Publicacoes_Bases/adm_embargo_icmbio_a
  * PRODES (INPE)     terrabrasilis.dpi.inpe.br  <biome>:yearly_deforestation
  * Vegetation-clearing authorisations (ASV and Uso Alternativo do Solo) registered in SINAFLOR
                      pamgia.ibama.gov.br  SINAFLORGEO/sinaflor_proj_externo_merge_a, layer 6

Personal data in the embargo and authorisation layers (CPF/CNPJ, names) is never downloaded:
only the term or authorisation number, dates, area and description are kept (LGPD).

Authorised clearing (Manual de Crédito Rural 2-9-18 accepts an ASV as proof): a PRODES polygon of
year Y counts as authorised where it lies inside an authorisation, issued or rectified (not
suspended), valid at some point of that PRODES year (start on or before 31/07/Y, end on or after
01/08/Y-1). The authorised area is the exact intersection with the union of such authorisations.
State authorisations not entered in SINAFLOR are not seen, so an uncovered clearing may still be
authorised; a covered one still needs the document itself, as the MCR asks.

PRODES year Y covers August of Y-1 to July of Y. "After 31/07/2019", the
rural-credit cut-off (Manual de Crédito Rural 2-9, item 17), is year >= 2020
exactly. The Forest Code mark of 22/07/2008 (Lei 12.651/2012, art. 3) falls
nine days before PRODES 2009 begins, so year >= 2009 approximates it.

EU Deforestation Regulation (Reg. 2023/1115, applying from 30/12/2026 under Reg. 2025/2650): the
cut-off is 31/12/2020. PRODES year 2022 onward (from 01/08/2021) is after it for certain. Year 2021
straddles it, and each polygon's image_date (the scene where the clearing was first seen) splits it:
seen on or before 31/12/2020, the clearing predates the cut-off; seen later, it happened between
01/08/2020 and that date, which no public layer narrows further: reported apart as uncertain.
PRODES maps the loss of native vegetation of every kind, forest or not, and the EUDR asks about
forest (FAO definition): a hit is a reason to verify, not a finding of non-compliance.

Usage: socioambiental.py <uf> <snap.parquet> <data_dir>
Writes <data_dir>/embargos/<uf>.parquet, <data_dir>/prodes/<uf>.parquet and
<data_dir>/socioambiental/<uf>.parquet (one row per cod_imovel with any hit).
"""
import csv
import io
import json
import os
import subprocess
import sys
import time
import urllib.parse
from pathlib import Path

import duckdb

csv.field_size_limit(sys.maxsize)  # a large polygon's WKT is one CSV field

ARCGIS = "https://pamgia.ibama.gov.br/server/rest/services/01_Publicacoes_Bases"
ASV_URL = "https://pamgia.ibama.gov.br/server/rest/services/SINAFLORGEO/sinaflor_proj_externo_merge_a/MapServer/6/query"
ASV_CAMPOS = ["nu_autorizacao", "tipo_atividade", "nm_orgao", "dt_valid_inicio", "dt_valid_fim", "status_autorizacao"]
EMBARGOS = {
    "IBAMA": ("adm_embargos_ibama_a", "uf", ["num_tad", "serie_tad", "dat_embargo", "qtd_area_embargada",
                                            "des_infracao", "sit_desmatamento", "num_auto_infracao", "des_tipo_bioma"]),
    "ICMBio": ("adm_embargo_icmbio_a", "uf", ["numero_ai", "serie", "data_auto", "desc_infra", "nome_uc", "tipo_infra"]),
}
TERRABRASILIS = "https://terrabrasilis.dpi.inpe.br/geoserver/ows"
PRODES = ["prodes-caatinga-nb:yearly_deforestation", "prodes-mata-atlantica-nb:yearly_deforestation",
          "prodes-cerrado-nb:yearly_deforestation", "prodes-pampa-nb:yearly_deforestation",
          "prodes-pantanal-nb:yearly_deforestation", "prodes-amazon-nb:yearly_deforestation_biome"]
MARCO_ANO = 2009  # first PRODES year entirely after 22/07/2008
MCR_ANO = 2020    # first PRODES year entirely after 31/07/2019: the rural-credit cut-off (MCR 2-9, item 17)
EUDR_ANO = 2022   # first PRODES year entirely after 31/12/2020, the EUDR cut-off
EUDR_CORTE = "2020-12-31"
# Thresholds that separate a real hit from boundary noise between independently drawn polygons:
DESMAT_MIN_HA = 1.0      # PRODES maps clearings from about 1 ha; less inside a record is misalignment
EMB_MIN_HA = 0.1         # an embargo counts if it overlaps the record by at least 0.1 ha...
EMB_MIN_FRAC = 0.5       # ...or covers at least half of the embargoed polygon (small embargoes)


def curl(url, *extra):
    r = subprocess.run(["curl", "-s", "-m", "300", "-A", "car-aberto/0.2", *extra, url], capture_output=True)
    if r.returncode:
        raise RuntimeError(f"curl exit {r.returncode}")
    return r.stdout


def csv_rows(body):
    """Data rows of a GeoServer CSV page (GeoServer answers errors in XML, with status 200)."""
    if body.lstrip().startswith(b"<"):
        raise RuntimeError(body[:200].decode(errors="replace"))
    return list(csv.reader(io.StringIO(body.decode())))[1:]


def paged(make_url, page, out, prefix, features_of, get=curl, ext="json"):
    """Fetch pages until a short one; resume from pages on disk; exponential backoff.
    ext="csv": pages are GeoServer CSV and features_of receives the data rows."""
    out.mkdir(parents=True, exist_ok=True)
    parse = json.loads if ext == "json" else csv_rows
    done = sorted(out.glob(f"{prefix}_*.{ext}"))
    if done and len(features_of(parse(done[-1].read_bytes()))) < page:
        return  # complete from an earlier run
    n = len(done)
    while True:
        for attempt in range(8):
            try:
                body = get(make_url(n * page))
                feats = features_of(parse(body))
                break
            except (RuntimeError, json.JSONDecodeError, KeyError) as e:
                wait = min(300, 15 * 2 ** attempt)
                print(f"{prefix} page {n}: {str(e)[:120]}; retry in {wait}s", flush=True)
                time.sleep(wait)
        else:
            raise SystemExit(f"{prefix}: gave up at page {n}")
        (out / f"{prefix}_{n:04d}.{ext}").write_bytes(body)
        print(prefix, n, len(feats), flush=True)
        if len(feats) < page:
            return
        n += 1
        time.sleep(2)


def poligono(expr):
    """SQL for the polygonal part of a geometry, made valid. Sources mix in lines or points (and
    GEOS refuses to repair a mixed-dimension collection), and only areas count here."""
    return f"ST_CollectionExtract(ST_MakeValid(ST_CollectionExtract({expr}, 3)), 3)"


def maior_pagina(raw, pat):
    """read_json reserves twice maximum_object_size per reader: size it to the largest page."""
    return max((f.stat().st_size for f in Path(raw).glob(pat)), default=0) + (1 << 20)


def baixar_embargos(uf, raw):
    for orgao, (layer, uf_field, fields) in EMBARGOS.items():
        q = {"where": f"{uf_field}='{uf.upper()}'", "outFields": ",".join(fields), "outSR": "4326",
             "orderByFields": "objectid", "resultRecordCount": 1000, "f": "geojson"}
        url = lambda off, q=q, layer=layer: (f"{ARCGIS}/{layer}/FeatureServer/0/query?"
                                             + urllib.parse.urlencode({**q, "resultOffset": off}))
        paged(url, 1000, raw, f"emb_{orgao}", lambda d: d["features"])


def baixar_asv(uf, raw):
    q = {"where": f"uf='{uf.upper()}'", "outFields": ",".join(ASV_CAMPOS), "outSR": "4326",
         "orderByFields": "objectid", "resultRecordCount": 1000, "f": "geojson"}
    paged(lambda off: f"{ASV_URL}?" + urllib.parse.urlencode({**q, "resultOffset": off}), 1000, raw, "asv",
          lambda d: d["features"])


def terrabrasilis_csv(layer, off, count, sort, cql):
    """TerraBrasilis rounds GeoJSON coordinates to 4 decimals (about 11 m), which collapses small
    polygons and skews areas; its CSV carries the geometry as full-precision WKT. WFS 1.0.0 keeps
    longitude/latitude order."""
    return (f"{TERRABRASILIS}?service=WFS&version=1.0.0&request=GetFeature&typeName={layer}"
            f"&maxFeatures={count}&startIndex={off}&sortBy={sort}&outputFormat=csv&CQL_FILTER={cql}")


def read_csv_wfs(pat):
    """SQL source over GeoServer CSV pages; layers of different biomes differ in columns."""
    return (f"read_csv('{pat}', header = true, all_varchar = true, union_by_name = true, "
            "max_line_size = 200000000, quote = '\"', escape = '\"')")


def baixar_prodes(uf, raw):
    for layer in PRODES:
        cql = urllib.parse.quote(f"state='{uf.upper()}' AND year>={MARCO_ANO}")
        url = lambda off, layer=layer: terrabrasilis_csv(layer, off, 5000, "uuid", cql)
        try:
            paged(url, 5000, raw, "prodes_" + layer.split(":")[0], lambda rows: rows, ext="csv")
        except SystemExit as e:  # a biome layer without a 'state' filter must not stop the others
            print(e, flush=True)


def main(uf, snap, data):
    uf = uf.lower()
    raw = Path(data) / "raw_socio" / uf
    baixar_embargos(uf, raw)
    baixar_prodes(uf, raw)
    baixar_asv(uf, raw)

    # A database file, not memory: its tables can spill to disk under the container's memory limit.
    work = raw / "trabalho.duckdb"
    work.unlink(missing_ok=True)
    con = duckdb.connect(str(work))
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("INSTALL spatial; LOAD spatial; SET geometry_always_xy = true;")
    con.execute("SET threads = 2")  # each JSON reader reserves twice the largest page up front
    feats = lambda pat: f"""(SELECT unnest(features, recursive := false) AS f FROM read_json('{raw}/{pat}',
                             maximum_object_size = {maior_pagina(raw, pat)}, columns = {{'features': 'JSON[]'}}))"""
    have = lambda pat: any(raw.glob(pat))

    # Embargoes may be points or lines (a notice at a spot): keep them, but split mixed collections.
    g = "ST_GeomFromGeoJSON(f->'$.geometry')"
    embargo_geom = f"CASE WHEN ST_GeometryType({g}) = 'GEOMETRYCOLLECTION' THEN {poligono(g)} ELSE ST_MakeValid({g}) END"
    parts = []
    if have("emb_IBAMA_*.json"):
        parts.append(f"""SELECT 'IBAMA' AS orgao, (f->>'$.properties.num_tad') || coalesce('-' || nullif(trim(f->>'$.properties.serie_tad'), ''), '') AS termo,
               to_timestamp(((f->>'$.properties.dat_embargo'))::BIGINT / 1000)::DATE AS data,
               (f->>'$.properties.des_infracao') AS descricao, (f->>'$.properties.sit_desmatamento') AS situacao,
               {embargo_geom} AS geom
            FROM {feats('emb_IBAMA_*.json')} WHERE (f->'$.geometry') IS NOT NULL AND (f->>'$.geometry') <> 'null'""")
    if have("emb_ICMBio_*.json"):
        parts.append(f"""SELECT 'ICMBio', (f->>'$.properties.numero_ai') || coalesce('-' || nullif(trim(f->>'$.properties.serie'), ''), ''),
               to_timestamp(((f->>'$.properties.data_auto'))::BIGINT / 1000)::DATE,
               (f->>'$.properties.desc_infra'), (f->>'$.properties.nome_uc'),
               {embargo_geom}
            FROM {feats('emb_ICMBio_*.json')} WHERE (f->'$.geometry') IS NOT NULL AND (f->>'$.geometry') <> 'null'""")
    emb_sql = " UNION ALL ".join(parts) or "SELECT NULL::VARCHAR orgao, NULL::VARCHAR termo, NULL::DATE data, NULL::VARCHAR descricao, NULL::VARCHAR situacao, NULL::GEOMETRY geom WHERE false"
    con.execute(f"CREATE TABLE emb AS {emb_sql}")

    # Authorisations: parsed here, not with read_json, whose buffers for these pages (a few polygons of
    # thousands of parts) overflow a 1.5 GB memory limit when the geometries are materialised.
    linhas = []
    for pg in sorted(raw.glob("asv_*.json")):
        for ft in json.loads(pg.read_bytes())["features"]:
            pr = ft["properties"]
            if ft.get("geometry") and "Suspensa" not in (pr.get("status_autorizacao") or ""):
                linhas.append((pr.get("nu_autorizacao"), pr.get("nm_orgao"), pr.get("tipo_atividade"),
                               pr.get("dt_valid_inicio"), pr.get("dt_valid_fim"), pr.get("status_autorizacao"),
                               json.dumps(ft["geometry"])))
    con.execute("CREATE TABLE asv_bruto (numero VARCHAR, orgao VARCHAR, tipo VARCHAR, ini BIGINT, fim_ms BIGINT, "
                "status VARCHAR, g VARCHAR)")
    con.executemany("INSERT INTO asv_bruto VALUES (?, ?, ?, ?, ?, ?, ?)", linhas)
    con.execute(f"""CREATE TABLE asv AS
        SELECT numero, orgao, tipo, to_timestamp(ini / 1000)::DATE AS inicio, to_timestamp(fim_ms / 1000)::DATE AS fim,
               status, {poligono("ST_GeomFromGeoJSON(g)")} AS geom
        FROM asv_bruto WHERE ini IS NOT NULL AND fim_ms IS NOT NULL""")
    con.execute("DROP TABLE asv_bruto")

    prodes_sql = (f"""SELECT year::DOUBLE::INTEGER AS ano, source AS fonte, try_cast(left(image_date, 10) AS DATE) AS data_imagem,
                             {poligono("ST_GeomFromText(geom)")} AS geom
                      FROM {read_csv_wfs(f'{raw}/prodes_*.csv')} WHERE geom IS NOT NULL AND geom <> ''"""
                  if have("prodes_*.csv")
                  else "SELECT NULL::INTEGER ano, NULL::VARCHAR fonte, NULL::DATE data_imagem, NULL::GEOMETRY geom WHERE false")
    con.execute(f"CREATE TABLE prodes AS {prodes_sql}")
    for t in ("emb", "prodes"):
        con.execute(f"COPY (SELECT * EXCLUDE geom, ST_AsWKB(geom) AS geometry FROM {t}) "
                    f"TO '{data}/{'embargos' if t == 'emb' else 'prodes'}/{uf}.parquet.tmp' (FORMAT parquet)")

    con.execute(f"CREATE TABLE im AS SELECT cod_imovel, {poligono('geom')} AS geom FROM read_parquet('{snap}') WHERE status_imovel <> 'CA'")
    con.execute(f"""
        CREATE TABLE e AS
        WITH x AS (
            SELECT i.cod_imovel, e.*, ST_Area_Spheroid(ST_Intersection(i.geom, e.geom)) / 1e4 AS ha,
                   ST_Area_Spheroid(e.geom) / 1e4 AS ha_embargo
            FROM im i JOIN emb e ON ST_Intersects(i.geom, e.geom))
        SELECT cod_imovel, list({{'orgao': orgao, 'termo': termo, 'data': data, 'descricao': descricao,
                                  'sobreposicao_ha': round(ha, 2)}} ORDER BY data DESC) AS embargos
        FROM x WHERE ha >= {EMB_MIN_HA} OR ha >= {EMB_MIN_FRAC} * ha_embargo
        GROUP BY 1""")
    # Authorisations on each record, and the post-2019 clearing they cover (see the module docstring).
    con.execute(f"""
        CREATE TABLE a AS
        SELECT cod_imovel, list({{'numero': numero, 'orgao': orgao, 'tipo': tipo, 'inicio': inicio, 'fim': fim,
                                  'status': status, 'sobreposicao_ha': round(ha, 2)}} ORDER BY inicio DESC) AS asv
        FROM (SELECT i.cod_imovel, a.* EXCLUDE geom, ST_Area_Spheroid(ST_Intersection(i.geom, a.geom)) / 1e4 AS ha
              FROM im i JOIN asv a ON ST_Intersects(i.geom, a.geom))
        WHERE ha >= {EMB_MIN_HA} GROUP BY 1""")
    con.execute(f"""
        CREATE TABLE c AS
        -- only clearings that touch some authorisation: the rest cannot be covered (keeps memory low)
        WITH pm AS (SELECT row_number() OVER () AS pid, p.ano, p.geom FROM prodes p
                    WHERE p.ano >= {MCR_ANO} AND EXISTS (SELECT 1 FROM asv a WHERE ST_Intersects(p.geom, a.geom))),
        xi AS (SELECT i.cod_imovel, p.pid, p.ano, ST_Intersection(i.geom, p.geom) AS g
               FROM im i JOIN pm p ON ST_Intersects(i.geom, p.geom)),
        cov AS (SELECT xi.cod_imovel, xi.pid,
                       ST_Area_Spheroid(ST_Intersection(any_value(xi.g), ST_Union_Agg(a.geom))) / 1e4 AS ha
                FROM xi JOIN asv a ON ST_Intersects(xi.g, a.geom)
                     AND a.inicio <= make_date(xi.ano, 7, 31) AND a.fim >= make_date(xi.ano - 1, 8, 1)
                GROUP BY 1, 2)
        SELECT cod_imovel, round(sum(ha), 2) AS desmat_pos2019_asv_ha FROM cov GROUP BY 1""")
    # Deforestation after the 2008 cut-off: exact area of intersection, per PRODES year.
    con.execute(f"""
        CREATE TABLE d AS
        WITH x AS (
            SELECT i.cod_imovel, p.ano,
                   -- EUDR period: 'pos' certainly after 31/12/2020, 'incerto' PRODES 2021 seen after it
                   CASE WHEN p.ano >= {EUDR_ANO} THEN 'pos'
                        WHEN p.ano = {EUDR_ANO - 1} AND p.data_imagem > DATE '{EUDR_CORTE}' THEN 'incerto' END AS eudr,
                   sum(ST_Area_Spheroid(ST_Intersection(i.geom, p.geom))) / 1e4 AS ha
            FROM im i JOIN prodes p ON ST_Intersects(i.geom, p.geom)
            GROUP BY 1, 2, 3),
        por_ano AS (
            SELECT cod_imovel, list({{'ano': ano, 'ha': round(ha, 2)}} ORDER BY ano) AS desmat_por_ano
            FROM (SELECT cod_imovel, ano, sum(ha) AS ha FROM x GROUP BY 1, 2) GROUP BY 1)
        SELECT cod_imovel, round(sum(ha), 2) AS desmat_pos2008_ha,
               round(CASE WHEN sum(ha) FILTER (WHERE ano >= {MCR_ANO}) >= {DESMAT_MIN_HA}
                          THEN sum(ha) FILTER (WHERE ano >= {MCR_ANO}) ELSE 0 END, 2) AS desmat_pos2019_ha,
               round(CASE WHEN sum(ha) FILTER (WHERE eudr = 'pos') >= {DESMAT_MIN_HA}
                          THEN sum(ha) FILTER (WHERE eudr = 'pos') ELSE 0 END, 2) AS desmat_pos_eudr_ha,
               round(CASE WHEN sum(ha) FILTER (WHERE eudr = 'incerto') >= {DESMAT_MIN_HA}
                          THEN sum(ha) FILTER (WHERE eudr = 'incerto') ELSE 0 END, 2) AS desmat_eudr_incerto_ha,
               max(ano) AS desmat_ultimo_ano, any_value(desmat_por_ano) AS desmat_por_ano
        FROM x JOIN por_ano USING (cod_imovel) GROUP BY 1 HAVING sum(ha) >= {DESMAT_MIN_HA}""")
    con.execute(f"""
        COPY (SELECT cod_imovel,  -- merged by the USING joins
                     coalesce(len(e.embargos), 0) AS embargos_n, e.embargos,
                     coalesce(d.desmat_pos2008_ha, 0) AS desmat_pos2008_ha,
                     coalesce(d.desmat_pos2019_ha, 0) AS desmat_pos2019_ha,
                     coalesce(d.desmat_pos_eudr_ha, 0) AS desmat_pos_eudr_ha,
                     coalesce(d.desmat_eudr_incerto_ha, 0) AS desmat_eudr_incerto_ha,
                     d.desmat_ultimo_ano, d.desmat_por_ano,
                     -- only where the clearing itself counts (>= 1 ha after 31/07/2019)
                     CASE WHEN d.desmat_pos2019_ha > 0 THEN least(coalesce(c.desmat_pos2019_asv_ha, 0), d.desmat_pos2019_ha)
                          ELSE 0 END AS desmat_pos2019_asv_ha,
                     a.asv
              FROM e FULL OUTER JOIN d USING (cod_imovel) FULL OUTER JOIN a USING (cod_imovel)
                   LEFT JOIN c USING (cod_imovel))
        TO '{data}/socioambiental/{uf}.parquet.tmp' (FORMAT parquet)""")
    print(con.execute(f"""SELECT count(*), sum((embargos_n > 0)::INT), sum((desmat_pos2008_ha > 0)::INT)
                          FROM read_parquet('{data}/socioambiental/{uf}.parquet.tmp')""").fetchall(), flush=True)
    for d_ in ("embargos", "prodes", "socioambiental"):
        os.replace(f"{data}/{d_}/{uf}.parquet.tmp", f"{data}/{d_}/{uf}.parquet")
    con.close()
    work.unlink(missing_ok=True)


if __name__ == "__main__":
    uf, snap, data = sys.argv[1:4]
    for d_ in ("embargos", "prodes", "socioambiental"):
        Path(data, d_).mkdir(parents=True, exist_ok=True)
    main(uf, snap, data)
