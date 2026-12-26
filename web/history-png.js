// Imagem do mapa mostrado na tela, com os dados do voo. Usa só as imagens já carregadas.
import { ALT_BANDS, displayName, feet, isNum, text } from "./format.js";
import { runs } from "./history-map.js";
import { about, duration, formatUtcSpan, routeText } from "./history-util.js";

const PAD = 14;
const LINE = 19;
const FONT = '"Chakra Petch", system-ui, sans-serif';
const CONTROL = /[\u0000-\u001f\u007f-\u009f\u200b-\u200f\u2028-\u202e\u2066-\u2069]/g;

function color(name, cls = "") {
  const probe = document.createElement("i");
  probe.className = cls;
  document.body.append(probe);
  const value = getComputedStyle(probe).getPropertyValue(name).trim();
  probe.remove();
  return value;
}

function wrap(g, content, width) {
  const lines = [""];
  for (let word of content.replace(CONTROL, "").split(" ")) {
    while (g.measureText(word).width > width) { // texto sem espaços
      let n = word.length;
      while (n > 1 && g.measureText(word.slice(0, n)).width > width) n = Math.floor(n * 0.9);
      lines.push(word.slice(0, n));
      word = word.slice(n);
    }
    const joined = lines.at(-1) ? `${lines.at(-1)} ${word}` : word;
    if (g.measureText(joined).width <= width) lines[lines.length - 1] = joined;
    else lines.push(word);
  }
  return lines.filter(Boolean);
}

function altitudes({ min_alt: low, max_alt: high }) {
  if (!isNum(low) || !isNum(high)) return null;
  return low === high ? feet(low) : `de ${feet(low)} a ${feet(high)}`;
}

function captions(tracks) {
  const single = tracks.length === 1;
  const lines = [];
  for (const { passage, info, route, number, cls, dash } of tracks) {
    const name = [displayName(passage), about(passage, info)].filter(Boolean).join(" · ");
    const time = `${formatUtcSpan(passage.start, passage.end)} (${duration(passage.end - passage.start)})`;
    if (single) {
      lines.push({ text: name, bold: true }, { text: time });
      if (altitudes(passage)) lines.push({ text: `Altitude ${altitudes(passage)}` });
    } else {
      lines.push({ text: `${number}. ${name} · ${time}`, key: cls, dash });
    }
    if (routeText(route)) lines.push({ text: `Rota estimada pelo indicativo, não é plano de voo: ${routeText(route)}`, muted: true });
  }
  if (tracks.some(({ passage }) => passage.simulated)) lines.push({ text: "DADOS SIMULADOS: não são aeronaves reais.", bold: true });
  if (tracks.some(({ points }) => points.some((p) => p.gap))) lines.push({ text: "Linha pontilhada: sem sinal, caminho desconhecido.", muted: true });
  lines.push({ text: "Trajeto captado por ADS-B, com precisão de até 60 m. Não use para navegação.", muted: true });
  return lines;
}

function drawMap(g, trackMap, tracks, width, height, scale) {
  const { map } = trackMap;
  const box = map.getContainer().getBoundingClientRect();
  g.fillStyle = color("--map-bg");
  g.fillRect(0, 0, width, height);
  // Em outra tela, para aplicar o filtro de uma vez, sem emendas entre as imagens.
  const base = document.createElement("canvas");
  base.width = width * scale;
  base.height = height * scale;
  const b = base.getContext("2d");
  b.scale(scale, scale);
  let missing = false;
  for (const tile of map.getPane("tilePane").querySelectorAll("img")) {
    const place = tile.getBoundingClientRect();
    if (place.right <= box.left || place.left >= box.right || place.bottom <= box.top || place.top >= box.bottom) continue;
    if (tile.complete && tile.naturalWidth) b.drawImage(tile, place.left - box.left, place.top - box.top, place.width, place.height);
    else missing = true;
  }
  g.save();
  const canFilter = "filter" in g;
  if (canFilter) g.filter = getComputedStyle(map.getPane("tilePane")).filter;
  else g.globalAlpha = 0.35; // Safari antigo: só escurece
  g.drawImage(base, 0, 0, width, height);
  g.restore();

  const single = tracks.length === 1;
  // latLngToContainerPoint arredonda para pixels inteiros, o que apareceria na imagem ampliada.
  const origin = map.getPixelOrigin();
  const spot = (place) => map.layerPointToContainerPoint(map.project(place).subtract(origin));
  const line = (points, stroke, weight, dash) => {
    g.beginPath();
    points.map(spot).forEach(({ x, y }, i) => (i ? g.lineTo(x, y) : g.moveTo(x, y)));
    g.strokeStyle = stroke;
    g.lineWidth = weight;
    g.setLineDash(dash ? dash.split(" ").map(Number) : []);
    g.stroke();
    g.setLineDash([]);
  };
  g.lineJoin = g.lineCap = "round";
  const outline = color("--outline");
  for (const track of tracks) {
    const parts = runs(track, single);
    for (const part of parts) if (!part.gap) line(part.points, outline, 6);
    for (const part of parts) {
      if (part.gap) line(part.points, color("--ink"), 2, "2 7");
      else line(part.points, color(single ? "--alt" : "--track", part.cls), 3, single ? "" : track.dash);
    }
  }
  g.font = `600 12px ${FONT}`;
  g.textBaseline = "middle";
  g.textAlign = "center";
  for (const { points, number, cls } of tracks) {
    if (!points.length) continue;
    for (const [point, end] of [[points.at(-1), true], [points[0], false]]) {
      const { x, y } = spot([point.lat, point.lon]);
      const label = single ? (end ? "Fim" : "Início") : String(number);
      const half = Math.max(10, g.measureText(label).width / 2 + 6);
      g.beginPath();
      if (end) g.rect(x - half, y - 10, half * 2, 20);
      else g.roundRect(x - half, y - 10, half * 2, 20, 10);
      g.fillStyle = color("--sunken");
      g.fill();
      g.lineWidth = 2;
      g.strokeStyle = single ? color("--accent") : color("--track", cls);
      g.stroke();
      g.fillStyle = color("--ink");
      g.fillText(label, x, y + 1);
    }
  }
  return missing;
}

// Em imagem estreita, o título ocupa a linha de cima.
function drawLegend(g, x, y, narrow) {
  g.font = `400 12px ${FONT}`;
  g.fillStyle = color("--ink");
  g.fillText("Altitude em mil pés", x, y);
  let left = narrow ? x : x + g.measureText("Altitude em mil pés").width + 12;
  if (narrow) y += LINE;
  for (const { cls, label } of [{ cls: "alt-ground", label: "solo" }, ...ALT_BANDS]) {
    g.fillStyle = color("--alt", cls);
    g.fillRect(left, y - 5, 14, 9);
    g.fillStyle = color("--ink");
    g.fillText(label, left + 18, y);
    left += 28 + g.measureText(label).width;
  }
}

// Devolve {blob, missing}. missing: parte do fundo ainda não carregou.
export async function picture(trackMap, tracks) {
  const { x: width, y: mapHeight } = trackMap.map.getSize();
  const scale = Math.max(2, Math.ceil(1200 / width));
  const canvas = document.createElement("canvas");
  const g = canvas.getContext("2d");
  const single = tracks.length === 1;
  const font = (line) => `${line.bold ? 700 : 400} ${line.bold ? 16 : 13}px ${FONT}`;
  await document.fonts.load(`700 16px ${FONT}`);

  const lines = captions(tracks).flatMap((line) => {
    g.font = font(line);
    const indent = line.key ? 44 : 0;
    return wrap(g, text(line.text) ?? "", width - PAD * 2 - indent).map((part, i) => ({ ...line, text: part, indent, key: i ? null : line.key }));
  });
  const narrow = width < 480;
  const legendLines = single ? (narrow ? 2 : 1) : 0;
  const height = mapHeight + PAD * 2 + LINE * (lines.length + 1 + legendLines);
  canvas.width = width * scale;
  canvas.height = height * scale;
  g.scale(scale, scale);
  g.fillStyle = color("--surface");
  g.fillRect(0, 0, width, height);
  g.save();
  g.beginPath();
  g.rect(0, 0, width, mapHeight);
  g.clip();
  const missing = drawMap(g, trackMap, tracks, width, mapHeight, scale);
  g.restore();

  g.textAlign = "left";
  g.textBaseline = "middle";
  let y = mapHeight + PAD + LINE / 2;
  if (single) drawLegend(g, PAD, y, narrow);
  y += LINE * legendLines;
  for (const line of lines) {
    if (line.key) {
      g.beginPath();
      g.moveTo(PAD, y);
      g.lineTo(PAD + 36, y);
      g.lineWidth = 3;
      g.lineCap = "butt";
      g.strokeStyle = color("--track", line.key);
      g.setLineDash(line.dash ? line.dash.split(" ").map(Number) : []);
      g.stroke();
      g.setLineDash([]);
    }
    g.font = font(line);
    g.fillStyle = color(line.muted ? "--muted" : "--ink");
    g.fillText(line.text, PAD + line.indent, y);
    y += LINE;
  }
  g.font = `400 13px ${FONT}`;
  g.fillStyle = color("--ink");
  g.fillText("© OpenStreetMap contributors", PAD, y);
  const blob = await new Promise((done) => canvas.toBlob(done, "image/png"));
  if (!blob) throw new Error("O navegador não conseguiu criar a imagem.");
  return { blob, missing };
}
