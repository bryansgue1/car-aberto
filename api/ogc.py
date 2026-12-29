"""OGC API - Features (Part 1: Core + GeoJSON) over the CAR snapshot.

Lets QGIS, ArcGIS and state systems add the CAR as a standard layer ("WFS / OGC API -
Features" connection in QGIS) with server-side bbox filtering: no code, no full download.
"""
import json

from fastapi import APIRouter, HTTPException, Query, Request

from api.main import COLS, MAX_LIMIT, clean, db, rows

router = APIRouter(prefix="/ogc", tags=["OGC API - Features"])
GEOJSON = "application/geo+json"
COLLECTION = "imoveis"


def base(req: Request) -> str:
    return str(req.base_url).rstrip("/") + "/ogc"


def collection_doc(b):
    xmin, ymin, xmax, ymax = db().execute(
        "SELECT min(xmin), min(ymin), max(xmax), max(ymax) FROM imoveis").fetchall()[0]
    return {
        "id": COLLECTION, "title": "Imóveis do CAR",
        "description": "Imóveis rurais do Cadastro Ambiental Rural (snapshot diário do Sicar), "
                       "com nota de qualidade e perfil.",
        "extent": {"spatial": {"bbox": [[xmin, ymin, xmax, ymax]],
                               "crs": "http://www.opengis.net/def/crs/OGC/1.3/CRS84"}},
        "itemType": "feature", "crs": ["http://www.opengis.net/def/crs/OGC/1.3/CRS84"],
        "links": [{"href": f"{b}/collections/{COLLECTION}/items", "rel": "items", "type": GEOJSON},
                  {"href": f"{b}/collections/{COLLECTION}", "rel": "self", "type": "application/json"}],
    }


@router.get("")
@router.get("/")
def landing(request: Request):
    b = base(request)
    return {"title": "CAR Aberto — OGC API Features",
            "links": [{"href": b, "rel": "self", "type": "application/json"},
                      {"href": f"{b}/conformance", "rel": "conformance", "type": "application/json"},
                      {"href": f"{b}/collections", "rel": "data", "type": "application/json"},
                      {"href": str(request.base_url) + "openapi.json", "rel": "service-desc",
                       "type": "application/vnd.oai.openapi+json;version=3.0"}]}


@router.get("/conformance")
def conformance():
    return {"conformsTo": [
        "http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/core",
        "http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/geojson",
        "http://www.opengis.net/spec/ogcapi-features-1/1.0/conf/oas30"]}


@router.get("/collections")
def collections(request: Request):
    b = base(request)
    return {"collections": [collection_doc(b)],
            "links": [{"href": f"{b}/collections", "rel": "self", "type": "application/json"}]}


@router.get(f"/collections/{COLLECTION}")
def collection(request: Request):
    return collection_doc(base(request))


@router.get(f"/collections/{COLLECTION}/items")
def items(request: Request, bbox: str | None = None,
          limit: int = Query(100, ge=1, le=MAX_LIMIT), offset: int = Query(0, ge=0),
          municipio: str | None = None, condicao: str | None = None):
    where, p = [], []
    if bbox:
        try:
            x1, y1, x2, y2 = map(float, bbox.split(","))
        except ValueError:
            raise HTTPException(400, "bbox = minx,miny,maxx,maxy")
        where.append("ST_Intersects(geom, ST_MakeEnvelope(?, ?, ?, ?))")  # R-tree index scan
        p += [x1, y1, x2, y2]
    if municipio:
        where.append("strip_accents(lower(municipio)) = strip_accents(lower(?))"); p.append(municipio)
    if condicao:
        where.append("strip_accents(lower(condicao)) LIKE '%' || strip_accents(lower(?)) || '%'")
        p.append(condicao)
    w = (" WHERE " + " AND ".join(where)) if where else ""
    total = db().execute(f"SELECT count(*) FROM imoveis{w}", p).fetchall()[0][0]
    rs = rows(f"SELECT {COLS}, ST_AsGeoJSON(geom) AS geometry FROM imoveis{w} "
              f"ORDER BY cod_imovel LIMIT {limit} OFFSET {offset}", p)
    feats = [{"type": "Feature", "id": r["cod_imovel"],
              "geometry": json.loads(r.pop("geometry")), "properties": clean(r)} for r in rs]
    url = str(request.url)
    links = [{"href": url, "rel": "self", "type": GEOJSON}]
    if offset + limit < total:
        q = dict(request.query_params); q.update(offset=str(offset + limit), limit=str(limit))
        nxt = str(request.url.replace_query_params(**q))
        links.append({"href": nxt, "rel": "next", "type": GEOJSON})
    from fastapi.responses import JSONResponse
    return JSONResponse({"type": "FeatureCollection", "features": feats, "numberMatched": total,
                         "numberReturned": len(feats), "links": links}, media_type=GEOJSON)


@router.get(f"/collections/{COLLECTION}/items/{{fid}}")
def item(fid: str):
    rs = rows(f"SELECT {COLS}, ST_AsGeoJSON(geom) AS geometry FROM imoveis WHERE cod_imovel = ?", [fid])
    if not rs:
        raise HTTPException(404, "imóvel não encontrado")
    r = rs[0]
    from fastapi.responses import JSONResponse
    return JSONResponse({"type": "Feature", "id": fid, "geometry": json.loads(r.pop("geometry")),
                         "properties": clean(r)}, media_type=GEOJSON)
