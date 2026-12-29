"""Municipal boundaries of one state from the IBGE API -> parquet (for the overview map).

Usage: malhas.py <uf> <out.parquet>
"""
import json
import os
import subprocess
import sys
import tempfile

import duckdb
import pyarrow as pa

UF_CODES = {"ro": 11, "ac": 12, "am": 13, "rr": 14, "pa": 15, "ap": 16, "to": 17, "ma": 21, "pi": 22,
            "ce": 23, "rn": 24, "pb": 25, "pe": 26, "al": 27, "se": 28, "ba": 29, "mg": 31, "es": 32,
            "rj": 33, "sp": 35, "pr": 41, "sc": 42, "rs": 43, "ms": 50, "mt": 51, "go": 52, "df": 53}
IBGE = "https://servicodados.ibge.gov.br/api"


def get(url):
    r = subprocess.run(["curl", "-sf", "-m", "120", url], capture_output=True, check=True)
    return r.stdout


def main(uf, out):
    code = UF_CODES[uf.lower()]
    mesh = get(f"{IBGE}/v3/malhas/estados/{code}?intrarregiao=municipio"
               "&formato=application/vnd.geo%2Bjson&qualidade=intermediaria")
    names = {str(m["id"]): m["nome"] for m in json.loads(get(f"{IBGE}/v1/localidades/estados/{code}/municipios"))}
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "mesh.json")
        open(path, "wb").write(mesh)
        con = duckdb.connect()
        con.execute("LOAD spatial;")
        con.register("nomes", pa.table({"cod": list(names), "nome": list(names.values())}))
        con.execute(f"""
            COPY (
              SELECT (f->>'$.properties.codarea')::INTEGER AS cod_municipio_ibge, n.nome,
                     '{uf.upper()}' AS uf, ST_GeomFromGeoJSON(f->'$.geometry') AS geom
              FROM (SELECT unnest(features) AS f FROM read_json('{path}', columns = {{'features': 'JSON[]'}}))
              LEFT JOIN nomes n ON n.cod = f->>'$.properties.codarea'
            ) TO '{out}' (FORMAT parquet)
        """)
        print(con.execute(f"SELECT count(*), count(nome) FROM read_parquet('{out}')").fetchall())


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
