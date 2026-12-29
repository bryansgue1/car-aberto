"""Data-quality flags for every CAR record of one state snapshot.

Usage: qualidade.py <snapshot.parquet> <out.parquet> [<pairs.parquet>]

The optional third file keeps each overlapping pair (the conflicts an inspector notifies together):
cod_a, cod_b, sobreposicao_ha, pct_a, pct_b and tipo (duplicado, contido or parcial).

Flags (all computed from the public layer alone):
  geometria_invalida   geometry is not valid (self-intersections, etc.)
  area_divergente      declared area differs > 5 % from the polygon's geodesic area
  sobreposicao_pct     % of the record's area overlapped by other active IRUs (sum, capped at 100;
                       slivers under 1 % of either record are border digitising noise and ignored)
  quase_identico       another active IRU covers the same land (IoU > 0.9): likely registered twice
  contido_em_outro     > 90 % of this record lies inside a larger active IRU (e.g. a sold or
                       inherited part registered while the original stays registered whole)
  contem_outros        number of smaller active IRUs lying > 90 % inside this one
  tamanho_atipico      area per fiscal module far from its municipality's median (> 3x or < 1/3)
  anos_sem_atualizar   years since the last update
Score 0-100: 100 minus penalties; the weights are stated below, not learned.
Areas are geodesic on the WGS84 ellipsoid (ST_Area_Spheroid, lon/lat order), not planar degrees.
"""
import os
import sys

import duckdb

PENALTY = {"geometria_invalida": 30, "area_divergente": 15, "quase_identico": 25,
           "contido_em_outro": 20, "contem_outros": 10, "sobreposicao_parcial": 10,
           "tamanho_atipico": 10, "desatualizado": 10}


def main(snap, out, pares=None):
    con = duckdb.connect()
    # Cap memory so a big state does not starve other services on the host; DuckDB spills to disk.
    con.execute(f"SET memory_limit = '{os.environ.get('DUCKDB_MEMORY_LIMIT', '75%')}'")
    con.execute("LOAD spatial; SET preserve_insertion_order = false; SET geometry_always_xy = true;")
    con.execute(f"""
        CREATE TABLE i AS
        SELECT cod_imovel, municipio, tipo_imovel, status_imovel, area_ha, modulos_fiscais, data_atualizacao,
               xmin, ymin, xmax, ymax,
               CASE WHEN ST_IsValid(geom) THEN geom ELSE ST_MakeValid(geom) END AS g,
               NOT ST_IsValid(geom) AS geometria_invalida
        FROM read_parquet('{snap}')
    """)
    # Geodesic area on WGS84; geometry_always_xy makes the (lon, lat) axis order explicit.
    con.execute("ALTER TABLE i ADD COLUMN area_calc_ha DOUBLE;"
                "UPDATE i SET area_calc_ha = ST_Area_Spheroid(g) / 1e4;")
    # Pairwise overlap between active rural properties (IRU). Settlements (AST) and traditional
    # territories (PCT) legitimately contain IRUs, so they are not counted as conflicts.
    con.execute("""
        CREATE TABLE par AS
        SELECT a.cod_imovel AS ca, b.cod_imovel AS cb, a.area_calc_ha AS aa, b.area_calc_ha AS ab,
               ST_Area_Spheroid(ST_Intersection(a.g, b.g)) / 1e4 AS inter
        FROM i a JOIN i b
          ON a.cod_imovel < b.cod_imovel
         AND a.xmin <= b.xmax AND b.xmin <= a.xmax AND a.ymin <= b.ymax AND b.ymin <= a.ymax
         AND ST_Intersects(a.g, b.g)
        WHERE a.status_imovel = 'AT' AND b.status_imovel = 'AT'
          AND a.tipo_imovel = 'IRU' AND b.tipo_imovel = 'IRU'
    """)
    # Both directions of each pair, dropping border slivers (< 1 % of the smaller record).
    con.execute("""
        CREATE TABLE ov AS
        WITH d AS (
            SELECT ca AS cod_imovel, cb AS outro, aa AS a_self, ab AS a_other, inter FROM par
            UNION ALL
            SELECT cb, ca, ab, aa, inter FROM par
        )
        SELECT cod_imovel,
               sum(inter) AS ov_ha,
               bool_or(inter / (a_self + a_other - inter) > 0.9) AS quase_identico,
               bool_or(inter / a_self > 0.9 AND a_other > a_self
                       AND inter / (a_self + a_other - inter) <= 0.9) AS contido_em_outro,
               count(*) FILTER (WHERE inter / a_other > 0.9 AND a_self > a_other
                                AND inter / (a_self + a_other - inter) <= 0.9) AS contem_outros
        FROM d
        WHERE inter >= 0.01 * least(a_self, a_other)
        GROUP BY 1
    """)
    if pares:
        con.execute(f"""
            COPY (SELECT ca AS cod_a, cb AS cod_b, round(inter, 2) AS sobreposicao_ha,
                         round(100 * inter / aa, 1) AS pct_a, round(100 * inter / ab, 1) AS pct_b,
                         CASE WHEN inter / (aa + ab - inter) > 0.9 THEN 'duplicado'
                              WHEN inter / least(aa, ab) > 0.9 THEN 'contido' ELSE 'parcial' END AS tipo
                  FROM par WHERE inter >= 0.01 * least(aa, ab))
            TO '{pares}' (FORMAT parquet, COMPRESSION zstd)""")
    con.execute("""
        CREATE TABLE ref AS
        SELECT municipio, median(area_ha / nullif(modulos_fiscais, 0)) AS ha_por_mf
        FROM i WHERE modulos_fiscais > 0 GROUP BY 1
    """)
    con.execute(f"""
        COPY (
          WITH f AS (
            SELECT i.cod_imovel, i.geometria_invalida,
                   round(i.area_calc_ha, 4) AS area_calculada_ha,
                   abs(i.area_ha - i.area_calc_ha) > 0.05 * greatest(i.area_calc_ha, 1e-9) AS area_divergente,
                   round(least(100, 100 * coalesce(ov.ov_ha, 0) / nullif(i.area_calc_ha, 0)), 1) AS sobreposicao_pct,
                   coalesce(ov.quase_identico, false) AS quase_identico,
                   coalesce(ov.contido_em_outro, false) AS contido_em_outro,
                   coalesce(ov.contem_outros, 0) AS contem_outros,
                   (i.area_ha / nullif(i.modulos_fiscais, 0)) NOT BETWEEN ref.ha_por_mf / 3 AND ref.ha_por_mf * 3
                       AS tamanho_atipico,
                   round(date_diff('day', i.data_atualizacao, current_date) / 365.25, 1) AS anos_sem_atualizar
            FROM i LEFT JOIN ov USING (cod_imovel) LEFT JOIN ref USING (municipio)
          )
          SELECT *,
                 greatest(0, 100
                   - {PENALTY['geometria_invalida']} * geometria_invalida::INT
                   - {PENALTY['area_divergente']} * area_divergente::INT
                   - {PENALTY['quase_identico']} * quase_identico::INT
                   - {PENALTY['contido_em_outro']} * contido_em_outro::INT
                   - {PENALTY['contem_outros']} * (contem_outros > 0)::INT
                   - CASE WHEN NOT quase_identico AND NOT contido_em_outro AND sobreposicao_pct >= 10
                          THEN {PENALTY['sobreposicao_parcial']} ELSE 0 END
                   - {PENALTY['tamanho_atipico']} * coalesce(tamanho_atipico, false)::INT
                   - CASE WHEN anos_sem_atualizar > 5 THEN {PENALTY['desatualizado']} ELSE 0 END
                 ) AS nota_qualidade
          FROM f
        ) TO '{out}' (FORMAT parquet, COMPRESSION zstd)
    """)
    cur = con.execute(f"""
        SELECT count(*) AS imoveis, sum(geometria_invalida::INT) AS invalidas,
               sum(area_divergente::INT) AS area_div, sum(quase_identico::INT) AS quase_identicos,
               sum(contido_em_outro::INT) AS contidos, count(*) FILTER (WHERE contem_outros > 0) AS contem,
               count(*) FILTER (WHERE sobreposicao_pct >= 10 AND NOT quase_identico AND NOT contido_em_outro)
                   AS parcial, sum(tamanho_atipico::INT) AS atipicos, round(avg(nota_qualidade), 1) AS nota_media
        FROM read_parquet('{out}')
    """)
    print(dict(zip([d[0] for d in cur.description], cur.fetchall()[0])))


if __name__ == "__main__":
    main(*sys.argv[1:4])
