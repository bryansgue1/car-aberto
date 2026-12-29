# CAR Aberto

Consultas pontuais aos dados públicos do Cadastro Ambiental Rural (CAR), sem baixar a base do
estado e sem sobrecarregar o Sicar. Em produção em **https://caraberto.org**. Protótipo para o
InovaCAR (Ciclo 1), Desafio 3: *Ampliando o acesso aos dados do CAR*.

| Hoje, pelo WFS do Sicar (Paraíba) | No CAR Aberto |
|---|---|
| 227 MB, 45 requisições, 27 falhas do servidor, 22 min | 470 bytes, ~30 ms |
| cada usuário repete o download | uma cópia por dia atende todos |

## O que faz

- **Consulta pontual** por ponto, código ou município (`GET /ponto`, `/imovel/{cod}`, `/busca`).
- **Filtros antes do download** (`GET /imoveis`): município, situação, tipo, área, data, mudança
  recente (ex.: analisados no último mês), problema (embargo, desmatamento, sobreposição, terra
  indígena, quilombo, UC, floresta pública), perfil; em JSON, GeoJSON, CSV, Excel, Shapefile,
  GeoPackage ou GeoParquet. Camada **OGC API - Features** (`/ogc`) para o QGIS.
- **Classificação**: parecer em cinco níveis pelo Manual de Crédito Rural, seção 2-9
  (Atualização 756/2026), com o motivo e o item do Manual (`api/parecer.py`); agrupamento
  automático por padrão com k-means (`scripts/perfis.py`); alertas de qualidade
  (`scripts/qualidade.py`).
- **Cruzamentos** por interseção geodésica exata: embargos IBAMA e ICMBio, PRODES e DETER (INPE),
  FUNAI, INCRA, CNUC (MMA) e Cadastro Nacional de Florestas Públicas (SFB).
- **Bancos**: carteira inteira numa chamada (`POST /lote`, até 10 mil), verificação da gleba do
  Sicor (`POST /gleba`), monitoramento desde uma data (`POST /monitor`), relatório PDF com
  comprovante verificável (`/comprovante`).
- **Órgãos ambientais**: fila de análise priorizada (`GET /fila`) com impedimentos, casos simples
  para análise em lote e pares sobrepostos.
- **Gestão do Sicar**: painel e linha do tempo do ciclo de vida do registro (`/painel`,
  `/linha-do-tempo`), movimentos diários entre cópias (`/mudancas`).
- **IA**: assistente em português no site (`api/chat.py`) e servidor **MCP** aberto
  (`mcp_server/`), para qualquer assistente consultar o CAR com os dados do dia.
- **Hub de conhecimento**: dicionário de dados em linguagem simples, ajuda e legislação, casos de
  uso, documentação OpenAPI (`/docs`).

Sem dados pessoais: nenhum CPF ou nome é coletado ou exposto, e as consultas não são registradas.

## Como funciona

1. `scripts/baixar_wfs.py`: baixa cada estado do WFS público do Sicar uma vez por dia, com uma
   única conexão, paginação e espera exponencial.
2. `scripts/ingerir.py`: snapshot do estado em GeoParquet ordenado pela curva de Hilbert.
3. `scripts/socioambiental.py`, `areas.py`, `deter.py`, `qualidade.py`, `perfis.py`,
   `historico.py`, `mudancas.py`: cruzamentos, qualidade, perfis, histórico e diferenças entre
   cópias.
4. `scripts/consolidar.py`: um DuckDB por estado com índice espacial R-tree.
5. `api/`: FastAPI + DuckDB, que lê só essas cópias. O Sicar nunca é consultado pelos usuários.

`scripts/atualizar.sh` encadeia tudo; em produção roda todo dia no contêiner `atualizador`.

## Rodar

```bash
uv sync
uv run uvicorn api.main:app --port 8791   # http://localhost:8791
```

Produção: `docker compose up -d` (API, servidor MCP e atualizador diário). `UFS` escolhe os
estados; `DUCKDB_MEMORY_LIMIT` limita a memória.

## Licença

Apache-2.0. Dados: Sicar / Serviço Florestal Brasileiro e demais fontes públicas citadas.
Projeto independente; não é um serviço oficial do governo.
