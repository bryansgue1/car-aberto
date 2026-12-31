"""Portfolio monitoring: what is new since a date on the records a lender holds.

A loan is checked once at origination; the land keeps changing. The bank keeps its list of CAR
codes and asks, daily or weekly, what happened since its last check: new DETER deforestation
alerts, validated MapBiomas alerts, new IBAMA/ICMBio embargoes, a record suspended or cancelled, a changed condition or area.
No account and no stored list: the request carries the codes, so nothing about the portfolio is
kept here.
"""
import glob
from datetime import date, timedelta

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field

from api.parecer import DEC
from api.main import MAX_LOTE, MIME, MUD_DIR, MOTIVOS, PARECER, arquivo, clean, db

router = APIRouter(tags=["Monitoramento"])
STATUS = {"AT": "ativo", "PE": "pendente", "SU": "suspenso", "CA": "cancelado"}


class Monitor(BaseModel):
    codigos: list[str] = Field(min_length=1, max_length=MAX_LOTE)
    desde: date | None = Field(None, description="Data da última verificação (padrão: 7 dias atrás)")


@router.post("/monitor")
def monitor(req: Monitor, formato: str = Query("json", pattern="^(json|csv|xlsx)$")):
    """Novidades desde uma data nos imóveis de uma carteira (até 10.000 códigos): alertas DETER de
    desmatamento, alertas MapBiomas validados, embargos novos, mudança de situação, condição ou área no CAR, imóvel removido.
    Uma linha por novidade, com o parecer atual do imóvel. Nada da carteira fica guardado."""
    desde = req.desde or date.today() - timedelta(days=7)
    if desde > date.today():
        raise HTTPException(422, "desde no futuro")
    import pyarrow as pa
    con = db()
    con.register("cods", pa.table({"cod_imovel": req.codigos}))
    mud = ""
    if glob.glob(f"{MUD_DIR}/*.parquet"):  # one row per change between daily snapshots
        mud = f"""UNION ALL
        SELECT m.cod_imovel, m.data_snapshot, 'cadastro',
               CASE WHEN m.tipo = 'removido' THEN 'imóvel removido da base pública do CAR'
                    WHEN m.status_antes IS DISTINCT FROM m.status_depois AND m.status_antes IS NOT NULL
                         THEN 'situação mudou de ' || coalesce({map_(STATUS, 'm.status_antes')}, m.status_antes)
                              || ' para ' || coalesce({map_(STATUS, 'm.status_depois')}, m.status_depois)
                    WHEN m.condicao_antes IS DISTINCT FROM m.condicao_depois
                         THEN 'condição: ' || coalesce(m.condicao_antes, '?') || ' → ' || coalesce(m.condicao_depois, '?')
                    WHEN m.area_antes IS DISTINCT FROM m.area_depois
                         THEN 'área retificada: ' || {DEC('m.area_antes')} || ' → ' || {DEC('m.area_depois')} || ' ha'
               END
        FROM read_parquet('{MUD_DIR}/*.parquet', union_by_name = true) m
        WHERE m.data_snapshot > $desde AND m.tipo <> 'novo' AND m.cod_imovel IN (SELECT cod_imovel FROM cods)"""
    tbl = con.execute(f"""
        WITH sel AS (SELECT *, {PARECER} AS parecer_atual, {MOTIVOS} AS motivos
                     FROM imoveis WHERE cod_imovel IN (SELECT cod_imovel FROM cods)),
        nov AS (
          SELECT cod_imovel, d.data, 'deter',
                 'alerta DETER/INPE: ' || {DEC('d.ha', 2)} || ' ha de ' ||
                 CASE d.classe WHEN 'MINERACAO' THEN 'mineração' ELSE 'desmatamento' END
          FROM sel, unnest(deter) AS t(d) WHERE d.data > $desde
          UNION ALL
          SELECT cod_imovel, e.data, 'embargo',
                 'embargo ' || e.orgao || ' ' || coalesce(e.termo, 's/ nº') ||
                 CASE WHEN e.sobreposicao_ha < 0.01 THEN ' (pontual, dentro do imóvel)'
                      ELSE ' sobre ' || {DEC('e.sobreposicao_ha', 2)} || ' ha' END
          FROM sel, unnest(embargos) AS t(e) WHERE e.data > $desde
          UNION ALL
          -- MapBiomas publishes weekly: what is new is what was published since, whenever detected
          SELECT cod_imovel, m.publicado, 'mapbiomas',
                 'alerta MapBiomas ' || m.codigo || ' validado: ' || {DEC('m.ha', 2)} || ' ha detectados em '
                 || strftime(m.detectado, '%d/%m/%Y') || ' (laudo: plataforma.alerta.mapbiomas.org/laudo/' || m.codigo || ')'
          FROM sel, unnest(coalesce(mba, [])) AS t(m) WHERE m.publicado > $desde
          {mud})
        SELECT n.cod_imovel, n.data, n.tipo AS novidade, n.descricao, s.municipio, s.uf,
               coalesce(s.parecer_atual, 'nao_encontrado') AS parecer_atual, s.motivos
        FROM nov n(cod_imovel, data, tipo, descricao) LEFT JOIN sel s USING (cod_imovel)
        WHERE n.descricao IS NOT NULL
        ORDER BY n.data DESC, n.cod_imovel""", {"desde": desde}).to_arrow_table()
    if formato != "json":
        return Response(arquivo(tbl, formato), media_type=MIME[formato],
                        headers={"Content-Disposition": f'attachment; filename="novidades-{desde}.{formato}"'})
    res = [clean(r) for r in tbl.to_pylist()]
    return {"desde": str(desde), "imoveis_monitorados": len(req.codigos),
            "imoveis_com_novidade": len({r["cod_imovel"] for r in res}), "novidades": res}


def map_(d, col):
    return "CASE " + " ".join(f"WHEN {col} = '{k}' THEN '{v}'" for k, v in d.items()) + " END"
