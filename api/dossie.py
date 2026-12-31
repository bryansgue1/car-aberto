"""The record's report as one self-contained HTML page: opens at once, prints to PDF from any
browser, works offline once saved, and carries the same verifiable receipt as the PDF.

Beyond the PDF it lists what the applicant can present for each finding (the exits the Manual de
Crédito Rural accepts), the EU Deforestation Regulation triage, the areas declared in the CAR, the
SINAFLOR clearing authorisations and the date of every source layer.
"""
import hashlib
import math
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

from api.eudr import avaliar
from api.fontes import fontes
from api.main import imovel, rows
from api.relatorio import CAMADA_TXT, PARECER_COR, PARECER_TXT, SITE, br, canonico, emitir, num, recortes, rings

router = APIRouter(tags=["Relatório"])
E = lambda v: escape("" if v is None else str(v))
CAMADA_FONTE = {"snap": "Imóveis do CAR (Sicar)", "embargos": "Embargos IBAMA/ICMBio", "prodes": "PRODES/INPE",
                "deter": "DETER/INPE", "areas_poligonos": "FUNAI, CNUC, INCRA, CNFP",
                "socioambiental": "Autorizações SINAFLOR", "temas": "Temas declarados no CAR",
                "mapbiomas": "MapBiomas Alerta"}


def mapa_svg(geom, extras, w=680, h=360):
    """Perimeter, PRODES clearing and embargoes clipped to it, in local equirectangular metres."""
    pts = [p for r in rings(geom) for p in r]
    if not pts:
        return ""
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    kx = math.cos(math.radians((min(ys) + max(ys)) / 2))
    gx, gy = (max(xs) - min(xs)) * kx or 1e-6, (max(ys) - min(ys)) or 1e-6
    s = min(w / gx, h / gy) * 0.9
    ox, oy = (w - gx * s) / 2, (h - gy * s) / 2
    tx = lambda p: f"{ox + (p[0] - min(xs)) * kx * s:.1f},{h - (oy + (p[1] - min(ys)) * s):.1f}"
    path = lambda g: " ".join("M" + " L".join(tx(p) for p in r) + "Z" for r in rings(g))
    camadas = [f'<path d="{path(geom)}" fill="#257de0" fill-opacity=".12" stroke="#257de0" stroke-width="1.6"/>']
    camadas += [f'<path d="{path(g)}" fill="#00b894" fill-opacity=".55" stroke="#00b894" stroke-width=".5"/>'
                for g in extras["prodes"]]
    camadas += [f'<path d="{path(g)}" fill="#f47230" fill-opacity=".55" stroke="#f47230" stroke-width=".5"/>'
                for g in extras["embargos"]]
    m_px = 111_320 / s  # metres per pixel (1 degree of latitude = 111.32 km)
    alvo = w / 4 * m_px
    passo = 10 ** math.floor(math.log10(alvo))
    comp = max(v for v in (passo, 2 * passo, 5 * passo) if v <= alvo)
    rot = f"{comp / 1000:g} km" if comp >= 1000 else f"{comp:g} m"
    return (f'<svg viewBox="0 0 {w} {h}" role="img" aria-label="Perímetro do imóvel com desmatamento e embargos">'
            f'<rect width="{w}" height="{h}" fill="none" stroke="#d5dcd8"/>{"".join(camadas)}'
            f'<line x1="10" y1="{h - 10}" x2="{10 + comp / m_px:.1f}" y2="{h - 10}" stroke="#17201b" stroke-width="2"/>'
            f'<text x="10" y="{h - 16}" font-size="11" fill="#17201b">{rot}</text>'
            f'<text x="{w - 18}" y="18" font-size="12" font-weight="700" fill="#17201b">N</text></svg>')


def saidas(p):
    """What the applicant can present for each finding, by the Manual de Crédito Rural 2-9 item."""
    out = []
    if p.get("status_imovel") in ("CA", "SU") or (p.get("condicao") or "").startswith("Cancelado"):
        out.append(("CAR cancelado ou suspenso (MCR 2-9-3)", "Reativar ou reinscrever o CAR no Sicar antes do crédito."))
    if p.get("embargos_n"):
        pct = 100 * sum(e["sobreposicao_ha"] or 0 for e in p.get("embargos") or []) / (p.get("area_ha") or 1)
        out.append(("Embargo ambiental (MCR 2-9-10)", "Termo de desembargo do IBAMA/ICMBio."
                    + (" Até 30/06/2027 o embargo cobre só até 5% do imóvel e cabe a exceção do MCR 2-9-12 (CAR ativo "
                       "aguardando análise): multas pagas, projeto de recuperação protocolado e área embargada isolada."
                       if pct <= 5 else "")))
    sem_asv = (p.get("desmat_pos2019_ha") or 0) - (p.get("desmat_pos2019_asv_ha") or 0)
    if (p.get("desmat_pos2019_ha") or 0) >= 1:
        if sem_asv >= 1:
            out.append(("Desmatamento após 31/07/2019 (MCR 2-9-17 e 18)",
                        "Uma destas: autorização de supressão (ASV), PRAD ou adesão ao PRA, TAC ou TCA com o órgão "
                        "ambiental, ou laudo técnico de sensoriamento remoto mostrando que a supressão foi regular."))
        else:
            nums = ", ".join(a["numero"] for a in (p.get("asv") or []) if a.get("sobreposicao_ha"))
            out.append(("Desmatamento coberto por autorização (MCR 2-9-18)",
                        f"Apresentar a autorização de supressão do SINAFLOR ({nums}) e conferir que vale para esta área."))
    for a in p.get("areas_restritas") or []:
        if a["camada"] == "unidade_conservacao":
            out.append((f"Unidade de conservação {a['nome']} (MCR 2-9-5)",
                        "Mostrar que a atividade financiada segue o Plano de Manejo da unidade."))
        elif a["efeito"] == "impedimento" and a["camada"] in ("terra_indigena", "quilombola"):
            out.append((f"{CAMADA_TXT[a['camada']]} {a['nome']} (MCR 2-9-7/8)",
                        "Só se o proponente for da própria comunidade."))
        elif a["camada"] == "floresta_publica_b":
            out.append((f"Floresta pública tipo B {a['nome']} (MCR 2-9-14/15)",
                        "Até 15 módulos fiscais: manter a vegetação nativa e não financiar dentro da área."))
    if p.get("condicao") == "Analisado, aguardando atendimento a notificação":
        out.append(("Notificação do órgão ambiental", "Responder a notificação no Sicar (central do proprietário)."))
    if (p.get("rl_deficit_min_ha") or 0) > 0 or (p.get("app_recompor_ha") or 0) > 0:
        out.append(("Passivo declarado no CAR", "Adesão ao PRA com termo de compromisso para recompor APP e Reserva "
                                               "Legal (Lei 12.651/2012, art. 59)."))
    out.append(("Cadastro de empregadores, trabalho escravo (MCR 2-9-4)",
                "Não verificado aqui (é sobre a pessoa): conferir o CPF/CNPJ do tomador. A página Verificar carteira "
                "faz isso no navegador, sem enviar o documento."))
    return out


@router.get("/relatorio/{cod_imovel}.html", response_class=HTMLResponse)
def dossie(cod_imovel: str):
    """Relatório do imóvel em HTML autocontido: parecer, o que apresentar para cada achado, EUDR,
    áreas declaradas, autorizações de supressão, fontes com data e comprovante verificável."""
    f = imovel(cod_imovel, geometria=True)
    p, geom = f["properties"], f["geometry"]
    snap = rows("SELECT max(data_atualizacao) AS d FROM imoveis WHERE uf = ?", [p["uf"]])[0]["d"]
    codigo = emitir(p, snap)
    agora = datetime.now(ZoneInfo("America/Sao_Paulo"))
    eu = avaliar(p)
    cor = PARECER_COR.get(p["parecer"], "#56635b")
    fatos_hash = hashlib.sha256(canonico({k: p.get(k) for k in sorted(p) if k not in ("embargos", "deter")}).encode()).hexdigest()
    F = fontes()
    datas = [(CAMADA_FONTE.get(c["camada"], c["camada"]), (c["por_uf"].get(p["uf"]) or {}).get("coletado_em", "")[:10],
              c.get("orgao", "")) for c in F["camadas"] if c["por_uf"].get(p["uf"])]

    def linha(r, v):
        return f"<tr><th>{E(r)}</th><td>{v}</td></tr>"

    tipo = {"IRU": "Imóvel rural", "AST": "Assentamento", "PCT": "Território tradicional"}.get(p["tipo_imovel"], p["tipo_imovel"])
    ident = "".join(linha(r, E(v)) for r, v in (
        ("Município / UF", f"{p['municipio']} / {p['uf']}"), ("Tipo", tipo),
        ("Área declarada", f"{num(p['area_ha'])} ha · {num(p['modulos_fiscais'])} módulos fiscais"),
        ("Situação no Sicar", p["condicao"]), ("Primeira inscrição", br(p.get("primeira_inscricao"))),
        ("Versão atual desde", br(p["dat_criacao"])), ("Qualidade do cadastro", f"{p['nota_qualidade']}/100")))
    des = p.get("desmat_por_ano") or []
    embs = p.get("embargos") or []
    asv = p.get("asv") or []
    verif = "".join(linha(r, v) for r, v in (
        ("Embargos IBAMA/ICMBio", "Nenhum nas bases consultadas." if not embs else "<br>".join(
            E(f"{e['orgao']} {e['termo'] or 's/ nº'} de {br(e['data'])}, {num(e['sobreposicao_ha'])} ha: {e['descricao'] or ''}")
            for e in embs[:8])),
        ("Desmatamento PRODES por ano", "Nenhum após 2008." if not des else
         E(", ".join(f"{d['ano']}: {num(d['ha'])} ha" for d in des))),
        ("Alertas DETER", "Nenhum de pelo menos 1 ha (o DETER cobre Amazônia e Cerrado)." if not p.get("deter_ha") else
         E(f"{num(p['deter_ha'])} ha em {p['deter_n']} alerta(s), o último em {br(p['deter_ultimo'])}")),
        ("Alertas MapBiomas Alerta (validados)", "Nenhum alerta validado no imóvel." if not p.get("mba") else "<br>".join(
            E(f"alerta {a['codigo']} · detectado em {br(a['detectado'])} · {num(a['ha'])} ha no imóvel")
            + f' · <a href="https://plataforma.alerta.mapbiomas.org/laudo/{a["codigo"]}">laudo</a>' for a in p["mba"][:8])),
        ("Áreas protegidas e públicas", "Nenhuma sobreposição." if not p.get("areas_restritas") else "<br>".join(
            E(f"{CAMADA_TXT[a['camada']]} {a['nome']} ({a['situacao']}): {num(a['ha'])} ha, {num(a['pct'], 1)}%")
            for a in p["areas_restritas"])),
        ("Autorizações de supressão (SINAFLOR)", "Nenhuma sobre o imóvel." if not asv else "<br>".join(
            E(f"nº {a['numero']} · {a['tipo']} · {br(a['inicio'])} a {br(a['fim'])} · {a['orgao']} · "
              f"{num(a['sobreposicao_ha'])} ha no imóvel") for a in asv[:8])),
    ))
    decl = "" if p.get("rl_ha") is None else "".join(linha(r, E(v)) for r, v in (
        ("Reserva Legal", f"{num(p['rl_ha'])} ha ({num(100 * p['rl_ha'] / p['area_ha'], 1) if p['area_ha'] else '—'}% da área)"),
        ("APP", f"{num(p['app_ha'])} ha, dos quais {num(p['app_recompor_ha'])} ha a recompor"),
        ("Vegetação nativa", f"{num(p['vegetacao_nativa_ha'])} ha"), ("Área consolidada", f"{num(p['consolidada_ha'])} ha"),
        ("Reserva Legal abaixo do mínimo", "não calculado (Amazônia Legal ou até 4 módulos fiscais)"
         if p.get("rl_deficit_min_ha") is None else f"faltam ao menos {num(p['rl_deficit_min_ha'])} ha"
         if p["rl_deficit_min_ha"] > 0 else "não")))
    eudr = "" if not eu else (
        f"<p><b>{E(eu['explicacao'])}</b>. Corte 31/12/2020; {num(eu['desmatamento_pos_corte_ha'])} ha depois do corte, "
        f"{num(eu['desmatamento_periodo_incerto_ha'])} ha em data incerta (PRODES 2021).</p><p class=muted>{E(eu['aviso'])}</p>"
        f'<p><a href="{SITE}/eudr/traces/{E(cod_imovel)}.geojson">GeoJSON para o TRACES NT</a></p>')
    acoes = "".join(f"<li><b>{E(t)}</b><br>{E(d)}</li>" for t, d in saidas(p))
    fontes_html = "".join(f"<tr><td>{E(n)}</td><td>{E(o)}</td><td>{E(br(d) if d else '—')}</td></tr>" for n, d, o in datas)

    html = f"""<!DOCTYPE html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Relatório CAR {E(cod_imovel)} — CAR Aberto</title>
<style>
 body {{ font: 15px/1.5 system-ui, -apple-system, "Segoe UI", sans-serif; color: #17201b; margin: 0; background: #f4f6f5; }}
 main {{ max-width: 860px; margin: 0 auto; background: #fff; padding: 28px 36px 40px; }}
 header {{ background: #0d2b20; color: #fff; padding: 14px 36px; max-width: 860px; margin: 0 auto; border-bottom: 3px solid #f2b705;
          display: flex; justify-content: space-between; align-items: baseline; flex-wrap: wrap; gap: 8px; }}
 header b {{ font-size: 18px; }} header b span {{ color: #f2b705; }} header small {{ opacity: .85; }}
 h1 {{ font-size: 18px; font-family: ui-monospace, monospace; margin: 0 0 12px; word-break: break-all; }}
 h2 {{ font-size: 16px; margin: 28px 0 8px; border-bottom: 1px solid #d5dcd8; padding-bottom: 4px; }}
 table {{ border-collapse: collapse; width: 100%; }} th, td {{ text-align: left; vertical-align: top; padding: 5px 8px 5px 0; }}
 th {{ width: 34%; color: #56635b; font-weight: 600; }} .fontes td {{ border-bottom: 1px solid #eef1ef; font-size: 13px; }}
 .parecer {{ border-left: 6px solid {cor}; padding: 10px 14px; background: #f7f9f8; margin: 16px 0; }}
 .parecer b {{ color: {cor}; }} .muted {{ color: #56635b; font-size: 13px; }} svg {{ width: 100%; height: auto; }}
 .leg span {{ display: inline-block; width: 11px; height: 11px; margin: 0 5px 0 12px; vertical-align: -1px; }}
 ol li {{ margin-bottom: 8px; }} a {{ color: #1f5fa8; }}
 .comp {{ margin-top: 26px; padding: 12px 14px; border: 1px solid #d5dcd8; font-size: 13px; word-break: break-all; }}
 @media print {{ body {{ background: #fff; }} main, header {{ max-width: none; }} .noprint {{ display: none; }}
                h2 {{ break-after: avoid; }} tr, li {{ break-inside: avoid; }} }}
</style></head><body>
<header><b>CAR <span>Aberto</span> · Relatório do imóvel</b><small>Gerado em {agora:%d/%m/%Y %H:%M} (Brasília)</small></header>
<main>
<h1>{E(cod_imovel)}</h1>
<p class="noprint muted">Para guardar em PDF: Imprimir, depois Salvar como PDF. <a href="{SITE}/relatorio/{E(cod_imovel)}.pdf">Versão em PDF</a> ·
 <a href="{SITE}/mapa.html?imovel={E(cod_imovel)}">Ver no mapa</a></p>
<table>{ident}</table>
<div class="parecer"><b>Parecer pelo Manual de Crédito Rural 2-9: {PARECER_TXT.get(p['parecer'], p['parecer'])}</b><br>
{E(p['motivos'] or 'Nenhum impedimento, condição ou alerta nas fontes consultadas.')}</div>
{mapa_svg(geom, recortes(cod_imovel))}
<p class="leg muted"><span style="background:#257de0"></span>Perímetro declarado<span style="background:#00b894"></span>Desmatamento PRODES após 2008<span style="background:#f47230"></span>Área embargada</p>
<h2>O que o proponente pode apresentar</h2>
<ol>{acoes}</ol>
<h2>Verificações</h2>
<table>{verif}</table>
{f'<h2>Declarado no CAR</h2><table>{decl}</table><p class="muted">Áreas desenhadas pelo próprio declarante no Sicar. O mínimo de Reserva Legal (20% fora da Amazônia Legal, art. 12) desconta a APP (art. 15) e só se aplica acima de 4 módulos fiscais (art. 67).</p>' if decl else ''}
{f'<h2>Regulamento europeu de desmatamento (EUDR)</h2>{eudr}' if eudr else ''}
<h2>Fontes e datas</h2>
<table class="fontes"><tr><th>Camada</th><th>Órgão</th><th>Coletada em</th></tr>{fontes_html}</table>
<p class="muted">Um dado ausente nas fontes não prova ausência de problema. O CAR é autodeclaratório e este relatório não substitui
a análise do órgão ambiental nem consulta oficial. PRODES: ano N cobre agosto de N-1 a julho de N; áreas pela interseção exata dos
polígonos, no elipsoide. Autorizações estaduais fora do SINAFLOR não aparecem.</p>
<div class="comp"><b>Comprovante {codigo}</b>: confira o que este relatório dizia, mesmo se o cadastro mudar, em
<a href="{SITE}/verificar.html?c={codigo}">{SITE}/verificar.html?c={codigo}</a><br>
SHA-256 dos dados do imóvel usados: {fatos_hash}</div>
</main></body></html>"""
    return HTMLResponse(html, headers={"Cache-Control": "public, max-age=300"})
