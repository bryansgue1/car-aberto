"""One-page PDF report of a CAR record, for a credit analyst's file or an inspector's case.

Everything in it comes from the same daily snapshot the API serves. The map is drawn
from the record's own geometry (no basemap tiles), with embargo and PRODES polygons
clipped to it, so the PDF is self-contained and reproducible.
"""
import glob
import hashlib
import io
import json
import math
import os
import re
import zipfile
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.graphics import renderPDF
from reportlab.graphics.barcode.qr import QrCodeWidget
from reportlab.graphics.shapes import Drawing
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas

from api.main import DATA, imovel, rows

router = APIRouter(tags=["Relatório"])
BRAND, IPE = colors.HexColor("#0d2b20"), colors.HexColor("#f2b705")  # site palette: forest + ipê
INK, INK2, LINE = colors.HexColor("#17201b"), colors.HexColor("#56635b"), colors.HexColor("#d5dcd8")
C_IMOVEL, C_EMB, C_DES = colors.HexColor("#257de0"), colors.HexColor("#f47230"), colors.HexColor("#00b894")
SITE = "https://caraberto.org"
PARECER_COR = {"impedimento": "#c8331f", "condicionado": "#1f5fa8", "atencao": "#a86a12", "ok": "#1e8a4c"}
PARECER_TXT = {"impedimento": "IMPEDIMENTO", "condicionado": "CONDICIONADO", "atencao": "ATENÇÃO", "ok": "NADA ENCONTRADO"}
COMPROVANTES = os.path.join(DATA, "comprovantes")
CAMADA_TXT = {"terra_indigena": "Terra Indígena", "quilombola": "Território quilombola",
              "unidade_conservacao": "Unidade de conservação", "floresta_publica_b": "Floresta pública tipo B"}


# Attributes kept with each clipped polygon, per R-tree-indexed table (scripts/consolidar.py).
ATTRS = {"embargos": ("embargos_geo", "orgao, termo, CAST(data AS VARCHAR) AS data"), "prodes": ("prodes_geo", "ano")}


def recortes_feicoes(cod):
    """Embargo and PRODES polygons clipped to the record, with their attributes.

    The record's geometry goes in as a constant so ST_Intersects becomes an R-tree scan; joining
    against the record row instead decodes every polygon of the layer (out of memory at 400 MB)."""
    wkt = rows("SELECT ST_AsText(geom) AS w FROM imoveis WHERE cod_imovel = ?", [cod])
    if not wkt or not wkt[0]["w"]:
        return {"embargos": [], "prodes": []}
    G = "ST_GeomFromText('%s')" % wkt[0]["w"]
    return {d: rows(f"SELECT ST_AsGeoJSON(ST_Intersection(geom, {G})) AS g, {cols} FROM {t} "
                    f"WHERE ST_Intersects(geom, {G})", [])
            for d, (t, cols) in ATTRS.items()}


def recortes(cod):
    """Embargo and PRODES polygons clipped to the record, as GeoJSON geometries."""
    return {k: [json.loads(r["g"]) for r in v] for k, v in recortes_feicoes(cod).items()}


@router.get("/imovel/{cod_imovel}/sobreposicoes")
def sobreposicoes(cod_imovel: str):
    """GeoJSON of the IBAMA/ICMBio embargoes and PRODES deforestation (2009 on) inside the record,
    clipped to its perimeter. Properties: tipo (embargo | desmatamento), orgao/termo/data or ano."""
    imovel(cod_imovel, geometria=False)  # 404 if the record does not exist
    fs = []
    feicoes = recortes_feicoes(cod_imovel)
    for d, tipo in (("embargos", "embargo"), ("prodes", "desmatamento")):
        for r in feicoes[d]:
            g = json.loads(r.pop("g"))
            if g["type"] in ("Polygon", "MultiPolygon", "GeometryCollection"):
                fs.append({"type": "Feature", "geometry": g, "properties": {"tipo": tipo, **r}})
    return {"type": "FeatureCollection", "features": fs}


def rings(geom):
    """Exterior and interior rings of any (multi)polygon or collection."""
    t, c = geom["type"], geom.get("coordinates")
    if t == "Polygon":
        yield from c
    elif t == "MultiPolygon":
        for poly in c:
            yield from poly
    elif t == "GeometryCollection":
        for g in geom["geometries"]:
            yield from rings(g)


def desenhar_mapa(cv, geom, extras, x0, y0, w, h):
    pts = [p for r in rings(geom) for p in r]
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    lat0 = (min(ys) + max(ys)) / 2
    kx = math.cos(math.radians(lat0))  # local equirectangular: metres east and north at equal scale
    gx, gy = (max(xs) - min(xs)) * kx or 1e-6, (max(ys) - min(ys)) or 1e-6
    s = min(w / gx, h / gy) * 0.9
    ox, oy = x0 + (w - gx * s) / 2, y0 + (h - gy * s) / 2
    tx = lambda p: (ox + (p[0] - min(xs)) * kx * s, oy + (p[1] - min(ys)) * s)

    def fill(g, stroke, fillc, alpha, width):
        path = cv.beginPath()
        for r in rings(g):
            q = [tx(p) for p in r]
            path.moveTo(*q[0])
            for p in q[1:]:
                path.lineTo(*p)
            path.close()
        cv.saveState()
        cv.setFillColor(fillc, alpha=alpha); cv.setStrokeColor(stroke); cv.setLineWidth(width)
        cv.drawPath(path, fill=1, stroke=1, fillMode=0)  # even-odd: holes stay holes
        cv.restoreState()

    cv.setStrokeColor(LINE); cv.rect(x0, y0, w, h)
    fill(geom, C_IMOVEL, C_IMOVEL, 0.12, 1.2)
    for g in extras["prodes"]:
        fill(g, C_DES, C_DES, 0.55, 0.3)
    for g in extras["embargos"]:
        fill(g, C_EMB, C_EMB, 0.55, 0.3)
    # Scale bar: a round length close to a quarter of the frame. 1 degree of latitude = 111.32 km.
    m_per_pt = 111_320 / s
    target = w / 4 * m_per_pt
    step = 10 ** math.floor(math.log10(target))
    length = max(v for v in (step, 2 * step, 5 * step) if v <= target)
    bx, by = x0 + 8, y0 + 8
    cv.setStrokeColor(INK); cv.setLineWidth(1.5)
    cv.line(bx, by, bx + length / m_per_pt, by)
    cv.setFont("Helvetica", 7); cv.setFillColor(INK)
    cv.drawString(bx, by + 4, f"{length / 1000:g} km" if length >= 1000 else f"{length:g} m")
    cv.drawString(x0 + w - 14, y0 + h - 14, "N")
    cv.line(x0 + w - 11, y0 + h - 30, x0 + w - 11, y0 + h - 17)


def linha(cv, y, rotulo, valor, x=20 * mm, w=55 * mm):
    cv.setFont("Helvetica", 8.5); cv.setFillColor(INK2); cv.drawString(x, y, rotulo)
    cv.setFont("Helvetica", 9); cv.setFillColor(INK)
    for i, part in enumerate(quebrar(str(valor), 62)):
        cv.drawString(x + w, y - i * 11, part)
    return y - 11 * max(1, len(quebrar(str(valor), 62))) - 3


def quebrar(txt, n):
    out, cur = [], ""
    for word in txt.split():
        if len(cur) + len(word) + 1 > n:
            out.append(cur); cur = word
        else:
            cur = f"{cur} {word}".strip()
    return out + [cur] if cur else out or [""]


def br(d):
    if not d:
        return "—"
    return (datetime.fromisoformat(d) if isinstance(d, str) else d).strftime("%d/%m/%Y")


def num(v, d=2):
    return "—" if v is None else f"{v:,.{d}f}".replace(",", "X").replace(".", ",").replace("X", ".")


@router.get("/relatorio/{cod_imovel}.pdf", response_class=Response)
def relatorio(cod_imovel: str):
    """Relatório em PDF de um imóvel: situação, qualidade, embargos e desmatamento pós-2008."""
    return Response(pdf(cod_imovel), media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="car-{cod_imovel}.pdf"',
                             # It carries its generation time: caches may keep it only briefly.
                             "Cache-Control": "public, max-age=300"})


MAX_ZIP = 100


class Codigos(BaseModel):
    codigos: list[str] = Field(min_length=1, max_length=MAX_ZIP)


@router.post("/relatorios.zip", response_class=Response)
def relatorios_zip(req: Codigos):
    """Até 100 relatórios em PDF num único ZIP (um arquivo por imóvel), para o dossiê de crédito.
    Códigos não encontrados entram em nao_encontrados.txt."""
    buf, faltam = io.BytesIO(), []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for cod in dict.fromkeys(c.strip() for c in req.codigos if c.strip()):
            try:
                z.writestr(f"car-{cod}.pdf", pdf(cod))
            except HTTPException:
                faltam.append(cod)
        if faltam:
            z.writestr("nao_encontrados.txt", "\n".join(faltam) + "\n")
    return Response(buf.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="relatorios-car-aberto.zip"'})


def emitir(p, base):
    """Keep what the report said, so anyone can check it later by its code (the bank's audit trail).

    The code is the first 64 bits of the SHA-256 of the facts in canonical JSON; the full hash
    is stored with them, so a stored record cannot be edited without its hash ceasing to match."""
    agora = datetime.now(ZoneInfo("America/Sao_Paulo"))
    fatos = {k: p.get(k) for k in ("cod_imovel", "municipio", "uf", "status_imovel", "condicao", "area_ha",
                                   "modulos_fiscais", "embargos_n", "desmat_pos2008_ha", "desmat_pos2019_ha",
                                   "deter_ha", "parecer", "motivos", "desmat_pos2019_asv_ha", "desmat_pos_eudr_ha",
                                   "desmat_eudr_incerto_ha", "rl_ha", "app_recompor_ha", "rl_deficit_min_ha")}
    fatos["areas_restritas"] = [{k: a[k] for k in ("camada", "nome", "efeito", "ha")} for a in p.get("areas_restritas") or []]
    fatos["base_sicar"] = str(base) if base else None
    fatos["emitido_em"] = agora.isoformat(timespec="seconds")
    h = hashlib.sha256(canonico(fatos).encode()).hexdigest()
    codigo = "-".join(h[i:i + 4] for i in range(0, 16, 4)).upper()
    os.makedirs(COMPROVANTES, exist_ok=True)
    with open(os.path.join(COMPROVANTES, f"{agora:%Y-%m}.jsonl"), "a", encoding="utf-8") as fh:
        fh.write(json.dumps({"codigo": codigo, "sha256": h, "fatos": fatos}, ensure_ascii=False) + "\n")
    return codigo


def canonico(fatos):
    return json.dumps(fatos, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)


@router.get("/comprovante/{codigo}")
def comprovante(codigo: str):
    """O que um relatório em PDF dizia quando foi emitido, pelo código impresso nele.
    integro=true quando os fatos guardados ainda batem com o hash calculado na emissão."""
    codigo = codigo.upper()
    if not re.fullmatch(r"[0-9A-F]{4}(-[0-9A-F]{4}){3}", codigo):
        raise HTTPException(422, "código inválido")
    alvo = f'{{"codigo": "{codigo}"'
    for arq in sorted(glob.glob(os.path.join(COMPROVANTES, "*.jsonl")), reverse=True):
        with open(arq, encoding="utf-8") as fh:
            for line in fh:
                if line.startswith(alvo):
                    r = json.loads(line)
                    r["integro"] = hashlib.sha256(canonico(r["fatos"]).encode()).hexdigest() == r["sha256"]
                    return r
    raise HTTPException(404, "comprovante não encontrado")


def pdf(cod_imovel):
    """The report as PDF bytes (404 HTTPException if the record does not exist)."""
    f = imovel(cod_imovel, geometria=True)
    p, geom = f["properties"], f["geometry"]
    extras = recortes(cod_imovel)
    snap = rows("SELECT max(data_atualizacao) AS d FROM imoveis WHERE uf = ?", [p["uf"]])[0]["d"]
    codigo = emitir(p, snap)

    buf = io.BytesIO()
    cv = canvas.Canvas(buf, pagesize=A4, pageCompression=1)
    cv.setTitle(f"CAR Aberto — Relatório {cod_imovel}")
    W, H = A4
    cv.setFillColor(BRAND); cv.rect(0, H - 22 * mm, W, 22 * mm, stroke=0, fill=1)
    cv.setFillColor(IPE); cv.rect(0, H - 23 * mm, W, 1 * mm, stroke=0, fill=1)
    cv.setFont("Helvetica-Bold", 15); cv.setFillColor(colors.white)
    cv.drawString(20 * mm, H - 13 * mm, "CAR ")
    x = 20 * mm + cv.stringWidth("CAR ", "Helvetica-Bold", 15)
    cv.setFillColor(IPE); cv.drawString(x, H - 13 * mm, "Aberto")
    x += cv.stringWidth("Aberto", "Helvetica-Bold", 15)
    cv.setFillColor(colors.white); cv.setFont("Helvetica", 12); cv.drawString(x, H - 13 * mm, "  ·  Relatório do imóvel")
    cv.setFont("Helvetica", 8.5)
    cv.drawRightString(W - 20 * mm, H - 13 * mm,
                       f"Gerado em {datetime.now(ZoneInfo('America/Sao_Paulo')).strftime('%d/%m/%Y %H:%M')} (Brasília)")

    y = H - 32 * mm
    cv.setFillColor(INK); cv.setFont("Helvetica-Bold", 11); cv.drawString(20 * mm, y, p["cod_imovel"])
    y -= 7 * mm
    tipo = {"IRU": "Imóvel rural", "AST": "Assentamento", "PCT": "Território tradicional"}.get(p["tipo_imovel"], p["tipo_imovel"])
    for r, v in (("Município / UF", f"{p['municipio']} / {p['uf']}"), ("Tipo", tipo),
                 ("Área declarada", f"{num(p['area_ha'])} ha · {num(p['modulos_fiscais'])} módulos fiscais"),
                 ("Situação no Sicar", p["condicao"]),
                 ("Primeira inscrição", br(p.get("primeira_inscricao"))),
                 ("Versão atual desde", br(p["dat_criacao"])),
                 ("Retificações enviadas", p.get("retificacoes") if p.get("retificacoes") is not None else "—")):
        y = linha(cv, y, r, v)

    # Verdict under the Manual de Crédito Rural, section 2-9
    y -= 2 * mm
    cor = colors.HexColor(PARECER_COR[p["parecer"]])
    motivos = quebrar(p["motivos"] or "Nenhum impedimento, condição ou alerta nas fontes consultadas.", 112)
    alto = (9 + 3.9 * len(motivos)) * mm
    cv.setFillColor(cor); cv.rect(20 * mm, y - alto + 4 * mm, 1.4 * mm, alto, stroke=0, fill=1)
    cv.setFont("Helvetica-Bold", 10); cv.drawString(24 * mm, y, "Parecer pelo Manual de Crédito Rural 2-9: "
                                                      + PARECER_TXT[p["parecer"]])
    cv.setFont("Helvetica", 8.3); cv.setFillColor(INK)
    for i, part in enumerate(motivos):
        cv.drawString(24 * mm, y - 5 * mm - i * 3.9 * mm, part)
    y -= alto + 1 * mm

    # Map
    mh = (78 if len(motivos) <= 2 else 62) * mm
    y -= mh + 3 * mm
    desenhar_mapa(cv, geom, extras, 20 * mm, y, W - 40 * mm, mh)
    y -= 6 * mm
    cv.setFont("Helvetica", 7.5)
    for i, (c, t) in enumerate(((C_IMOVEL, "Perímetro declarado no CAR"), (C_DES, "Desmatamento PRODES após 22/07/2008"),
                                (C_EMB, "Área embargada (IBAMA/ICMBio)"))):
        x = 20 * mm + i * 58 * mm
        cv.setFillColor(c); cv.rect(x, y, 3 * mm, 3 * mm, stroke=0, fill=1)
        cv.setFillColor(INK2); cv.drawString(x + 4.5 * mm, y + 0.6 * mm, t)

    # Checks
    y -= 10 * mm
    cv.setFillColor(INK); cv.setFont("Helvetica-Bold", 10.5); cv.drawString(20 * mm, y, "Verificações")
    y -= 7 * mm
    embs = p.get("embargos") or []
    des = p.get("desmat_por_ano") or []
    alertas_q = [t for k, t in (("quase_identico", "provável cadastro duplicado"),
                                ("contido_em_outro", "dentro de outro imóvel ativo"),
                                ("geometria_invalida", "geometria inválida")) if p.get(k)]
    if (p.get("sobreposicao_pct") or 0) >= 10 and not alertas_q:
        alertas_q.append(f"sobreposição de {num(p['sobreposicao_pct'], 0)}% com outros imóveis")
    areas = p.get("areas_restritas") or []
    checks = [
        ("Áreas protegidas e públicas",
         "Nenhuma sobreposição com terra indígena (FUNAI), território quilombola (INCRA), unidade de conservação "
         "(CNUC) ou floresta pública tipo B (CNFP)." if not areas else "; ".join(
             f"{CAMADA_TXT[a['camada']]} {a['nome']} ({a['situacao']}): {num(a['ha'])} ha, {num(a['pct'], 1)}% do imóvel"
             for a in areas[:4]) + (" …" if len(areas) > 4 else "")),
        ("Embargos ambientais",
         "Nenhum embargo do IBAMA ou ICMBio sobreposto ao imóvel." if not embs else
         f"{len(embs)} embargo(s): " + "; ".join(
             f"{e['orgao']} {e['termo'] or 's/ nº'} de {br(e['data'])} "
             + (f"({num(e['sobreposicao_ha'])} ha sobrepostos)" if e['sobreposicao_ha'] >= 0.01
              else "(embargo pontual dentro do imóvel)") for e in embs[:4]) + (" …" if len(embs) > 4 else "")),
        ("Desmatamento após 31/07/2019",
         "Nenhum desmatamento PRODES de pelo menos 1 ha após 31/07/2019 (marco do Manual de Crédito Rural 2-9, item 17)."
         if not p.get("desmat_pos2019_ha") else
         f"{num(p['desmat_pos2019_ha'])} ha (PRODES 2020 em diante). Marco usado pelo Manual de Crédito Rural 2-9, item 17; "
         "confirme na lista oficial do MMA."),
        ("Alertas recentes (DETER)",
         "Nenhum alerta de desmatamento DETER/INPE de pelo menos 1 ha nos últimos 18 meses (o DETER cobre Amazônia e Cerrado)."
         if not p.get("deter_ha") else
         f"{num(p['deter_ha'])} ha em {p['deter_n']} alerta(s), o último em {br(p['deter_ultimo'])}: desmatamento recente, "
         "ainda não consolidado no PRODES."),
        ("Desmatamento pós-2008 (PRODES)",
         "Nenhum polígono de desmatamento do PRODES após 22/07/2008 dentro do imóvel." if not des else
         f"{num(p['desmat_pos2008_ha'])} ha: " + ", ".join(f"{d['ano']}: {num(d['ha'])} ha" for d in des)),
        ("Qualidade do cadastro",
         f"Nota {p['nota_qualidade']}/100. " + ("Alertas: " + "; ".join(alertas_q) + "." if alertas_q else "Sem alertas.")),
    ]
    for r, v in checks:
        if y < 48 * mm:  # keep clear of the footer
            cv.showPage(); y = H - 20 * mm
        y = linha(cv, y, r, v, w=55 * mm)

    # Footer
    cv.setStrokeColor(LINE); cv.line(20 * mm, 30 * mm, W - 20 * mm, 30 * mm)
    cv.setFont("Helvetica", 7); cv.setFillColor(INK2)
    url = f"{SITE}/verificar.html?c={codigo}"
    qr = QrCodeWidget(url); b = qr.getBounds(); lado = 19 * mm
    d = Drawing(lado, lado, transform=[lado / (b[2] - b[0]), 0, 0, lado / (b[3] - b[1]), 0, 0]); d.add(qr)
    renderPDF.draw(d, cv, W - 20 * mm - lado, 9 * mm)
    cv.setFont("Helvetica-Bold", 8.5); cv.setFillColor(INK)
    cv.drawString(20 * mm, 37 * mm, f"Comprovante {codigo}")
    cv.setFont("Helvetica", 7.5); cv.setFillColor(INK2)
    cv.drawString(20 * mm, 33.5 * mm, f"Confira o que este relatório dizia, mesmo se o cadastro mudar: {url}")
    nota = ("Fontes: Sicar/Serviço Florestal Brasileiro (cópia diária, registro mais recente em "
            f"{br(snap) if snap else '—'}); embargos IBAMA e ICMBio; PRODES e DETER/INPE; terras indígenas FUNAI; "
            "unidades de conservação CNUC/MMA; territórios quilombolas INCRA; florestas públicas CNFP/SFB; malhas IBGE. "
            "Parecer pela seção 2-9 do Manual de Crédito Rural (Atualização 756, 15/05/2026); não verifica o cadastro "
            "de empregadores (item 4) nem exceções que dependem de documento do proponente. "
            "O CAR é autodeclaratório e este relatório não substitui a análise do órgão ambiental competente "
            "nem consulta oficial. Desmatamento PRODES: ano N cobre agosto de N-1 a julho de N; áreas calculadas "
            "pela interseção exata dos polígonos. Os alertas de qualidade são calculados pelo CAR Aberto. "
            f"Confira o imóvel em {SITE}/mapa.html?imovel={cod_imovel}")
    yy = 26 * mm
    for part in quebrar(nota, 104):  # clear of the QR code on the right
        cv.drawString(20 * mm, yy, part); yy -= 9
    cv.showPage(); cv.save()
    return buf.getvalue()
