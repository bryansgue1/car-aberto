"""Cluster CAR records into profiles by pattern (k-means on standardized features).

Usage: perfis.py <snapshot.parquet> <qualidade.parquet> <out.parquet> [k]
Each profile gets a plain-language label derived from its centroid, so analysts see
"small, old, partially overlapping" instead of "cluster 3".
"""
import sys

import duckdb
import numpy as np
from sklearn.cluster import KMeans
from sklearn.preprocessing import StandardScaler

FEATURES = ["log_area", "modulos_fiscais", "sobreposicao_pct", "anos_desde_versao",
            "anos_sem_atualizar", "contido", "identico", "analisado"]


def label(c, med):
    """Describe a centroid (in original units) relative to the state's medians."""
    parts = ["pequeno" if c["modulos_fiscais"] <= 1 else "médio" if c["modulos_fiscais"] <= 4 else "grande"]
    if c["identico"] > 0.5:
        parts.append("provável cadastro duplicado")
    elif c["contido"] > 0.5:
        parts.append("dentro de outro imóvel")
    elif c["sobreposicao_pct"] > 10:
        parts.append("com sobreposição parcial")
    if c["analisado"] > 0.5:
        parts.append("já analisado")
    if c["anos_sem_atualizar"] > 5:
        parts.append(f"sem atualização há {c['anos_sem_atualizar']:.0f} anos")
    parts.append("antigo" if c["anos_desde_versao"] > med["anos_desde_versao"] + 2 else
                 "recente" if c["anos_desde_versao"] < med["anos_desde_versao"] - 2 else "idade típica")
    return ", ".join(parts)


def main(snap, qual, out, k=6):
    con = duckdb.connect()
    df = con.execute(f"""
        SELECT s.cod_imovel, ln(1 + s.area_ha) AS log_area, s.modulos_fiscais, q.sobreposicao_pct,
               date_diff('day', s.dat_criacao, current_date) / 365.25 AS anos_desde_versao,
               coalesce(q.anos_sem_atualizar, date_diff('day', s.dat_criacao, current_date) / 365.25)
                   AS anos_sem_atualizar,
               q.contido_em_outro::INT AS contido, q.quase_identico::INT AS identico,
               (s.condicao LIKE 'Analisado%')::INT AS analisado
        FROM read_parquet('{snap}') s JOIN read_parquet('{qual}') q USING (cod_imovel)
        WHERE s.status_imovel = 'AT'
    """).df()
    X = df[FEATURES].to_numpy(float)
    km = KMeans(n_clusters=int(k), n_init=10, random_state=0).fit(StandardScaler().fit_transform(X))
    df["perfil_id"] = km.labels_
    med = df[FEATURES].median()
    # Medians for continuous features (robust to a few extreme overlaps), means for 0/1 shares.
    g = df.groupby("perfil_id")[FEATURES]
    cent = g.median()
    shares = ["contido", "identico", "analisado"]
    cent[shares] = g.mean()[shares]
    names = {i: label(cent.loc[i], med) for i in cent.index}
    df["perfil"] = df["perfil_id"].map(names)
    con.register("df", df[["cod_imovel", "perfil_id", "perfil"]])
    con.execute(f"COPY df TO '{out}' (FORMAT parquet, COMPRESSION zstd)")
    summary = df.groupby(["perfil_id", "perfil"]).size().sort_values(ascending=False)
    print(summary.to_string())
    print(cent.round(2).assign(log_area=lambda d: np.expm1(d.log_area).round(1)).rename(
        columns={"log_area": "area_ha"}).to_string())


if __name__ == "__main__":
    main(*sys.argv[1:4], *(sys.argv[4:5] or [6]))
