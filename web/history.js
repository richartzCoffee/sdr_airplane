// Pesquisa de passagens, trajeto, comparação e exportação.
import { agencyLabel, displayName, el, feet, isNum, setText } from "./format.js";
import { TrackView } from "./history-track.js";
import { about, button, duration, formatDate, formatSpan, reason } from "./history-util.js";

const MAX_COMPARE = 10;
const TYPING_MS = 400;
const DAY = 86400;
const PERIODS = [["", "Qualquer data"], ["today", "Hoje"], ["yesterday", "Ontem"], ["7", "Últimos 7 dias"], ["30", "Últimos 30 dias"], ["custom", "Escolher datas…"]];
const AGENCIES = [["", "Todas as aeronaves"], ["police", "Só da polícia"], ["fire", "Só dos bombeiros"], ["security", "Só de secretarias de segurança"]];
const HEIGHTS = [
  ["", "Qualquer altitude"], [",4999", "Baixa: até 1.500 m (5 mil pés)"], ["5000,9999", "De 1.500 a 3.000 m (5 a 10 mil pés)"],
  ["10000,19999", "De 3.000 a 6.000 m (10 a 20 mil pés)"], ["20000,29999", "De 6.000 a 9.000 m (20 a 30 mil pés)"], ["30000,", "Alta: acima de 9.000 m (30 mil pés)"],
];
// Só sugestões: qualquer código pode ser digitado.
const MODELS = [
  ["A319", "Airbus A319"], ["A320", "Airbus A320"], ["A20N", "Airbus A320neo"], ["A321", "Airbus A321"], ["A21N", "Airbus A321neo"], ["A332", "Airbus A330-200"],
  ["A339", "Airbus A330-900neo"], ["A359", "Airbus A350-900"], ["AT76", "ATR 72-600"], ["B737", "Boeing 737-700"], ["B738", "Boeing 737-800"],
  ["B38M", "Boeing 737 MAX 8"], ["B763", "Boeing 767-300"], ["B77W", "Boeing 777-300ER"], ["B789", "Boeing 787-9"], ["E190", "Embraer 190"], ["E195", "Embraer 195"],
  ["E295", "Embraer 195-E2"], ["C208", "Cessna Caravan"], ["C172", "Cessna 172"], ["AS50", "Helicóptero Esquilo"], ["EC35", "Helicóptero EC135"], ["R44", "Helicóptero Robinson R44"],
];

const wrapLon = (lon) => ((((lon + 180) % 360) + 360) % 360) - 180;

// Meia-noite local de hoje mais n dias.
function midnight(days) {
  const date = new Date();
  return new Date(date.getFullYear(), date.getMonth(), date.getDate() + days).getTime() / 1000;
}

function field(label, input) {
  const box = el("label", "field");
  box.append(el("span", "", label), input);
  return box;
}

function option(label, value) {
  const node = el("option", "", label);
  node.value = value;
  return node;
}

function select(options) {
  const node = el("select");
  for (const [value, label] of options) node.append(option(label, value));
  return node;
}

function toggle(label, className = "history-check") {
  const input = el("input");
  input.type = "checkbox";
  const box = el("label", className);
  box.append(input, el("span", "", label));
  return [box, input];
}

class History {
  constructor(app) {
    this.app = app;
    this.admin = app.user.level >= app.LEVELS.admin;
    this.retention = undefined; // dias; null: para sempre; undefined: desconhecido
    this.chosen = new Map(); // id -> passagem marcada para comparar
    this.request = 0;
    this.next = null;
    this.shown = 0;
    this.track = new TrackView(app, (ts, passage) => this.#go(ts, passage));
    this.#build();
  }

  // --- Janela ---

  #build() {
    const dialog = this.dialog = el("dialog", "history-dialog");
    dialog.setAttribute("aria-labelledby", "history-title");
    // Escape fecha esta janela, sem fechar também a ficha.
    dialog.addEventListener("keydown", (e) => { if (e.key === "Escape") e.stopPropagation(); });
    dialog.addEventListener("close", () => { this.request += 1; clearTimeout(this.typing); });

    const title = el("h2", "", "Pesquisar aeronaves que já passaram");
    title.id = "history-title";
    const head = el("div", "history-head");
    head.append(title, button("Fechar", "action", () => dialog.close()));

    this.note = el("p", "history-note");
    this.note.setAttribute("role", "status");
    this.list = el("ul", "history-list");
    this.more = button("Mostrar mais", "action", () => this.#search(true));
    this.retry = button("Tentar de novo", "action", () => this.#search(this.retryMore));
    this.clear = button("Limpar filtros", "action", () => { this.#reset(); this.#search(); this.text.focus(); });
    const foot = el("div", "history-foot");
    foot.append(this.more, this.retry, this.clear);
    const body = this.body = el("div", "history-body");
    body.append(this.#form(), this.note, this.list, foot);

    this.barText = el("p");
    this.barText.setAttribute("role", "status");
    this.compare = button("Comparar trajetos", "action history-primary", () => this.track.open([...this.chosen.values()]));
    this.bar = el("div", "history-bar");
    this.bar.append(this.barText, this.compare, button("Desmarcar", "action", () => {
      this.chosen.clear();
      for (const box of this.list.querySelectorAll(".history-pick input")) box.checked = false;
      this.#showBar();
      this.text.focus();
    }));

    dialog.append(head, body, this.bar);
    document.getElementById("panels").append(dialog);
    this.#showBar();
  }

  #form() {
    const form = this.form = el("form", "history-form");
    this.text = el("input");
    // Não usa type "search": nele, Escape limpa o texto em vez de fechar a janela.
    Object.assign(this.text, { type: "text", enterKeyHint: "search", placeholder: "Voo ou matrícula. Ex.: GLO1234 ou PR-GXB", autocomplete: "off", spellcheck: false, maxLength: 40 });
    this.period = select(PERIODS);
    this.from = Object.assign(el("input"), { type: "datetime-local" });
    this.to = Object.assign(el("input"), { type: "datetime-local" });
    this.dates = el("div", "history-dates");
    this.dates.append(field("De", this.from), field("Até", this.to));
    this.model = Object.assign(el("input"), { type: "text", placeholder: "Código. Ex.: B738", autocomplete: "off", spellcheck: false, maxLength: 10 });
    const models = el("datalist");
    models.id = "history-models";
    for (const [code, name] of MODELS) models.append(option(name, code));
    this.model.setAttribute("list", models.id);
    this.agency = select(AGENCIES);
    this.height = select(HEIGHTS);
    const [helicopterBox, helicopter] = toggle("Só helicópteros");
    const [areaBox, area] = toggle("Só na área que o mapa mostra");
    const [keptBox, kept] = toggle("Só as protegidas");
    Object.assign(this, { helicopter, area, kept });

    this.moreFilters = el("details", "history-more");
    this.moreLabel = el("summary", "", "Mais filtros");
    const grid = el("div", "history-grid");
    grid.append(field("Modelo da aeronave", this.model), field("Altitude do voo", this.height), field("Segurança pública", this.agency), helicopterBox, areaBox, keptBox);
    this.moreFilters.append(this.moreLabel, grid);

    const first = el("div", "history-first");
    const submit = el("button", "action history-primary", "Pesquisar");
    submit.type = "submit";
    const what = field("O que procurar", this.text);
    what.classList.add("grow");
    first.append(what, field("Quando", this.period), submit);
    form.append(first, this.dates, this.moreFilters, models);

    form.addEventListener("submit", (e) => { e.preventDefault(); this.#search(); });
    form.addEventListener("input", (e) => {
      this.#showFilters();
      clearTimeout(this.typing);
      this.typing = setTimeout(() => this.#search(), ["text", "datetime-local"].includes(e.target.type) ? TYPING_MS : 0);
    });
    this.#showFilters();
    return form;
  }

  #reset() {
    this.form.reset();
    this.#showFilters();
  }

  #showFilters() {
    this.dates.hidden = this.period.value !== "custom";
    const active = [this.model.value.trim(), this.height.value, this.agency.value, this.helicopter.checked, this.area.checked, this.kept.checked].filter(Boolean).length;
    setText(this.moreLabel, active ? `Mais filtros (${active} em uso)` : "Mais filtros");
  }

  open(text = null) {
    if (text !== null) {
      this.#reset();
      this.text.value = text;
    }
    this.dialog.showModal();
    this.text.focus();
    this.#search();
  }

  // Sai da pesquisa e reproduz o instante, com a região da passagem no mapa.
  #go(ts, passage) {
    if (this.track.dialog.open) this.track.dialog.close();
    this.dialog.close();
    const { min_lat: south, max_lat: north, min_lon: west, max_lon: east } = passage;
    if ([south, west, north, east].every(isNum) && west <= east) {
      this.app.map.fitBounds([[south, west], [north, east]], { padding: [40, 40], maxZoom: 11, animate: false });
    }
    this.app.goTo(ts, passage.hex);
  }

  // --- Pesquisa ---

  // Error se o que foi preenchido não puder ser pesquisado.
  #query() {
    const query = new URLSearchParams();
    const set = (name, value) => { if (value !== "" && value !== null) query.set(name, value); };
    const between = (from, to) => Object.entries({ from, to }).forEach(([name, value]) => set(name, value));
    set("q", this.text.value.replace(/\s/g, "")); // "PR GXB" e "GLO 1234" também servem
    const period = this.period.value;
    if (period === "custom") {
      const [from, to] = [this.from, this.to].map(({ value }) => (value ? new Date(value).getTime() / 1000 : null));
      if (from !== null && to !== null && from > to) throw new Error("A data inicial é depois da final. Corrija o período.");
      between(from, to === null ? null : to + 59.999); // o minuto inteiro
    } else if (period === "yesterday") {
      between(midnight(-1), midnight(0) - 0.001);
    } else if (period) {
      between(period === "today" ? midnight(0) : midnight(1 - Number(period)), null);
    }
    set("type", this.model.value.trim());
    const [low, high] = this.height.value.split(",");
    set("min_alt", low);
    set("max_alt", high ?? "");
    set("agency", this.agency.value);
    if (this.helicopter.checked) set("kind", "helicopter");
    if (this.kept.checked) set("protected", "1");
    if (this.area.checked) {
      const bounds = this.app.map.getBounds();
      const wide = bounds.getEast() - bounds.getWest() >= 360;
      const lat = (value) => Math.min(Math.max(value, -90), 90).toFixed(5);
      const lon = (value) => wrapLon(value).toFixed(5);
      set("bbox", [
        lat(bounds.getSouth()), wide ? -180 : lon(bounds.getWest()), lat(bounds.getNorth()), wide ? 180 : lon(bounds.getEast()),
      ].join(","));
    }
    return query;
  }

  async #search(more = false) {
    clearTimeout(this.typing);
    const mine = ++this.request;
    this.retry.hidden = this.clear.hidden = true;
    if (!more) {
      this.more.hidden = true;
      this.list.setAttribute("aria-busy", "true");
    }
    this.more.disabled = true;
    let answer;
    try {
      if (!more) this.query = this.#query();
      const query = new URLSearchParams(this.query);
      if (more) query.set("cursor", this.next);
      this.#say(more ? "Carregando mais…" : "Pesquisando…");
      if (this.admin && !more) this.retention = await this.#loadRetention();
      answer = await this.app.api("GET", `/api/passages?${query}`);
    } catch (error) {
      if (mine !== this.request) return;
      if (!more) this.#empty();
      this.#say(`Não foi possível pesquisar. ${reason(error)}`);
      this.retryMore = more;
      this.retry.hidden = false;
      return;
    } finally {
      if (mine === this.request) {
        this.list.removeAttribute("aria-busy");
        this.more.disabled = false;
      }
    }
    if (mine !== this.request) return;
    if (!more) this.#empty();
    const rows = answer.passages.map((passage) => this.#row(passage));
    this.list.append(...rows);
    this.shown += rows.length;
    this.next = answer.next;
    const hadFocus = more && (document.activeElement === this.more || document.activeElement === document.body);
    this.more.hidden = !this.next;
    if (hadFocus) rows[0]?.querySelector(".history-primary")?.focus();
    const filtered = this.query.size > 0;
    this.clear.hidden = !(filtered && !this.shown);
    this.#say(!this.shown ? (filtered ? "Nenhuma passagem com estes filtros." : "Nada foi gravado ainda. As passagens aparecem aqui quando a gravação estiver ligada.")
      : this.next ? `${this.shown} passagens mais recentes` : this.shown === 1 ? "1 passagem" : `${this.shown} passagens`);
  }

  // Só o admin conhece o prazo. Sem ele, a pesquisa continua a funcionar.
  async #loadRetention() {
    try {
      return (await this.app.api("GET", "/api/settings")).retention_days;
    } catch {
      return undefined;
    }
  }

  #empty() {
    this.list.replaceChildren();
    this.shown = 0;
    this.next = null;
    this.body.scrollTop = 0;
  }

  #say(message) {
    setText(this.note, message);
  }

  // --- Resultados ---

  #row(passage, open = false) {
    const row = el("li", "history-row");
    const name = displayName(passage);
    const title = el("div", "history-title");
    title.append(el("h3", "history-name", name));
    const badge = (label) => { if (label) title.append(el("span", "badge", label)); };
    badge(passage.kind === "helicopter" && "Helicóptero");
    badge(agencyLabel(passage.agency));
    badge(passage.protection && "Protegida");
    badge(passage.simulated && "Simulada");

    const facts = el("div", "history-facts");
    const add = (content, className) => { if (content) facts.append(el("p", className, content)); };
    add(about(passage));
    add(`${formatSpan(passage.start, passage.end)} · ${duration(passage.end - passage.start)}`, "history-when");
    const { min_alt: low, max_alt: high } = passage;
    add(!isNum(high) ? "Altitude não informada" : low === high ? `Altitude: ${feet(high)}` : `Altitude: de ${feet(low)} a ${feet(high)}`, "note");
    add(this.#fate(passage), "note");

    const [pick, box] = toggle("Comparar", "history-check history-pick");
    box.checked = this.chosen.has(passage.id);
    box.setAttribute("aria-label", `Comparar ${name}, ${formatSpan(passage.start, passage.end)}`);
    box.addEventListener("change", () => this.#choose(passage, box));

    const options = el("div", "history-options");
    options.id = `history-options-${passage.id}`;
    options.hidden = !open;
    const optionsButton = button(passage.protection ? "Proteção" : "Não excluir", "action", () => {
      options.hidden = !options.hidden;
      optionsButton.setAttribute("aria-expanded", String(!options.hidden));
    });
    optionsButton.setAttribute("aria-expanded", String(open));
    optionsButton.setAttribute("aria-controls", options.id);
    this.#protection(passage, options, row);

    const actions = el("div", "history-buttons");
    actions.append(
      button("Voltar a este momento", "action history-primary", () => this.#go(passage.start, passage)),
      button("Ver trajeto e baixar", "action", () => this.track.open([passage])),
      optionsButton, pick,
    );
    row.append(title, facts, actions, options);
    return row;
  }

  #fate(passage) {
    if (passage.protection) {
      return passage.protection === "airspace" ? "Não será excluída, nem as outras aeronaves do período" : "O trajeto não será excluído";
    }
    if (!this.admin || this.retention === undefined) return null;
    return this.retention === null ? "Sem prazo para excluir" : `Será excluída a partir de ${formatDate(passage.end + this.retention * DAY)}`;
  }

  #protection(passage, box, row) {
    const note = el("p", "note");
    note.setAttribute("role", "alert");
    const choice = (scope, label, help) => {
      const node = button(label, "action", async () => {
        const buttons = [...box.querySelectorAll("button")];
        for (const other of buttons) other.disabled = true;
        try {
          await this.app.api(scope ? "PUT" : "DELETE", `/api/passages/${passage.id}/protection`, scope ? { scope } : undefined);
        } catch (error) {
          setText(note, `Não foi possível mudar. ${reason(error)}`);
          for (const other of buttons) other.disabled = false;
          node.focus();
          return;
        }
        Object.assign(passage, { protection: scope, protected_by: scope && this.app.user.name, protected_at: scope && Date.now() / 1000 });
        const fresh = this.#row(passage, true);
        const focused = row.contains(document.activeElement) || document.activeElement === document.body;
        row.replaceWith(fresh);
        if (focused) fresh.querySelector("[aria-expanded]").focus();
      });
      const item = el("div", "history-choice");
      item.append(node, el("p", "note", help));
      return item;
    };
    if (passage.protection && passage.protected_by) {
      box.append(el("p", "", `Marcada por ${passage.protected_by}${passage.protected_at ? ` em ${formatDate(passage.protected_at)}` : ""}.`));
    }
    if (passage.protection !== "track") box.append(choice("track", "Guardar só este trajeto", "Guarda o caminho desta aeronave. Ocupa pouco espaço."));
    if (passage.protection !== "airspace") box.append(choice("airspace", "Guardar tudo em volta", "Guarda também todas as outras aeronaves daquele período. Ocupa mais espaço."));
    if (passage.protection) box.append(choice(null, "Desfazer a proteção", "A passagem volta a seguir o prazo de exclusão do sistema."));
    box.append(note);
  }

  // --- Comparação ---

  #choose(passage, box) {
    const full = box.checked && this.chosen.size >= MAX_COMPARE;
    if (full) box.checked = false;
    else if (box.checked) this.chosen.set(passage.id, passage);
    else this.chosen.delete(passage.id);
    this.#showBar(full);
  }

  #showBar(full = false) {
    const count = this.chosen.size;
    this.bar.hidden = !count;
    this.compare.disabled = count < 2;
    setText(this.barText, full ? `O máximo é ${MAX_COMPARE} passagens. Desmarque uma para trocar.`
      : count === 1 ? "1 marcada. Marque outra para comparar." : `${count} marcadas para comparar`);
  }
}

// Recebe o contexto descrito em web/features.js.
export function mount(app) {
  if (app.user.level < app.LEVELS.research) return;
  const history = new History(app);
  app.addAction({ label: "Pesquisar", level: app.LEVELS.research, onClick: () => history.open() });
  app.addDetailAction({ label: "Passagens anteriores", level: app.LEVELS.research, onClick: (aircraft) => history.open(aircraft.hex) });
}
