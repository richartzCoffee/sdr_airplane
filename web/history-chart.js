// Gráfico de altitude e velocidade no tempo. O instante escolhido, por ponteiro ou teclado, aparece também no mapa.
import { el, isNum } from "./format.js";
import { duration, formatSeconds, formatTime } from "./history-util.js";

const NS = "http://www.w3.org/2000/svg";
const LEFT = 52;
const RIGHT = 12;
const PLOTS = [
  { key: "alt_ft", title: "Altitude (pés)", top: 22, height: 96 },
  { key: "speed_kt", title: "Velocidade (nós)", top: 148, height: 72 },
];
const HEIGHT = 246;
const TIME_STEPS = [10, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
const number = new Intl.NumberFormat("pt-BR");

function draw(tag, attributes, content) {
  const node = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attributes)) if (value !== undefined) node.setAttribute(key, value);
  if (content !== undefined) node.textContent = content;
  return node;
}

function niceStep(range, count) {
  const raw = range / count;
  const power = 10 ** Math.floor(Math.log10(raw));
  return [1, 2, 5, 10].find((n) => n * power >= raw) * power;
}

export class TrackChart {
  // onMove(segundos desde o início)
  constructor(root, onMove) {
    this.root = root;
    this.onMove = onMove;
    this.tracks = [];
    this.at = 0;
    this.span = 0;
    root.classList.add("history-chart");
    root.tabIndex = 0;
    root.setAttribute("role", "slider");
    root.setAttribute("aria-label", "Instante do trajeto. Use as setas para percorrer.");
    root.setAttribute("aria-valuemin", "0");
    const follow = (e) => {
      const box = root.getBoundingClientRect();
      this.move(((e.clientX - box.left - LEFT) / (box.width - LEFT - RIGHT)) * this.span);
    };
    root.addEventListener("pointerdown", follow);
    root.addEventListener("pointermove", follow);
    root.addEventListener("keydown", (e) => {
      const step = Math.max(1, this.span / 100);
      const to = {
        ArrowRight: this.at + step, ArrowUp: this.at + step, ArrowLeft: this.at - step, ArrowDown: this.at - step,
        PageUp: this.at + step * 10, PageDown: this.at - step * 10, Home: 0, End: this.span,
      }[e.key];
      if (to === undefined) return;
      e.preventDefault();
      this.move(to);
    });
    new ResizeObserver(() => this.#draw()).observe(root);
  }

  setTracks(tracks) {
    this.tracks = tracks.filter((track) => track.points.length);
    this.start = this.tracks.length === 1 ? this.tracks[0].points[0].ts : null; // null: comparação, no tempo desde o início
    this.span = Math.max(0, ...this.tracks.map(({ points }) => points.at(-1).ts - points[0].ts));
    this.root.hidden = !this.tracks.length;
    this.root.setAttribute("aria-valuemax", String(Math.round(this.span)));
    this.#draw();
  }

  // text: situação no instante, para leitores de tela.
  describe(text) {
    this.root.setAttribute("aria-valuetext", text);
  }

  move(seconds) {
    this.at = Math.min(Math.max(seconds, 0), this.span);
    this.root.setAttribute("aria-valuenow", String(Math.round(this.at)));
    this.#placeCursor();
    this.onMove(this.at);
  }

  #x(seconds) {
    return LEFT + (this.span ? seconds / this.span : 0) * (this.width - LEFT - RIGHT);
  }

  #placeCursor() {
    const x = this.#x(this.at);
    this.cursor?.setAttribute("x1", x);
    this.cursor?.setAttribute("x2", x);
  }

  #draw() {
    this.width = this.root.clientWidth;
    if (!this.width || !this.tracks.length) return;
    const svg = draw("svg", { width: this.width, height: HEIGHT, "aria-hidden": "true" });
    for (const plot of PLOTS) this.#plot(svg, plot);
    this.#timeAxis(svg);
    this.cursor = draw("line", { class: "history-chart-cursor", y1: PLOTS[0].top, y2: PLOTS[1].top + PLOTS[1].height });
    svg.append(this.cursor);
    this.root.replaceChildren(svg);
    this.#placeCursor();
  }

  #plot(svg, { key, title, top, height }) {
    const values = this.tracks.flatMap(({ points }) => points.map((p) => p[key]).filter(isNum));
    svg.append(draw("text", { class: "history-chart-title", x: 0, y: top - 8 }, title));
    if (!values.length) {
      svg.append(draw("text", { x: LEFT, y: top + height / 2 }, "Sem dados"));
      return;
    }
    // Laço em vez de Math.max(...): um trajeto longo passaria do limite de argumentos.
    const high = values.reduce((a, b) => Math.max(a, b), 10);
    const low = values.reduce((a, b) => Math.min(a, b), 0);
    const step = niceStep(high - low, 3);
    const [bottom, ceiling] = [Math.floor(low / step) * step, Math.ceil(high / step) * step];
    const y = (value) => top + height - ((value - bottom) / (ceiling - bottom)) * height;
    for (let value = bottom; value <= ceiling; value += step) {
      svg.append(
        draw("line", { class: "history-chart-grid", x1: LEFT, x2: this.width - RIGHT, y1: y(value), y2: y(value) }),
        draw("text", { x: LEFT - 6, y: y(value) + 4, "text-anchor": "end" }, number.format(value)),
      );
    }
    for (const track of this.tracks) {
      const first = track.points[0].ts;
      let path = "";
      let open = false;
      for (const point of track.points) {
        if (point.gap || !isNum(point[key])) open = false;
        if (!isNum(point[key])) continue;
        const spot = `${this.#x(point.ts - first).toFixed(1)} ${y(point[key]).toFixed(1)}`;
        path += open ? `L${spot}` : `M${spot}h0`; // h0: um ponto isolado também aparece
        open = true;
      }
      const single = this.start !== null;
      svg.append(draw("path", { class: `history-chart-line ${single ? "" : track.cls}`, d: path, "stroke-dasharray": single ? undefined : track.dash }));
    }
  }

  #timeAxis(svg) {
    const y = PLOTS[1].top + PLOTS[1].height + 18;
    const slots = Math.max(2, Math.floor((this.width - LEFT) / 90));
    const step = TIME_STEPS.find((s) => this.span / s <= slots) ?? Math.ceil(this.span / slots / 86400) * 86400;
    // Marcas em horas redondas do fuso local.
    const origin = this.start === null ? 0 : this.start - new Date(this.start * 1000).getTimezoneOffset() * 60;
    for (let t = Math.ceil(origin / step) * step - origin; t <= this.span; t += step) {
      const x = this.#x(t);
      const label = this.start === null ? (t ? duration(t, step < 60) : "início") : (step < 60 ? formatSeconds : formatTime)(this.start + t);
      svg.append(
        draw("line", { class: "history-chart-grid", x1: x, x2: x, y1: PLOTS[1].top + PLOTS[1].height, y2: PLOTS[1].top + PLOTS[1].height + 5 }),
        draw("text", { x: Math.min(x, this.width - 24), y, "text-anchor": "middle" }, label),
      );
    }
  }
}
