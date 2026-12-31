"""MCP server for CAR Aberto: lets any AI assistant query the CAR in natural language.

Thin wrapper over the public HTTP API (CAR_API_URL), so it holds no data and no secrets.
Run: stdio (default) for desktop clients, or `--http` for remote clients.
"""
import os
import sys

import httpx
from mcp.server.mcpserver import MCPServer

API = os.environ.get("CAR_API_URL", "http://localhost:8791")
mcp = MCPServer("car-aberto", instructions=(
    "Dados públicos do Cadastro Ambiental Rural (CAR) do Brasil, snapshot diário do Sicar. "
    "Responda em linguagem simples. 'condicao' é a situação da análise do cadastro; "
    "'modulos_fiscais' <= 4 indica pequena propriedade. Cite o cod_imovel quando houver."))


def get(path, **params):
    r = httpx.get(f"{API}{path}", params={k: v for k, v in params.items() if v is not None}, timeout=60)
    r.raise_for_status()
    return r.json()


@mcp.tool()
def imovel_no_ponto(lat: float, lon: float) -> dict:
    """Quais imóveis do CAR cobrem uma coordenada (graus decimais, WGS84)."""
    return get("/ponto", lat=lat, lon=lon)


@mcp.tool()
def imovel_por_codigo(cod_imovel: str) -> dict:
    """Dados de um imóvel pelo código do CAR (ex.: PB-2500205-2902A102...): situação, parecer pelo Manual
    de Crédito Rural com motivos, embargos, desmatamento, autorizações de supressão (asv), áreas declaradas
    e links para o relatório completo (relatorio_html, com o que o proponente pode apresentar) e o PDF."""
    r = get(f"/imovel/{cod_imovel}", geometria=False)
    site = os.environ.get("CAR_SITE_URL", "https://caraberto.org")
    props = r.get("properties", r)
    props["relatorio_html"] = f"{site}/relatorio/{cod_imovel}.html"
    props["relatorio_pdf"] = f"{site}/relatorio/{cod_imovel}.pdf"
    return r


@mcp.tool()
def buscar_imoveis(uf: str | None = None, municipio: str | None = None, condicao: str | None = None,
                   tipo: str | None = None, desde: str | None = None,
                   area_min: float | None = None, area_max: float | None = None,
                   problema: str | None = None, nota_max: int | None = None,
                   limite: int = 20) -> dict:
    """Lista imóveis filtrados. condicao aceita trecho (ex.: 'notificação', 'conformidade',
    'aguardando'). desde = AAAA-MM-DD (atualizados a partir da data).
    problema = quase_identico | contido_em_outro | geometria_invalida | sobreposicao | contem_outros |
    embargo | desmatamento | desmatamento_pos2019 | terra_indigena | quilombola | unidade_conservacao |
    floresta_publica_b | app_a_recompor | deficit_reserva_legal | desmatamento_pos_eudr | alerta_mapbiomas.
    nota_max = nota de qualidade máxima (0-100). Retorna o total e uma amostra."""
    return get("/imoveis", uf=uf, municipio=municipio, condicao=condicao, tipo=tipo, desde=desde,
               area_min=area_min, area_max=area_max, problema=problema, nota_max=nota_max,
               limite=min(limite, 100))


@mcp.tool()
def painel_regularizacao(uf: str | None = None, municipio: str | None = None) -> dict:
    """Onde a regularização trava: % na fila de análise, anos de espera, notificados sem resposta,
    municípios com mais fila, retificações e problemas de qualidade."""
    return get("/painel", uf=uf, municipio=municipio, top=10)


@mcp.tool()
def verificar_lote(codigos: list[str] | None = None, pontos: list[dict] | None = None) -> dict:
    """Verifica muitos imóveis de uma vez (ex.: carteira de crédito rural).
    codigos = lista de cod_imovel; pontos = [{"lat": .., "lon": .., "id": ".."}]."""
    r = httpx.post(f"{API}/lote", json={"codigos": codigos or [], "pontos": pontos or []}, timeout=120)
    r.raise_for_status()
    return r.json()


@mcp.tool()
def verificar_eudr(codigos: list[str]) -> dict:
    """Triagem pelo Regulamento Europeu de Desmatamento (EUDR, corte 31/12/2020) de um ou mais
    imóveis: desmatamento PRODES após o corte, período incerto (PRODES 2021), alertas DETER recentes,
    embargos e áreas protegidas. Para exportar à UE, o GeoJSON TRACES NT de cada imóvel está em
    /eudr/traces/<cod_imovel>.geojson."""
    r = httpx.post(f"{API}/eudr/lote", json={"codigos": codigos}, timeout=120)
    r.raise_for_status()
    return r.json()


@mcp.tool()
def fontes() -> dict:
    """De onde vem cada dado: endereço oficial, data da coleta, número de registros e SHA-256 do
    arquivo usado, por estado. Use para citar a fonte e a data de uma resposta."""
    return get("/fontes")


@mcp.tool()
def dicionario() -> dict:
    """Significado, em linguagem simples, de cada campo e de cada situação (condicao) do CAR."""
    return get("/dicionario")


@mcp.tool()
def estatisticas(uf: str | None = None, municipio: str | None = None, por: str = "condicao") -> dict:
    """Contagem e área agregadas. por = condicao | municipio | tipo_imovel | status_imovel | ano | perfil."""
    return get("/estatisticas", uf=uf, municipio=municipio, por=por)


if __name__ == "__main__":
    if "--http" in sys.argv:
        # In a container behind the reverse proxy; stateless so any replica can answer.
        mcp.run(transport="streamable-http", host="0.0.0.0", port=int(os.environ.get("PORT", 8000)),
                stateless_http=True)
    else:
        mcp.run(transport="stdio")
