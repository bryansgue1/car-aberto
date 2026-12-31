"""Push notices for a portfolio: the bank registers its CAR codes and an https address once, and
every day, after the data is refreshed, whatever /monitor would answer is POSTed there.

Opt-in and without accounts. What is kept: the CAR codes (public identifiers), the address, an
HMAC key to sign each delivery and the SHA-256 of the management token; no names, contracts or
values. The token, shown once, reads or deletes the registration.

Deliveries go only to https addresses whose every resolved IP is public (no loopback, private,
link-local or reserved ranges), checked at registration and again before each delivery, with
redirects refused, so the server cannot be pointed at its own network. (A DNS answer that changes
between that check and the connection is not covered; the payload is only the bank's own codes.)

Sources publish late: an embargo enters the IBAMA layer weeks after the date on the term. Each run
therefore looks back JANELA days and sends only what was not delivered before (kept as hashes).
"""
import hashlib
import hmac
import ipaddress
import json
import os
import re
import secrets
import socket
import urllib.parse
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import httpx
from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, Field

from api.main import DATA, MAX_LOTE

router = APIRouter(tags=["Monitoramento"])
DIR = os.path.join(DATA, "alertas")
MAX_ASSINATURAS = 1000
ID = re.compile(r"[0-9a-f]{32}")
JANELA = 90  # days looked back on each run
CABECALHO = "X-CAR-Aberto-Assinatura"


class Inscricao(BaseModel):
    codigos: list[str] = Field(min_length=1, max_length=MAX_LOTE)
    webhook: str = Field(max_length=500, description="Endereço https que recebe um POST JSON por dia com novidades")
    nome: str | None = Field(None, max_length=80, description="Rótulo livre, para o banco se achar")


def destino_publico(url: str) -> str:
    """The address if it is https and resolves only to public IPs; otherwise HTTPException(422)."""
    u = urllib.parse.urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise HTTPException(422, "o webhook deve ser um endereço https, sem usuário e senha")
    try:
        ips = {a[4][0] for a in socket.getaddrinfo(u.hostname, u.port or 443, proto=socket.IPPROTO_TCP)}
    except socket.gaierror:
        raise HTTPException(422, "o endereço do webhook não resolve")
    if not ips or not all(ipaddress.ip_address(ip.split("%")[0]).is_global for ip in ips):
        raise HTTPException(422, "o webhook deve apontar para um endereço público na internet")
    return url


def assinar(segredo: str, corpo: bytes) -> str:
    return "sha256=" + hmac.new(segredo.encode(), corpo, hashlib.sha256).hexdigest()


def entregar(reg: dict, evento: dict) -> int:
    """POST one signed JSON event; returns the HTTP status (0 when it could not be delivered)."""
    corpo = json.dumps(evento, ensure_ascii=False, default=str).encode()
    try:
        destino_publico(reg["webhook"])
        r = httpx.post(reg["webhook"], content=corpo, timeout=15, follow_redirects=False,
                       headers={"content-type": "application/json", CABECALHO: assinar(reg["segredo"], corpo),
                                "user-agent": "car-aberto-alertas/1"})
        return r.status_code
    except (HTTPException, httpx.HTTPError):
        return 0


def _arquivo(id_: str) -> str:
    if not ID.fullmatch(id_):
        raise HTTPException(422, "id inválido")
    return os.path.join(DIR, f"{id_}.json")


def _carregar(id_: str, token: str | None) -> dict:
    path = _arquivo(id_)
    if not os.path.exists(path):
        raise HTTPException(404, "inscrição não encontrada")
    with open(path) as f:
        reg = json.load(f)
    if not token or not hmac.compare_digest(reg["token_sha256"], hashlib.sha256(token.encode()).hexdigest()):
        raise HTTPException(403, "token inválido")
    return reg


def _salvar(reg: dict):
    path = _arquivo(reg["id"])
    with open(f"{path}.tmp", "w") as f:
        json.dump(reg, f)
    os.replace(f"{path}.tmp", path)


@router.post("/alertas", status_code=201)
def inscrever(req: Inscricao):
    """Receber as novidades da carteira por webhook, todo dia, sem consultar. Envia na hora um evento
    'teste' assinado; a inscrição só é criada se o endereço responder 2xx. Guarde o token (gerencia
    a inscrição) e o segredo (confere a assinatura HMAC-SHA256 no cabeçalho X-CAR-Aberto-Assinatura):
    não são mostrados de novo."""
    destino_publico(req.webhook)
    os.makedirs(DIR, exist_ok=True)
    if len(os.listdir(DIR)) >= MAX_ASSINATURAS:
        raise HTTPException(503, "limite de inscrições atingido")
    token, segredo = secrets.token_urlsafe(24), secrets.token_urlsafe(32)
    reg = {"id": secrets.token_hex(16), "nome": req.nome, "webhook": req.webhook, "segredo": segredo,
           "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
           "codigos": list(dict.fromkeys(c.strip().upper() for c in req.codigos if c.strip())),
           "criado_em": datetime.now(ZoneInfo("America/Sao_Paulo")).isoformat(timespec="seconds"),
           "desde": str(date.today()), "ultima_entrega": None, "ultimo_status": None, "enviados": {}}
    status = entregar(reg, {"evento": "teste", "inscricao": reg["id"], "imoveis_monitorados": len(reg["codigos"])})
    if not 200 <= status < 300:
        raise HTTPException(422, f"o webhook não aceitou o evento de teste (HTTP {status or 'sem resposta'})")
    _salvar(reg)
    return {"id": reg["id"], "token": token, "segredo": segredo, "imoveis_monitorados": len(reg["codigos"]),
            "como_conferir": f"HMAC-SHA256 do corpo com o segredo, em hexadecimal, no cabeçalho {CABECALHO} (sha256=...)"}


@router.get("/alertas/{id_}")
def consultar(id_: str, x_token: str | None = Header(None)):
    """Situação da inscrição (cabeçalho X-Token): imóveis, última entrega e o status HTTP que o webhook deu."""
    reg = _carregar(id_, x_token)
    return {k: reg[k] for k in ("id", "nome", "webhook", "criado_em", "desde", "ultima_entrega", "ultimo_status")} | {
        "imoveis_monitorados": len(reg["codigos"])}


@router.delete("/alertas/{id_}", status_code=204)
def cancelar(id_: str, x_token: str | None = Header(None)):
    """Apaga a inscrição e a lista de códigos (cabeçalho X-Token)."""
    _carregar(id_, x_token)
    os.remove(_arquivo(id_))


def enviar_todas():
    """Daily job (scripts/atualizar.sh, after the databases are rebuilt): one delivery per
    registration with what /monitor finds in the window and was not delivered yet; nothing is sent
    when nothing is new. Nothing older than the registration is sent."""
    from api.monitor import Monitor, monitor
    hoje = date.today()
    chave = lambda n: hashlib.sha256(f"{n['cod_imovel']}|{n['data']}|{n['novidade']}|{n['descricao']}".encode()).hexdigest()[:24]
    for nome in sorted(os.listdir(DIR)) if os.path.isdir(DIR) else []:
        if not nome.endswith(".json"):
            continue
        with open(os.path.join(DIR, nome)) as f:
            reg = json.load(f)
        inicio = max(date.fromisoformat(reg["desde"]) - timedelta(days=1), hoje - timedelta(days=JANELA))
        r = monitor(Monitor(codigos=reg["codigos"], desde=inicio), formato="json")
        enviados = {k: d for k, d in reg.get("enviados", {}).items() if d >= str(hoje - timedelta(days=JANELA + 1))}
        novas = [n for n in r["novidades"] if chave(n) not in enviados]
        if novas:
            status = entregar(reg, {"evento": "novidades", "inscricao": reg["id"], "imoveis_monitorados": len(reg["codigos"]),
                                    "imoveis_com_novidade": len({n["cod_imovel"] for n in novas}), "novidades": novas})
            reg["ultima_entrega"], reg["ultimo_status"] = str(hoje), status
            if 200 <= status < 300:  # otherwise they go again tomorrow
                enviados |= {chave(n): str(n["data"]) for n in novas}
        reg["enviados"] = enviados
        print(reg["id"][:8], len(novas), "novidades", reg.get("ultimo_status"), flush=True)
        _salvar(reg)


if __name__ == "__main__":
    enviar_todas()
