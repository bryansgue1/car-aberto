"""Map endpoints: vector tiles of records, municipality overview, unified search."""
import glob
import json
import math
import re
import threading

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response

from api.main import DATA, db, layers, rows, clean

router = APIRouter(tags=["Mapa"])
MUN_DIR = f"{DATA}/municipios"
MIN_ZOOM_IMOVEIS = 11  # below this, the overview uses municipalities (tiles would be MBs)

# Situation classes for colouring (stable codes; the legend lives in the front end).
SITUACAO = """CASE
    WHEN status_imovel = 'CA' THEN 5
    WHEN condicao LIKE 'Analisado, em conformidade%' THEN 3
    WHEN condicao LIKE 'Analisado, aguardando regularização%' THEN 4
    WHEN condicao = 'Analisado, aguardando atendimento a notificação' THEN 2
    WHEN condicao = 'Em análise' THEN 1
    ELSE 0 END"""
PROBLEMA = """CASE
    WHEN quase_identico THEN 3 WHEN contido_em_outro THEN 2
    WHEN geometria_invalida THEN 4 WHEN sobreposicao_pct >= 10 THEN 1 ELSE 0 END"""

# Socio-environmental class: 3 embargo, 2 deforestation >= 1 ha after 31/07/2019 (rural-credit cutoff),
# 1 deforestation only between 2008 and 2019, 0 none.
SOCIO = ("CASE WHEN coalesce(embargos_n, 0) > 0 THEN 3 WHEN coalesce(desmat_pos2019_ha, 0) >= 1 THEN 2 "
         "WHEN coalesce(desmat_pos2008_ha, 0) > 0 THEN 1 ELSE 0 END")
# EU Deforestation Regulation class: 2 PRODES clearing >= 1 ha after 31/12/2020, 1 only in the uncertain
# PRODES 2021 window, 0 none, -1 not computed for this state yet.
EUDR = ("CASE WHEN desmat_pos_eudr_ha IS NULL THEN -1 WHEN desmat_pos_eudr_ha >= 1 THEN 2 "
        "WHEN desmat_eudr_incerto_ha >= 1 THEN 1 ELSE 0 END")
# Declared in Sicar: 2 Legal Reserve below the minimum, 1 APP to restore, 0 neither, -1 not computed.
DECLARADO = ("CASE WHEN rl_ha IS NULL THEN -1 WHEN rl_deficit_min_ha > 0 THEN 2 "
             "WHEN app_recompor_ha > 0 THEN 1 ELSE 0 END")

_cache = {"key": None, "mun": {}}
_cache_lock = threading.Lock()


@router.get("/tiles/{z}/{x}/{y}.pbf")
def tile(z: int, x: int, y: int):
    """Mapbox Vector Tile of CAR records (layer 'imoveis'), zoom >= 11."""
    if z < MIN_ZOOM_IMOVEIS or z > 22 or not (0 <= x < 2 ** z and 0 <= y < 2 ** z):
        return Response(b"", media_type="application/vnd.mapbox-vector-tile")
    cur = db()
    cur.execute("SET geometry_always_xy = true")
    # Tile bounds in lon/lat, exact inverse Web Mercator; a constant envelope lets the R-tree answer.
    n = 2 ** z
    lon = lambda i: i / n * 360 - 180
    lat = lambda j: math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * j / n))))
    blob = cur.execute(f"""
        SELECT ST_AsMVT({{
            'geom': ST_AsMVTGeom(ST_Transform(geom, 'EPSG:4326', 'EPSG:3857'),
                                 ST_Extent(ST_TileEnvelope(?, ?, ?)), 4096, 64, true),
            'cod': cod_imovel, 's': {SITUACAO}, 'p': {PROBLEMA}, 'e': {SOCIO}, 'u': {EUDR}, 'r': {DECLARADO},
            'n': nota_qualidade, 'a': round(area_ha, 2)
        }}, 'imoveis')
        FROM imoveis
        WHERE ST_Intersects(geom, ST_MakeEnvelope(?, ?, ?, ?))
    """, [z, x, y, lon(x), lat(y + 1), lon(x + 1), lat(y)]).fetchall()[0][0]
    return Response(blob or b"", media_type="application/vnd.mapbox-vector-tile",
                    headers={"Cache-Control": "public, max-age=86400"})


@router.get("/municipios.geojson")
def municipios(uf: str | None = None):
    """Municipal boundaries with regularisation indicators (overview map)."""
    if not glob.glob(f"{MUN_DIR}/*.parquet"):
        raise HTTPException(503, "malhas municipais ainda não carregadas")
    key = (layers(), tuple(sorted(glob.glob(f"{MUN_DIR}/*.parquet"))))
    ck = (uf or "").upper()
    with _cache_lock:
        if _cache["key"] != key:
            _cache.update(key=key, mun={})
        if ck in _cache["mun"]:
            return Response(_cache["mun"][ck], media_type="application/geo+json")
    where, p = ("WHERE m.uf = ?", [ck]) if uf else ("", [])
    rs = rows(f"""
        WITH s AS (
            SELECT cod_municipio_ibge, count(*) AS imoveis,
                   count(*) FILTER (WHERE condicao = 'Aguardando análise') AS na_fila,
                   round(100.0 * count(*) FILTER (WHERE condicao LIKE 'Analisado%') / count(*), 1) AS pct_analisado,
                   count(*) FILTER (WHERE condicao = 'Analisado, aguardando atendimento a notificação') AS notificados,
                   count(*) FILTER (WHERE quase_identico) AS duplicados,
                   count(*) FILTER (WHERE contido_em_outro) AS contidos,
                   count(*) FILTER (WHERE embargos_n > 0) AS com_embargo,
                   round(sum(desmat_pos2008_ha), 0) AS desmat_pos2008_ha,
                   round(median(date_diff('day', primeira_inscricao, current_date) / 365.25)
                         FILTER (WHERE condicao = 'Aguardando análise'), 1) AS anos_fila
            FROM imoveis WHERE status_imovel <> 'CA' GROUP BY 1
        )
        SELECT m.cod_municipio_ibge AS cod, m.nome, m.uf, s.* EXCLUDE (cod_municipio_ibge),
               ST_AsGeoJSON(ST_SimplifyPreserveTopology(m.geom, 0.002)) AS geometry
        FROM read_parquet('{MUN_DIR}/*.parquet') m
        LEFT JOIN s USING (cod_municipio_ibge) {where}
    """, p)
    feats = []
    for r in rs:
        g = json.loads(r.pop("geometry"))
        feats.append({"type": "Feature", "id": r["cod"], "geometry": g, "properties": clean(r)})
    body = json.dumps({"type": "FeatureCollection", "features": feats}, ensure_ascii=False,
                      separators=(",", ":")).encode()
    with _cache_lock:
        _cache["mun"][ck] = body
    return Response(body, media_type="application/geo+json", headers={"Cache-Control": "public, max-age=3600"})


NUM = r"-?\d{1,3}(?:[.,]\d+)?"
# Decimal pair: "lat, lon", "lat lon", "lat; lon"; Brazilian decimal commas need ";" or a space between.
PAR = re.compile(rf"^\s*({NUM})\s*(?:;|\s|,(?=\s*-?\d))\s*({NUM})\s*$")
# Links: Google Maps (@lat,lon / q=lat,lon / !3dlat!4dlon), OpenStreetMap (#map=z/lat/lon, mlat=&mlon=).
LINKS = [re.compile(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)"),
         re.compile(r"@(-?\d+\.\d+),(-?\d+\.\d+)"),
         re.compile(r"[?&](?:q|query|ll|center)=(-?\d+\.\d+)(?:,|%2C)\s*(-?\d+\.\d+)", re.I),
         re.compile(r"#map=\d+(?:\.\d+)?/(-?\d+\.\d+)/(-?\d+\.\d+)"),
         re.compile(r"mlat=(-?\d+\.\d+).*?mlon=(-?\d+\.\d+)")]
# Degrees, minutes, seconds: 6°33'18.7"S 35°34'41.9"W (also "6 33 18 S", decimal degrees with a hemisphere).
DMS = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*[°º\s]\s*(?:(\d{1,2}(?:[.,]\d+)?)\s*['′\s]\s*)?"
                 r"(?:(\d{1,2}(?:[.,]\d+)?)\s*(?:\"|″|''|\s)\s*)?([NSLOEW])", re.I)


def _no_brasil(lat: float, lon: float) -> bool:
    return -34 <= lat <= 6 and -74 <= lon <= -28


def coordenada(q: str) -> tuple[float, float] | None:
    """A point written any common way, or None: decimal pair (either order), DMS, or a map link."""
    pares = []
    for rx in LINKS:
        if m := rx.search(q):
            pares.append((float(m[1]), float(m[2])))
            break
    if not pares and len(ds := DMS.findall(q)) == 2:
        val = []
        for g, mi, se, h in ds:
            v = float(g.replace(",", ".")) + float((mi or "0").replace(",", ".")) / 60 \
                + float((se or "0").replace(",", ".")) / 3600
            val.append((-v if h.upper() in "SOW" else v, h.upper() in "NS"))
        (a, a_lat), (b, b_lat) = val
        if a_lat != b_lat:
            pares.append((a, b) if a_lat else (b, a))
    if not pares and (m := PAR.match(q)):
        a, b = float(m[1].replace(",", ".")), float(m[2].replace(",", "."))
        pares += [(a, b), (b, a)]  # lon, lat is a common slip: accept it when only that order lands in Brazil
    return next(((la, lo) for la, lo in pares if _no_brasil(la, lo)), None)


COD = re.compile(r"^[A-Za-z]{2}-\d{7}-[0-9A-Fa-f.]{6,40}$")


@router.get("/busca")
def busca(q: str = Query(..., min_length=2, max_length=2000)):
    """One search box: a CAR code (or its beginning), a point written any common way (decimal,
    degrees-minutes-seconds, Google Maps or OpenStreetMap link), or a municipality name."""
    q = q.strip()
    if pt := coordenada(q):
        return {"tipo": "ponto", "lat": pt[0], "lon": pt[1]}
    if len(q) > 80:
        return {"tipo": "municipio", "resultados": []}
    if COD.match(q):
        rs = rows("""SELECT cod_imovel, municipio, uf, condicao, (xmin + xmax) / 2 AS lon, (ymin + ymax) / 2 AS lat,
                            xmin, ymin, xmax, ymax
                     FROM imoveis WHERE cod_imovel LIKE ? || '%' ORDER BY cod_imovel LIMIT 8""", [q.upper()])
        return {"tipo": "imovel", "resultados": [clean(r) for r in rs]}
    rs = rows("""SELECT municipio, uf, count(*) AS imoveis,
                        min(xmin) AS xmin, min(ymin) AS ymin, max(xmax) AS xmax, max(ymax) AS ymax
                 FROM imoveis
                 WHERE strip_accents(lower(municipio)) LIKE '%' || strip_accents(lower(?)) || '%'
                 GROUP BY 1, 2 ORDER BY strip_accents(lower(municipio)) NOT LIKE strip_accents(lower(?)) || '%',
                          imoveis DESC LIMIT 8""", [q, q])
    return {"tipo": "municipio", "resultados": [clean(r) for r in rs]}
