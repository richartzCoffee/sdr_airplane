# Contratos do plano 2

Complementa `docs/contracts.md`, que continua valendo no que não for mudado aqui. O que está em `docs/plan-2.md` é o objetivo; em caso de conflito, vale este arquivo.

## Regras

- Cada agente altera **somente os seus arquivos** (tabela abaixo). Precisa de algo em outro arquivo? Não altere: relate na entrega.
- `tests/` pertence somente ao agente de testes. Não altere, desative ou contorne testes. Se um teste parecer errado, relate.
- Só a integração faz commits. Ninguém usa `git push`, `sudo` ou o receptor real.
- O radar do usuário pode estar aberto na porta 8080: não o encerre e não use a pasta `data/` do repositório principal. Teste com `--simulate`, outra porta e pasta temporária.
- Python 3.12+, só biblioteca padrão e `aiohttp` 3.11+. O Raspberry Pi usa Python 3.13, que avalia as anotações de tipo na hora: não use nomes definidos depois nem escondidos (um método `list` esconde o tipo `list`). JavaScript em módulos ES, sem build e sem CDN. Textos da interface em português do Brasil, simples.
- Tempo em UTC, em segundos. SQLite fora do laço assíncrono (`asyncio.to_thread`).
- Código simples e curto, no estilo do que existe. Comentário só quando o motivo não é evidente.

## Arquivos

| Pacote | Arquivos |
|---|---|
| PT-10 Acesso | `accounts.py`, `api_accounts.py`, `web/session.js`, `web/session.css` |
| PT-11 Gravação | `recording.py`, `recording_service.py`, `retention.py`, `clock.py`, `api_recordings.py`, `api_settings.py` |
| PT-12 Histórico | `passages.py`, `api_passages.py` |
| PT-12 Exportação | `export.py` |
| PT-18 Identificação | `classify.py`, `identity.py`, `api_identity.py`, `enrich/db.py`, `enrich/service.py`, `web/format.js`, `web/map.js`, `web/list.js`, `web/detail.js` |
| PT-13 Pesquisa e mapas | `web/history.js`, `web/history.css`, `web/player.js`, e arquivos novos `web/history-*.js` |
| PT-14 Painel Admin | `web/admin.js`, `web/admin.css` |
| PT-15 Painel do receptor | `receiver.py`, `health.py`, `api_health.py`, `web/health.js`, `web/health.css` |
| PT-16 Instalador | `packaging/` |
| PT-19 Alertas | `alerts.py`, `api_alerts.py`, `web/alerts.js`, `web/alerts.css` |
| Integração | `models.py`, `config.py`, `settings.py`, `radar.py`, `web_base.py`, `api_live.py`, `server.py`, `__main__.py`, `web/index.html`, `web/app.js`, `web/features.js`, `web/style.css`, `docs/` |

Cada `api_*.py` tem `setup(app)`, que registra as rotas e, se preciso, acrescenta a `app.cleanup_ctx`. A integração inclui o módulo em `server.MODULES`. `cleanup_ctx` acrescentado em `setup` roda depois de `app[RADAR]` existir.

## Rotas

- Toda rota declara o nível com `@access(Level.X)`, de `web_base.py`, como decorador mais externo. Sem declaração, exige `ADMIN`.
- `POST`, `PUT`, `PATCH` e `DELETE` usam também `@own_page_only` (cabeçalho `X-Radar: 1`).
- Erro: `{"error": "texto para o usuário"}` com o código HTTP, por `error()`. Corpo JSON inválido ou campo desconhecido: 400.
- `this_computer_only` deixa de existir: vale o nível da pessoa.

## PT-10: acesso

`Level`: `VIEWER` 1, `RESEARCH` 2, `ADMIN` 3. Na API, os nomes são `"visualizacao"`, `"pesquisa"` e `"admin"`.

```python
class Accounts:                                      # SQLite em data_dir / "users.sqlite", arquivo com permissão 0600
    def __init__(self, path: Path, *, clock=time.time)
    needs_setup: bool                                # nenhum admin foi criado
    def setup_code(self) -> str | None               # código de instalação; None depois do primeiro admin
    def create_admin(self, name: str, password: str, code: str | None) -> User     # code=None: pedido do próprio computador
    def login(self, name: str, password: str, address: str) -> tuple[User, str]    # str: código da sessão
    def session(self, token: str) -> User | None
    def logout(self, token: str) -> None
    def close(self) -> None
    # e as operações de pessoas usadas pelas rotas abaixo
@dataclass(frozen=True)
class User: id: int; name: str; level: Level; must_change: bool; active: bool
ACCOUNTS: web.AppKey      # em api_accounts.py
```

| Rota | Nível | Resposta |
|---|---|---|
| `GET /api/session` | público | `{"setup": bool, "code_required": bool, "user": {"id","name","level","must_change"} ou null}` |
| `POST /api/setup` `{name, password, code?}` | público | 201 e já entra; 403 código errado ou ausente; 409 já existe admin |
| `POST /api/login` `{name, password}` | público | 200 `{"user"}`; 401 com o mesmo texto para nome ou senha errados; 429 com `Retry-After` |
| `POST /api/logout` | público | 204 |
| `POST /api/password` `{current, new}` | `VIEWER` | 204; encerra as outras sessões da pessoa |
| `GET /api/users` | `ADMIN` | `{"users": [{"id","name","level","active","must_change","created_at","last_login_at"}]}` |
| `POST /api/users` `{name, level, password}` | `ADMIN` | 201 `{"id"}`; `must_change` verdadeiro; 409 nome repetido |
| `PATCH /api/users/{id}` `{level?, active?, password?}` | `ADMIN` | 204; encerra as sessões dela. Senha nova liga `must_change` |
| `DELETE /api/users/{id}` | `ADMIN` | 204 |
| `GET /api/audit?limit=` | `ADMIN` | `{"entries": [{"ts","user","action","detail"}]}`, mais recente primeiro |

- **Middleware** `authenticate`, em `api_accounts.py`, depois de `local_network_only`: lê `handler.level` da rota encontrada (`request.match_info.handler`), 401 sem sessão, 403 sem nível, 404 de rota inexistente só para quem entrou. `/static/` é público. Guarda `request["user"]`.
- Enquanto não houver admin, só funcionam `/`, `/static/`, `/api/session` e `/api/setup`; as demais dão 401.
- Com `must_change`, só funcionam sessão, senha e saída; as demais dão 403 com `{"error", "must_change": true}`.
- `code_required` é falso só quando `from_this_computer(request)` e não há cabeçalhos `Forwarded`/`X-Forwarded-For`. O código tem ao menos 40 bits, é fácil de digitar (sem 0/O, 1/I), fica no arquivo da base e tem limite de tentativas.
- Senha: 10 a 200 caracteres; `hashlib.scrypt` com sal próprio e parâmetros guardados junto, ajustados para caber em um Raspberry Pi 3. O cálculo roda em thread, no máximo 2 ao mesmo tempo. Nome inexistente gasta o mesmo tempo.
- Nome: 2 a 40 caracteres, letras, números, `.`, `-`, `_`; comparação sem diferenciar maiúsculas.
- Limite: após 5 erros por nome ou 20 por endereço em 15 min, 429 crescente. O limite por nome não pode impedir para sempre o admin de entrar.
- Sessão: 256 bits, resumo SHA-256 na base, 30 dias sem uso, cookie `HttpOnly; SameSite=Strict; Path=/`, `Secure` se a conexão for HTTPS. Não regrava a base a cada pedido.
- Nunca fica sem admin ativo: 409. Uma pessoa não pode se rebaixar ou excluir.
- SSE: o middleware guarda em `request["session_valid"]` uma função rápida, sem parâmetros, que `web_base.still_allowed(request)` consulta a cada envio; a sessão encerrada derruba o fluxo em até 5 s.
- Registro de ações: entrar, falhas em série, criar, mudar ou excluir pessoa, e o que outros módulos registrarem por `audit(request, action, detail)`, de `api_accounts.py`. Nunca registra senha, código ou sessão. Guarda 1 ano.
- `python -m sdr_airplane` ganha `codigo` e `senha NOME` pela integração; `accounts.py` fornece `reset_password(name, password)`.
- **Página** (`session.js`): `signIn()` só termina com a pessoa dentro e devolve `{id, name, level}` com `level` numérico. Telas: primeiro acesso (com campo de código, se exigido), entrar, trocar senha provisória. Acrescenta em `#actions` um botão com o nome, para trocar a senha e sair. Exporta `sessionEnded()`, chamada quando um pedido devolver 401: volta à tela de entrada.

## PT-11: gravação, prazo e proteção

`Settings` (`settings.py`, pronto): `record_always`, `retention_days`, `min_free_gb`, `antenna_lat`, `antenna_lon`.

- `RecordingService` grava sempre que `record_always` valer, com uma gravação por dia (troca à meia-noite local), e reage à mudança da opção sem reiniciar. Com `record_always`, parar manualmente dá 409. Atributos públicos: `store`, `index`, `timeline`, `retention`, `active`, `problem: str | None` (texto para o painel do receptor).
- A cada segundo com gravação ativa, chama `index.add(now, planes, recording_id)` com aeronaves já identificadas (`identify`). Uma falha do índice não interrompe a gravação.
- `Timeline(store)`: como `Replay`, mas sobre todas as gravações e trajetos guardados, por instante absoluto. `span() -> tuple[float, float] | None`; `frame(at)`; `trail(hex, at, seconds=1800)`; `points(hex, start, end) -> list[TrackPoint]`.
- `TrackPoint` (`recording.py`): `ts, lat, lon, alt_ft, speed_kt, track, on_ground, gap` (`gap=True`: houve mais de 60 s sem sinal antes deste ponto).
- Tabela `kept (passage INTEGER, first REAL, last REAL, data BLOB)`: trajeto protegido, no mesmo formato dos blocos, com uma só aeronave.
- `Retention(store, settings, clock_ok)`: `preview(days) -> {"passages", "days", "bytes", "before"}`; `run(now) -> dict`. Apaga blocos com `last < now - dias`. Antes, na mesma transação, copia para `kept` o trajeto das passagens com `protection = 'track'`. Não apaga blocos que cruzem uma passagem com `protection = 'airspace'`. Apaga as passagens vencidas sem proteção. Uma queda em qualquer ponto não perde dado protegido. Roda ao iniciar e uma vez por dia, em lotes curtos que não travam a gravação.
- Passagem que deixa de ser protegida volta a seguir o prazo.
- `clock.py`: `clock_ok(marker=...) -> bool`. Verdadeiro se o `systemd-timesyncd`, `chrony` ou `timedatectl` indicar hora sincronizada, ou se o admin confirmou a hora nesta inicialização. Com falso, não grava em modo contínuo nem apaga; `problem` explica.
- Espaço livre abaixo de `min_free_gb`: encerra a gravação e informa em `problem`; volta sozinha com folga de 10%. Nunca apaga para liberar espaço.
- Banco antigo: acrescenta as tabelas sem perder gravações e indexa as existentes em segundo plano, uma vez. Antes, copia o arquivo para `recordings.sqlite.antes-v2`.

| Rota | Nível | Resposta |
|---|---|---|
| `GET /api/recordings` | `RESEARCH` | como antes |
| `POST /api/recordings`, `POST /api/recordings/stop`, `DELETE /api/recordings/{id}` | `ADMIN` | como antes, mais 409 com `{"error", "protected": n}` ao excluir gravação com passagens protegidas |
| `GET /api/replay/...` | `RESEARCH` | como antes |
| `GET /api/timeline` | `RESEARCH` | `{"start", "end"}`, ou nulos |
| `GET /api/timeline/events?at=&speed=` | `RESEARCH` | igual a `/api/replay/{id}/events`, com `"id": null` |
| `GET /api/timeline/aircraft/{hex}?at=` | `RESEARCH` | igual a `/api/replay/{id}/aircraft/{hex}` |
| `GET /api/settings` | `ADMIN` | as cinco opções |
| `PATCH /api/settings` | `ADMIN` | 200 com as opções. Prazo menor que o atual (ou o primeiro prazo) sem `"confirm": true`: 409 com `{"error", "preview"}` |
| `GET /api/retention/preview?days=` | `ADMIN` | a prévia |
| `GET /api/storage` | `ADMIN` | `{"bytes", "free", "start", "end", "passages", "protected", "now", "clock_ok", "problem", "last_cleanup"}`; `now` é a hora do radar |
| `POST /api/clock/confirm` | `ADMIN` | 204 |

## PT-12: histórico, `passages.py`

Tabela `passages`, no mesmo arquivo das gravações (usa `RecordingStore.connection()`, que a integração já fornece como contexto com a trava): `id, hex, flight, registration, type, kind, agency, start, end, min_alt, max_alt, min_lat, max_lat, min_lon, max_lon, recording, protection` (nulo, `'track'` ou `'airspace'`), `protected_by, protected_at, simulated`.

```python
class PassageIndex:
    def __init__(self, store: RecordingStore)
    def add(self, now: float, planes: list[Aircraft], recording_id: int, *, simulated=False) -> None
    def flush(self) -> None                 # grava o que está em memória; também a cada 30 s
    def search(self, query: PassageQuery) -> tuple[list[dict], str | None]      # resultados e cursor
    def get(self, passage_id: int) -> dict | None
    def protect(self, passage_id: int, scope: str | None, user: str) -> bool
```

- Nova passagem após 30 min sem sinal ou quando o indicativo muda de um valor para outro. Indicativo que surge depois completa a passagem aberta. Reiniciar o programa antes de 30 min continua a mesma passagem.
- `q` procura por início de matrícula, indicativo ou código ICAO, sem diferenciar maiúsculas nem hífen. Sempre por parâmetro SQL; `%` e `_` são texto comum.
- Até 1 s com 1 milhão de passagens. Ordem: mais recente primeiro, com cursor estável.

| Rota | Nível | Resposta |
|---|---|---|
| `GET /api/passages?q=&from=&to=&type=&kind=&agency=&min_alt=&max_alt=&bbox=S,O,N,L&protected=1&limit=&cursor=` | `RESEARCH` | `{"passages": [...], "next"}`; `limit` de 1 a 200, padrão 50 |
| `GET /api/passages/{id}` | `RESEARCH` | `{"passage", "points": [TrackPoint], "info", "route"}`; a rota é estimada |
| `PUT /api/passages/{id}/protection` `{"scope": "track" ou "airspace"}` | `RESEARCH` | 204 |
| `DELETE /api/passages/{id}/protection` | `RESEARCH` | 204; 403 se a marca é de outra pessoa e quem pede não é admin |
| `GET /api/passages/export?ids=1,2&format=csv` | `RESEARCH` | arquivo para baixar, 1 a 10 passagens; `csv`, `geojson` ou `kml` |

## PT-12: exportação, `export.py`

Funções puras, sem rede nem banco: `export(format: str, tracks: list[Track]) -> tuple[bytes, str, str]` (conteúdo, tipo MIME, extensão); `ValueError` se o formato não existe.

```python
@dataclass
class Track: passage: dict; points: list[TrackPoint]; info: AircraftInfo | None; route: RouteInfo | None
```

- CSV: UTF-8 com BOM, separador `;`, ponto decimal, uma linha por ponto, horário ISO 8601 em UTC. Texto que comece por `=`, `+`, `-`, `@`, tabulação ou retorno recebe apóstrofo.
- GeoJSON (RFC 7946): longitude antes da latitude; um trecho por intervalo sem `gap`; altitude em metros; cruza a longitude 180 sem riscar o mapa.
- KML 2.2 com `gx:Track` por trecho, `altitudeMode` absoluto, ou no solo; texto escapado.
- Todos trazem origem dos dados, precisão de até 60 m e a rota marcada como **estimada pelo indicativo, não é plano de voo**. Sem posição da antena.

## PT-18: identificação

- `AircraftInfo` e `Aircraft` já têm `kind`, `agency` e, só no primeiro, `kind_source` e `agency_name`.
- Helicóptero, nesta ordem: correção do admin; ANAC, `CD_CLS` iniciado por `H`; modelo ICAO em lista de helicópteros; categoria `A7`.
- Segurança pública: `OPERADORES` da ANAC com polícia (militar, civil, federal, rodoviária, científica), bombeiros ou secretaria de segurança/defesa social. **Só importa o nome se for de órgão público; nunca de pessoa física nem de empresa**, e nunca `PROPRIETARIOS`. Atenção a falsos positivos, como sobrenomes e associações. Isto substitui a proibição de ler `OPERADORES` em `contracts.md`.
- Matrícula ausente na base: se o indicativo, sem hífen, for uma marca brasileira existente na ANAC (`PP`, `PR`, `PS`, `PT`, `PU` mais três letras), usa essa matrícula e os dados dela. Vale só quando o `hex` é brasileiro (`e40000` a `e7ffff`).
- `identity.py`: correções do admin em `data_dir / "identity.sqlite"`. `PUT /api/identity/{hex}` `{registration?, kind?, agency?}` e `DELETE`, nível `ADMIN`; `GET /api/identity`, `ADMIN`.
- `EnrichmentService.lookup_local(hex, flight=None)`: roda a cada segundo por aeronave, então precisa ser rápido. Uma base já importada sem as colunas novas é reimportada sozinha.
- Página: helicóptero com ícone próprio (rotor), no mapa e na lista; selo discreto de polícia, bombeiros ou segurança; na ficha, tipo, órgão e fonte da classificação; filtros "Helicópteros" e "Segurança pública" na lista. O ícone continua a girar com a proa e a usar a cor da altitude.

# Rodada 2

A rodada 1 está integrada: leia o código dela. Os módulos `alerts.py`, `api_alerts.py`, `health.py` e `api_health.py` existem vazios e já estão em `server.MODULES`. Para trabalho contínuo, use `app.cleanup_ctx` em `setup(app)`: o `Radar` já iniciou nesse momento (`app[RADAR]`). A pessoa do pedido é `request["user"]` (`User`), e `api_accounts.audit(request, ação, detalhe)` registra ações do admin.

**Página.** Cada módulo exporta `mount(app)` com o contexto descrito no início de `web/features.js` (`user`, `api`, `addAction`, `addDetailAction`, `notice`, `select`, `goTo`, `aircraft`, `on`, `map`) e cria os seus elementos em `#panels`. Regras:

- Nunca `innerHTML` com dados: use `el()` e `textContent`. Texto vindo do rádio, de bases ou de pessoas é hostil.
- Use as variáveis de cor e as classes de `style.css` (`.action`, `.note`, `dialog.recordings` como modelo). Classes novas com prefixo próprio (`history-`, `admin-`, `health-`, `alerts-`).
- Teclado, foco visível, `aria-*`, 390 px de largura sem rolagem lateral, alvos de 44 px no celular, `prefers-reduced-motion`. Informação nunca só pela cor. Escape em uma janela não fecha também a ficha (`stopPropagation`).
- Todo carregamento tem estado de espera, vazio e erro. Exclusão pede confirmação.

## PT-13: pesquisa e mapas

- Botão **Pesquisar** no topo, nível pesquisa. Filtros: texto, período (hora local), modelo, tipo (helicóptero), segurança pública, altitude, área visível no mapa e só protegidos. Rotas de PT-12, com "Mostrar mais" pelo cursor.
- Resultado: matrícula ou indicativo, modelo, início, duração, altitudes, proteção. O prazo só é conhecido pelo admin (`GET /api/settings`): mostre a data de exclusão só para ele.
- Ações: **Voltar a este momento** (`app.goTo(ts, hex)`), **Ver trajeto**, marcar para **comparar** (até 10), **Não excluir** (trajeto ou todo o espaço aéreo daquele período; desfazer), **Exportar** CSV, GeoJSON, KML e PNG.
- Na ficha: **Passagens anteriores** abre a pesquisa com o código ICAO.
- Trajeto: mapa Leaflet próprio, cor pela altitude (as mesmas faixas), falha de recepção (`gap`) tracejada e com legenda, início e fim marcados, gráfico de altitude e velocidade no tempo em SVG ou canvas, com o ponto sob o cursor ou teclado marcado no mapa. Comparação: uma cor e um traço por passagem, com legenda, no tempo desde o início de cada uma.
- PNG: feito no navegador com as imagens de `/tiles` da área mostrada (nunca outras), trajeto, dados do voo, horário UTC, "rota estimada" se houver rota e "© OpenStreetMap contributors".
- `player.js`: `goTo(ts)` reproduz a linha do tempo inteira (`/api/timeline/...`, `id` nulo) a partir de `ts`. A seleção da aeronave é da integração. Trocar de instante durante uma reprodução funciona. **Gravações** continua a funcionar; excluir só aparece para o admin, e o 409 de passagens protegidas mostra a quantidade.
- Com a gravação contínua ligada, `POST /api/recordings/stop` devolve 409 com o motivo: mostre-o.

## PT-14: painel Admin

Botão **Admin** no topo, nível admin. Só usa rotas que já existem. Seções:

- **Gravação:** gravar sempre ou manual; guardar para sempre ou excluir após N dias; espaço livre mínimo. Prazo menor devolve 409 com `preview`: mostre passagens, dias e tamanho e peça confirmação explícita antes de repetir com `"confirm": true`. Diga que a limpeza roda uma vez por dia e que a exclusão não pode ser desfeita.
- **Espaço:** tamanho usado, livre, período guardado, passagens, protegidas, última limpeza e o problema, se houver. Se `clock_ok` for falso, mostre a hora do radar (`now`) e a deste aparelho, e um botão para confirmar (`POST /api/clock/confirm` com `{"now": hora deste aparelho}`).
- **Pessoas:** listar, criar com senha provisória gerada no navegador (`crypto.getRandomValues`) ou digitada, trocar nível, ativar, desativar, nova senha provisória, excluir. A própria conta não pode ser rebaixada nem excluída.
- **Antena:** latitude e longitude opcionais, para os alertas por distância, com "Usar o centro do mapa" e "Apagar". Diga que a posição fica só no computador do radar.
- **Identificação:** correções existentes, com desfazer. Na ficha, **Corrigir identificação** (matrícula, helicóptero, órgão).
- **Registro:** últimas ações (`GET /api/audit`).

## PT-15: painel do receptor

| Rota | Nível | Resposta |
|---|---|---|
| `GET /api/health` | `VIEWER` | `{"level": "ok"\|"warning"\|"error", "summary"}`; para o admin, também `"items"` e `"failures"` |
| `POST /api/receiver/restart` | `ADMIN` | 202; 409 na simulação; no máximo um a cada 10 s (429) |
| `GET /api/health/report` | `ADMIN` | texto para baixar, sem senhas, nomes de pessoas, endereços, posição da antena nem posições de aeronaves |

- `items`: `{"id", "title", "level", "text", "cause", "action"}`, com `id` em `usb`, `decoder`, `signal`, `computer`, `clock`, `recording`, `internet`. Tabela da seção 3.4 do plano. `level` pode ser `"unknown"`, quando não há como medir. A internet nunca passa de `warning`.
- `failures`: últimos 7 dias, `{"id", "title", "text", "start", "end" (nulo: em curso), "count"}`, em `data_dir / "health.sqlite"`. A mesma falha repetida em 10 min é uma só, com contagem. Falha em curso quando o programa cai termina no último instante conhecido.
- Coleta a cada 10 s, fora do laço assíncrono quando lê arquivos ou chama programas. Fontes: `ReceiverSupervisor` (acrescente contadores de reinício, reconexão e as últimas linhas de erro), `stats.json` do `readsb`, `/sys/class/thermal`, `vcgencmd get_throttled` ou `/sys/devices/platform/soc/*/get_throttled` no Raspberry Pi, `shutil.disk_usage`, `radar.recording.problem`, `radar.recording.clock.ok()`, `radar.enrich.status()`, `radar.tiles.status()`. Fonte ausente é `unknown`, nunca erro.
- "Sem sinal" traz as duas hipóteses: antena solta ou nenhum avião por perto.
- `ReceiverSupervisor.restart()`: encerra o `readsb` atual e recomeça sem esperar a pausa de erro. Não mexe em processo que o programa não iniciou.
- Página: botão no topo com texto (**Receptor: tudo certo**, **atenção**, **falha**), atualizado a cada 15 s e quando `status` mudar. Para o admin, abre o painel com itens, falhas, **Reiniciar o receptor** (com confirmação) e **Baixar relatório**. Para os demais, só o resumo.

## PT-16: instalador

- `packaging/build.sh` gera `dist/sdr-airplane_VERSÃO_all.deb` com `dpkg-deb`, sem rede e sem root, a partir dos arquivos versionados (`git ls-files`), nunca de `data/`, `tests/`, `docs/` ou `config.toml`. Versão em `pyproject.toml`. Mesma entrada, mesmo arquivo (`SOURCE_DATE_EPOCH`).
- Programa em `/usr/lib/sdr-airplane/{src,web}` (o código procura `web` dois níveis acima do módulo). `/usr/bin/sdr-airplane`: sem argumentos mostra situação e endereço; `codigo` e `senha NOME` rodam `python3 -m sdr_airplane --config /etc/sdr-airplane/config.toml ...` como o usuário do serviço.
- `config.toml` em `/etc/sdr-airplane` é `conffile`, com `[paths] data = "/var/lib/sdr-airplane"` e `runtime = "/run/sdr-airplane"` (já aceitos por `config.py`).
- Dependências: `python3 (>= 3.12)`, `python3-aiohttp (>= 3.11)`, `readsb`, `rtl-sdr`, `adduser`; `python3-aiohttp` do Debian 13 é 3.11.16.
- Usuário `sdr-airplane` sem shell e sem senha, no grupo `plugdev`. Serviço `sdr-airplane.service`: `Restart=always`, `--no-browser`, `RuntimeDirectory`, `StateDirectory` com modo 0700, e proteções do `systemd` que não impeçam USB, rede nem a leitura de temperatura.
- **`readsb.service`:** usa o mesmo receptor. Se ele já existia antes desta instalação e estava ativo ou habilitado, não o pare: instale sem iniciar o nosso serviço e diga os comandos para trocar. Se veio como dependência agora, desabilite-o. Guarde essa decisão no `preinst`, pois a dependência pode ser configurada antes do `postinst`.
- `postinst` mostra o endereço e o código de instalação. Atualizar reinicia o serviço e mantém dados e configuração. `remove` mantém os dados. Só `purge` apaga `/var/lib/sdr-airplane`, `/etc/sdr-airplane` e o usuário.
- Funciona sem `systemd` ativo (contêiner): instala sem falhar.
- `packaging/test.sh`: roda em um contêiner Debian 13 limpo e confere instalar, abrir a página com `--simulate`, atualizar, remover, reinstalar com os dados e `purge`.

## PT-19: alertas

| Rota | Nível | Resposta |
|---|---|---|
| `GET /api/alerts` | `RESEARCH` | `{"rules": [{"id", "kind", "match", "max_km", "enabled", "paused"}], "antenna": bool}`, só as da pessoa; `paused`: nulo, `"level"` ou `"antenna"`; `max_km` nulo para quem não é admin |
| `POST /api/alerts` `{kind, match?, max_km?}` | `RESEARCH` | 201 `{"id"}`; até 50 por pessoa (409) |
| `PATCH /api/alerts/{id}` `{match?, max_km?, enabled?}` | `RESEARCH` | 204; 404 se for de outra pessoa |
| `DELETE /api/alerts/{id}` | `RESEARCH` | 204 |
| `GET /api/alerts/events?after=&limit=` | `RESEARCH` | `{"events": [...], "unread"}`, do mais novo para o mais antigo |
| `POST /api/alerts/read` `{"until": id}` | `RESEARCH` | 204 |

- `kind`: `aircraft` (com `match`: matrícula, indicativo ou código ICAO inteiros, sem diferenciar maiúsculas nem hífen), `helicopter` ou `agency`.
- `max_km` só pode ser usado por admin e exige a posição da antena. Motivo: avisos por distância revelariam a posição da antena a quem não pode vê-la. Se a pessoa perde o nível admin, as regras com distância param. A distância também só aparece para o admin.
- Aviso: `{"id", "rule", "ts", "hex", "flight", "registration", "type", "kind", "agency", "alt_ft", "speed_kt", "track", "distance_km"}`. Um por regra e passagem: só repete após 30 min sem sinal, também depois de reiniciar. Com distância, avisa quando a aeronave entra no raio. Se a identificação chega depois, avisa nesse momento.
- Avalia ao vivo, a cada segundo, com `radar.state.snapshot()` e `radar.identify()`, com a página aberta ou não. Dados simulados só avisam na simulação. Guarda em `data_dir / "alerts.sqlite"` por 90 dias, até 1000 por pessoa. Pessoa excluída ou desativada não gera avisos.
- Página: botão **Alertas** com a quantidade não lida; regras; histórico com **Ver no mapa** (se está no ar) ou **Voltar a este momento**; na ficha, **Avisar sobre esta aeronave**. Cartão ao chegar aviso, sem roubar o foco, com vários agrupados. Som (Web Audio) e voz (`speechSynthesis` em `pt-BR`) desligados por padrão, ligados com um clique e guardados no aparelho; a voz nunca usa serviço externo quando houver voz local. Ao abrir a página, avisos antigos não tocam som. Consulta a cada 3 s.
- "Por perto" só com distância conhecida; sem ela, "captado pelo receptor".
