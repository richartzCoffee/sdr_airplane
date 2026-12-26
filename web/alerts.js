// Alertas de aeronaves: regras, avisos, voz e histórico.
import { agencyLabel, displayName, el, feet, hasPosition, heading, isNum, knots, setText, text } from "./format.js";
import { formatInstant } from "./player.js";

const POLL_MS = 3000;
const SETTLE_MS = 1300; // tempo para o servidor avaliar uma aeronave que acabou de aparecer
const LIVE_MS = 5000; // sem dados ao vivo há mais tempo: reprodução ou queda
const LATE_MS = 60000; // após uma pausa maior, os avisos já são antigos: não tocam som
const BATCH = 100;
const HISTORY = [50, 200, 1000]; // o servidor guarda até 1000
const GROUP = 3; // aeronaves no cartão e na fala; as demais só contam
const PHONE = window.matchMedia("(max-width: 719px)");
const NEAR_KM = 30;

const KINDS = [["aircraft", "Aeronave específica"], ["helicopter", "Helicópteros"], ["agency", "Segurança pública"]];
const KIND_HELP = {
  aircraft: "Digite a matrícula, o indicativo do voo ou o código ICAO completo.",
  helicopter: "Avisa sobre qualquer helicóptero captado.",
  agency: "Avisa sobre aeronaves da polícia, dos bombeiros e da segurança pública. Elas podem voar sem transmitir: a falta de aviso não indica que não estão por perto.",
};
const PAUSED = {
  level: "Parado: avisos por distância são só para o admin.",
  antenna: "Parado: falta a posição da antena, no painel Admin.",
};
const OF_AGENCY = { police: "da polícia", fire: "dos bombeiros", security: "da segurança pública" };
const km = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 1 });
const plain = (v) => (text(v) ?? "").replace(/[ ~-]/g, "").toUpperCase();

function button(label, onClick, className = "action") {
  const node = el("button", className, label);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

// Um botão desligado perde o foco: devolve, se a pessoa não foi para outro lugar.
async function busy(node, work) {
  const focused = document.activeElement === node;
  node.disabled = true;
  try {
    await work();
  } finally {
    node.disabled = false;
    if (focused && document.activeElement === document.body) node.focus({ preventScroll: true });
  }
}

// --- Texto dos avisos ---------------------------------------------------------

const near = (e) => isNum(e.distance_km) && e.distance_km <= NEAR_KM;
const what = (e) => [e.kind === "helicopter" ? "Helicóptero" : "Aeronave", OF_AGENCY[e.agency]].filter(Boolean).join(" ");
const name = (e) => text(e.registration) ?? displayName(e);

function where(e) {
  if (near(e)) return `por perto, a ${km.format(e.distance_km)} km`;
  const heard = e.kind === "helicopter" ? "captado pelo receptor" : "captada pelo receptor";
  return isNum(e.distance_km) ? `${heard}, a ${km.format(e.distance_km)} km` : heard;
}

const facts = (e) => [
  name(e) !== text(e.flight) && text(e.flight), text(e.type), feet(e.alt_ft), knots(e.speed_kt),
  isNum(e.track) && `proa ${heading(e.track)}`,
].filter(Boolean).join(" · ");

export function speech(events) {
  if (events.length > GROUP) return `${events.length} aeronaves dos seus alertas foram captadas.`;
  return events.map((e) => {
    const place = near(e) ? "por perto" : where(e).split(",")[0];
    const height = isNum(e.alt_ft) ? `, a ${feet(e.alt_ft)}` : "";
    // Só letras, números e hífen: o nome vem do rádio.
    return `${what(e)} ${name(e).replace(/[^\p{L}\p{N} -]/gu, "").slice(0, 12)} ${place}${height}.`;
  }).join(" ");
}

// Uma aeronave pode cumprir mais de uma regra: mostra uma vez, com o aviso mais novo.
function byAircraft(events) {
  const found = new Map();
  for (const e of events) if (!found.has(e.hex)) found.set(e.hex, e);
  return [...found.values()];
}

// --- Som e voz ----------------------------------------------------------------

class Sound {
  #context = null;

  constructor() {
    // O navegador só libera o som depois de um toque ou de uma tecla na página.
    const unlock = () => { if (this.on("sound")) this.#wake(); };
    for (const type of ["pointerup", "keydown"]) document.addEventListener(type, unlock, { passive: true });
  }

  on(key) {
    try {
      return localStorage.getItem(`alerts-${key}`) === "1";
    } catch {
      return false;
    }
  }

  set(key, value) {
    try {
      localStorage.setItem(`alerts-${key}`, value ? "1" : "0");
    } catch { /* sem armazenamento: não há como lembrar a escolha */ }
    if (key === "voice" && !value) window.speechSynthesis?.cancel();
  }

  get blocked() {
    return (this.on("sound") || this.on("voice")) && navigator.userActivation?.hasBeenActive === false;
  }

  // Prefere uma voz do próprio aparelho. Uma voz externa só serve quando não há local em português.
  voice() {
    const voices = (window.speechSynthesis?.getVoices() ?? [])
      .map((voice) => ({ voice, lang: voice.lang.replace("_", "-").toLowerCase() }))
      .filter(({ lang }) => lang === "pt" || lang.startsWith("pt-"));
    const rank = ({ voice, lang }) => (voice.localService ? 0 : 2) + (lang === "pt-br" ? 0 : 1);
    return voices.sort((a, b) => rank(a) - rank(b))[0]?.voice ?? null;
  }

  #wake() {
    const Context = window.AudioContext;
    if (!Context) return null;
    this.#context ??= new Context();
    if (this.#context.state === "suspended") this.#context.resume().catch(() => {});
    return this.#context;
  }

  chime() {
    const context = navigator.userActivation?.hasBeenActive === false ? null : this.#wake();
    if (!context) return;
    [880, 1175].forEach((pitch, i) => {
      const start = context.currentTime + 0.05 + i * 0.18;
      const tone = context.createOscillator();
      const volume = context.createGain();
      tone.frequency.value = pitch;
      volume.gain.setValueAtTime(0.0001, start);
      volume.gain.exponentialRampToValueAtTime(0.2, start + 0.02);
      volume.gain.exponentialRampToValueAtTime(0.0001, start + 0.35);
      tone.connect(volume).connect(context.destination);
      tone.start(start);
      tone.stop(start + 0.4);
    });
  }

  say(message) {
    const voice = this.voice();
    // Uma fala à espera já basta: sem isto, muitos avisos formariam uma fila longa.
    if (!voice || window.speechSynthesis.pending) return;
    const words = new SpeechSynthesisUtterance(message);
    words.voice = voice;
    words.lang = voice.lang;
    window.speechSynthesis.speak(words);
  }

  play(events) {
    if (this.on("sound")) this.chime();
    if (this.on("voice")) this.say(speech(events));
  }
}

// --- Página -------------------------------------------------------------------

// Recebe o contexto descrito em web/features.js.
export function mount(app) {
  if (app.user.level < app.LEVELS.research) return;
  const admin = app.user.level >= app.LEVELS.admin;
  const sound = new Sound();
  const live = { planes: new Map(), keys: new Map(), at: -Infinity };
  let unread = 0;
  let last = null; // último aviso conhecido; null: ainda não consultou
  let polling = false;
  let polledAt = -Infinity;
  let answeredAt = -Infinity;
  let settle = null;

  const isLive = (hex) => performance.now() - live.at < LIVE_MS && live.planes.has(hex);

  // --- Botão do topo ---

  const opener = app.addAction({ label: "Alertas", level: app.LEVELS.research, onClick: openDialog });
  const count = el("span", "alerts-count");
  count.hidden = true;
  opener.append(count);

  function setUnread(value) {
    unread = value;
    count.hidden = !value;
    setText(count, value > 99 ? "99+" : String(value));
    if (value) opener.setAttribute("aria-label", `Alertas, ${value} ${value === 1 ? "aviso não lido" : "avisos não lidos"}`);
    else opener.removeAttribute("aria-label");
  }

  // --- Mostrar a aeronave ou o momento ---

  async function show(e, report) {
    report("");
    if (isLive(e.hex)) {
      dialog.close();
      app.select(e.hex);
      const plane = live.planes.get(e.hex);
      if (hasPosition(plane)) app.map.panTo([plane.lat, plane.lon]);
      return true;
    }
    try {
      const { start, end } = await app.api("GET", "/api/timeline");
      if (!isNum(start) || e.ts < start || e.ts > end) {
        const recent = Date.now() / 1000 - e.ts < 120; // a gravação vai para o disco uma vez por minuto
        report(recent ? "Este momento ainda não está no disco. Se a gravação estiver ligada, tente de novo em um minuto." : "Não há gravação deste momento.");
        return false;
      }
      dialog.close();
      app.goTo(e.ts, e.hex);
      return true;
    } catch (error) {
      report(`Não foi possível voltar a este momento. ${error.message}`);
      return false;
    }
  }

  const showLabel = (hex) => (isLive(hex) ? "Ver no mapa" : "Voltar a este momento");
  const showButtons = new Set(); // {node, hex}: o texto muda quando a aeronave sai do ar

  function showButton(e, report, onShown = () => {}) {
    const node = button(showLabel(e.hex), () => busy(node, async () => {
      if (await show(e, report)) onShown();
    }));
    const label = () => {
      const value = showLabel(e.hex);
      setText(node, value);
      node.setAttribute("aria-label", `${value}: ${name(e)}`);
    };
    label();
    showButtons.add({ node, label });
    return node;
  }

  function refreshButtons() {
    for (const item of showButtons) {
      if (item.node.isConnected) item.label();
      else showButtons.delete(item);
    }
  }

  // --- Cartão: fica entre o topo e o mapa, sem cobrir nada e sem mudar o foco ---

  const card = el("section", "alerts-card");
  card.setAttribute("aria-label", "Avisos novos");
  card.hidden = true;
  const cardHead = el("div", "alerts-card-head");
  const cardTitle = el("p", "alerts-card-title");
  const cardList = el("ul", "alerts-card-list");
  const cardNote = el("p", "note");
  cardNote.setAttribute("role", "status");
  const cardMore = button("", openDialog);
  cardHead.append(cardTitle, cardMore, button("Dispensar", dismiss));
  card.append(cardHead, cardList, cardNote);
  // Região sempre presente: leitores de tela anunciam só o texto do aviso.
  const spoken = el("p", "alerts-spoken");
  spoken.setAttribute("role", "status");
  document.getElementById("panels").append(spoken, card);
  let pending = []; // avisos no cartão, do mais novo para o mais antigo

  function dismiss() {
    const focused = card.contains(document.activeElement);
    pending = [];
    card.hidden = true;
    cardList.replaceChildren();
    setText(spoken, "");
    if (focused) opener.focus({ preventScroll: true });
  }

  function cardNoteText(message) {
    setText(cardNote, message || (sound.blocked ? "Clique na página para liberar o som dos próximos avisos." : ""));
    cardNote.hidden = !cardNote.textContent;
  }

  function renderCard() {
    const focusedHex = document.activeElement?.closest?.(".alerts-item")?.dataset.hex;
    setText(cardTitle, pending.length === 1 ? "Aviso novo" : `${pending.length} avisos novos`);
    const shown = PHONE.matches ? 1 : GROUP; // no celular, o mapa precisa do espaço
    const hidden = pending.length - shown;
    setText(cardMore, hidden > 0 ? `Ver mais ${hidden}` : "Abrir alertas");
    // Mantém os itens que já estavam: o foco e a leitura não se perdem.
    const old = new Map([...cardList.children].map((item) => [item.dataset.id, item]));
    cardList.replaceChildren(...pending.slice(0, shown).map((e) => old.get(String(e.id)) ?? eventItem(e, cardNoteText, () => {
      pending = pending.filter((other) => other.hex !== e.hex);
      if (pending.length) renderCard();
      else dismiss();
    })));
    cardNoteText("");
    card.hidden = false;
    if (focusedHex) cardList.querySelector(`[data-hex="${CSS.escape(focusedHex)}"] button`)?.focus({ preventScroll: true });
  }

  function eventItem(e, report, onShown) {
    const item = el("li", "alerts-item");
    item.dataset.hex = e.hex;
    item.dataset.id = String(e.id);
    const about = el("div", "alerts-about");
    const title = el("p", "alerts-name", name(e));
    const kind = [e.kind === "helicopter" && "Helicóptero", agencyLabel(e.agency)].filter(Boolean);
    for (const label of kind) title.append(" ", el("span", "badge", label));
    const place = where(e);
    about.append(title, el("p", "alerts-facts", facts(e) || "Sem dados de voo ainda"),
      el("p", "note", `${formatInstant(e.ts)} · ${place}`));
    item.append(about, showButton(e, report, onShown));
    return item;
  }

  // --- Consulta ---

  async function poll() {
    if (polling) return;
    polling = true;
    polledAt = performance.now();
    try {
      const first = last === null;
      const data = await app.api("GET", first ? "/api/alerts/events?limit=1" : `/api/alerts/events?after=${last}&limit=${BATCH}`);
      const late = performance.now() - answeredAt > LATE_MS;
      answeredAt = performance.now();
      const fresh = data.events;
      last = Math.max(last ?? 0, ...fresh.map((e) => e.id));
      setUnread(data.unread);
      if (first || !fresh.length) return;
      if (dialog.open) loadHistory();
      const planes = byAircraft(fresh);
      if (!dialog.open) {
        pending = byAircraft([...fresh, ...pending]);
        renderCard();
      }
      setText(spoken, speech(planes));
      if (!late) sound.play(planes);
    } catch { /* a queda já aparece no topo; tenta de novo na próxima vez */ } finally {
      polling = false;
    }
  }

  // Os eventos do servidor chegam a cada segundo, também em segundo plano, onde o navegador atrasa os temporizadores.
  const tick = () => { if (performance.now() - polledAt >= POLL_MS - 100) poll(); };
  setInterval(tick, 1000);
  app.on("status", tick);
  app.on("aircraft", (aircraft) => {
    live.at = performance.now();
    const keys = new Map(aircraft.map((a) => [a.hex, [a.registration, a.flight, a.kind, a.agency].join("|")]));
    const news = [...keys].some(([hex, key]) => live.keys.get(hex) !== key);
    live.keys = keys;
    live.planes = new Map(aircraft.map((a) => [a.hex, a]));
    if (news && last !== null && !settle) settle = setTimeout(() => { settle = null; poll(); }, SETTLE_MS);
    tick();
  });
  setInterval(refreshButtons, 1000);
  poll();

  // --- Janela ---

  const dialog = el("dialog", "recordings alerts-dialog");
  dialog.setAttribute("aria-labelledby", "alerts-title");
  const head = el("div", "recordings-head");
  const title = el("h2", "", "Alertas");
  title.id = "alerts-title";
  head.append(title, button("Fechar", () => dialog.close()));
  const body = el("div", "alerts-body");
  dialog.append(head, body);
  // Escape fecha só esta janela, e não também a ficha da aeronave.
  dialog.addEventListener("keydown", (e) => { if (e.key === "Escape") e.stopPropagation(); });

  function section(label, ...nodes) {
    const node = el("section", "alerts-section");
    node.append(el("h3", "", label), ...nodes);
    body.append(node);
  }

  function message() {
    const node = el("p", "note");
    node.setAttribute("role", "status");
    node.hidden = true;
    return Object.assign(node, {
      show(value, tone = "") {
        setText(node, value);
        node.hidden = !value;
        node.dataset.tone = tone;
      },
    });
  }

  // Regras.
  let rules = [];
  const ruleList = el("ul", "alerts-rules");
  const ruleNote = message();

  async function loadRules() {
    if (!ruleList.children.length) ruleNote.show("Carregando…");
    try {
      const data = await app.api("GET", "/api/alerts");
      rules = data.rules;
      setAntenna(data.antenna);
      renderRules();
      ruleNote.show(rules.length ? "" : "Nenhum alerta ainda. Crie o primeiro abaixo.");
    } catch (error) {
      ruleNote.show(`Não foi possível ler os alertas. ${error.message}`, "error");
    }
  }

  function ruleName(rule) {
    const base = rule.kind === "aircraft" ? `Aeronave ${rule.match}`
      : rule.kind === "helicopter" ? "Qualquer helicóptero" : "Segurança pública";
    return isNum(rule.max_km) ? `${base}, a até ${km.format(rule.max_km)} km` : base;
  }

  function renderRules() {
    ruleList.replaceChildren(...rules.map((rule) => {
      const item = el("li", "alerts-rule");
      const label = el("label", "alerts-check");
      const box = el("input");
      box.type = "checkbox";
      box.checked = rule.enabled;
      const words = el("span");
      words.append(el("span", "alerts-name", ruleName(rule)));
      const state = el("span", "note");
      const describe = () => setText(state, !box.checked ? "Desligado" : PAUSED[rule.paused] ?? "Ligado");
      describe();
      words.append(state);
      label.append(box, words);
      box.addEventListener("change", async () => {
        box.disabled = true;
        try {
          await app.api("PATCH", `/api/alerts/${rule.id}`, { enabled: box.checked });
          rule.enabled = box.checked;
          ruleNote.show("");
        } catch (error) {
          box.checked = rule.enabled;
          ruleNote.show(`Não foi possível mudar o alerta. ${error.message}`, "error");
        }
        box.disabled = false;
        box.focus({ preventScroll: true });
        describe();
      });
      const remove = button("Excluir", async () => {
        if (!window.confirm(`Excluir o alerta "${ruleName(rule)}"? Os avisos já recebidos continuam no histórico.`)) return;
        remove.disabled = true;
        try {
          await app.api("DELETE", `/api/alerts/${rule.id}`);
          await loadRules();
          title.tabIndex = -1;
          title.focus({ preventScroll: true });
        } catch (error) {
          remove.disabled = false;
          ruleNote.show(`Não foi possível excluir. ${error.message}`, "error");
        }
      });
      remove.setAttribute("aria-label", `Excluir: ${ruleName(rule)}`);
      item.append(label, remove);
      return item;
    }));
  }

  // Alerta novo.
  const form = el("form", "alerts-form");
  const kind = el("select");
  for (const [value, label] of KINDS) {
    const option = el("option", "", label);
    option.value = value;
    kind.append(option);
  }
  const match = el("input");
  Object.assign(match, { type: "text", maxLength: 16, autocomplete: "off", spellcheck: false, placeholder: "PR-ABC", required: true });
  match.setAttribute("autocapitalize", "characters");
  const distance = el("input");
  Object.assign(distance, { type: "number", min: "1", max: "1000", step: "any", placeholder: "Sem limite", inputMode: "decimal" });
  const field = (label, input) => {
    const node = el("label", "field");
    node.append(el("span", "", label), input);
    return node;
  };
  const matchField = field("Matrícula, indicativo ou código", match);
  const kindHelp = el("p", "note");
  const antennaHelp = el("p", "note", "Para avisar só dentro de uma distância, informe a posição da antena no painel Admin.");
  antennaHelp.hidden = true;
  const formNote = message();
  const submit = el("button", "action", "Criar alerta");
  submit.type = "submit";
  const fields = el("div", "alerts-fields");
  fields.append(field("Avisar sobre", kind), matchField);
  if (admin) fields.append(field("Distância máxima, em km", distance));
  form.append(fields, kindHelp, antennaHelp, submit, formNote);

  function setAntenna(known) {
    distance.disabled = !known;
    if (!known) distance.value = "";
    antennaHelp.hidden = !admin || known;
  }

  function renderKind() {
    const own = kind.value === "aircraft";
    matchField.hidden = !own;
    match.disabled = !own;
    setText(kindHelp, KIND_HELP[kind.value]);
  }
  kind.addEventListener("change", renderKind);
  renderKind();

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const rule = { kind: kind.value };
    if (rule.kind === "aircraft") rule.match = match.value;
    if (distance.value) rule.max_km = Number(distance.value);
    submit.disabled = true;
    formNote.show("");
    try {
      await app.api("POST", "/api/alerts", rule);
      match.value = "";
      formNote.show("Alerta criado.");
      await loadRules();
    } catch (error) {
      formNote.show(`Não foi possível criar o alerta. ${error.message}`, "error");
    }
    submit.disabled = false;
    submit.focus({ preventScroll: true });
  });

  // Som e voz.
  const voiceNote = el("p", "note");
  const soundRow = el("div", "alerts-sound");

  function renderVoice() {
    const voice = sound.voice();
    setText(voiceNote, !voice ? "Este navegador não tem voz em português: só o som funciona."
      : voice.localService ? "O som e a voz funcionam só com esta página aberta. A escolha vale para este aparelho."
        : "Este aparelho não tem voz própria em português. O navegador usa uma voz da internet e envia a ela o texto do aviso.");
  }

  function toggle(key, label, sample) {
    const node = el("label", "alerts-check");
    const box = el("input");
    box.type = "checkbox";
    box.checked = sound.on(key);
    box.addEventListener("change", () => {
      sound.set(key, box.checked);
      if (box.checked) sample();
    });
    node.append(box, el("span", "", label));
    soundRow.append(node);
  }
  toggle("sound", "Tocar um som", () => sound.chime());
  toggle("voice", "Falar o aviso", () => sound.say("Os avisos serão falados assim."));
  window.speechSynthesis?.addEventListener?.("voiceschanged", renderVoice);
  renderVoice();

  // Histórico.
  const history = el("ul", "alerts-history");
  const historyNote = message();
  const more = button("Mostrar mais", () => { size += 1; loadHistory(); });
  more.hidden = true;
  let size = 0;
  let loading = 0;

  async function loadHistory() {
    const mine = ++loading;
    if (!history.children.length) historyNote.show("Carregando…");
    try {
      const limit = HISTORY[size];
      const data = await app.api("GET", `/api/alerts/events?limit=${limit}`);
      if (mine !== loading) return;
      const { events } = data;
      const newIds = new Set(events.slice(0, data.unread).map((e) => String(e.id)));
      const old = new Map([...history.children].map((item) => [item.dataset.id, item]));
      // Duas regras cumpridas no mesmo instante aparecem uma vez.
      const rows = events.filter((e, i) => !events.slice(Math.max(0, i - 50), i).some((other) => other.hex === e.hex && other.ts === e.ts));
      history.replaceChildren(...rows.map((e) => {
        const id = String(e.id);
        const item = old.get(id) ?? eventItem(e, (text) => historyNote.show(text, "error"));
        if (newIds.has(id) && !item.querySelector(".alerts-new")) item.querySelector(".alerts-name").append(" ", el("span", "alerts-new", "novo"));
        return item;
      }));
      more.hidden = events.length < limit || size === HISTORY.length - 1;
      historyNote.show(events.length ? "" : "Nenhum aviso ainda. Eles ficam guardados aqui por 90 dias, mesmo com a página fechada.");
      if (events.length && data.unread) {
        await app.api("POST", "/api/alerts/read", { until: events[0].id });
        setUnread(0);
      }
    } catch (error) {
      if (mine === loading) historyNote.show(`Não foi possível ler os avisos. ${error.message}`, "error");
    }
  }

  section("Seus alertas", ruleNote, ruleList);
  section("Alerta novo", form);
  section("Som e voz", soundRow, voiceNote);
  section("Histórico de avisos", historyNote, history, more);
  dialog.addEventListener("close", () => {
    history.replaceChildren();
    formNote.show("");
    opener.focus({ preventScroll: true });
  });
  document.getElementById("panels").append(dialog);

  function openDialog() {
    dismiss();
    size = 0;
    if (!dialog.open) dialog.showModal();
    dialog.scrollTop = 0;
    loadRules();
    loadHistory();
  }

  // --- Ficha da aeronave ---

  let noticeTimer = null;
  function announce(text, tone) {
    clearTimeout(noticeTimer);
    app.notice("alerts", text, tone);
    noticeTimer = setTimeout(() => app.notice("alerts", null), 8000);
  }

  app.addDetailAction({
    label: "Avisar sobre esta aeronave",
    level: app.LEVELS.research,
    onClick: (aircraft, node) => aircraft && busy(node, async () => {
      const label = name(aircraft);
      const code = text(aircraft.registration) ?? aircraft.hex.replace("~", "");
      try {
        const data = await app.api("GET", "/api/alerts");
        const own = new Set([aircraft.hex, aircraft.registration, aircraft.flight].map(plain).filter(Boolean));
        const same = data.rules.find((rule) => rule.kind === "aircraft" && own.has(plain(rule.match)));
        if (same?.enabled) {
          announce(`Você já tem um alerta para ${label}.`, "ok");
        } else {
          if (same) await app.api("PATCH", `/api/alerts/${same.id}`, { enabled: true });
          else await app.api("POST", "/api/alerts", { kind: "aircraft", match: code });
          announce(`Alerta criado para ${label}. Você recebe um aviso a cada passagem.`, "ok");
        }
      } catch (error) {
        announce(`Não foi possível criar o alerta. ${error.message}`, "error");
      }
    }),
  });
}
