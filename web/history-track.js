// Janela do trajeto de uma passagem, ou da comparação de até 10.
import { ALT_BANDS, altitudeFull, displayName, el, setText, speedFull } from "./format.js";
import { TrackChart } from "./history-chart.js";
import { TrackMap } from "./history-map.js";
import { picture } from "./history-png.js";
import { about, button, duration, fileName, formatSeconds, formatSpan, reason, routeText, sampleAt, save, saveExport, unwrap } from "./history-util.js";

const DASHES = [undefined, "14 6", "6 5", "16 5 4 5", "20 5 4 5 4 5"];
const FORMATS = [
  ["Imagem (PNG)", "png"],
  ["Planilha (CSV)", "csv"],
  ["Google Earth (KML)", "kml"],
  ["Outros mapas (GeoJSON)", "geojson"],
];

function swatch(cls, dash) {
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
  svg.setAttribute("class", "history-swatch");
  svg.setAttribute("viewBox", "0 0 44 10");
  svg.setAttribute("aria-hidden", "true");
  const line = document.createElementNS("http://www.w3.org/2000/svg", "path");
  line.setAttribute("d", "M0 5h44");
  line.setAttribute("class", cls);
  if (dash) line.setAttribute("stroke-dasharray", dash);
  svg.append(line);
  return svg;
}

export class TrackView {
  // onGo(ts, passage): voltar a um instante no mapa principal.
  constructor(app, onGo) {
    this.app = app;
    this.onGo = onGo;
    this.request = 0;
    this.tracks = [];

    const dialog = this.dialog = el("dialog", "history-dialog history-track");
    dialog.setAttribute("aria-labelledby", "history-track-title");
    dialog.addEventListener("keydown", (e) => { if (e.key === "Escape") e.stopPropagation(); });
    dialog.addEventListener("close", () => { this.request += 1; });

    this.title = el("h2", "", "Trajeto");
    this.title.id = "history-track-title";
    const head = el("div", "history-head");
    head.append(this.title, button("Fechar", "action", () => dialog.close()));

    this.note = el("p", "history-note");
    this.note.setAttribute("role", "status");
    this.retry = button("Tentar de novo", "action", () => this.open(this.passages));
    this.content = el("div", "history-track-content");

    this.mapBox = el("div", "history-map");
    this.mapBox.setAttribute("role", "region");
    this.mapBox.setAttribute("aria-label", "Mapa do trajeto");
    this.readout = el("p", "history-readout");
    this.chartBox = el("div");
    this.chart = new TrackChart(this.chartBox, (seconds) => this.#point(seconds));
    const chartArea = el("div", "history-chart-area");
    chartArea.append(this.readout, this.chartBox);

    this.cards = el("ul", "history-cards");
    this.legend = el("ul", "history-legend");
    this.exports = el("div", "history-buttons");
    for (const [label, format] of FORMATS) this.exports.append(button(label, "action", (e) => this.#export(format, e.currentTarget)));
    this.exportNote = el("p", "note");
    this.exportNote.setAttribute("role", "status");
    this.mapNote = el("p", "note", "Parte do fundo do mapa não carregou. O trajeto não é afetado.");
    const side = el("div", "history-side");
    this.legendTitle = el("h3", "", "Legenda");
    side.append(
      this.cards, this.legendTitle, this.legend, this.mapNote,
      el("h3", "", "Baixar"), this.exports, this.exportNote,
      el("p", "note", "O trajeto é o caminho captado pela antena, com precisão de até 60 m. A rota provável é estimada pelo indicativo: não é plano de voo."),
    );
    this.content.append(this.mapBox, chartArea, side);
    dialog.append(head, this.note, this.retry, this.content);
    document.getElementById("panels").append(dialog);
  }

  async open(passages) {
    this.passages = passages;
    const mine = ++this.request;
    if (!this.dialog.open) this.dialog.showModal();
    setText(this.title, passages.length > 1 ? `Comparação de ${passages.length} passagens` : `Trajeto de ${displayName(passages[0])}`);
    this.#say("Carregando o trajeto…");
    this.content.hidden = true;
    const answers = await Promise.allSettled(passages.map(({ id }) => this.app.api("GET", `/api/passages/${id}`)));
    if (mine !== this.request) return;
    const failed = answers.filter(({ status }) => status === "rejected");
    if (failed.length === answers.length) {
      this.#say(`Não foi possível carregar o trajeto. ${reason(failed[0].reason)}`, true);
      return;
    }
    let near = null;
    this.tracks = answers.flatMap(({ value }, i) => {
      if (!value) return [];
      const points = unwrap(value.points, near);
      near ??= points[0]?.lon ?? null;
      return [{ ...value, points, number: i + 1, cls: `history-n${i + 1}`, dash: DASHES[i % DASHES.length] }];
    });
    const located = this.tracks.some(({ points }) => points.length);
    const empty = this.tracks.filter(({ points }) => !points.length).length;
    this.#say([
      failed.length && `${failed.length} de ${answers.length} passagens não puderam ser carregadas.`,
      !located ? "A aeronave foi captada, mas não enviou a posição. Não há trajeto para mostrar."
        : empty && `${empty} sem posição captada: não aparecem no mapa.`,
    ].filter(Boolean).join(" "), failed.length > 0);
    this.content.hidden = false;
    this.mapBox.hidden = this.legend.hidden = this.legendTitle.hidden = !located;
    this.readout.hidden = !located;
    this.exports.firstChild.disabled = !located;
    this.mapNote.hidden = true;
    setText(this.exportNote, "");
    this.#showCards();
    this.#showLegend();
    this.map ??= new TrackMap(this.mapBox, (ok) => { this.mapNote.hidden = ok; });
    this.map.draw(this.tracks);
    this.chart.setTracks(this.tracks);
    this.chart.move(0);
    this.content.scrollTop = 0;
  }

  #say(message, retry = false) {
    setText(this.note, message);
    this.note.hidden = !message;
    this.retry.hidden = !retry;
  }

  #showCards() {
    const single = this.tracks.length === 1;
    this.cards.replaceChildren(...this.tracks.map((track) => {
      const { passage, info, route } = track;
      const card = el("li", "history-card");
      const name = el("p", "history-name", single ? displayName(passage) : `${track.number}. ${displayName(passage)}`);
      if (!single) name.prepend(swatch(track.cls, track.dash));
      card.append(name);
      const add = (content, className = "") => { if (content) card.append(el("p", className, content)); };
      add(about(passage, info));
      add(`${formatSpan(passage.start, passage.end)} · ${duration(passage.end - passage.start)}`, "note");
      if (routeText(route)) add(`Rota provável, estimada: ${routeText(route)}`, "note");
      if (passage.simulated) add("Dados simulados", "note");
      track.values = el("p", "history-values");
      if (!single) card.append(track.values);
      track.go = button("Voltar a este momento", single ? "action history-primary" : "action", () => {
        this.onGo(this.#instant(track), passage);
      });
      card.append(track.go);
      return card;
    }));
  }

  #showLegend() {
    const single = this.tracks.length === 1;
    const item = (sign, label) => {
      const row = el("li");
      row.append(sign, el("span", "", label));
      return row;
    };
    const rows = [];
    if (single) {
      const bands = [{ cls: "alt-ground", label: "no solo" }, ...ALT_BANDS.map((b) => ({ cls: b.cls, label: `${b.label.replace("<", "até ").replace(">", "acima de ")} mil pés` }))];
      rows.push(...bands.map(({ cls, label }) => item(swatch(cls), label)));
      if (this.tracks[0].points.some((p) => !p.on_ground && p.alt_ft === null)) rows.push(item(swatch("alt-none"), "altitude não informada"));
    } else {
      rows.push(item(el("span", "history-flag start", "1"), "Início"), item(el("span", "history-flag end", "1"), "Fim"));
    }
    if (this.tracks.some(({ points }) => points.some((p) => p.gap))) rows.push(item(swatch("history-gap", "2 7"), "Sem sinal: caminho desconhecido"));
    this.legend.replaceChildren(...rows);
  }

  // Instante escolhido no gráfico. O trajeto pode começar depois do primeiro sinal.
  #instant({ points, passage }) {
    if (!points.length) return passage.start;
    return Math.min(points[0].ts + this.chart.at, points.at(-1).ts);
  }

  #point(seconds) {
    const single = this.tracks.length === 1;
    const said = [];
    this.tracks.forEach((track, i) => {
      if (!track.points.length) return;
      const ts = track.points[0].ts + seconds;
      const over = ts > track.points.at(-1).ts + 0.001;
      const sample = over ? null : sampleAt(track.points, Math.min(ts, track.points.at(-1).ts));
      this.map.point(i, track, sample);
      const values = sample
        ? [sample.on_ground ? "no solo" : altitudeFull(sample.alt_ft) ?? "altitude não informada", speedFull(sample.speed_kt)].filter(Boolean).join(" · ")
        : over ? "já tinha saído do alcance" : "sem sinal neste instante";
      setText(track.values, values);
      said.push(single ? `${formatSeconds(ts)} · ${values}` : `${displayName(track.passage)}: ${values}`);
    });
    const time = single ? "" : `${duration(seconds, true)} desde o início de cada passagem`;
    setText(this.readout, single ? said[0] ?? "" : time);
    this.chart.describe([time, ...said].filter(Boolean).join(". "));
  }

  async #export(format, pressed) {
    const mine = this.request;
    const passages = this.tracks.map(({ passage }) => passage);
    const name = fileName(passages, format);
    pressed.disabled = true;
    setText(this.exportNote, "Preparando o arquivo…");
    let message = "Arquivo pronto. Confira os downloads do navegador.";
    try {
      if (format === "png") {
        const { blob, missing } = await picture(this.map, this.tracks);
        save(blob, name);
        if (missing) message = "Imagem pronta, mas parte do fundo do mapa não tinha carregado.";
      } else {
        await saveExport(passages.map(({ id }) => id), format, name);
      }
    } catch (error) {
      message = `Não foi possível criar o arquivo. ${reason(error)}`;
    } finally {
      pressed.disabled = false;
    }
    if (mine !== this.request) return;
    setText(this.exportNote, message);
    if (document.activeElement === document.body) pressed.focus(); // desativar o botão tirou o foco
  }
}
