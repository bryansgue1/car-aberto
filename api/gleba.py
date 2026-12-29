"""Check the plot a loan finances (gleba), not only the CAR record: the bank sends the polygon it
reports to the Central Bank, and gets back which CAR records it lies in, how much of it lies
outside any record, and what embargo, deforestation or protected land touches the plot itself.

Areas are geodesic (ST_Area_Spheroid on the WGS 84 ellipsoid), with the stored lon/lat order
declared explicitly (geometry_always_xy).
"""
import json

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from api.main import MOTIVOS, PARECER, PARECERES, db

router = APIRouter(tags=["Gleba"])
MAX_GLEBAS = 100
MIN_HA = 0.01      # overlaps below 100 m2 are drawing noise between independent polygons
FORA_TOLERANCIA = 1.0  # % of the plot outside every record still read as "inside"
ORDEM = {k: i for i, k in enumerate(PARECERES)}  # impedimento first


class Gleba(BaseModel):
    geometry: dict = Field(description="GeoJSON Polygon ou MultiPolygon, longitude/latitude (SIRGAS 2000 ou WGS 84)")
    id: str | None = Field(None, max_length=200, description="Identificador seu, devolvido como veio")


class Glebas(BaseModel):
    glebas: list[Gleba] = Field(min_length=1, max_length=MAX_GLEBAS)


def ha(expr):
    return f"ST_Area_Spheroid({expr}) / 1e4"


def verificar(con, g):
    """One plot. The geometry goes into the SQL as WKT that DuckDB itself produced (digits,
    letters, brackets), so spatial predicates see a constant and use the R-tree indexes."""
    if g.geometry.get("type") not in ("Polygon", "MultiPolygon"):
        raise HTTPException(422, "a gleba deve ser Polygon ou MultiPolygon")
    try:
        wkt, area = con.execute(f"SELECT ST_AsText(x), {ha('x')} FROM (SELECT ST_CollectionExtract(ST_MakeValid(ST_GeomFromGeoJSON(?)), 3) x)",
                                [json.dumps(g.geometry)]).fetchone()
    except Exception:
        raise HTTPException(422, "geometria GeoJSON inválida")
    if not area or area <= 0:
        raise HTTPException(422, "a gleba não tem área")
    if area > 1e6:
        raise HTTPException(422, "gleba maior que 1 milhão de hectares: confira a projeção (use longitude/latitude)")
    G = f"ST_GeomFromText('{wkt}')"
    imoveis = [dict(zip(("cod_imovel", "municipio", "uf", "condicao", "parecer", "motivos", "ha_na_gleba"), r))
               for r in con.execute(f"""
        SELECT cod_imovel, municipio, uf, condicao, {PARECER}, {MOTIVOS}, round({ha(f'ST_Intersection(geom, {G})')}, 2)
        FROM imoveis WHERE ST_Intersects(geom, {G}) ORDER BY 7 DESC""").fetchall()]
    imoveis = [i for i in imoveis if i["ha_na_gleba"] >= MIN_HA]
    dentro = con.execute(f"""SELECT {ha(f'ST_Intersection(ST_Union_Agg(geom), {G})')}
                             FROM imoveis WHERE ST_Intersects(geom, {G}) AND status_imovel <> 'CA'""").fetchone()[0] or 0
    emb = con.execute(f"""SELECT count(*), sum({ha(f'ST_Intersection(geom, {G})')}) FROM embargos_geo
                          WHERE ST_Intersects(geom, {G})""").fetchone()
    des = con.execute(f"""SELECT sum({ha(f'ST_Intersection(geom, {G})')}) FILTER (WHERE ano >= 2020),
                                 sum({ha(f'ST_Intersection(geom, {G})')})
                          FROM prodes_geo WHERE ST_Intersects(geom, {G})""").fetchone()
    areas = [dict(zip(("camada", "nome", "situacao", "efeito", "ha"), r)) for r in con.execute(f"""
        SELECT camada, nome, situacao, efeito, round({ha(f'ST_Intersection(geom, {G})')}, 2)
        FROM areas_geo WHERE ST_Intersects(geom, {G})""").fetchall()]
    areas = [a for a in areas if a["ha"] >= MIN_HA]

    pct_fora = max(0.0, 100 * (1 - dentro / area))
    num = lambda x, d=1: f"{x:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    achados = []  # (parecer, text) found on the plot itself
    if not imoveis or pct_fora >= 100 - FORA_TOLERANCIA:
        achados.append(("impedimento", "gleba fora de imóvel ativo inscrito no CAR (MCR 2-9-3)"))
    elif pct_fora > FORA_TOLERANCIA:
        achados.append(("atencao", f"{num(pct_fora)}% da gleba fora de imóvel ativo do CAR: o empreendimento deve "
                                   "estar dentro do imóvel informado"))
    if len(imoveis) > 1:
        achados.append(("atencao", f"gleba sobre {len(imoveis)} imóveis do CAR"))
    if emb[0]:
        achados.append(("impedimento", f"{emb[0]} embargo(s) IBAMA/ICMBio sobre {num(emb[1] or 0, 2)} ha da própria gleba"))
    if (des[0] or 0) >= 1:
        achados.append(("condicionado", f"{num(des[0])} ha desmatados após 31/07/2019 dentro da gleba (PRODES)"))
    elif (des[1] or 0) >= 1:
        achados.append(("atencao", f"{num(des[1])} ha desmatados entre 2008 e 2019 dentro da gleba (PRODES)"))
    for a in areas:
        achados.append((a["efeito"], f"{a['nome']} ({a['situacao']}): {num(a['ha'], 2)} ha da gleba"))
    pareceres = [p for p, _ in achados] + [i["parecer"] for i in imoveis[:1]]  # the main record's verdict counts
    parecer = min(pareceres, key=ORDEM.__getitem__) if pareceres else "ok"
    return {"id": g.id, "area_ha": round(area, 2), "parecer": parecer,
            "motivos": "; ".join(t for _, t in sorted(achados, key=lambda x: ORDEM[x[0]])),
            "pct_fora_do_car": round(pct_fora, 1), "imoveis": imoveis,
            "embargos_na_gleba": emb[0], "desmat_pos2019_ha_na_gleba": round(des[0] or 0, 2),
            "desmat_pos2008_ha_na_gleba": round(des[1] or 0, 2), "areas_restritas_na_gleba": areas}


@router.post("/gleba")
def gleba(req: Glebas):
    """Verifica até 100 glebas (o polígono financiado, como vai ao Sicor): em que imóveis do CAR
    cada uma está e quanto fica fora, embargos, desmatamento PRODES e terras indígenas, quilombos,
    unidades de conservação e florestas públicas sobre a própria gleba, e um parecer (impedimento,
    condicionado, atencao, ok) que soma esses achados ao parecer do imóvel principal."""
    con = db()
    con.execute("SET geometry_always_xy = true")  # stored as lon, lat
    res = [verificar(con, g) for g in req.glebas]
    return {"n": len(res), "resumo": {k: sum(r["parecer"] == k for r in res) for k in PARECERES[:4]}, "resultados": res}
