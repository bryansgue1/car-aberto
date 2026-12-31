"""EU Deforestation Regulation (Reg. 2023/1115, applying from 30/12/2026 under Reg. 2025/2650):
a per-record screening against the 31/12/2020 cut-off, and the plot geolocation file the EU's
TRACES NT system takes with a due-diligence statement.

Screening, from the public layers already crossed with each record (scripts/socioambiental.py,
deter.py, areas.py):
  desmatamento_pos_corte  PRODES clearing of at least 1 ha seen in year 2022 or later (after the cut-off
                          for certain)
  alerta_recente          no such PRODES hit, but DETER clearing alerts of at least 1 ha in the last 18 months
                          (alerts, not yet the consolidated PRODES map)
  verificar               PRODES 2021 clearing seen after 31/12/2020: it happened between 01/08/2020 and
                          the image date, so before or after the cut-off cannot be told from public data
  sem_indicio             none of the above in the sources consulted
PRODES maps the loss of native vegetation of any kind and the EUDR asks about forest (FAO
definition): a hit calls for verification, it is not a finding of non-compliance. Legality in the
country of production (art. 3 b) is reported apart: embargoes and protected lands.

TRACES NT file (EUDR Information System, GeoJSON RFC 7946): one Feature per plot, WGS84 lon/lat with
the source's full precision (at least 6 decimals), polygon rings closed and oriented counter-clockwise
(holes clockwise), properties ProductionPlace, ProducerCountry (ISO 3166-1 alpha-2) and Area (ha,
numeric). Plots up to 4 ha may be sent as a point; the polygon is always sent here, as it is more
precise and always accepted. Each statement takes up to 25 MB: larger batches are cut into parts.
"""
import json
import re

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, Field

from api.main import clean, rows

router = APIRouter(tags=["eudr"])

CORTE = "2020-12-31"
VIGENCIA = "2026-12-30"
MIN_HA = 1.0
TRACES_MAX_BYTES = 25 * 1024 * 1024
MAX_TRACES = 5000
COD = re.compile(r"[A-Z]{2}-\d{7}-[0-9A-F.]{32,40}")

RESULTADOS = {
    "desmatamento_pos_corte": "Desmatamento PRODES após 31/12/2020 dentro do imóvel",
    "alerta_recente": "Alertas de desmatamento após o corte: DETER (últimos 18 meses) ou MapBiomas Alerta validado",
    "verificar": "Desmatamento PRODES 2021 visto após o corte: data exata não determinável pelas fontes públicas",
    "sem_indicio": "Nenhum desmatamento após 31/12/2020 nas fontes consultadas",
}
COLS = ("cod_imovel, uf, municipio, area_ha, condicao, desmat_pos_eudr_ha, desmat_eudr_incerto_ha, "
        "deter_ha, deter_ultimo, embargos_n, embargos, areas_restritas, desmat_por_ano, mba_pos_eudr_ha")


def avaliar(r: dict) -> dict:
    """Screening of one record (a row with COLS)."""
    pos, inc, deter = (r.get("desmat_pos_eudr_ha") or 0), (r.get("desmat_eudr_incerto_ha") or 0), (r.get("deter_ha") or 0)
    if r.get("desmat_pos_eudr_ha") is None:
        resultado = None  # this state's database predates the EUDR split: no answer rather than a wrong one
    elif pos >= MIN_HA:
        resultado = "desmatamento_pos_corte"
    elif deter >= MIN_HA or (r.get("mba_pos_eudr_ha") or 0) >= MIN_HA:
        resultado = "alerta_recente"
    elif inc >= MIN_HA:
        resultado = "verificar"
    else:
        resultado = "sem_indicio"
    restritas = [a for a in (r.get("areas_restritas") or []) if a.get("efeito") in ("impedimento", "condicionado")]
    return {
        "cod_imovel": r["cod_imovel"], "uf": r["uf"], "municipio": r["municipio"], "area_ha": r["area_ha"],
        "corte": CORTE, "resultado": resultado,
        "explicacao": RESULTADOS.get(resultado, "Cruzamento EUDR ainda não calculado para este estado"),
        "desmatamento_pos_corte_ha": round(pos, 2), "desmatamento_periodo_incerto_ha": round(inc, 2),
        "deter_ha": round(deter, 2), "deter_ultimo": r.get("deter_ultimo"),
        "mapbiomas_alerta_pos_corte_ha": r.get("mba_pos_eudr_ha"),
        "desmatamento_por_ano_prodes": r.get("desmat_por_ano"),
        "legalidade": {
            "embargos": r.get("embargos_n") or 0,
            "areas_protegidas": [{k: a[k] for k in ("camada", "nome", "efeito")} for a in restritas],
        },
        "aviso": "Triagem por dados públicos (PRODES e DETER/INPE, MapBiomas Alerta, IBAMA, ICMBio, FUNAI, CNUC). O PRODES mapeia "
                 "supressão de vegetação nativa de qualquer tipo; o EUDR trata de floresta. Não substitui a "
                 "diligência devida do operador.",
    }


@router.get("/eudr/{cod_imovel}")
def eudr(cod_imovel: str):
    """EUDR screening of one record against the 31/12/2020 cut-off."""
    if not COD.fullmatch(cod_imovel):
        raise HTTPException(422, "cod_imovel inválido")
    rs = rows(f"SELECT {COLS} FROM imoveis WHERE cod_imovel = ?", [cod_imovel])
    if not rs:
        raise HTTPException(404, "imóvel não encontrado")
    return {"regulamento": "Regulamento (UE) 2023/1115 (EUDR)", "aplicavel_desde": VIGENCIA, **avaliar(clean(rs[0]))}


def _area_assinada(anel):
    return sum(x1 * y2 - x2 * y1 for (x1, y1), (x2, y2) in zip(anel, anel[1:])) / 2


def _rfc7946(geom: dict) -> dict:
    """Exterior rings counter-clockwise, holes clockwise (RFC 7946, section 3.1.6)."""
    def orientar(poligono):
        return [anel if (_area_assinada(anel) > 0) == (i == 0) else anel[::-1] for i, anel in enumerate(poligono)]
    if geom["type"] == "Polygon":
        return {"type": "Polygon", "coordinates": orientar(geom["coordinates"])}
    if geom["type"] == "MultiPolygon":
        return {"type": "MultiPolygon", "coordinates": [orientar(p) for p in geom["coordinates"]]}
    raise ValueError(geom["type"])


def _num(v: float) -> str:
    """A coordinate with every decimal the source has, never fewer than 6 (TRACES NT minimum)."""
    t = f"{v:.8f}".rstrip("0")
    inteiro, dec = t.split(".")
    return f"{inteiro}.{dec.ljust(6, '0')}"


def _coords(c) -> str:
    return "[" + (",".join(_num(x) for x in c) if isinstance(c[0], (int, float)) else ",".join(_coords(x) for x in c)) + "]"


def _geom_json(g: dict) -> str:
    return '{"type":"' + g["type"] + '","coordinates":' + _coords(g["coordinates"]) + "}"


class Traces(BaseModel):
    codigos: list[str] = Field(..., min_length=1, max_length=MAX_TRACES)
    parte: int = Field(1, ge=1, description="parte do arquivo, quando passa de 25 MB")


def traces_geojson(codigos: list[str], parte: int = 1) -> tuple[bytes, int, list[str]]:
    """The TRACES NT FeatureCollection for these records, cut into parts under 25 MB."""
    validos = [c for c in dict.fromkeys(codigos) if COD.fullmatch(c)]
    rs = rows(f"""SELECT cod_imovel, area_ha, ST_AsGeoJSON(ST_MakeValid(geom)) AS g FROM imoveis
                  WHERE cod_imovel IN (SELECT unnest(?::VARCHAR[]))""", [validos])
    achados = {r["cod_imovel"]: r for r in rs}
    partes, atual, tam = [], [], 0
    for c in validos:
        if c not in achados:
            continue
        props = json.dumps({"ProductionPlace": c, "ProducerCountry": "BR",
                            "Area": round(float(achados[c]["area_ha"]), 4)}, separators=(",", ":"))
        f = ('{"type":"Feature","geometry":' + _geom_json(_rfc7946(json.loads(achados[c]["g"])))
             + ',"properties":' + props + "}")
        if atual and tam + len(f) + 64 > TRACES_MAX_BYTES:
            partes.append(atual); atual, tam = [], 0
        atual.append(f); tam += len(f) + 1
    if atual:
        partes.append(atual)
    if parte > max(len(partes), 1):
        raise HTTPException(404, f"há {len(partes)} parte(s)")
    corpo = ('{"type":"FeatureCollection","features":[' + ",".join(partes[parte - 1] if partes else []) + "]}").encode()
    return corpo, len(partes), [c for c in validos if c not in achados]


def _resposta(corpo, n_partes, faltam, nome):
    return Response(corpo, media_type="application/geo+json", headers={
        "Content-Disposition": f'attachment; filename="{nome}"', "X-Partes": str(n_partes),
        "X-Nao-Encontrados": str(len(faltam))})


@router.get("/eudr/traces/{cod_imovel}.geojson")
def traces_um(cod_imovel: str):
    """Plot geolocation of one record in the format TRACES NT accepts."""
    corpo, n, faltam = traces_geojson([cod_imovel])
    if faltam or n == 0:
        raise HTTPException(404, "imóvel não encontrado")
    return _resposta(corpo, n, faltam, f"traces-{cod_imovel}.geojson")


@router.post("/eudr/traces")
def traces_lote(req: Traces):
    """Plot geolocation of many records for one due-diligence statement; header X-Partes says how many
    25 MB parts there are (ask for each with 'parte')."""
    corpo, n, faltam = traces_geojson(req.codigos, req.parte)
    return _resposta(corpo, n, faltam, f"traces-car-aberto-parte{req.parte}.geojson")


@router.post("/eudr/lote")
def eudr_lote(req: Traces):
    """EUDR screening of many records at once (a trader's supplier list)."""
    validos = [c for c in dict.fromkeys(req.codigos) if COD.fullmatch(c)]
    rs = {r["cod_imovel"]: avaliar(clean(r)) for r in
          rows(f"SELECT {COLS} FROM imoveis WHERE cod_imovel IN (SELECT unnest(?::VARCHAR[]))", [validos])}
    res = [rs.get(c) or {"cod_imovel": c, "resultado": "nao_encontrado"} for c in validos]
    resumo = {k: sum(r["resultado"] == k for r in res) for k in (*RESULTADOS, "nao_encontrado")}
    return {"corte": CORTE, "n": len(res), "resumo": resumo, "resultados": res}
