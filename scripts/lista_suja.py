"""The federal register of employers caught keeping workers in conditions analogous to slavery
(Cadastro de Empregadores, Portaria Interministerial MTE/MDHC/MIR nº 18/2024), as SHA-256 hashes.

Rural credit is barred to anyone on it (Manual de Crédito Rural 2-9, item 4, as rewritten by
Resolução CMN 5.268/2025). The register names people by CPF or CNPJ, and a bank's portfolio is
keyed by the same numbers. To check one against the other without the portfolio leaving the bank,
the site serves only the hash of each listed document's digits; the page hashes the bank's numbers
in the browser and compares. The register itself is public; hashing keeps us from re-displaying it.

Usage: lista_suja.py <data_dir>  ->  <data_dir>/lista_suja.json
"""
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

URL = ("https://www.gov.br/trabalho-e-emprego/pt-br/assuntos/inspecao-do-trabalho/areas-de-atuacao/"
       "cadastro_de_empregadores.pdf")
DOC = re.compile(r"\b(\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}|\d{3}\.\d{3}\.\d{3}-\d{2})\b")  # CNPJ | CPF, as printed
DATA = re.compile(r"[Cc]adastro atualizado em (\d{2})/(\d{2})/(\d{4})")


def main(data):
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp, "lista.pdf")
        subprocess.run(["curl", "-sL", "-m", "300", "-A", "car-aberto/0.2", "-o", str(pdf), URL], check=True)
        texto = subprocess.run(["pdftotext", "-layout", str(pdf), "-"], capture_output=True, check=True).stdout.decode()
    docs = {re.sub(r"\D", "", d) for d in DOC.findall(texto)}
    m = DATA.search(texto)
    if not docs or not m:
        raise SystemExit("lista_suja: layout not recognised; keeping the previous file")
    out = {"fonte": URL, "norma": "Portaria Interministerial MTE/MDHC/MIR nº 18/2024; MCR 2-9, item 4",
           "atualizado_em": f"{m[3]}-{m[2]}-{m[1]}", "documentos": len(docs),
           "cpf": sum(len(d) == 11 for d in docs), "cnpj": sum(len(d) == 14 for d in docs),
           "hash": "sha256 dos dígitos do CPF (11) ou CNPJ (14), sem pontuação",
           "sha256": sorted(hashlib.sha256(d.encode()).hexdigest() for d in docs)}
    dest = Path(data, "lista_suja.json")
    Path(f"{dest}.tmp").write_text(json.dumps(out))
    Path(f"{dest}.tmp").rename(dest)
    print(f"lista_suja: {out['documentos']} documents ({out['cpf']} CPF, {out['cnpj']} CNPJ), updated {out['atualizado_em']}")


if __name__ == "__main__":
    main(sys.argv[1])
