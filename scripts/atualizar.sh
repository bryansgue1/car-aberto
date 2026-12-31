#!/bin/sh
# Daily refresh, one state at a time: download, snapshot, diff, quality, profiles, history.
# Env: UFS (space-separated, default all 27), DATA (default /data), INTERVALO (seconds, default 86400; 0 = one pass).
set -u
UFS="${UFS:-ac al am ap ba ce df es go ma mg ms mt pa pb pe pi pr rj rn ro rr rs sc se sp to}"
DATA="${DATA:-/data}"
for d in snap prev mudancas qualidade conflitos perfis historico historico_versoes municipios consulta raw; do mkdir -p "$DATA/$d"; done
while true; do
  HOJE=$(date +%F)
  # Slave-labour employers register (MTE), published every few months: weekly or when missing.
  if [ ! -f "$DATA/lista_suja.json" ] || [ "$(date +%u)" = 1 ]; then
    python scripts/lista_suja.py "$DATA" || echo "lista_suja failed"
  fi
  for uf in $UFS; do
    raw="$DATA/raw/$HOJE/$uf"
    python scripts/baixar_wfs.py "sicar_imoveis_$uf" "$raw" || { echo "$uf: download failed"; rm -rf "$raw"; continue; }
    # Keep what the download cost (bytes, requests, errors, minutes): the baseline the API reports.
    mkdir -p "$DATA/sicar_download" && cp "$raw/sicar_imoveis_$uf.resumo.json" "$DATA/sicar_download/$uf.json" 2>/dev/null
    python scripts/ingerir.py "$raw" "sicar_imoveis_$uf" "$DATA/snap/$uf.parquet.tmp" ||
      { echo "$uf: ingest failed"; rm -rf "$raw"; continue; }
    if [ -f "$DATA/snap/$uf.parquet" ]; then
      cp "$DATA/snap/$uf.parquet" "$DATA/prev/$uf.parquet"
      python scripts/mudancas.py "$DATA/prev/$uf.parquet" "$DATA/snap/$uf.parquet.tmp" "$DATA/mudancas" "$HOJE"
    fi
    python scripts/qualidade.py "$DATA/snap/$uf.parquet.tmp" "$DATA/qualidade/$uf.parquet.tmp" \
                                "$DATA/conflitos/$uf.parquet.tmp" &&
      python scripts/perfis.py "$DATA/snap/$uf.parquet.tmp" "$DATA/qualidade/$uf.parquet.tmp" \
                               "$DATA/perfis/$uf.parquet.tmp"
    # History changes slowly: refresh it weekly (Mondays) or when missing. No geometry needed.
    if [ ! -f "$DATA/historico/$uf.parquet" ] || [ "$(date +%u)" = 1 ]; then
      hraw="$DATA/raw/$HOJE/hist_$uf"
      python scripts/baixar_wfs.py "sicar_imoveis_historico_$uf" "$hraw" \
          cod_imovel,status_imovel,dat_criacao,area,m_fiscal,flg_ativo &&
        python scripts/historico.py "$hraw" "sicar_imoveis_historico_$uf" "$DATA/historico/$uf.parquet.tmp" \
                                    "$DATA/historico_versoes/$uf.parquet.tmp" &&
        mv "$DATA/historico/$uf.parquet.tmp" "$DATA/historico/$uf.parquet" &&
        mv "$DATA/historico_versoes/$uf.parquet.tmp" "$DATA/historico_versoes/$uf.parquet"
    fi
    # Municipal boundaries (IBGE) change rarely: fetch once.
    [ -f "$DATA/municipios/$uf.parquet" ] ||
      { python scripts/malhas.py "$uf" "$DATA/municipios/$uf.parquet.tmp" &&
        mv "$DATA/municipios/$uf.parquet.tmp" "$DATA/municipios/$uf.parquet"; } || echo "$uf: IBGE mesh failed"
    # Atomic swaps: the API never reads half-written files.
    for d in snap qualidade conflitos perfis; do
      [ -f "$DATA/$d/$uf.parquet.tmp" ] && mv "$DATA/$d/$uf.parquet.tmp" "$DATA/$d/$uf.parquet"
    done
    # Embargoes (IBAMA, ICMBio) and PRODES: weekly (Mondays) or when missing, against today's snapshot.
    if [ ! -f "$DATA/socioambiental/$uf.parquet" ] || [ "$(date +%u)" = 1 ]; then
      rm -rf "$DATA/raw_socio/$uf"
      python scripts/socioambiental.py "$uf" "$DATA/snap/$uf.parquet" "$DATA" || echo "$uf: socioambiental failed"
      rm -rf "$DATA/raw_socio/$uf"
    fi
    # DETER alerts (Amazon, Cerrado) change daily: refresh every run.
    rm -rf "$DATA/raw_deter/$uf"
    python scripts/deter.py "$uf" "$DATA/snap/$uf.parquet" "$DATA" || echo "$uf: deter failed"
    rm -rf "$DATA/raw_deter/$uf"
    # MapBiomas Alerta publishes weekly (Tuesdays): every day is cheap and catches it the same day.
    rm -rf "$DATA/raw_mapbiomas/$uf"
    python scripts/mapbiomas.py "$uf" "$DATA/snap/$uf.parquet" "$DATA" || echo "$uf: mapbiomas failed"
    rm -rf "$DATA/raw_mapbiomas/$uf"
    # Indigenous lands, conservation units, quilombos, Tipo B public forests: weekly or when missing.
    if [ ! -f "$DATA/areas/$uf.parquet" ] || [ "$(date +%u)" = 1 ]; then
      rm -rf "$DATA/raw_areas/$uf"
      python scripts/areas.py "$uf" "$DATA/snap/$uf.parquet" "$DATA" || echo "$uf: areas failed"
      rm -rf "$DATA/raw_areas/$uf"
    fi
    # Themes declared in Sicar (Legal Reserve, APP, native vegetation): weekly or when missing.
    if [ ! -f "$DATA/temas/$uf.parquet" ] || [ "$(date +%u)" = 1 ]; then
      rm -rf "$DATA/raw_temas/$uf"
      python scripts/temas.py "$uf" "$DATA/snap/$uf.parquet" "$DATA" || echo "$uf: temas failed"
      rm -rf "$DATA/raw_temas/$uf"
    fi
    # The API reads only this pre-joined file; rebuild it after any layer changed.
    python scripts/consolidar.py "$uf" "$DATA" || echo "$uf: consolidar failed"
    rm -rf "$DATA/raw/$HOJE"
  done
  # Portfolios registered at POST /alertas get what changed, by webhook, once the databases are rebuilt.
  CAR_DATA="$DATA" python -m api.alertas || echo "alertas failed"
  [ "${INTERVALO:-86400}" = 0 ] && break  # INTERVALO=0: one pass, then exit
  sleep "${INTERVALO:-86400}"
done
