"""Download one SICAR WFS layer politely: one connection, paged, with backoff.

Logs every request (bytes, seconds, errors) so the cost of the current
access path can be reported as a baseline.
"""
import json, os, subprocess, sys, time
from pathlib import Path

WFS = "https://geoserver.car.gov.br/geoserver/sicar/wfs"
PAGE = 5000


def fetch(layer, start, props=None):
    url = (f"{WFS}?service=WFS&version=2.0.0&request=GetFeature&typeNames=sicar:{layer}"
           f"&count={PAGE}&startIndex={start}&sortBy=cod_imovel&outputFormat=application/json")
    if props:  # attribute subset, e.g. skip geometry for history layers
        url += "&propertyName=" + props
    # curl, not urllib: the server only negotiates TLS ciphers OpenSSL-in-Python rejects.
    # Sicar answers only Brazilian addresses: SICAR_PROXY (http://user:pass@host:port) routes the
    # request through a proxy in Brazil; TLS stays end to end (CONNECT tunnel).
    proxy = ["-x", os.environ["SICAR_PROXY"]] if os.environ.get("SICAR_PROXY") else []
    t0 = time.time()
    r = subprocess.run(["curl", "-s", "-m", "300", "-A", "car-aberto/0.2", *proxy, url],
                       capture_output=True)
    if r.returncode:
        raise RuntimeError(f"curl exit {r.returncode}")
    return r.stdout, time.time() - t0


def resumo(out, layer):
    """What getting the whole layer from Sicar cost this time: bytes, requests, server errors,
    wall-clock minutes. Written next to the pages as <layer>.resumo.json."""
    ev = [json.loads(l) for l in open(out / f"{layer}.log.jsonl")]
    ok = [e for e in ev if "bytes" in e]
    ts = [e["t"] for e in ev if "t" in e]
    r = {"camada": layer, "registros": sum(e["n"] for e in ok), "bytes": sum(e["bytes"] for e in ok),
         "requisicoes": len(ev), "erros": len(ev) - len(ok),
         "minutos": round((max(ts) - min(ts) + ok[0]["s"]) / 60, 1) if len(ts) == len(ev) else None,
         "data": time.strftime("%Y-%m-%d")}
    (out / f"{layer}.resumo.json").write_text(json.dumps(r))


def main(layer, outdir, props=None):
    out = Path(outdir); out.mkdir(parents=True, exist_ok=True)
    log = open(out / f"{layer}.log.jsonl", "a")
    start = sum(1 for _ in out.glob(f"{layer}_*.json")) * PAGE  # resume
    while True:
        for attempt in range(8):
            try:
                body, dt = fetch(layer, start, props)
                if body.lstrip().startswith(b"<"):
                    txt = body.decode(errors="replace")
                    i = txt.find("<ows:ExceptionText>")  # keep the server's reason, not the XML header
                    raise RuntimeError(txt[i + 19:i + 220] if i >= 0 else txt[:200])
                feats = json.loads(body)["features"]
                break
            except (RuntimeError, json.JSONDecodeError) as e:
                wait = min(300, 15 * 2 ** attempt)
                log.write(json.dumps({"start": start, "error": str(e)[:200], "wait": wait, "t": time.time()}) + "\n"); log.flush()
                time.sleep(wait)
        else:
            sys.exit(f"gave up at {start}")
        (out / f"{layer}_{start // PAGE:04d}.json").write_bytes(body)
        log.write(json.dumps({"start": start, "n": len(feats), "bytes": len(body), "s": round(dt, 2), "t": time.time()}) + "\n"); log.flush()
        print(start, len(feats), len(body), round(dt, 1), flush=True)
        if len(feats) < PAGE:
            resumo(out, layer)
            return
        start += PAGE
        time.sleep(3)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None)
