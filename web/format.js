// Funções puras de formatação. Dado ausente ou inválido vira null, nunca "undefined" ou "NaN".

export const MISSING = "não informado";
export const EMERGENCY = {
  7500: "interferência ilícita",
  7600: "falha de comunicação",
  7700: "emergência geral",
};
export const AGENCY = {
  police: "Polícia",
  fire: "Bombeiros",
  security: "Segurança pública",
};

// Faixas de altitude em pés. As cores ficam em style.css (.alt-N).
export const ALT_BANDS = [
  { max: 5000, cls: "alt-1", label: "<5" },
  { max: 10000, cls: "alt-2", label: "5–10" },
  { max: 20000, cls: "alt-3", label: "10–20" },
  { max: 30000, cls: "alt-4", label: "20–30" },
  { max: Infinity, cls: "alt-5", label: ">30" },
];

const integer = new Intl.NumberFormat("pt-BR", { maximumFractionDigits: 0 });
const decimal = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const degrees = new Intl.NumberFormat("pt-BR", { minimumFractionDigits: 4, maximumFractionDigits: 4 });
const WINDS = ["N", "NE", "L", "SE", "S", "SO", "O", "NO"];

export const isNum = (v) => typeof v === "number" && Number.isFinite(v);

export function text(v) {
  if (isNum(v)) return String(v);
  return typeof v === "string" && v.trim() ? v.trim() : null;
}

// -0 apareceria como "-0".
const int = (v) => integer.format(Math.round(v) || 0);

export const feet = (v) => (isNum(v) ? `${int(v)} pés` : null);
export const knots = (v) => (isNum(v) ? `${int(v)} nós` : null);
export const altitudeFull = (v) => (isNum(v) ? `${int(v)} pés (${int(v * 0.3048)} m)` : null);
export const speedFull = (v) => (isNum(v) ? `${int(v)} nós (${int(v * 1.852)} km/h)` : null);
export const signal = (v) => (isNum(v) ? `${decimal.format(v)} dBFS` : null);

export function heading(v) {
  if (!isNum(v)) return null;
  const d = ((v % 360) + 360) % 360;
  return `${int(d) === "360" ? "0" : int(d)}° (${WINDS[Math.round(d / 45) % 8]})`;
}

export function verticalRate(v) {
  if (!isNum(v)) return null;
  if (Math.abs(v) < 100) return "nivelada";
  return `${v > 0 ? "subindo" : "descendo"} ${int(Math.abs(v))} pés/min`;
}

export function ago(seconds) {
  if (!isNum(seconds)) return null;
  const s = Math.max(0, Math.floor(seconds));
  if (s < 60) return `há ${s} s`;
  if (s < 3600) return `há ${Math.floor(s / 60)} min`;
  if (s < 86400) return `há ${Math.floor(s / 3600)} h`;
  return `há ${Math.floor(s / 86400)} d`;
}

export function hasPosition(a) {
  return isNum(a.lat) && isNum(a.lon) && Math.abs(a.lat) <= 90 && Math.abs(a.lon) <= 180;
}

export const position = (a) =>
  hasPosition(a) ? `${degrees.format(a.lat)}; ${degrees.format(a.lon)}` : null;

export function isoDate(v) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(text(v) ?? "");
  if (!m) return null;
  const t = new Date();
  const today = [t.getFullYear(), t.getMonth() + 1, t.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
  return `${m[3]}/${m[2]}/${m[1]}${m[0] < today ? " (vencido)" : ""}`;
}

export function httpsUrl(v) {
  try {
    const url = new URL(v);
    return url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

export const icao = (a) => a.hex.toUpperCase();
export const displayName = (a) => text(a.flight) ?? text(a.registration) ?? icao(a);
export const emergency = (a) => EMERGENCY[text(a.squawk)] ?? null;
export const agencyLabel = (value) => AGENCY[value] ?? null;

export function altClass(alt, onGround = false) {
  if (onGround) return "alt-ground";
  if (!isNum(alt)) return "alt-none";
  return ALT_BANDS.find((b) => alt < b.max).cls;
}

// Escreve só quando muda: preserva a seleção de texto e evita trabalho do navegador.
export function setText(node, value) {
  if (node.textContent !== value) node.textContent = value;
}

export function el(tag, className, content) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (content !== undefined) node.textContent = content;
  return node;
}

const SVG = "http://www.w3.org/2000/svg";
const PLANE = "M12 1.5c.9 0 1.5 1.2 1.5 2.8V9l8.5 5.2v2.2l-8.5-2.6v4.9l2.7 2v1.8L12 21.4l-4.2 1.1v-1.8l2.7-2v-4.9L2 16.4v-2.2L10.5 9V4.3c0-1.6.6-2.8 1.5-2.8z";
// Corpo com cauda e as pás em X.
const HELICOPTER = "M12 4c2.3 0 3.8 2.6 3.8 6 0 3.300-1.200 5.400-2.500 6.200l-.1 4.800h2.300v2.200H8.500V21h2.300l-.1-4.800C9.400 15.400 8.200 13.300 8.200 10c0-3.400 1.500-6 3.800-6zM2 2.8L3.8 1 22 19.2 20.2 21zM22 2.8L3.8 21 2 19.2 20.2 1z";
const DOT = "M12 6a6 6 0 1 0 0 12 6 6 0 0 0 0-12z"; // proa desconhecida

export function planeSvg() {
  const svg = document.createElementNS(SVG, "svg");
  svg.setAttribute("viewBox", "0 0 24 24");
  svg.setAttribute("aria-hidden", "true");
  for (const cls of ["halo", "body"]) {
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("class", cls);
    svg.append(path);
  }
  return svg;
}

export function pointPlane(svg, track, kind = null) {
  const key = isNum(track) ? String(Math.round(track)) : "none";
  const kindKey = kind ?? "";
  if (svg.dataset.track === key && svg.dataset.kind === kindKey) return;
  svg.dataset.track = key;
  svg.dataset.kind = kindKey;
  const shape = kind === "helicopter" ? HELICOPTER : key === "none" ? DOT : PLANE;
  for (const path of svg.children) path.setAttribute("d", shape);
  svg.style.transform = key === "none" ? "" : `rotate(${key}deg)`;
}
