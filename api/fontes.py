"""Provenance of every layer the answers come from: official address, when we collected it,
how many records it has and the SHA-256 of the exact file, per state. Anyone can fetch the
same source and check that our copy is the one that produced a verdict."""
import glob
import hashlib
import json
import os
import threading
from datetime import datetime, timezone

import duckdb
from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from api.main import DATA

router = APIRouter(tags=["fontes"])

# layer folder -> what it is, who publishes it, where it is read from, and a summary query
# (column names as written by scripts/ingerir.py, socioambiental.py, deter.py and areas.py).
CAMADAS = {
    "snap": {
        "nome": "Imóveis do CAR (camada pública do Sicar)",
        "orgao": "Serviço Florestal Brasileiro / MGI",
        "url": "https://geoserver.car.gov.br/geoserver/sicar/wfs (sicar:sicar_imoveis_<uf>)",
        "resumo": "SELECT count(*) AS registros, max(data_atualizacao)::DATE AS dado_mais_recente FROM t",
    },
    "embargos": {
        "nome": "Áreas embargadas IBAMA e ICMBio",
        "orgao": "IBAMA, ICMBio",
        "url": "https://pamgia.ibama.gov.br/server/rest/services/01_Publicacoes_Bases "
               "(adm_embargos_ibama_a, adm_embargo_icmbio_a)",
        "resumo": "SELECT (SELECT count(*) FROM t) AS registros, (SELECT max(data) FROM t) AS dado_mais_recente, "
                  "(SELECT map_from_entries(list((orgao, n))) FROM (SELECT orgao, count(*) AS n FROM t GROUP BY 1)) "
                  "AS por_orgao",
    },
    "prodes": {
        "nome": "Desmatamento anual PRODES (todos os biomas)",
        "orgao": "INPE",
        "url": "https://terrabrasilis.dpi.inpe.br/geoserver/ows (prodes-*:yearly_deforestation)",
        "resumo": "SELECT count(*) AS registros, min(ano) AS primeiro_ano, max(ano) AS ultimo_ano FROM t",
    },
    "deter": {
        "nome": "Alertas de desmatamento DETER (Amazônia e Cerrado)",
        "orgao": "INPE",
        "url": "https://terrabrasilis.dpi.inpe.br/geoserver/ows (deter-amz:deter_amz, deter-cerrado-nb:deter_cerrado)",
        "resumo": "SELECT count(*) FILTER (WHERE deter_n > 0) AS imoveis_com_alerta, "
                  "max(deter_ultimo) AS dado_mais_recente FROM t",
    },
    "socioambiental": {
        "nome": "Autorizações de supressão de vegetação (ASV e uso alternativo do solo), cruzadas por imóvel",
        "orgao": "IBAMA / SINAFLOR (inclui autorizações estaduais lançadas no SINAFLOR)",
        "url": "https://pamgia.ibama.gov.br/server/rest/services/SINAFLORGEO/sinaflor_proj_externo_merge_a/MapServer/6",
        "resumo": "SELECT count(*) FILTER (WHERE asv IS NOT NULL) AS imoveis_com_autorizacao, "
                  "count(*) FILTER (WHERE desmat_pos2019_asv_ha > 0) AS imoveis_com_desmatamento_autorizado FROM t",
    },
    "mapbiomas": {
        "nome": "Alertas de desmatamento validados (MapBiomas Alerta), cruzados por imóvel",
        "orgao": "MapBiomas (CC BY 4.0)",
        "url": "https://maps.alerta.mapbiomas.org/geoserver/ows (mapbiomas-alertas:dashboard-alerts)",
        "resumo": "SELECT count(*) AS imoveis_com_alerta, max(mba_ultimo) AS dado_mais_recente FROM t",
    },
    "temas": {
        "nome": "Temas declarados no CAR: Reserva Legal, APP, APP a recompor, vegetação nativa, área consolidada",
        "orgao": "Serviço Florestal Brasileiro / MGI",
        "url": "https://consulta.car.gov.br/geoserver/consulta_publica/wfs (arl_*, app_*, app_escadinha_*, "
               "vegetacao_nativa, area_consolidada)",
        "resumo": "SELECT count(*) FILTER (WHERE rl_ha > 0) AS imoveis_com_reserva_legal, "
                  "count(*) FILTER (WHERE app_recompor_ha > 0) AS imoveis_com_app_a_recompor FROM t",
    },
    "areas_poligonos": {
        "nome": "Terras indígenas, unidades de conservação, quilombos e florestas públicas",
        "orgao": "FUNAI, MMA (CNUC), INCRA, Serviço Florestal Brasileiro (CNFP)",
        "url": "https://geoserver.funai.gov.br/geoserver/Funai/ows; https://geoservicos.inde.gov.br/geoserver/MMA/ows; "
               "INCRA Áreas de Quilombolas (ArcGIS); https://mapas.florestal.gov.br (CNFP)",
        "resumo": "SELECT (SELECT count(*) FROM t) AS registros, "
                  "(SELECT map_from_entries(list((camada, n))) FROM (SELECT camada, count(*) AS n FROM t GROUP BY 1)) "
                  "AS por_camada",
    },
}

_cache: dict[tuple[str, float], dict] = {}
_lock = threading.Lock()


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for bloco in iter(lambda: f.read(1 << 20), b""):
            h.update(bloco)
    return h.hexdigest()


def _arquivo(camada: str, path: str) -> dict:
    """Summary of one layer file, computed once per file version."""
    chave = (path, os.path.getmtime(path))
    with _lock:
        if chave in _cache:
            return _cache[chave]
    con = duckdb.connect()
    con.execute(f"CREATE VIEW t AS SELECT * FROM read_parquet('{path}')")
    try:
        cur = con.execute(CAMADAS[camada]["resumo"])
        linha = dict(zip([d[0] for d in cur.description], cur.fetchall()[0]))
    except duckdb.BinderException:  # file written before the columns the summary reads
        linha = {"registros": con.execute("SELECT count(*) FROM t").fetchall()[0][0]}
    con.close()
    info = {
        **{k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in linha.items()},
        "coletado_em": datetime.fromtimestamp(chave[1], timezone.utc).isoformat(timespec="seconds"),
        "bytes": os.path.getsize(path),
        "sha256": _sha256(path),
    }
    with _lock:
        _cache[chave] = info
    return info


@router.get("/fontes")
def fontes():
    """Every source layer, per state: official address, collection time, record count and the
    SHA-256 of the file our answers were computed from."""
    ufs = sorted(os.path.basename(f)[:2].upper() for f in glob.glob(f"{DATA}/snap/*.parquet"))
    saida = []
    for camada, meta in CAMADAS.items():
        por_uf = {}
        for uf in ufs:
            path = f"{DATA}/{camada}/{uf.lower()}.parquet"
            if os.path.exists(path):
                por_uf[uf] = _arquivo(camada, path)
        saida.append({"camada": camada, **{k: v for k, v in meta.items() if k != "resumo"}, "por_uf": por_uf})
    custo = {}
    for uf in ufs:  # what the last full download of the state from Sicar took (scripts/baixar_wfs.py)
        try:
            with open(f"{DATA}/sicar_download/{uf.lower()}.json") as f:
                custo[uf] = json.load(f)
        except (OSError, ValueError):
            pass
    return {"ufs": ufs, "camadas": saida, "custo_baixar_estado_no_sicar": custo,
            "como_conferir": "baixe a mesma camada no endereço oficial e compare; o sha256 identifica o arquivo "
                             "exato usado nas respostas daquele dia"}


@router.get("/precisao")
def precisao():
    """How well our crossing reproduces an independent one: our alert x record pairs and areas
    against the CAR crossing MapBiomas Alerta publishes with each alert (scripts/mapbiomas.py)."""
    out = {}
    for f in sorted(glob.glob(f"{DATA}/precisao/mapbiomas_*.json")):
        with open(f) as fh:
            r = json.load(fh)
        out[r["uf"]] = r
    return {"referencia": "cruzamento alerta x CAR publicado pelo MapBiomas Alerta (rural_properties_list)",
            "como_ler": "revocacao: dos pares do MapBiomas com imóvel ativo hoje, quantos também achamos. "
                        "precisao_comparavel: dos nossos pares com sobreposição >= 1 ha e versão do imóvel anterior à "
                        "publicação do alerta, quantos o MapBiomas também lista. Área: diferença mediana entre as "
                        "duas interseções.",
            "por_uf": out}


@router.get("/lista-suja.json")
def lista_suja():
    """SHA-256 of each CPF/CNPJ in the federal slave-labour employers register (scripts/lista_suja.py),
    for checking a portfolio in the browser without sending it."""
    path = f"{DATA}/lista_suja.json"
    if not os.path.exists(path):
        raise HTTPException(503, "lista ainda não baixada")
    return FileResponse(path, media_type="application/json", headers={"Cache-Control": "public, max-age=3600"})
