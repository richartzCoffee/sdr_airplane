# Contratos entre os pacotes

Tipos em `src/sdr_airplane/models.py` e `config.py`. Estes três arquivos são congelados.
Só há dependência externa de `aiohttp`. Tempo sempre em UTC, em segundos.

## Regras de propriedade

- Cada agente altera somente os arquivos do seu pacote.
- `tests/` pertence somente ao agente de testes. Nenhum outro agente altera, desativa ou contorna testes.
- Se um teste parecer errado, relate com a cláusula do contrato. Não adapte o teste.
- Só a integração faz commits.

## PT-01: `detector.py`, `receiver.py`

```python
@dataclass(frozen=True)
class Dongle:
    sysfs_path: Path; vid: str; pid: str; manufacturer: str; product: str; serial: str; busnum: int; devnum: int

def scan(sysfs_root: Path = Path("/sys/bus/usb/devices")) -> list[Dongle]
    # vid 0bda, pid 2838 ou 2832. Atributo ausente -> "". Dispositivo que some durante a leitura é ignorado.
def choose(dongles: list[Dongle]) -> Dongle | None
    # Preferência a product == "Blog V4"; depois a menor (busnum, devnum).
def resolve_index(chosen: Dongle, dongles: list[Dongle], usb_strings: list[tuple[str, str, str]]) -> int
    # usb_strings: (manufacturer, product, serial) na ordem da librtlsdr. Um só receptor -> 0.
    # Iguais entre si: usa a ordem relativa por (busnum, devnum). Sem par -> LookupError.
def librtlsdr_strings() -> list[tuple[str, str, str]]   # via ctypes; [] se a biblioteca faltar

class ReceiverSupervisor:
    def __init__(self, config: Config, *, scan_fn=scan, strings_fn=librtlsdr_strings,
                 poll_interval=2.0, backoff_initial=1.0, backoff_max=30.0, no_signal_after=60.0)
    json_path: Path            # config.runtime_dir / "aircraft.json"
    status: ReceiverStatus
    detail: str | None         # texto curto em português para o usuário
    dongle: Dongle | None
    async def run(self) -> None    # laço até stop() ou cancelamento
    async def stop(self) -> None   # SIGINT, espera 5 s, depois SIGKILL; só o próprio processo; idempotente
```

- Comando: `readsb --device-type rtlsdr --device <índice> --gain=<config.gain> --quiet --write-json <runtime_dir> --write-json-every 1`. Sem rede.
- Executável ausente -> `ERROR`, com instrução de instalação em `detail`; tenta de novo depois.
- Saída do `readsb` com "busy"/"usb_claim_interface" -> `BUSY`. Outra saída -> `ERROR`. Reinício com espera dobrada até o máximo; volta ao início após 60 s estável.
- `RECEIVING` quando `messages` do JSON aumenta. `NO_SIGNAL` após `no_signal_after` sem aumento.
- Receptor retirado -> encerra o processo e volta a `SEARCHING`. Apaga um `aircraft.json` antigo antes de iniciar.

## PT-02: `state.py`, `simulator.py`

```python
class AircraftState:
    def __init__(self, json_path: Path, *, stale_after=15.0, drop_after=60.0, trail_max=500)
    def update(self, raw: dict, received_at: float | None = None) -> None   # objeto no formato aircraft.json
    def snapshot(self, now: float | None = None) -> list[Aircraft]          # ordenado por hex
    def get(self, hex: str) -> Aircraft | None
    def trail(self, hex: str) -> list[TrailPoint]
    last_message_at: float | None
    async def run(self, interval=1.0) -> None   # relê json_path; tolera arquivo ausente ou parcial

class Simulator:
    def __init__(self, out_dir: Path, *, count=8, seed=1, center=(-23.5, -46.6))
    def step(self, now: float) -> dict           # formato aircraft.json do readsb
    async def run(self, interval=1.0) -> None    # grava out_dir/aircraft.json de forma atômica
```

- Mapeamento: `alt_baro`->`alt_ft` (`"ground"` -> `on_ground=True`, `alt_ft=None`; sem `alt_baro`, usa `alt_geom`), `gs`->`speed_kt`, `baro_rate` ou `geom_rate`->`vrate_fpm`, `seen`->`seen_s`, `seen_pos`->`seen_pos_s`.
- `hex` com prefixo `~` (não ICAO) é mantido. Entrada sem `hex` ou com tipo inválido é ignorada sem derrubar as demais.
- O tempo de referência é o `now` do JSON. `snapshot(now)` soma a idade decorrida a `seen_s` e `seen_pos_s`, calcula `stale` e omite `seen_s` maior que `drop_after`. `update` descarta da memória as aeronaves vencidas e seus rastros.
- Rastro: só acrescenta ponto se a posição mudou.
- O simulador inclui uma aeronave sem posição e uma no solo.

## PT-03: `enrich/db.py`, `enrich/adsbdb.py`, `enrich/service.py`

```python
class AircraftDB:                      # SQLite
    def __init__(self, path: Path)
    def import_tar1090(self, gz_path: Path) -> int
    def import_rab(self, csv_path: Path) -> int
    def lookup(self, hex: str) -> AircraftInfo | None      # aceita maiúsculas/minúsculas
    def close(self) -> None

class AdsbdbClient:
    def __init__(self, session, cache_path: Path, *, base_url="https://api.adsbdb.com/v0",
                 enabled=True, min_interval=1.0, clock=time.time)
    async def aircraft(self, hex: str) -> AircraftInfo | None
    async def route(self, callsign: str) -> RouteInfo | None

class EnrichmentService:
    def __init__(self, config: Config, session, *, tar1090_url=..., rab_url=..., adsbdb_url=...)
    async def start(self) -> None      # não bloqueia; atualiza bases com mais de 7 dias em segundo plano
    async def stop(self) -> None
    def lookup_local(self, hex: str) -> AircraftInfo | None
    async def details(self, hex: str, flight: str | None) -> tuple[AircraftInfo | None, RouteInfo | None]
    def status(self) -> dict           # {"ready": bool, "updated_at": float|None, "error": str|None}
```

- tar1090-db: `https://github.com/wiedehopf/tar1090-db/raw/refs/heads/csv/aircraft.csv.gz`. Linhas `HEX;matrícula;tipo;flags;modelo;ano;operador;`. Sem cabeçalho. A coluna `operador` não é importada, pois contém nomes de pessoas físicas. `AircraftDB.lookup` retorna sempre `operator=None`; o operador vem só da adsbdb, quando houver código de companhia (`registered_owner_operator_flag_code`).
- ANAC: `https://sistemas.anac.gov.br/dadosabertos/Aeronaves/RAB/dados_aeronaves.csv`. UTF-8 com BOM; linha 1 = data; linha 2 = cabeçalho; `;`. Usar `MARCAS`, `DS_MODELO`, `NM_FABRICANTE`, `NR_ANO_FABRICACAO`, `NR_ASSENTOS`, `DT_VALIDADE_CVA` (DDMMAAAA). Nunca importar `PROPRIETARIOS` nem `OPERADORES`.
- Ligação: matrícula sem hífen = `MARCAS`. Dados da ANAC completam ou substituem modelo, fabricante, ano e assentos quando não vazios.
- Importação em transação; arquivo inválido ou vazio -> exceção `ValueError` e a base anterior continua. Importação roda em thread, sem travar o laço assíncrono.
- API: `/aircraft/{HEX}` e `/callsign/{CS}`. 404 = não encontrado. Cache persistente: aeronave 30 dias, rota 24 h, não encontrado 24 h. Falha de rede não entra no cache e retorna None. 429 -> nenhuma consulta por 300 s. Intervalo mínimo entre consultas. Pedidos simultâneos iguais viram um só. `enabled=False` -> nenhuma consulta. `hex` com `~` não é consultado.
- `photo_url` só aceita `https://`.

## PT-04: `tiles.py`

```python
class TileInvalid(ValueError)
class TileUnavailable(Exception)
@dataclass
class TileResult: data: bytes; source: str     # "disk" | "network" | "revalidated" | "stale"

class TileCache:
    def __init__(self, directory: Path, session, *, upstream: str, contact: str = "", enabled: bool = True,
                 max_bytes=2_000_000_000, default_ttl=604800, clock=time.time)
    enabled: bool                              # valor recebido no construtor
    async def get(self, z: int, x: int, y: int) -> TileResult
    def status(self) -> dict                   # {"enabled": bool, "bytes": int, "tiles": int}
```

- `z` de 0 a 19; `x`, `y` de 0 a 2^z-1; fora disso `TileInvalid`.
- `enabled=False`: imagens já salvas são entregues, mesmo vencidas; nenhum pedido externo; sem imagem -> `TileUnavailable`.
- `User-Agent: sdr-airplane/0.1.0`; com `contact` não vazio, `sdr-airplane/0.1.0 (<contact>)`. Sem `Referer`, sem cabeçalhos `no-cache`.
- Validade por `Cache-Control: max-age`, depois `Expires`, depois `default_ttl`. Vencida -> `If-None-Match` / `If-Modified-Since`. 304 -> `revalidated`. Falha -> `stale`, se houver arquivo; senão `TileUnavailable`.
- Só salva resposta 200 com conteúdo PNG. Gravação atômica. Pedidos simultâneos iguais -> um download. No máximo 2 downloads ao mesmo tempo.
- Acima de `max_bytes`, remove as usadas há mais tempo. Nenhuma função de download antecipado.

## PT-05: `web/index.html`, `web/app.js`, `web/style.css`

`app.js` pode ser dividido em módulos ES em `web/*.js`, importados por caminho relativo.

Consome somente a API abaixo. Leaflet em `/static/vendor/leaflet/`. Arquivos de `web/` em `/static/`. Sem CDN.

## PT-06: `server.py` e API HTTP

| Rota | Resposta |
|---|---|
| `GET /` | `web/index.html` |
| `GET /static/...` | arquivos de `web/` |
| `GET /api/events` | SSE. `event: aircraft` com `{"now", "aircraft": [Aircraft]}` e `event: status` com o objeto de status; ambos ao conectar e a cada 1 s |
| `GET /api/status` | `{"receiver": {"status", "detail", "device"}, "last_message_at", "simulated", "enrich": {...}, "tiles": {...}}` |
| `GET /api/aircraft/{hex}` | `{"aircraft": Aircraft, "info": AircraftInfo ou null, "route": RouteInfo ou null, "trail": [TrailPoint]}`; 404 se desconhecida |
| `GET /tiles/{z}/{x}/{y}.png` | PNG com `X-Tile-Source`; 400 inválida; 503 indisponível |

Ao iniciar, o servidor apaga o `aircraft.json` de uma execução anterior.

`create_app(config: Config, *, simulate: bool = False) -> aiohttp.web.Application`

## PT-08: gravação e reprodução, `recording.py`

```python
class RecordingStore:                          # SQLite em data_dir / "recordings.sqlite"
    def __init__(self, path: Path)             # encerra gravações interrompidas por queda do programa
    def list(self) -> list[dict]               # mais recente primeiro
        # {"id", "started_at", "ended_at" (None se ativa), "aircraft": int, "bytes": int, "simulated": bool}
    def delete(self, recording_id: int) -> bool   # False se não existe; ValueError se ativa. Devolve o espaço ao disco
    def close(self) -> None

class Recorder:                                # síncrono; pode ser chamado de outra thread
    def __init__(self, store, *, chunk_seconds=600.0, flush_seconds=60.0)
    active: dict | None                        # {"id", "started_at", "bytes"}
    def start(self, now: float, *, simulated: bool = False) -> int   # RuntimeError se já ativa
    def add(self, now: float, aircraft: list[Aircraft]) -> None      # sem gravação ativa: não faz nada
    def stop(self, now: float) -> None         # idempotente; gravação sem nenhum dado é descartada

class Replay:
    def __init__(self, store, recording_id: int)          # KeyError se não existe
    start: float; end: float
    def frame(self, at: float) -> list[Aircraft]          # ordenado por hex
    def trail(self, hex: str, at: float, seconds: float = 1800.0) -> list[TrailPoint]   # só até `at`
```

- Economia: guarda somente os pontos necessários para refazer o voo por interpolação linear. Os blocos usam inteiros, diferenças e LZMA.
- Erro máximo após a reprodução, para dados recebidos: posição 60 m; altitude 75 pés; velocidade 5 nós; proa 4 graus; razão de subida 320 pés/min. `flight`, `squawk`, `category` e `on_ground` são exatos.
- Não são gravados: `rssi` (None), `messages` (0), matrícula e tipo (vêm das bases na reprodução).
- Instante do dado: `now - seen_s` para o voo e `now - seen_pos_s` para a posição. Dado repetido não é gravado de novo.
- Silêncio de até 60 s é interpolado. Acima disso, vale o último dado, com `seen_s` e `seen_pos_s` crescentes, `stale` após 15 s, e a aeronave sai após 60 s sem dado. Antes do primeiro dado, ela não aparece.
- Em uma queda do programa, perde-se no máximo cerca de `flush_seconds` de dados.
- Meta de espaço: menos de 5 KB por hora de voo de uma aeronave em rota estável, medido em `bytes`.

### API

`POST` e `DELETE` exigem o cabeçalho `X-Radar: 1` (senão 403): impede que outro site acione a gravação. Iniciar e parar também exigem que o pedido venha do próprio computador do radar (senão 403), por loopback ou pelo endereço dele na rede. Excluir é permitido a toda a rede local e ao Tailscale.

Acesso: `Config.host` é `"0.0.0.0"` por padrão. Nesse caso, todas as rotas respondem 403 a endereços que não sejam privados, loopback ou do Tailscale, 100.64.0.0/10 (`server.is_local`), o que exclui a internet. Com outro `host`, esse filtro não se aplica.

Cabeçalho `Host`: todas as rotas respondem 403 se ele não for um IP, um nome sem ponto (`localhost`, nome do computador), um nome `.local` ou `.ts.net`, ou o próprio `Config.host` (`server.is_own_name`). Impede DNS rebinding.

| Rota | Resposta |
|---|---|
| `GET /api/recordings` | `{"recordings": [...]}` |
| `POST /api/recordings` | inicia: 201 `{"id"}`; 409 se já ativa |
| `POST /api/recordings/stop` | encerra: 200 `{"stopped": bool}` |
| `DELETE /api/recordings/{id}` | 204; 404 se não existe; 409 se ativa |
| `GET /api/replay/{id}/events?at=&speed=` | SSE com `status`, `aircraft` (`now` é o instante gravado) e `replay` `{"id", "at", "start", "end", "speed", "ended"}`. `speed` de 0 (pausa) a 120, padrão 1; `at` padrão no início, limitado ao intervalo. Encerra após `ended: true`. 400 parâmetro inválido; 404 inexistente |
| `GET /api/replay/{id}/aircraft/{hex}?at=` | mesmo formato de `/api/aircraft/{hex}`; 404 se ausente naquele instante |

`/api/status` ganha `"recording"`: `null` ou `{"id", "started_at", "bytes"}`. `Config.record_auto: bool = False` (`[recording] auto` no TOML) inicia a gravação com o programa. Ao encerrar o programa, a gravação ativa é finalizada.
