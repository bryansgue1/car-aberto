"""Join every per-record layer of one state into the single file the API queries.

The API answers every query from this database alone: the joins (quality, profiles,
history, embargoes/deforestation) are done once a day here instead of on every request,
and an R-tree index on geom turns point, tile and bbox queries into index scans
(measured on PB: about 0.3 ms per point query, ~7,900 queries/s with 50 concurrent
clients, against ~60/s scanning Parquet). Rows keep the snapshot's Hilbert order.

Usage: consolidar.py <uf> <data_dir>   ->  <data_dir>/consulta/<uf>.duckdb
"""
import os
import sys
from pathlib import Path

import duckdb

QUAL = ("nota_qualidade", "quase_identico", "contido_em_outro", "contem_outros",
        "sobreposicao_pct", "geometria_invalida")


def main(uf, data):
    uf = uf.lower()
    has = lambda d: Path(data, d, f"{uf}.parquet").exists()
    src = lambda d: f"read_parquet('{data}/{d}/{uf}.parquet')"
    colunas = lambda d: {r[0] for r in duckdb.sql(f"DESCRIBE SELECT * FROM {src(d)}").fetchall()}
    out = Path(data, "consulta"); out.mkdir(parents=True, exist_ok=True)
    tmp = out / f"{uf}.duckdb.tmp"
    tmp.unlink(missing_ok=True)
    con = duckdb.connect(str(tmp))
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("LOAD spatial;")
    sel, joins = ["s.* EXCLUDE (file_row_number)"], []
    if has("qualidade"):
        sel += [f"q.{c}" for c in QUAL]; joins.append(f"LEFT JOIN {src('qualidade')} q USING (cod_imovel)")
    else:
        sel += [f"NULL AS {c}" for c in QUAL]
    if has("perfis"):
        sel.append("pf.perfil"); joins.append(f"LEFT JOIN {src('perfis')} pf USING (cod_imovel)")
    else:
        sel.append("NULL::VARCHAR AS perfil")
    if has("historico"):
        # The main layer dates only the current version; the history layer has the first one.
        sel += ["least(s.dat_criacao, coalesce(h.primeira_inscricao, s.dat_criacao)) AS primeira_inscricao",
                "coalesce(h.n_versoes_anteriores, 0) AS retificacoes"]
        joins.append(f"LEFT JOIN {src('historico')} h USING (cod_imovel)")
    else:
        sel += ["s.dat_criacao AS primeira_inscricao", "NULL::INT AS retificacoes"]
    if has("socioambiental"):
        sel += ["coalesce(so.embargos_n, 0) AS embargos_n", "coalesce(so.desmat_pos2008_ha, 0) AS desmat_pos2008_ha",
                "coalesce(so.desmat_pos2019_ha, 0) AS desmat_pos2019_ha", "so.desmat_ultimo_ano",
                "so.embargos", "so.desmat_por_ano"]
        joins.append(f"LEFT JOIN {src('socioambiental')} so USING (cod_imovel)")
    else:
        sel += ["NULL::INT AS embargos_n", "NULL::DOUBLE AS desmat_pos2008_ha", "NULL::DOUBLE AS desmat_pos2019_ha",
                "NULL::INT AS desmat_ultimo_ano",
                "NULL::STRUCT(orgao VARCHAR, termo VARCHAR, data DATE, descricao VARCHAR, sobreposicao_ha DOUBLE)[] AS embargos",
                "NULL::STRUCT(ano INTEGER, ha DOUBLE)[] AS desmat_por_ano"]
    # EU Deforestation Regulation split (socioambiental.py); files written before it lack the columns.
    tem_eudr = has("socioambiental") and "desmat_pos_eudr_ha" in colunas("socioambiental")
    sel += (["coalesce(so.desmat_pos_eudr_ha, 0) AS desmat_pos_eudr_ha",
             "coalesce(so.desmat_eudr_incerto_ha, 0) AS desmat_eudr_incerto_ha"] if tem_eudr else
            ["NULL::DOUBLE AS desmat_pos_eudr_ha", "NULL::DOUBLE AS desmat_eudr_incerto_ha"])
    # SINAFLOR clearing authorisations (socioambiental.py, later than the EUDR split)
    tem_asv = has("socioambiental") and "asv" in colunas("socioambiental")
    sel += (["coalesce(so.desmat_pos2019_asv_ha, 0) AS desmat_pos2019_asv_ha", "so.asv"] if tem_asv else
            ["NULL::DOUBLE AS desmat_pos2019_asv_ha",
             "NULL::STRUCT(numero VARCHAR, orgao VARCHAR, tipo VARCHAR, inicio DATE, fim DATE, status VARCHAR, sobreposicao_ha DOUBLE)[] AS asv"])
    if has("deter"):
        sel += ["coalesce(dt.deter_n, 0) AS deter_n", "coalesce(dt.deter_ha, 0) AS deter_ha", "dt.deter_ultimo",
                "dt.deter"]
        joins.append(f"LEFT JOIN {src('deter')} dt USING (cod_imovel)")
    else:
        sel += ["0 AS deter_n", "0.0 AS deter_ha", "NULL::DATE AS deter_ultimo",
                "NULL::STRUCT(data DATE, classe VARCHAR, ha DOUBLE)[] AS deter"]
    MBA = ("mba_n", "mba_ha", "mba_ultimo", "mba_pos2019_ha", "mba_pos_eudr_ha", "mba")
    if has("mapbiomas"):  # MapBiomas Alerta validated alerts (mapbiomas.py)
        sel += [f"mb.{c}" for c in MBA]; joins.append(f"LEFT JOIN {src('mapbiomas')} mb USING (cod_imovel)")
    else:
        sel += ["NULL::INT AS mba_n", "NULL::DOUBLE AS mba_ha", "NULL::DATE AS mba_ultimo", "NULL::DOUBLE AS mba_pos2019_ha",
                "NULL::DOUBLE AS mba_pos_eudr_ha", "NULL::STRUCT(codigo BIGINT, detectado DATE, publicado DATE, classes VARCHAR[], ha DOUBLE)[] AS mba"]
    TEMAS = ("rl_ha", "vegetacao_nativa_ha", "consolidada_ha", "app_ha", "app_recompor_ha", "rl_deficit_min_ha")
    if has("temas"):  # themes declared in Sicar (temas.py)
        sel += [f"tm.{c}" for c in TEMAS]; joins.append(f"LEFT JOIN {src('temas')} tm USING (cod_imovel)")
    else:
        sel += [f"NULL::DOUBLE AS {c}" for c in TEMAS]
    if has("areas"):
        sel.append("ar.areas_restritas"); joins.append(f"LEFT JOIN {src('areas')} ar USING (cod_imovel)")
    else:
        sel.append("NULL::STRUCT(camada VARCHAR, nome VARCHAR, situacao VARCHAR, efeito VARCHAR, ha DOUBLE, pct DOUBLE)[] "
                   "AS areas_restritas")
    # Keep the snapshot's row order (Hilbert, from ingerir.py): it is what makes point queries prune.
    con.execute(f"""
        CREATE TABLE imoveis AS
          SELECT {", ".join(sel)}
          FROM read_parquet('{data}/snap/{uf}.parquet', file_row_number = true) s {" ".join(joins)}
          ORDER BY s.file_row_number""")
    # Overlapping pairs (from qualidade.py), for the inspectors' conflict list.
    con.execute("CREATE TABLE conflitos (cod_a VARCHAR, cod_b VARCHAR, sobreposicao_ha DOUBLE, pct_a DOUBLE, "
                "pct_b DOUBLE, tipo VARCHAR)")
    if has("conflitos"):
        con.execute(f"INSERT INTO conflitos SELECT cod_a, cod_b, sobreposicao_ha, pct_a, pct_b, tipo FROM {src('conflitos')}")
    # Embargo, deforestation and protected-area polygons, indexed, for checking a financed plot.
    camadas = {
        "embargos_geo": ("embargos", "orgao, termo, data, ST_GeomFromWKB(geometry) AS geom",
                         "orgao VARCHAR, termo VARCHAR, data DATE, geom GEOMETRY"),
        "prodes_geo": ("prodes", "ano, ST_GeomFromWKB(geometry) AS geom", "ano INTEGER, geom GEOMETRY"),
        "areas_geo": ("areas_poligonos", "camada, nome, situacao, efeito, ST_GeomFromWKB(geometry) AS geom",
                      "camada VARCHAR, nome VARCHAR, situacao VARCHAR, efeito VARCHAR, geom GEOMETRY"),
    }
    for tabela, (d, cols, schema) in camadas.items():
        con.execute(f"CREATE TABLE {tabela} ({schema})")
        if has(d):
            con.execute(f"INSERT INTO {tabela} SELECT {cols} FROM {src(d)} WHERE geometry IS NOT NULL")
        con.execute(f"CREATE INDEX {tabela}_geom ON {tabela} USING RTREE (geom)")
    con.execute("CREATE INDEX imoveis_geom ON imoveis USING RTREE (geom)")
    con.execute("CREATE INDEX imoveis_cod ON imoveis (cod_imovel)")
    print(con.execute("SELECT count(*) FROM imoveis").fetchall())
    con.close()
    os.replace(tmp, out / f"{uf}.duckdb")  # atomic: the API attaches the new file on its next request


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
