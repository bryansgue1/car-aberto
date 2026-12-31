"""CAR Aberto API: point and filtered queries over daily CAR snapshots (GeoParquet).

Reads only local snapshot files; never touches Sicar.
Env: CAR_DATA (default dados) with consulta/ (one pre-joined, R-tree indexed <uf>.duckdb per
state, built by scripts/consolidar.py), mudancas/ and historico_versoes/.
"""
import glob
import hashlib
import io
import json
import os
import re
import tempfile
import threading
import time
import zipfile
from datetime import date, timedelta

import duckdb
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field

DATA = os.environ.get("CAR_DATA", "dados")
CONS_DIR, MUD_DIR, VERS_DIR = (f"{DATA}/{d}" for d in ("consulta", "mudancas", "historico_versoes"))
COLS = ("cod_imovel, uf, municipio, cod_municipio_ibge, status_imovel, condicao, tipo_imovel, "
        "area_ha, modulos_fiscais, dat_criacao, data_atualizacao, nota_qualidade, quase_identico, "
        "contido_em_outro, contem_outros, sobreposicao_pct, geometria_invalida, perfil, "
        "embargos_n, desmat_pos2008_ha, desmat_pos2019_ha, desmat_ultimo_ano, deter_n, deter_ha, deter_ultimo, "
        "desmat_pos_eudr_ha, desmat_eudr_incerto_ha, rl_ha, vegetacao_nativa_ha, consolidada_ha, app_ha, "
        "app_recompor_ha, rl_deficit_min_ha, desmat_pos2019_asv_ha, mba_n, mba_ha, mba_ultimo, mba_pos2019_ha, "
        "mba_pos_eudr_ha")
# Columns added after the first deploys: typed NULLs until each state's database is rebuilt.
NOVAS = {c: "DOUBLE" for c in ("desmat_pos_eudr_ha", "desmat_eudr_incerto_ha", "rl_ha", "vegetacao_nativa_ha",
                               "consolidada_ha", "app_ha", "app_recompor_ha", "rl_deficit_min_ha",
                               "desmat_pos2019_asv_ha", "mba_ha", "mba_pos2019_ha", "mba_pos_eudr_ha")}
NOVAS |= {"mba_n": "INTEGER", "mba_ultimo": "DATE", "mba": "STRUCT(codigo BIGINT, detectado DATE, publicado DATE, classes VARCHAR[], ha DOUBLE)[]"}
NOVAS["asv"] = "STRUCT(numero VARCHAR, orgao VARCHAR, tipo VARCHAR, inicio DATE, fim DATE, status VARCHAR, sobreposicao_ha DOUBLE)[]"
DETALHE = "embargos, desmat_por_ano, areas_restritas, deter, asv, mba"  # lists: only on the single-record endpoint
AREA_CAMADAS = ("terra_indigena", "quilombola", "unidade_conservacao", "floresta_publica_b")
PROBLEMAS = ("quase_identico", "contido_em_outro", "geometria_invalida", "sobreposicao", "contem_outros",
             "embargo", "desmatamento", "desmatamento_pos2019", "desmatamento_pos_eudr", "app_a_recompor",
             "deficit_reserva_legal", "alerta_mapbiomas") + AREA_CAMADAS
MUDOU = {  # transitions seen between daily snapshots
    "analisado": "condicao_depois LIKE 'Analisado%' AND coalesce(condicao_antes, '') NOT LIKE 'Analisado%'",
    "notificado": "condicao_depois = 'Analisado, aguardando atendimento a notificação' "
                  "AND coalesce(condicao_antes, '') <> condicao_depois",
    "cancelado": "condicao_depois LIKE 'Cancelado%' AND coalesce(condicao_antes, '') NOT LIKE 'Cancelado%'",
    "novo": "tipo = 'novo'",
    "retificado": "tipo = 'alterado' AND area_antes IS DISTINCT FROM area_depois",
}
MAX_LIMIT = 5000      # rows per page in JSON
MAX_EXPORT = 50000    # rows per file download (csv, xlsx, parquet, geojson, gpkg, shp)
MAX_LOTE = 10000
FORMATOS = ("json", "csv", "xlsx", "parquet", "geojson", "gpkg", "shp")
MIME = {"csv": "text/csv; charset=utf-8", "parquet": "application/vnd.apache.parquet",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "geojson": "application/geo+json", "gpkg": "application/geopackage+sqlite3", "shp": "application/zip"}

app = FastAPI(title="CAR Aberto", version="0.1.0",
              description="Consultas pontuais ao Cadastro Ambiental Rural sem baixar a base inteira.")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["GET", "POST"], allow_headers=["*"],
                   expose_headers=["Server-Timing", "ETag", "X-Bytes-Saved", "X-Total", "X-Partes"])

# GET answers change only when a state's database (or the daily change log) is rebuilt: the
# ETag is that version plus the URL, so a client that already has the answer gets 304 with no body
# and no query is run. Static pages keep their own ETags.
_API_GET = ("/ponto", "/imovel/", "/imoveis", "/estatisticas", "/mudancas", "/saude", "/fila", "/painel",
            "/linha-do-tempo", "/dicionario", "/busca", "/fontes", "/eudr/", "/tiles/", "/municipios", "/lista-suja", "/precisao")
# (not /relatorio/: every PDF registers its own receipt code, so each request must reach it)


def _versao_dados():
    mud = max((os.path.getmtime(f) for f in glob.glob(f"{MUD_DIR}/*.parquet")), default=0)
    return f"{layers()}{mud}"


def sicar_bytes(uf):
    """Bytes the last full download of this state's layer from Sicar took (scripts/baixar_wfs.py)."""
    try:
        with open(f"{DATA}/sicar_download/{uf.lower()}.json") as f:
            return json.load(f)["bytes"]
    except (OSError, ValueError, KeyError):
        return None


@app.middleware("http")
async def server_timing(request, call_next):
    """Time spent in the server, apart from the network (shown on the home page); ETag/304 on data
    GETs; X-Bytes-Saved: how much less than downloading the whole state from Sicar this answer moved."""
    t0 = time.perf_counter()
    path = request.url.path
    etag = None
    if request.method == "GET" and path.startswith(_API_GET):
        etag = 'W/"' + hashlib.sha1(f"{_versao_dados()}|{request.url.path}?{request.url.query}".encode()).hexdigest()[:20] + '"'
        if request.headers.get("if-none-match") == etag:
            return Response(status_code=304, headers={"ETag": etag})
    resp = await call_next(request)
    resp.headers["Server-Timing"] = f"app;dur={(time.perf_counter() - t0) * 1000:.1f}"
    if etag and resp.status_code == 200:
        resp.headers["ETag"] = etag
        uf = (path.split("/")[-1][:2] if path.startswith(("/imovel/", "/eudr/"))
              else request.query_params.get("uf"))
        n, total = resp.headers.get("content-length"), sicar_bytes(uf) if uf else None
        if n and total:
            resp.headers["X-Bytes-Saved"] = str(max(0, total - int(n)))
    return resp

_lock = threading.Lock()
_state = {"con": None, "layers": None}


def layers():
    """Which states are loaded, and their file versions: the connection is rebuilt when
    this changes (fresh deploys start empty and the daily job replaces files)."""
    return tuple(sorted((f, os.path.getmtime(f)) for f in glob.glob(f"{CONS_DIR}/*.duckdb")))


def db():
    """A cursor on the process-wide DuckDB connection (one memory pool for all threads)."""
    has = layers()
    if not has:
        raise HTTPException(503, "nenhum snapshot disponível ainda; a primeira carga está em andamento")
    with _lock:
        if _state["con"] is None or _state["layers"] != has:
            _state["con"], _state["layers"] = _connect(has), has
        return _state["con"].cursor()


# Tables besides imoveis in each state's database (scripts/consolidar.py).
EXTRA = {
    "conflitos": [("cod_a", "VARCHAR"), ("cod_b", "VARCHAR"), ("sobreposicao_ha", "DOUBLE"), ("pct_a", "DOUBLE"),
                  ("pct_b", "DOUBLE"), ("tipo", "VARCHAR")],
    "embargos_geo": [("orgao", "VARCHAR"), ("termo", "VARCHAR"), ("data", "DATE"), ("geom", "GEOMETRY")],
    "prodes_geo": [("ano", "INTEGER"), ("geom", "GEOMETRY")],
    "areas_geo": [("camada", "VARCHAR"), ("nome", "VARCHAR"), ("situacao", "VARCHAR"), ("efeito", "VARCHAR"),
                  ("geom", "GEOMETRY")],
}


def _connect(files):
    con = duckdb.connect()
    con.execute("LOAD spatial;")
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    # One pre-joined database per state with an R-tree on geom (scripts/consolidar.py):
    # spatial predicates on a constant geometry become index scans; no joins at request time.
    parts, extra = [], {t: [] for t in EXTRA}
    for i, (f, _) in enumerate(files):
        con.execute(f"ATTACH '{f}' AS s{i} (READ_ONLY)")
        parts.append(f"SELECT * FROM s{i}.imoveis")
        have = {r[0] for r in con.execute("SELECT table_name FROM duckdb_tables() WHERE database_name = ?",
                                          [f"s{i}"]).fetchall()}
        for t in EXTRA:
            if t in have:
                extra[t].append(f"SELECT * FROM s{i}.{t}")
    # BY NAME: a state built before a column was added still lines up (missing columns are NULL);
    # the empty typed SELECT keeps every column present even if no state has it yet.
    parts.append("SELECT " + ", ".join(f"NULL::{t} AS {c}" for c, t in NOVAS.items()) + " WHERE false")
    con.execute("CREATE VIEW imoveis AS " + " UNION ALL BY NAME ".join(parts))
    for t, schema in EXTRA.items():  # empty, typed views for states built before a table existed
        vazio = "SELECT " + ", ".join(f"NULL::{tipo} AS {c}" for c, tipo in schema) + " WHERE false"
        con.execute(f"CREATE VIEW {t} AS " + (" UNION ALL ".join(extra[t]) or vazio))
    return con


def rows(sql, params):
    cur = db().execute(sql, params)
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def jsonable(v):
    return v.isoformat() if hasattr(v, "isoformat") else v


def clean(r):
    return {k: jsonable(v) for k, v in r.items()}


def feature_collection(rs):
    feats = []
    for r in rs:
        geom = json.loads(r.pop("geometry")) if r.get("geometry") else None
        feats.append({"type": "Feature", "geometry": geom, "properties": clean(r)})
    return {"type": "FeatureCollection", "features": feats}


@app.get("/ponto")
def ponto(lat: float = Query(..., ge=-34, le=6), lon: float = Query(..., ge=-74, le=-28),
          geometria: bool = False):
    """Which CAR records cover a point (bank / inspector use case)."""
    geo = ", ST_AsGeoJSON(geom) AS geometry" if geometria else ""
    rs = rows(f"""
        SELECT {COLS}{geo} FROM imoveis
        WHERE ST_Intersects(geom, ST_Point(?, ?))
    """, [lon, lat])  # a lone ST_Intersects with a constant point is answered by the R-tree index
    return feature_collection(rs) if geometria else {"n": len(rs), "imoveis": [clean(r) for r in rs]}


@app.get("/imovel/{cod_imovel}")
def imovel(cod_imovel: str, geometria: bool = True):
    if not re.fullmatch(r"[A-Z]{2}-\d{7}-[0-9A-F.]{32,40}", cod_imovel):
        raise HTTPException(422, "cod_imovel inválido")
    geo = ", ST_AsGeoJSON(geom) AS geometry" if geometria else ""
    rs = rows(f"SELECT {COLS}, {DETALHE}, retificacoes, primeira_inscricao, {PARECER} AS parecer, "
              f"{MOTIVOS} AS motivos{geo} FROM imoveis WHERE cod_imovel = ?", [cod_imovel])
    if not rs:
        raise HTTPException(404, "imóvel não encontrado")
    return feature_collection(rs)["features"][0] if geometria else clean(rs[0])


def filtro(uf, municipio, condicao, tipo, desde, area_min, area_max,
           nota_max=None, problema=None, perfil=None, mudou_para=None, mudou_desde=None,
           mf_min=None, mf_max=None, status=None, bbox=None, criado_desde=None, criado_ate=None):
    where, params = [], []
    if bbox:  # oeste,sul,leste,norte in degrees; the bounding-box columns prune before the exact test
        o, s_, l, n = bbox
        where.append("xmax >= ? AND xmin <= ? AND ymax >= ? AND ymin <= ? "
                     "AND ST_Intersects(geom, ST_MakeEnvelope(?, ?, ?, ?))")
        params += [o, l, s_, n, o, s_, l, n]
    for col, op, val in (("modulos_fiscais", ">=", mf_min), ("modulos_fiscais", "<=", mf_max),
                         ("dat_criacao", ">=", criado_desde), ("dat_criacao", "<=", criado_ate)):
        if val is not None:
            where.append(f"{col} {op} ?"); params.append(val)
    if status:
        where.append("status_imovel = ?"); params.append(status.upper())
    if mudou_para:
        if not glob.glob(f"{MUD_DIR}/*.parquet"):
            where.append("false")
        else:
            where.append(f"""cod_imovel IN (SELECT cod_imovel FROM read_parquet('{MUD_DIR}/*.parquet')
                              WHERE data_snapshot >= ? AND {MUDOU[mudou_para]})""")
            params.append(mudou_desde or date.today() - timedelta(days=30))
    if nota_max is not None:
        where.append("nota_qualidade <= ?"); params.append(nota_max)
    if problema == "sobreposicao":
        where.append("sobreposicao_pct >= 10")
    elif problema == "contem_outros":
        where.append("contem_outros > 0")
    elif problema == "embargo":
        where.append("embargos_n > 0")
    elif problema == "desmatamento":
        where.append("desmat_pos2008_ha > 0")
    elif problema == "desmatamento_pos2019":
        where.append("desmat_pos2019_ha > 0")
    elif problema == "desmatamento_pos_eudr":
        where.append("desmat_pos_eudr_ha >= 1")
    elif problema == "app_a_recompor":
        where.append("app_recompor_ha > 0")
    elif problema == "deficit_reserva_legal":
        where.append("rl_deficit_min_ha > 0")
    elif problema == "alerta_mapbiomas":
        where.append("mba_pos2019_ha >= 1")
    elif problema in AREA_CAMADAS:
        where.append("list_contains(list_transform(coalesce(areas_restritas, []), lambda a: a.camada), ?)")
        params.append(problema)
    elif problema:
        where.append(f"{problema}")  # whitelisted by the Query pattern
    if perfil:
        where.append("strip_accents(lower(perfil)) LIKE '%' || strip_accents(lower(?)) || '%'"); params.append(perfil)
    for col, val in (("uf", uf), ("tipo_imovel", tipo)):
        if val:
            where.append(f"{col} = ?"); params.append(val.upper())
    if municipio:
        where.append("strip_accents(lower(municipio)) = strip_accents(lower(?))"); params.append(municipio)
    if condicao:
        where.append("strip_accents(lower(condicao)) LIKE '%' || strip_accents(lower(?)) || '%'")
        params.append(condicao)
    if desde:
        where.append("data_atualizacao >= ?"); params.append(desde)
    if area_min is not None:
        where.append("area_ha >= ?"); params.append(area_min)
    if area_max is not None:
        where.append("area_ha <= ?"); params.append(area_max)
    return (" WHERE " + " AND ".join(where)) if where else "", params


@app.get("/imoveis")
def imoveis(uf: str | None = None, municipio: str | None = None, condicao: str | None = None,
            tipo: str | None = Query(None, description="IRU, AST ou PCT"),
            desde: date | None = Query(None, description="atualizados a partir desta data"),
            area_min: float | None = None, area_max: float | None = None,
            nota_max: int | None = Query(None, ge=0, le=100, description="nota de qualidade máxima"),
            problema: str | None = Query(None, pattern="^(" + "|".join(PROBLEMAS) + ")$"),
            perfil: str | None = Query(None, description="trecho do perfil, ex.: 'duplicado'"),
            mudou_para: str | None = Query(None, pattern="^(" + "|".join(MUDOU) + ")$",
                                           description="só imóveis que mudaram para esta situação..."),
            mudou_desde: date | None = Query(None, description="...a partir desta data (padrão: últimos 30 dias)"),
            mf_min: float | None = Query(None, ge=0, description="módulos fiscais mínimos"),
            mf_max: float | None = Query(None, ge=0, description="módulos fiscais máximos (4 = pequena propriedade)"),
            status: str | None = Query(None, pattern="^(AT|PE|SU|CA|at|pe|su|ca)$",
                                       description="status do imóvel: AT ativo, PE pendente, SU suspenso, CA cancelado"),
            bbox: str | None = Query(None, description="retângulo oeste,sul,leste,norte em graus, ex.: -35.6,-6.6,-35.5,-6.5"),
            criado_desde: date | None = Query(None, description="versão atual criada a partir desta data"),
            criado_ate: date | None = Query(None, description="versão atual criada até esta data"),
            formato: str = Query("json", pattern="^(" + "|".join(FORMATOS) + ")$",
                                 description="json (paginado) ou um arquivo: csv, xlsx, parquet, geojson, gpkg, shp (zip)"),
            limite: int = Query(100, ge=1, le=MAX_EXPORT,
                                description=f"até {MAX_LIMIT} em json; até {MAX_EXPORT} nos arquivos"),
            offset: int = Query(0, ge=0)):
    """Filtered extract: only the slice asked for, in the format asked for."""
    caixa = None
    if bbox:
        try:
            caixa = [float(x) for x in bbox.split(",")]
            assert len(caixa) == 4 and caixa[0] < caixa[2] and caixa[1] < caixa[3]
        except (ValueError, AssertionError):
            raise HTTPException(422, "bbox = oeste,sul,leste,norte (oeste < leste, sul < norte)")
    w, p = filtro(uf, municipio, condicao, tipo, desde, area_min, area_max, nota_max, problema, perfil,
                  mudou_para, mudou_desde, mf_min, mf_max, status, caixa, criado_desde, criado_ate)
    total = db().execute(f"SELECT count(*) FROM imoveis{w}", p).fetchall()[0][0]
    if formato == "json" and limite > MAX_LIMIT:
        raise HTTPException(422, f"em json o limite é {MAX_LIMIT} por página; para mais, peça um arquivo")
    page = f" ORDER BY cod_imovel LIMIT {limite} OFFSET {offset}"
    if formato == "json":
        return {"total": total, "limite": limite, "offset": offset,
                "imoveis": [clean(r) for r in rows(f"SELECT {COLS} FROM imoveis{w}{page}", p)]}
    nome = "car-" + re.sub(r"[^a-z0-9]+", "-", strip(municipio or uf or "recorte").lower()).strip("-")
    headers = {"Content-Disposition": f'attachment; filename="{nome}.{"zip" if formato == "shp" else formato}"',
               "X-Total": str(total)}
    if formato == "geojson":
        fc = feature_collection(rows(f"SELECT {COLS}, ST_AsGeoJSON(geom) AS geometry FROM imoveis{w}{page}", p))
        fc["total"] = total
        return Response(json.dumps(fc, ensure_ascii=False), media_type=MIME["geojson"], headers=headers)
    if formato in ("gpkg", "shp"):
        return Response(gdal(f"SELECT {COLS}, geom FROM imoveis{w}{page}", p, formato, nome),
                        media_type=MIME[formato], headers=headers)
    tbl = db().execute(f"SELECT {COLS}, ST_AsWKB(geom) AS geom_wkb FROM imoveis{w}{page}", p).to_arrow_table()
    if formato != "parquet":
        tbl = tbl.drop_columns(["geom_wkb"])
    return Response(arquivo(tbl, formato), media_type=MIME[formato], headers=headers)


def strip(s):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def arquivo(tbl, formato):
    """An Arrow table as csv, xlsx or parquet bytes."""
    buf = io.BytesIO()
    if formato == "csv":
        import pyarrow.csv as pc
        pc.write_csv(tbl, buf)
    elif formato == "parquet":
        import pyarrow.parquet as pq
        pq.write_table(tbl, buf, compression="zstd")
    else:  # xlsx: what a bank analyst opens; numbers stay numbers, dates and lists become text
        from openpyxl import Workbook
        from openpyxl.cell import WriteOnlyCell
        from openpyxl.styles import Font
        wb = Workbook(write_only=True)
        ws = wb.create_sheet("CAR Aberto")
        ws.freeze_panes = "A2"
        head = []
        for name in tbl.column_names:
            c = WriteOnlyCell(ws, value=name); c.font = Font(bold=True); head.append(c)
        ws.append(head)
        for r in tbl.to_pylist():
            ws.append([v if v is None or isinstance(v, (int, float, str)) else
                       ("; ".join(map(str, v)) if isinstance(v, list) else str(v)) for v in r.values()])
        wb.save(buf)
    return buf.getvalue()


def gdal(sql, params, formato, nome):
    """Query result with geometry as a GeoPackage or a zipped Shapefile (SIRGAS 2000, EPSG:4674)."""
    con = db()
    con.execute("SET geometry_always_xy = true")  # stored as lon, lat: write it that way
    with tempfile.TemporaryDirectory() as d:
        # COPY takes no bound parameters: materialise the filtered rows first (temp table: this cursor only).
        con.execute(f"CREATE TEMP TABLE x AS {sql}", params)
        # Shapefile: 10-character field names, no booleans; the dictionary keeps the full names.
        cols = con.execute("SELECT column_name, column_type FROM (DESCRIBE x)").fetchall()
        sel = ", ".join(f"{c}::INTEGER AS {c}" if t == "BOOLEAN" and formato == "shp" else c for c, t in cols)
        path = f"{d}/{nome}.{formato}"
        driver = "GPKG" if formato == "gpkg" else "ESRI Shapefile"
        con.execute(f"COPY (SELECT {sel} FROM x) TO '{path}' "
                    f"(FORMAT GDAL, DRIVER '{driver}', SRS 'EPSG:4674', LAYER_NAME '{nome}'"
                    + (", LAYER_CREATION_OPTIONS 'ENCODING=UTF-8'" if formato == "shp" else "") + ")")
        con.execute("DROP TABLE x")
        if formato == "gpkg":
            return open(path, "rb").read()
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for f in sorted(glob.glob(f"{d}/{nome}.*")):
                z.write(f, os.path.basename(f))
        return buf.getvalue()


@app.get("/estatisticas")
def estatisticas(uf: str | None = None, municipio: str | None = None,
                 por: str = Query("condicao", pattern="^(condicao|municipio|tipo_imovel|status_imovel|ano|perfil|parecer)$")):
    """Aggregates for dashboards: count and area by a chosen dimension (parecer: the Manual de
    Crédito Rural 2-9 verdict, over every record of any status)."""
    w, p = filtro(uf, municipio, None, None, None, None, None)
    dim = {"ano": "year(dat_criacao)", "parecer": PARECER}.get(por, por)
    rs = rows(f"""
        SELECT {dim} AS grupo, count(*) AS imoveis, round(sum(area_ha), 1) AS area_ha,
               round(100.0 * count(*) FILTER (WHERE modulos_fiscais <= 4) / count(*), 1) AS pct_ate_4_mf,
               round(avg(nota_qualidade), 1) AS nota_media
        FROM imoveis{w} GROUP BY 1 ORDER BY imoveis DESC
    """, p)
    return {"por": por, "grupos": [clean(r) for r in rs]}


@app.get("/mudancas")
def mudancas(desde: date, uf: str | None = None, municipio: str | None = None,
             tipo: str | None = Query(None, pattern="^(novo|alterado|removido)$"),
             limite: int = Query(1000, ge=1, le=MAX_LIMIT), offset: int = Query(0, ge=0)):
    """Changes between daily snapshots since a date: update a local copy without a full download."""
    if not glob.glob(f"{MUD_DIR}/*.parquet"):
        return {"total": 0, "mudancas": []}
    where, p = ["data_snapshot >= ?"], [desde]
    if uf:
        where.append("uf = ?"); p.append(uf.upper())
    if municipio:
        where.append("strip_accents(lower(municipio)) = strip_accents(lower(?))"); p.append(municipio)
    if tipo:
        where.append("tipo = ?"); p.append(tipo)
    src = f"read_parquet('{MUD_DIR}/*.parquet') WHERE " + " AND ".join(where)
    total = db().execute(f"SELECT count(*) FROM {src}", p).fetchall()[0][0]
    rs = rows(f"SELECT * FROM {src} ORDER BY data_snapshot, cod_imovel LIMIT {limite} OFFSET {offset}", p)
    return {"total": total, "mudancas": [clean(r) for r in rs]}


class Ponto(BaseModel):
    lat: float = Field(ge=-34, le=6)
    lon: float = Field(ge=-74, le=-28)
    id: str | None = None


class Lote(BaseModel):
    codigos: list[str] = Field(default_factory=list, max_length=MAX_LOTE)
    pontos: list[Ponto] = Field(default_factory=list, max_length=MAX_LOTE)


LOTE_COLS = ("cod_imovel, municipio, uf, status_imovel, condicao, area_ha, modulos_fiscais, "
             "data_atualizacao, nota_qualidade, quase_identico, contido_em_outro, sobreposicao_pct, "
             "embargos_n, desmat_pos2008_ha, desmat_pos2019_ha, desmat_ultimo_ano, deter_n, deter_ha, deter_ultimo, "
             "desmat_pos_eudr_ha, desmat_eudr_incerto_ha, rl_ha, app_ha, app_recompor_ha, rl_deficit_min_ha, "
             "desmat_pos2019_asv_ha, mba_n, mba_ha, mba_ultimo, mba_pos2019_ha, embargos, areas_restritas, asv")


# Verdict SQL (PARECER, MOTIVOS): shared with /gleba and /monitor.
from api.parecer import MOTIVOS, PARECER, PARECERES  # noqa: E402,F401


@app.post("/lote")
def lote(req: Lote, formato: str = Query("json", pattern="^(json|csv|xlsx)$")):
    """Bulk compliance check (e.g. a bank's rural-credit portfolio): many codes and/or points
    in one request, one row per input, with a verdict (parecer: impedimento, condicionado,
    atencao, ok, nao_encontrado) and its reasons (motivos), per the Manual de Crédito Rural 2-9. Inputs with no match come back with nulls."""
    if len(req.codigos) + len(req.pontos) > MAX_LOTE:
        raise HTTPException(422, f"máximo {MAX_LOTE} itens por lote")
    import pyarrow as pa
    con = db()  # own cursor: registered tables stay local to this request
    out = []
    if req.codigos:
        con.register("cods", pa.table({"entrada": req.codigos, "ordem": list(range(len(req.codigos)))}))
        out.append(con.execute(f"""
            SELECT c.ordem, 'codigo' AS tipo_entrada, c.entrada, i.* EXCLUDE (cod_imovel), i.cod_imovel
            FROM cods c LEFT JOIN (SELECT {LOTE_COLS} FROM imoveis) i ON i.cod_imovel = c.entrada
        """).to_arrow_table())
    if req.pontos:
        con.register("pts", pa.table({
            "entrada": [p.id or f"{p.lat},{p.lon}" for p in req.pontos],
            "lat": [p.lat for p in req.pontos], "lon": [p.lon for p in req.pontos],
            "ordem": list(range(len(req.codigos), len(req.codigos) + len(req.pontos)))}))
        out.append(con.execute(f"""
            SELECT p.ordem, 'ponto' AS tipo_entrada, p.entrada, i.* EXCLUDE (cod_imovel, geom, xmin, ymin, xmax, ymax),
                   i.cod_imovel
            FROM pts p LEFT JOIN (SELECT {LOTE_COLS}, geom, xmin, ymin, xmax, ymax FROM imoveis) i
              ON p.lon BETWEEN i.xmin AND i.xmax AND p.lat BETWEEN i.ymin AND i.ymax
             AND ST_Intersects(i.geom, ST_Point(p.lon, p.lat))
        """).to_arrow_table())
    if not out:
        return {"n": 0, "resumo": {}, "resultados": []}
    con.register("res", pa.concat_tables(out, promote_options="default"))
    tbl = con.execute(f"SELECT tipo_entrada, entrada, {PARECER} AS parecer, {MOTIVOS} AS motivos, "
                      "* EXCLUDE (ordem, tipo_entrada, entrada, embargos, areas_restritas) FROM res ORDER BY ordem"
                      ).to_arrow_table()
    if formato != "json":
        return Response(arquivo(tbl, formato), media_type=MIME[formato],
                        headers={"Content-Disposition": f'attachment; filename="carteira-car-aberto.{formato}"'})
    res = [clean(r) for r in tbl.to_pylist()]
    resumo = {k: sum(r["parecer"] == k for r in res) for k in PARECERES}
    return {"n": len(res), "resumo": resumo, "resultados": res}


@app.get("/saude")
def saude():
    n, ufs, atual = db().execute(
        "SELECT count(*), list(DISTINCT uf ORDER BY uf), max(data_atualizacao) FROM imoveis").fetchall()[0]
    # When each state's copy was last rebuilt: a reader must know if a state stopped updating.
    # (the date of the Sicar download, snap/<uf>.parquet, not of the database rebuilt from it)
    copias = {}
    for f, t in layers():
        uf = os.path.basename(f)[:2]
        snap = f"{DATA}/snap/{uf}.parquet"
        copias[uf.upper()] = date.fromtimestamp(os.path.getmtime(snap) if os.path.exists(snap) else t).isoformat()
    return {"imoveis": n, "ufs": ufs, "ultimo_registro": jsonable(atual), "copias": copias}


# The analysis queue split for an environmental agency: what to look at first, and what is
# simple enough to analyse in bulk. Same verdict as /lote; "simples" = nothing found, up to
# 4 fiscal modules (small holdings) and no data-quality alert.
FILA_GRUPOS = ("impedimento", "condicionado", "atencao", "simples", "demais")
GRUPO = ("CASE WHEN parecer IN ('impedimento', 'condicionado', 'atencao') THEN parecer "
         "WHEN modulos_fiscais <= 4 AND nota_qualidade = 100 THEN 'simples' ELSE 'demais' END")
FILA_COLS = ("cod_imovel, municipio, uf, area_ha, modulos_fiscais, primeira_inscricao, "
             "round(date_diff('day', primeira_inscricao, current_date) / 365.25, 1) AS anos_na_fila, "
             "nota_qualidade, embargos_n, desmat_pos2019_ha")


@app.get("/fila")
def fila(uf: str | None = None, municipio: str | None = None,
         grupo: str = Query("impedimento", pattern="^(" + "|".join(FILA_GRUPOS) + "|conflitos)$"),
         formato: str = Query("json", pattern="^(json|csv|xlsx)$"), limite: int = Query(200, ge=1, le=MAX_EXPORT)):
    """Fila de análise priorizada para o órgão ambiental: os imóveis aguardando análise, separados
    pelo parecer do Manual de Crédito Rural (impedimento, condicionado, atencao), os simples para
    análise em lote (nada encontrado, até 4 módulos fiscais, sem alerta de qualidade) e os demais.
    grupo=conflitos lista pares de imóveis sobrepostos (duplicado, contido ou parcial) com pelo
    menos um deles na fila, para notificar os dois de uma vez."""
    w, p = filtro(uf, municipio, None, None, None, None, None)
    fila_w = (w + " AND " if w else " WHERE ") + "status_imovel = 'AT' AND condicao = 'Aguardando análise'"
    base = f"(SELECT *, {GRUPO} AS grupo FROM (SELECT *, {PARECER} AS parecer FROM imoveis{fila_w}))"
    resumo = {g: {"imoveis": 0, "area_ha": 0} for g in FILA_GRUPOS}
    for r in rows(f"SELECT grupo, count(*) AS n, round(sum(area_ha)) AS ha FROM {base} GROUP BY 1", p):
        resumo[r["grupo"]] = {"imoveis": r["n"], "area_ha": r["ha"]}
    pares = f"""(SELECT c.tipo, c.sobreposicao_ha, c.cod_a, a.municipio, a.condicao AS condicao_a, c.pct_a,
                        c.cod_b, b.condicao AS condicao_b, c.pct_b
                 FROM conflitos c JOIN imoveis a ON a.cod_imovel = c.cod_a JOIN imoveis b ON b.cod_imovel = c.cod_b
                 WHERE c.cod_a IN (SELECT cod_imovel FROM imoveis{w})
                   AND 'Aguardando análise' IN (a.condicao, b.condicao))"""
    resumo["conflitos"] = rows(f"SELECT count(*) AS pares, round(sum(sobreposicao_ha)) AS area_ha FROM {pares}",
                               p)[0]
    if grupo == "conflitos":
        sql = f"SELECT * FROM {pares} ORDER BY tipo = 'duplicado' DESC, sobreposicao_ha DESC LIMIT {limite}"
    else:
        ordem = "area_ha DESC" if grupo in ("impedimento", "condicionado", "atencao") else "primeira_inscricao"
        sql = (f"SELECT {FILA_COLS}, parecer, {MOTIVOS} AS motivos FROM {base} WHERE grupo = ? "
               f"ORDER BY {ordem} LIMIT {limite}")
        p = p + [grupo]
    if formato != "json":
        tbl = db().execute(sql, p).to_arrow_table()
        return Response(arquivo(tbl, formato), media_type=MIME[formato],
                        headers={"Content-Disposition": f'attachment; filename="fila-{grupo}.{formato}"'})
    return {"resumo": resumo, "grupo": grupo, "imoveis" if grupo != "conflitos" else "pares": rows(sql, p)}


@app.get("/painel")
def painel(uf: str | None = None, municipio: str | None = None, top: int = Query(15, ge=1, le=300)):
    """Where regularisation gets stuck: queue age, unanswered notifications, municipalities,
    rectifications and data problems. Cancelled records are left out."""
    w, p = filtro(uf, municipio, None, None, None, None, None)
    w = (w + " AND " if w else " WHERE ") + "status_imovel <> 'CA'"
    base = f"""(SELECT *, condicao = 'Aguardando análise' AS na_fila,
                       condicao LIKE 'Analisado%' AS analisado,
                       condicao = 'Analisado, aguardando atendimento a notificação' AS notificado,
                       date_diff('day', primeira_inscricao, current_date) / 365.25 AS anos_inscrito
                FROM imoveis{w})"""
    q = lambda sql: [clean(r) for r in rows(sql, p)]
    resumo = q(f"""
        SELECT count(*) AS imoveis, count(*) FILTER (WHERE na_fila) AS na_fila,
               round(100.0 * count(*) FILTER (WHERE na_fila) / count(*), 1) AS pct_na_fila,
               count(*) FILTER (WHERE analisado) AS analisados,
               count(*) FILTER (WHERE notificado) AS notificados_sem_resposta,
               round(median(anos_inscrito) FILTER (WHERE na_fila), 1) AS anos_mediana_na_fila,
               round(avg(retificacoes), 2) AS retificacoes_media,
               count(*) FILTER (WHERE quase_identico) AS provaveis_duplicados,
               count(*) FILTER (WHERE contido_em_outro) AS contidos_em_outro,
               round(avg(nota_qualidade), 1) AS nota_media,
               count(*) FILTER (WHERE embargos_n > 0) AS com_embargo,
               count(*) FILTER (WHERE desmat_pos2008_ha > 0) AS com_desmatamento_pos2008,
               round(sum(desmat_pos2008_ha), 0) AS desmatamento_pos2008_ha,
               count(*) FILTER (WHERE desmat_pos2019_ha > 0) AS com_desmatamento_pos2019
        FROM {base}""")[0]
    por_ano = q(f"""
        SELECT year(primeira_inscricao) AS ano, count(*) AS imoveis,
               count(*) FILTER (WHERE na_fila) AS na_fila, count(*) FILTER (WHERE analisado) AS analisados,
               round(100.0 * count(*) FILTER (WHERE analisado) / count(*), 1) AS pct_analisado
        FROM {base} GROUP BY 1 ORDER BY 1""")
    notificacoes = q(f"""
        SELECT CASE WHEN m < 6 THEN 'menos de 6 meses' WHEN m < 12 THEN '6 a 12 meses'
                    WHEN m < 24 THEN '1 a 2 anos' ELSE 'mais de 2 anos' END AS desde_ultima_atualizacao,
               count(*) AS imoveis, min(m) AS ordem
        FROM (SELECT date_diff('month', data_atualizacao, current_date) AS m FROM {base} WHERE notificado)
        GROUP BY 1 ORDER BY ordem""")
    municipios = q(f"""
        SELECT municipio, count(*) AS imoveis, count(*) FILTER (WHERE na_fila) AS na_fila,
               round(100.0 * count(*) FILTER (WHERE analisado) / count(*), 1) AS pct_analisado,
               count(*) FILTER (WHERE notificado) AS notificados,
               round(median(anos_inscrito) FILTER (WHERE na_fila), 1) AS anos_mediana_na_fila,
               round(avg(nota_qualidade), 1) AS nota_media
        FROM {base} GROUP BY 1 ORDER BY na_fila DESC LIMIT {top}""")
    retificacoes = q(f"""
        SELECT least(retificacoes, 5) AS retificacoes, count(*) AS imoveis,
               round(100.0 * count(*) FILTER (WHERE analisado) / count(*), 1) AS pct_analisado
        FROM {base} WHERE retificacoes IS NOT NULL GROUP BY 1 ORDER BY 1""")
    for r in notificacoes:
        r.pop("ordem")
    return {"resumo": resumo, "por_ano_inscricao": por_ano, "notificados_por_tempo": notificacoes,
            "municipios": municipios, "retificacoes": retificacoes}


ETAPAS = [  # lifecycle of a record, in order; 'condicao' values observed in Sicar
    ("Inscrito, aguardando análise", "condicao = 'Aguardando análise'"),
    ("Em análise", "condicao LIKE 'Em análise%'"),
    ("Reenviado após notificação, aguarda nova análise", "condicao LIKE 'Aguardando análise, após%'"),
    ("Notificado: aguarda o produtor", "condicao = 'Analisado, aguardando atendimento a notificação'"),
    ("Aguarda regularização ambiental", "condicao LIKE 'Analisado, aguardando regulariza%'"),
    ("Analisado, em conformidade", "condicao LIKE 'Analisado, em conformidade%'"),
]


@app.get("/linha-do-tempo")
def linha_do_tempo(uf: str | None = None, municipio: str | None = None):
    """Lifecycle of the records over time, for Sicar administrators:
    - mensal: registrations and rectifications sent each month (from every version in the
      Sicar history layer plus the current one);
    - etapas: where active records are now in the lifecycle;
    - diario: transitions seen between our daily snapshots (analysed, notified, new,
      cancelled, rectified). Sicar publishes no analysis dates, so this series starts on the
      first day CAR Aberto ran and grows every day."""
    w, p = filtro(uf, municipio, None, None, None, None, None)
    q = lambda sql, extra=(): [clean(r) for r in rows(sql, [*p, *extra])]
    sel = f"(SELECT cod_imovel, dat_criacao, status_imovel, condicao FROM imoveis{w})"
    vers = (f"SELECT cod_imovel, versao FROM read_parquet('{VERS_DIR}/*.parquet') UNION "
            if glob.glob(f"{VERS_DIR}/*.parquet") else "")
    mensal = q(f"""
        WITH s AS {sel},
             v AS (SELECT v.cod_imovel, v.versao FROM ({vers} SELECT cod_imovel, dat_criacao FROM s) v
                   JOIN s USING (cod_imovel)),
             r AS (SELECT cod_imovel, versao, row_number() OVER (PARTITION BY cod_imovel ORDER BY versao) AS k FROM v)
        SELECT strftime(date_trunc('month', versao), '%Y-%m') AS mes,
               count(*) FILTER (WHERE k = 1) AS inscricoes, count(*) FILTER (WHERE k > 1) AS retificacoes
        FROM r GROUP BY 1 ORDER BY 1""")
    ativos = f"(SELECT * FROM {sel} WHERE status_imovel <> 'CA')"
    etapas = q("SELECT " + ", ".join(f"count(*) FILTER (WHERE {c}) AS e{i}" for i, (_, c) in enumerate(ETAPAS))
               + f", count(*) AS total FROM {ativos}")[0]
    etapas_l = [{"etapa": n, "imoveis": etapas[f"e{i}"]} for i, (n, _) in enumerate(ETAPAS)]
    outros = etapas["total"] - sum(e["imoveis"] for e in etapas_l)
    if outros:
        etapas_l.append({"etapa": "Outras situações", "imoveis": outros})
    diario = []
    if glob.glob(f"{MUD_DIR}/*.parquet"):
        mw, mp = ["true"], []
        if uf:
            mw.append("uf = ?"); mp.append(uf.upper())
        if municipio:
            mw.append("strip_accents(lower(municipio)) = strip_accents(lower(?))"); mp.append(municipio)
        diario = [clean(r) for r in rows(f"""
            SELECT data_snapshot AS dia, {", ".join(f"count(*) FILTER (WHERE {c}) AS {k}" for k, c in MUDOU.items())}
            FROM read_parquet('{MUD_DIR}/*.parquet') WHERE {" AND ".join(mw)}
            GROUP BY 1 ORDER BY 1""", mp)]
    return {"mensal": mensal, "etapas": etapas_l, "diario": diario,
            "nota": "Movimentos diários contados desde o início da coleta diária do CAR Aberto."}


@app.get("/dicionario")
def dicionario():
    """Plain-language meaning of every field and every 'condicao' value."""
    from api.dicionario import CAMPOS, CONDICOES
    return {"campos": CAMPOS, "condicoes": CONDICOES}


from api.ogc import router as ogc_router  # noqa: E402  (needs the names above)

app.include_router(ogc_router)

from api.mapa import router as mapa_router  # noqa: E402

app.include_router(mapa_router)

from api.relatorio import router as relatorio_router  # noqa: E402
from api.gleba import router as gleba_router  # noqa: E402
from api.monitor import router as monitor_router  # noqa: E402

app.include_router(relatorio_router)
from api.fontes import router as fontes_router  # noqa: E402
app.include_router(fontes_router)
from api.eudr import router as eudr_router  # noqa: E402
app.include_router(eudr_router)
from api.dossie import router as dossie_router  # noqa: E402
app.include_router(dossie_router)
app.include_router(gleba_router)
app.include_router(monitor_router)
from api.alertas import router as alertas_router  # noqa: E402
app.include_router(alertas_router)

from api.chat import router as chat_router  # noqa: E402

app.include_router(chat_router)

from fastapi.staticfiles import StaticFiles  # noqa: E402

class Web(StaticFiles):
    """The site's pages and assets. Short cache lifetime: a deploy reaches visitors (and the
    Cloudflare edge) within minutes instead of the CDN's default of hours."""
    async def get_response(self, path, scope):
        r = await super().get_response(path, scope)
        if r.status_code == 200:
            r.headers["Cache-Control"] = "public, max-age=300"
        return r


WEB_DIR = os.path.join(os.path.dirname(__file__), "..", "web")
if os.path.isdir(WEB_DIR):
    app.mount("/", Web(directory=WEB_DIR, html=True), name="web")
