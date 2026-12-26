import { ago, displayName, el, emergency, isNum, setText, text } from "./format.js";
import { DetailView } from "./detail.js";
import { mountFeatures } from "./features.js";
import { ListView } from "./list.js";
import { MapView } from "./map.js";
import { Player, formatInstant } from "./player.js";
import { checkSession, sessionEnded, signIn } from "./session.js";

const REFRESH_MS = 15000; // renovação da ficha
const RETRY_MS = 5000; // ficha após falha
const FETCH_TIMEOUT_MS = 20000;
const SILENCE_MS = 8000; // conexão aberta sem eventos
const RECONNECT_MS = 3000;

const RECEIVER = {
  procurando: { label: "Procurando o receptor", tone: "wait", help: "Conecte o RTL-SDR a uma porta USB. O sistema o encontra sozinho." },
  iniciando: { label: "Iniciando o receptor", tone: "wait" },
  recebendo: { label: "Recebendo", tone: "ok" },
  sem_sinal: { label: "Sem sinal", tone: "warn", help: "Nenhuma mensagem recebida. Aproxime a antena da janela, na vertical." },
  ocupado: { label: "Receptor ocupado", tone: "error", help: "Outro programa está usando o receptor. Feche-o para liberar a recepção." },
  erro: { label: "Erro no receptor", tone: "error", help: "Consulte as mensagens no terminal." },
};

const $ = (id) => document.getElementById(id);
const layout = $("layout");

const live = {
  connection: "connecting", // connecting | online | offline
  everConnected: false,
  status: null,
  aircraft: new Map(),
  hasData: false,
  serverNow: null, // relógio do servidor no último evento
  dataAt: 0, // performance.now() do último evento aircraft
};
let awaited = null; // aeronave a selecionar quando aparecer na reprodução
let selection = null; // {hex, aircraft, info, route, phase, flight, controller, timer, opener}
let tilesFailing = false;
let noteDismissed = null;

const elapsed = () => (live.dataAt ? (performance.now() - live.dataAt) / 1000 : 0);

const list = new ListView(
  { rows: $("rows"), scroll: $("scroll"), empty: $("empty"), count: $("count"), search: $("search"), sort: $("sort") },
  { onSelect: select },
);
const map = new MapView($("map"), { onSelect: select, onTiles: (ok) => { tilesFailing = !ok; renderMapNote(); } });
const detail = new DetailView($("detail"), { onClose: deselect, onCenter: () => selection && map.center(selection.hex) });

const player = new Player({ onSource: changeSource, onError: (message) => notice("record", message, "error") });

// --- Avisos -----------------------------------------------------------------

const notices = new Map();

// Mantém o mesmo nó enquanto o aviso existe: leitores de tela anunciam só mudanças.
function notice(key, message, tone, onClick) {
  let node = notices.get(key);
  if (!message) {
    node?.remove();
    notices.delete(key);
    return;
  }
  if (!node) {
    node = el(onClick ? "button" : "p", "notice");
    if (onClick) {
      node.type = "button";
      node.addEventListener("click", () => node.action());
    } else {
      node.setAttribute("role", tone === "error" ? "alert" : "status");
    }
    notices.set(key, node);
    $("notices").append(node);
  }
  node.action = onClick;
  node.dataset.tone = tone;
  setText(node, message);
}

function renderStatus() {
  const { connection, status } = live;
  const receiver = status?.receiver ?? {};
  const state = RECEIVER[receiver.status] ?? { label: "Receptor sem estado conhecido", tone: "wait" };
  const simulated = status?.simulated === true;
  const offline = connection === "offline";

  let [label, tone] = [state.label, state.tone];
  if (offline) [label, tone] = ["Sem conexão com o servidor", "error"];
  else if (!status) [label, tone] = ["Conectando…", "wait"];
  else if (player.active) [label, tone] = ["Reproduzindo gravação", "warn"];
  else if (simulated) [label, tone] = ["Simulação", "warn"];
  $("receiver").dataset.tone = tone;
  setText($("receiver-text"), label);

  const device = text(receiver.device);
  $("receiver").title = device && !simulated ? `Receptor: ${device}` : "";

  notice("simulated", simulated && !player.active && "DADOS SIMULADOS: estas aeronaves não são reais.", "warn");
  notice("offline", offline && (live.everConnected
    ? "O servidor parou de responder. As posições abaixo podem estar antigas. Tentando reconectar…"
    : "Não foi possível falar com o servidor. Verifique se o programa está em execução. Tentando de novo…"), "error");
  const problem = !offline && !simulated && !player.active && status && (state.help || (state.tone !== "ok" && text(receiver.detail)));
  notice("receiver", problem && `${state.label}. ${text(receiver.detail) ?? state.help}`, state.tone);
  document.body.classList.toggle("offline", offline);

  let empty = "Aguardando dados do servidor…";
  if (offline) empty = "Sem dados: o servidor não responde.";
  else if (live.hasData && player.active) empty = "Nenhuma aeronave neste instante da gravação.";
  else if (live.hasData && (simulated || receiver.status === "recebendo")) empty = "Nenhuma aeronave ao alcance agora. Elas aparecem aqui assim que o sinal chegar.";
  else if (live.hasData) empty = "Nenhuma aeronave. A lista começa quando o receptor captar sinais.";
  list.setEmptyText(empty);
  renderClock();
  renderMapNote();
}

function renderClock() {
  const { status } = live;
  if (!status) return setText($("last-message"), "");
  if (player.active) return setText($("last-message"), isNum(live.serverNow) ? formatInstant(live.serverNow) : "");
  const now = isNum(live.serverNow) ? live.serverNow + elapsed() : Date.now() / 1000;
  setText($("last-message"), isNum(status.last_message_at)
    ? `Última mensagem ${ago(now - status.last_message_at)}` : "Nenhuma mensagem recebida");
}

function renderMapNote() {
  const enabled = live.status?.tiles?.enabled;
  const reason = enabled === false ? "disabled" : enabled && tilesFailing ? "network" : null;
  if (!reason) noteDismissed = null;
  $("map-note").hidden = !reason || reason === noteDismissed;
  setText($("map-note-text"), {
    disabled: "O acesso ao OpenStreetMap está desligado em config.toml. O mapa mostra só as imagens já salvas. As aeronaves continuam a aparecer.",
    network: "Parte do fundo do mapa não carregou. Verifique a internet. O sistema tentará de novo.",
  }[reason] ?? "");
  $("map-note-close").onclick = () => { noteDismissed = reason; renderMapNote(); };
}

function renderEmergencies() {
  const alarms = [...live.aircraft.values()].filter(emergency);
  for (const a of alarms) {
    notice(`alarm-${a.hex}`, `${displayName(a)}: transponder ${text(a.squawk)}, ${emergency(a)}. Abrir ficha`, "error",
      () => select(a.hex, notices.get(`alarm-${a.hex}`)));
  }
  const keep = new Set(alarms.map((a) => `alarm-${a.hex}`));
  for (const key of [...notices.keys()]) if (key.startsWith("alarm-") && !keep.has(key)) notice(key, null);
}

// --- Eventos do servidor ----------------------------------------------------

const listeners = { aircraft: [], status: [] };
const emit = (name, data) => listeners[name].forEach((listener) => listener(data));

let source = null;
let lastEventAt = 0;
let reconnectTimer = null;
let finished = false; // a gravação terminou de reproduzir

function connect() {
  clearTimeout(reconnectTimer);
  source?.close();
  lastEventAt = performance.now();
  finished = false;
  source = new EventSource(player.url());
  source.addEventListener("aircraft", (e) => receive(e, onAircraft));
  source.addEventListener("status", (e) => receive(e, (data) => { live.status = data; emit("status", data); map.setTilesEnabled(data.tiles?.enabled === true); player.onStatus(data.recording); }));
  source.addEventListener("replay", (e) => receive(e, (data) => { finished = player.onReplay(data); }));
  source.onerror = () => {
    if (finished) return source.close(); // fim da gravação, não é falha
    setConnection("offline");
    // Erro HTTP encerra o EventSource de vez; queda de rede ele mesmo reconecta.
    if (source.readyState !== EventSource.CLOSED) return;
    checkSession();
    scheduleReconnect();
  };
}

// Troca entre o modo ao vivo e a reprodução, ou muda o instante.
function changeSource(jump) {
  if (jump) {
    map.setTrail([]);
    live.aircraft = new Map();
    live.hasData = false;
    if (selection) Object.assign(selection, { restart: true });
  }
  connect();
  renderStatus();
}

function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(connect, RECONNECT_MS);
}

function setConnection(value) {
  live.connection = value;
  if (value === "online") live.everConnected = true;
  renderStatus();
}

function receive(event, apply) {
  let data;
  try {
    data = JSON.parse(event.data);
  } catch {
    return;
  }
  if (!data || typeof data !== "object") return;
  lastEventAt = performance.now();
  apply(data);
  setConnection("online");
}

function onAircraft(data) {
  if (!Array.isArray(data.aircraft)) return;
  live.serverNow = isNum(data.now) ? data.now : null;
  live.dataAt = performance.now();
  live.hasData = true;
  live.aircraft = new Map(data.aircraft.filter((a) => a && typeof a.hex === "string" && a.hex).map((a) => [a.hex, a]));
  const aircraft = [...live.aircraft.values()];
  list.update(aircraft);
  map.update(aircraft);
  renderEmergencies();
  if (!player.active) emit("aircraft", aircraft);
  if (!player.active) awaited = null;
  if (awaited && live.aircraft.has(awaited)) {
    const hex = awaited;
    awaited = null;
    select(hex);
    map.center(hex);
  }

  const current = selection && live.aircraft.get(selection.hex);
  if (current) {
    const returned = selection.gone || selection.restart;
    selection.restart = false;
    selection.aircraft = current;
    selection.gone = false;
    map.extendTrail(current);
    if (returned || text(current.flight) !== selection.flight) loadDetails();
  } else if (selection) {
    selection.gone = true;
  }
  renderDetail();
}

setInterval(() => {
  if (!source) return; // ainda na tela de entrada
  renderClock();
  if (live.connection === "offline") renderDetail();
  if (!finished && source.readyState !== EventSource.CLOSED && performance.now() - lastEventAt > SILENCE_MS) {
    setConnection("offline");
    connect();
  }
}, 1000);

// --- Seleção e ficha --------------------------------------------------------

function select(hex, opener = null) {
  const aircraft = live.aircraft.get(hex);
  if (!aircraft) return;
  if (selection?.hex === hex) {
    map.center(hex);
    return;
  }
  stopDetails();
  selection = { hex, aircraft, info: null, route: null, phase: "loading", flight: null, gone: false, opener };
  layout.classList.add("has-detail");
  detail.open();
  list.select(hex);
  map.select(hex);
  renderDetail();
  loadDetails();
  // No layout em que a ficha cobre a lista, o foco precisa ir junto.
  if (opener && (opener === document.activeElement || document.activeElement === document.body) && !opener.offsetParent) $("detail").focus({ preventScroll: true });
}

function deselect() {
  if (!selection) return;
  const { hex, opener } = selection;
  stopDetails();
  selection = null;
  layout.classList.remove("has-detail");
  detail.close();
  list.select(null);
  map.select(null);
  if (opener?.isConnected && opener.offsetParent) opener.focus({ preventScroll: true });
  else if (!list.focusRow(hex)) $("toggle").focus({ preventScroll: true });
}

function stopDetails() {
  if (!selection) return;
  selection.controller?.abort();
  clearTimeout(selection.timer);
}

function renderDetail() {
  if (selection) detail.render({ ...selection, elapsed: elapsed(), enrich: live.status?.enrich });
}

async function loadDetails() {
  const mine = selection;
  stopDetails();
  const controller = new AbortController();
  mine.controller = controller;
  const flight = text(mine.aircraft.flight);
  if (flight !== mine.flight) mine.route = null; // a rota pertence ao indicativo anterior
  mine.flight = flight;
  const timeout = setTimeout(() => controller.abort(), FETCH_TIMEOUT_MS);
  // Só a consulta mais nova da aeronave atual pode escrever na ficha.
  const current = () => selection === mine && mine.controller === controller;
  let wait = REFRESH_MS;
  try {
    const response = await fetch(player.detailsUrl(mine.hex), { signal: controller.signal, cache: "no-store" });
    if (response.status === 401) return sessionEnded();
    if (response.status !== 404 && !response.ok) throw new Error(`HTTP ${response.status}`);
    const data = response.ok ? await response.json() : null;
    if (!current()) return;
    if (data) {
      mine.info = data.info ?? null;
      mine.route = data.route ?? null;
      if (Array.isArray(data.trail)) map.setTrail(data.trail.filter(Boolean));
      map.extendTrail(mine.aircraft);
    }
    mine.phase = "ready";
  } catch {
    if (!current()) return;
    mine.phase = "error";
    wait = RETRY_MS;
  } finally {
    clearTimeout(timeout);
  }
  mine.timer = setTimeout(loadDetails, wait);
  renderDetail();
}

document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && selection && e.target !== $("search")) deselect();
});

$("toggle").addEventListener("click", () => {
  const open = layout.classList.toggle("list-open");
  $("toggle").setAttribute("aria-expanded", String(open));
  setText($("toggle"), open ? "Recolher lista" : "Mostrar lista");
});

const user = await signIn();
$("record").hidden = user.level < 3;
$("recordings-open").hidden = user.level < 2;

// No celular, os botões do topo ficam em um menu.
const menu = $("menu-open");
function openMenu(open) {
  $("actions").classList.toggle("open", open);
  menu.setAttribute("aria-expanded", String(open));
}
menu.hidden = false;
menu.addEventListener("click", () => openMenu(menu.getAttribute("aria-expanded") !== "true"));
$("actions").addEventListener("click", (e) => { if (e.target.closest("button")) openMenu(false); });
// Uma janela devolve o foco ao botão que a abriu, agora escondido no menu.
document.addEventListener("close", () => setTimeout(() => {
  if (document.activeElement === document.body && menu.offsetParent) menu.focus();
}), true);
mountFeatures({
  user, notice, select, detail, map: map.map,
  goTo: (ts, hex) => {
    if (hex && selection?.hex !== hex) deselect();
    awaited = hex ?? null;
    player.goTo(ts);
  },
  aircraft: () => [...live.aircraft.values()],
  on: (name, listener) => listeners[name].push(listener),
});
connect();
