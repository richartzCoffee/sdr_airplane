// Textos, cálculos do trajeto e download, usados pela pesquisa.
import { displayName, el, isNum, text } from "./format.js";
import { sessionEnded } from "./session.js";

const dateTime = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" });
const dateOnly = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short" });
const time = new Intl.DateTimeFormat("pt-BR", { timeStyle: "short" });
const timeSeconds = new Intl.DateTimeFormat("pt-BR", { timeStyle: "medium" });
const utc = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "medium", timeZone: "UTC" });

const at = (seconds) => new Date(seconds * 1000);
export const formatDateTime = (seconds) => dateTime.format(at(seconds));
export const formatDate = (seconds) => dateOnly.format(at(seconds));
export const formatTime = (seconds) => time.format(at(seconds));
export const formatSeconds = (seconds) => timeSeconds.format(at(seconds));
export function formatUtcSpan(start, end) {
  const [from, to] = [start, end].map((seconds) => utc.format(at(seconds)));
  const [day, clock] = to.split(", ");
  return `${from} a ${from.startsWith(day) ? clock : to} UTC`;
}
export const formatSpan = (start, end) => `${formatDateTime(start)} às ${formatDate(start) === formatDate(end) ? formatTime(end) : formatDateTime(end)}`;

export function duration(seconds, exact = false) {
  const total = Math.max(0, Math.round(seconds));
  const [h, m, s] = [Math.floor(total / 3600), Math.floor((total % 3600) / 60), total % 60];
  if (exact) return [h && `${h} h`, (h || m) && `${m} min`, `${s} s`].filter(Boolean).join(" ");
  if (total < 60) return "menos de 1 min";
  return [h && `${h} h`, (m || !h) && `${m} min`].filter(Boolean).join(" ");
}

// Matrícula e modelo, sem repetir o nome.
export function about(passage, info = null) {
  const registration = text(passage.registration) ?? text(info?.registration);
  const model = text(info?.model) ?? text(passage.type) ?? text(info?.type);
  return [registration, model].filter((v) => v && v !== displayName(passage)).join(" · ");
}

export function routeText(route) {
  const place = (code, name) => [text(name), text(code) && `(${text(code)})`].filter(Boolean).join(" ");
  const from = place(route?.origin_icao, route?.origin_name);
  const to = place(route?.destination_icao, route?.destination_name);
  return from || to ? `${from || "origem não informada"} → ${to || "destino não informado"}` : null;
}

// TypeError: o pedido não chegou ao servidor, e o texto do navegador vem em inglês.
export const reason = (error) => (error instanceof TypeError ? "O servidor não respondeu." : error.message);

export function button(label, className, onClick) {
  const node = el("button", className, label);
  node.type = "button";
  node.addEventListener("click", onClick);
  return node;
}

// Um trajeto que cruza a longitude 180 continua além dela, em vez de riscar o mapa inteiro.
// near: longitude de referência, para que trajetos comparados fiquem na mesma cópia do mapa.
export function unwrap(points, near = null) {
  let last = near;
  return points.map((point) => {
    const lon = last === null ? point.lon : point.lon + 360 * Math.round((last - point.lon) / 360);
    last = lon;
    return { ...point, lon };
  });
}

// Situação no instante t. null: antes, depois ou durante uma falha de recepção.
export function sampleAt(points, t) {
  let low = 0;
  let high = points.length - 1;
  if (high < 0 || t < points[0].ts || t > points[high].ts) return null;
  while (low < high) {
    const middle = (low + high + 1) >> 1;
    if (points[middle].ts <= t) low = middle;
    else high = middle - 1;
  }
  const [a, b] = [points[low], points[low + 1]];
  if (!b || a.ts === t) return a;
  if (b.gap) return null;
  const part = (t - a.ts) / (b.ts - a.ts);
  const mix = (key) => (isNum(a[key]) && isNum(b[key]) ? a[key] + (b[key] - a[key]) * part : a[key]);
  return { ...a, ts: t, lat: mix("lat"), lon: mix("lon"), alt_ft: mix("alt_ft"), speed_kt: mix("speed_kt") };
}

export function save(blob, name) {
  const link = el("a");
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
}

export async function saveExport(ids, format, name) {
  const response = await fetch(`/api/passages/export?ids=${ids.join(",")}&format=${format}`, { cache: "no-store" });
  if (response.status === 401) sessionEnded();
  if (!response.ok) {
    const data = await response.json().catch(() => null);
    throw new Error(data?.error ?? `O servidor respondeu com o código ${response.status}.`);
  }
  save(await response.blob(), name);
}

export function fileName(passages, extension) {
  const [first] = passages;
  const clean = displayName(first).replace(/[^A-Za-z0-9-]/g, "").slice(0, 12) || first.hex.replace(/\W/g, "");
  const stamp = at(first.start).toISOString().slice(0, 16).replace(/[-:]/g, "").replace("T", "-");
  return `${passages.length > 1 ? `comparacao-${passages.length}` : `trajeto-${clean}`}-${stamp}-UTC.${extension}`;
}
