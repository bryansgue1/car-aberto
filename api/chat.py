"""Chat assistant in Portuguese over the same data the API serves.

Claude answers by calling tools that run the platform's own endpoints in-process,
so every number in a reply comes from the daily snapshot, never from the model.
Needs ANTHROPIC_API_KEY (or any credential the SDK resolves); without one the
endpoint answers 503 and the rest of the platform is unaffected.
"""
import json
import os
import threading
import time
from collections import defaultdict, deque

import anthropic
from anthropic import beta_tool
from fastapi import APIRouter, HTTPException, Request
from fastapi.testclient import TestClient
from pydantic import BaseModel, Field

router = APIRouter(tags=["Assistente"])
MODEL = os.environ.get("CHAT_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("CHAT_EFFORT", "low")  # chat: short factual answers over tool results
MAX_RESULT_CHARS = 12000                         # keep tool results small: summaries, not dumps
PER_MINUTE = int(os.environ.get("CHAT_PER_MINUTE", "6"))

SYSTEM = """Você é o assistente do CAR Aberto, uma plataforma independente e de código aberto que dá acesso
aos dados públicos do Cadastro Ambiental Rural (CAR/Sicar), cruzados com embargos do IBAMA e ICMBio, desmatamento
PRODES e DETER (INPE), terras indígenas (FUNAI), quilombos (INCRA), unidades de conservação (CNUC) e florestas
públicas (SFB). Cada imóvel tem um parecer pelo Manual de Crédito Rural, seção 2-9: impedimento, condicionado,
atencao ou ok; "impedimento" é esse parecer, não uma situação do Sicar. Responda em português do Brasil, de forma curta e clara, para pessoas leigas e técnicas.

Regras:
- Use as ferramentas para qualquer número, situação ou imóvel. Nunca invente dados; se a ferramenta não trouxer
  a informação, diga que não há esse dado.
- Cite de onde vem o dado (Sicar, IBAMA/ICMBio, PRODES) e lembre, quando for relevante, que o CAR é
  autodeclaratório e que os alertas de qualidade e os cruzamentos são do CAR Aberto, não análise oficial.
- Não peça nem trate dados pessoais (CPF, nomes). A base não contém esses dados.
- Quando citar um imóvel, inclua o link https://caraberto.org/mapa.html?imovel=<código> e, se útil, o relatório
  em PDF https://caraberto.org/relatorio/<código>.pdf.
- Datas no formato dd/mm/aaaa; números com separador brasileiro."""

_local = threading.local()


def _api():
    """In-process client for the platform's own endpoints (same validation, same data)."""
    if not hasattr(_local, "c"):
        from api.main import app
        _local.c = TestClient(app, raise_server_exceptions=False)
    return _local.c


def _get(path, **params):
    r = _api().get(path, params={k: v for k, v in params.items() if v not in (None, "")})
    body = r.text if r.status_code == 200 else json.dumps({"erro": r.status_code, "detalhe": r.text[:300]})
    return body if len(body) <= MAX_RESULT_CHARS else body[:MAX_RESULT_CHARS] + " …(resultado cortado)"


@beta_tool
def imovel_no_ponto(lat: float, lon: float) -> str:
    """Quais imóveis do CAR cobrem uma coordenada (graus decimais, WGS84).

    Args:
        lat: latitude, ex. -7.0856
        lon: longitude, ex. -38.1510
    """
    return _get("/ponto", lat=lat, lon=lon)


@beta_tool
def imovel_por_codigo(cod_imovel: str) -> str:
    """Um imóvel pelo código do CAR: situação, área, qualidade, embargos e desmatamento após 2008 e após 31/07/2019.

    Args:
        cod_imovel: código completo, ex. PB-2516201-99240236A32744A5BDDF6D2981434F47
    """
    return _get(f"/imovel/{cod_imovel}", geometria="false")


@beta_tool
def buscar_imoveis(municipio: str = "", condicao: str = "", problema: str = "", mudou_para: str = "",
                   area_min: float | None = None, limite: int = 10) -> str:
    """Busca imóveis com filtros; devolve o total e os primeiros registros.

    Args:
        municipio: nome do município, ex. Sousa
        condicao: trecho da situação, ex. 'notificação', 'Aguardando análise', 'conformidade'
        problema: um de quase_identico, contido_em_outro, geometria_invalida, sobreposicao, contem_outros, embargo, desmatamento, desmatamento_pos2019, terra_indigena, quilombola, unidade_conservacao, floresta_publica_b
        mudou_para: só imóveis que mudaram nos últimos 30 dias para: analisado, notificado, cancelado, novo, retificado
        area_min: área mínima em hectares
        limite: quantos registros listar (1 a 20)
    """
    return _get("/imoveis", municipio=municipio, condicao=condicao, problema=problema, mudou_para=mudou_para,
                area_min=area_min, limite=max(1, min(int(limite), 20)))


@beta_tool
def painel(municipio: str = "") -> str:
    """Indicadores da regularização (estado inteiro ou um município): fila de análise, anos de espera,
    notificados, duplicados, embargos, desmatamento, por ano de inscrição e por município.

    Args:
        municipio: nome do município; vazio para o estado inteiro
    """
    return _get("/painel", municipio=municipio, top=10)


@beta_tool
def linha_do_tempo(municipio: str = "") -> str:
    """Ciclo de vida dos cadastros: inscrições e retificações por mês, imóveis por etapa hoje e
    movimentos diários (analisados, notificados, novos, cancelados).

    Args:
        municipio: nome do município; vazio para o estado inteiro
    """
    return _get("/linha-do-tempo", municipio=municipio)


@beta_tool
def pareceres(municipio: str = "", uf: str = "") -> str:
    """Quantos imóveis (de qualquer situação) têm cada parecer pelo Manual de Crédito Rural, seção 2-9:
    impedimento, condicionado, atencao ou ok (nada encontrado). Use para perguntas sobre crédito rural,
    impedimentos ou restrições num município ou estado.

    Args:
        municipio: nome do município; vazio para todos
        uf: sigla do estado, ex. PB; vazio para todos
    """
    return _get("/estatisticas", municipio=municipio, uf=uf, por="parecer")


@beta_tool
def fila_de_analise(municipio: str = "", uf: str = "", grupo: str = "impedimento") -> str:
    """Fila de análise do órgão ambiental (só imóveis ativos aguardando análise): resumo por grupo e
    os primeiros imóveis do grupo pedido.

    Args:
        municipio: nome do município; vazio para todos
        uf: sigla do estado; vazio para todos
        grupo: impedimento, condicionado, atencao, simples (candidatos à análise em lote), demais ou conflitos (pares sobrepostos)
    """
    return _get("/fila", municipio=municipio, uf=uf, grupo=grupo, limite=10)


@beta_tool
def dicionario() -> str:
    """Significado de cada campo e de cada situação do CAR, em linguagem simples."""
    return _get("/dicionario")


TOOLS = [imovel_no_ponto, imovel_por_codigo, buscar_imoveis, pareceres, fila_de_analise, painel, linha_do_tempo,
         dicionario]


class Mensagem(BaseModel):
    role: str = Field(pattern="^(user|assistant)$")
    content: str = Field(max_length=4000)


class Conversa(BaseModel):
    mensagens: list[Mensagem] = Field(min_length=1, max_length=20)


_hits: dict[str, deque] = defaultdict(deque)
_hits_lock = threading.Lock()


def _limitar(ip):
    now = time.monotonic()
    with _hits_lock:
        q = _hits[ip]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= PER_MINUTE:
            raise HTTPException(429, "muitas perguntas seguidas; aguarde um minuto")
        q.append(now)


@router.post("/chat")
def chat(conversa: Conversa, request: Request):
    """Pergunte em português sobre os dados do CAR. Responde com base nas ferramentas da plataforma."""
    if conversa.mensagens[-1].role != "user":
        raise HTTPException(422, "a última mensagem deve ser do usuário")
    _limitar(request.headers.get("cf-connecting-ip") or (request.client.host if request.client else "?"))
    try:
        client = anthropic.Anthropic()
        runner = client.beta.messages.tool_runner(
            model=MODEL, max_tokens=8000, system=SYSTEM, tools=TOOLS,
            output_config={"effort": EFFORT},
            betas=["server-side-fallback-2026-07-01"], fallbacks="default",
            messages=[m.model_dump() for m in conversa.mensagens],
            max_iterations=8,
        )
        final = runner.until_done()
    except anthropic.AuthenticationError:
        raise HTTPException(503, "assistente indisponível: credencial da API não configurada")
    except anthropic.RateLimitError:
        raise HTTPException(503, "assistente sobrecarregado; tente de novo em instantes")
    except anthropic.APIConnectionError:
        raise HTTPException(503, "assistente indisponível no momento")
    except anthropic.APIStatusError as e:
        raise HTTPException(502, f"erro do provedor de IA ({e.status_code})")
    except TypeError as e:  # no credential at all: the SDK refuses to build the client
        if "api_key" in str(e) or "auth" in str(e).lower():
            raise HTTPException(503, "assistente indisponível: credencial da API não configurada")
        raise
    if final.stop_reason == "refusal":
        return {"resposta": "Não posso responder a essa pergunta. Tente perguntar sobre os dados do CAR."}
    texto = "".join(b.text for b in final.content if b.type == "text").strip()
    return {"resposta": texto or "Não encontrei uma resposta. Tente reformular a pergunta."}
