import {
  agencyLabel, altClass, displayName, el, emergency, feet, hasPosition, icao, isNum, knots, planeSvg, pointPlane, setText, text,
} from "./format.js";

const byName = (a, b) => displayName(a).localeCompare(displayName(b), "pt-BR", { numeric: true }) || (a.hex < b.hex ? -1 : 1);
const byNumber = (get, dir) => (a, b) => {
  const [x, y] = [get(a), get(b)];
  if (isNum(x) && isNum(y)) return (x - y) * dir || byName(a, b);
  return isNum(x) - isNum(y) ? isNum(y) - isNum(x) : byName(a, b); // sem dado no fim
};
const SORTS = {
  name: byName,
  alt: byNumber((a) => (a.on_ground ? 0 : a.alt_ft), -1),
  speed: byNumber((a) => a.speed_kt, -1),
  recent: byNumber((a) => (isNum(a.seen_s) ? Math.floor(a.seen_s / 5) : null), 1),
  signal: byNumber((a) => a.rssi, -1),
};

export class ListView {
  constructor({ rows, scroll, empty, count, search, sort }, { onSelect }) {
    Object.assign(this, { rows, scroll, empty, count, search, sort, onSelect });
    this.items = new Map(); // hex -> nós da linha
    this.aircraft = [];
    this.selected = null;
    this.emptyText = "Aguardando dados do servidor…";
    this.pointerInside = false;
    this.filters = {
      helicopter: this.#filterButton("Helicópteros", (a) => a.kind === "helicopter"),
      agency: this.#filterButton("Segurança pública", (a) => Boolean(agencyLabel(a.agency))),
    };
    scroll.addEventListener("pointerenter", (e) => { this.pointerInside = e.pointerType === "mouse"; });
    scroll.addEventListener("pointerleave", () => { this.pointerInside = false; });
    search.addEventListener("input", () => this.render(true));
    sort.addEventListener("change", () => this.render(true));
    rows.addEventListener("keydown", (e) => this.#arrows(e));
  }

  #filterButton(label, match) {
    const button = el("button", "filter-toggle", label);
    button.type = "button";
    button.setAttribute("aria-pressed", "false");
    const filter = { button, match, active: false };
    button.addEventListener("click", () => {
      filter.active = !filter.active;
      button.setAttribute("aria-pressed", String(filter.active));
      this.render(true);
    });
    const tools = this.search.closest(".tools");
    if (tools) {
      tools.append(button);
    }
    return filter;
  }

  #arrows(e) {
    const step = { ArrowDown: 1, ArrowUp: -1 }[e.key];
    const row = e.target.closest("li");
    if (!step || !row) return;
    e.preventDefault();
    (step > 0 ? row.nextElementSibling : row.previousElementSibling)?.firstElementChild.focus();
  }

  update(aircraft) {
    this.aircraft = aircraft;
    this.render(false);
  }

  setEmptyText(value) {
    this.emptyText = value;
    this.#renderEmpty();
  }

  select(hex) {
    this.selected = hex;
    for (const [key, item] of this.items) this.#markSelected(key, item);
  }

  focusRow(hex) {
    const button = this.items.get(hex)?.button;
    button?.focus();
    return Boolean(button && document.activeElement === button);
  }

  #markSelected(hex, item) {
    if (hex === this.selected) item.button.setAttribute("aria-current", "true");
    else item.button.removeAttribute("aria-current");
  }

  render(force) {
    const query = this.search.value.trim().toLocaleLowerCase("pt-BR");
    const visible = this.aircraft.filter((a) => (!query
      || [a.flight, a.registration, a.type, a.hex, a.squawk].some((v) => text(v)?.toLocaleLowerCase("pt-BR").includes(query)))
      && Object.values(this.filters).every((filter) => !filter.active || filter.match(a)));
    const compare = SORTS[this.sort.value] ?? byName;
    visible.sort((a, b) => Boolean(emergency(b)) - Boolean(emergency(a)) || compare(a, b));

    // Linhas não mudam de lugar sob o ponteiro ou o foco. As novas entram no fim até a saída.
    const hold = !force && (this.pointerInside || this.rows.contains(document.activeElement));
    if (hold) {
      const place = new Map([...this.rows.children].map((node, i) => [node.dataset.hex, i]));
      visible.sort((a, b) => (place.get(a.hex) ?? Infinity) - (place.get(b.hex) ?? Infinity) || 0);
    }

    const top = this.scroll.scrollTop;
    const keep = new Set(visible.map((a) => a.hex));
    for (const [hex, item] of this.items) {
      if (keep.has(hex)) continue;
      if (item.li.contains(document.activeElement)) {
        const near = item.li.nextElementSibling ?? item.li.previousElementSibling;
        (near?.firstElementChild ?? this.search).focus({ preventScroll: true });
      }
      item.li.remove();
      this.items.delete(hex);
    }
    visible.forEach((a, i) => {
      const item = this.items.get(a.hex) ?? this.#create(a.hex);
      this.#fill(item, a);
      if (this.rows.children[i] !== item.li) this.rows.insertBefore(item.li, this.rows.children[i] ?? null);
    });
    if (this.scroll.scrollTop !== top) this.scroll.scrollTop = top;

    const total = this.aircraft.length;
    const mapped = this.aircraft.filter(hasPosition).length;
    setText(this.count, total ? `${total} ${total === 1 ? "aeronave" : "aeronaves"}, ${mapped} no mapa` : "Nenhuma aeronave");
    this.#renderEmpty();
  }

  #renderEmpty() {
    this.empty.hidden = this.items.size > 0;
    const query = this.search.value.trim();
    const filtered = Object.values(this.filters).some((filter) => filter.active);
    setText(this.empty, this.aircraft.length && (query || filtered)
      ? query ? `Nenhuma aeronave corresponde a “${query}”.` : "Nenhuma aeronave corresponde aos filtros."
      : this.emptyText);
  }

  #create(hex) {
    const li = el("li");
    li.dataset.hex = hex;
    const button = el("button", "row");
    button.type = "button";
    const svg = planeSvg();
    const [name, alt, about, speed] = ["name", "alt", "about", "speed"].map((c) => el("span", c));
    const flag = el("span", "flag");
    const agency = el("span", "badge");
    button.append(svg, name, alt, about, speed, flag, agency);
    button.addEventListener("click", () => this.onSelect(hex, button));
    li.append(button);
    const item = { li, button, svg, name, alt, about, speed, flag, agency };
    this.items.set(hex, item);
    this.#markSelected(hex, item);
    return item;
  }

  #fill(item, a) {
    const alarm = emergency(a);
    const located = hasPosition(a);
    const agency = agencyLabel(a.agency);
    item.button.className = `row ${altClass(a.alt_ft, a.on_ground)}${a.stale ? " stale" : ""}${alarm ? " alarm" : ""}${a.kind === "helicopter" ? " kind-helicopter" : ""}`;
    pointPlane(item.svg, a.track, a.kind);
    const name = displayName(a);
    setText(item.name, name);
    const trend = !a.on_ground && isNum(a.vrate_fpm) && Math.abs(a.vrate_fpm) >= 100 ? (a.vrate_fpm > 0 ? " ↑" : " ↓") : "";
    setText(item.alt, a.on_ground ? "no solo" : (feet(a.alt_ft) ?? "sem altitude") + trend);
    const about = [text(a.registration), text(a.type)].filter((v) => v && v !== name);
    if (!about.length) about.push(`ICAO ${icao(a)}`);
    setText(item.about, about.join(" · "));
    setText(item.speed, knots(a.speed_kt) ?? "");
    setText(item.agency, agency ?? "");
    item.agency.hidden = !agency;
    const flag = alarm ? `${text(a.squawk)}: ${alarm}` : !located ? "sem posição" : a.stale ? "posição antiga" : "";
    setText(item.flag, flag);
    item.flag.hidden = !flag;
  }
}
