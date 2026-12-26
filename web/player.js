// Gravação, lista de gravações e controles de reprodução.
import { api as request } from "./features.js";
import { el, isNum, setText } from "./format.js";

const ERROR_MS = 20000;
const $ = (id) => document.getElementById(id);
const dateTime = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "medium" });
const clock = new Intl.DateTimeFormat("pt-BR", { timeStyle: "medium" });

export const formatInstant = (seconds) => dateTime.format(new Date(seconds * 1000));

function duration(seconds) {
  const total = Math.max(0, Math.round(seconds));
  const [h, m, s] = [Math.floor(total / 3600), Math.floor((total % 3600) / 60), total % 60];
  const two = (n) => String(n).padStart(2, "0");
  return h ? `${h}:${two(m)}:${two(s)}` : `${m}:${two(s)}`;
}

function size(bytes) {
  if (bytes < 1000) return `${bytes} bytes`;
  const [value, unit] = bytes < 1e6 ? [bytes / 1000, "KB"] : [bytes / 1e6, "MB"];
  return `${value.toLocaleString("pt-BR", { maximumFractionDigits: 1 })} ${unit}`;
}

export class Player {
  // onSource(jump): troca a origem dos dados. jump: o instante mudou, então rastro e ficha recomeçam.
  constructor({ onSource, onError }) {
    this.onSource = onSource;
    this.onError = onError;
    this.replay = null; // {id, start, end, at, from, speed, playing, ended}; id nulo: linha do tempo com tudo que foi gravado
    this.recording = null;
    this.dragging = false;

    $("record").addEventListener("click", () => this.#toggleRecording());
    $("recordings-open").addEventListener("click", () => this.#openList());
    $("recordings-close").addEventListener("click", () => $("recordings").close());
    $("play").addEventListener("click", () => this.#togglePlay());
    $("live").addEventListener("click", () => this.#goLive());
    $("speed").addEventListener("change", () => {
      this.replay.speed = Number($("speed").value);
      if (this.replay.playing) this.#play(false);
    });
    $("seek").addEventListener("input", () => {
      this.dragging = true;
      this.replay.at = Number($("seek").value);
      this.#render();
    });
    $("seek").addEventListener("change", () => {
      this.dragging = false;
      this.replay.at = Number($("seek").value);
      this.replay.ended = false;
      this.#play(true);
    });
  }

  get active() {
    return this.replay !== null;
  }

  url() {
    if (!this.replay) return "/api/events";
    const { at, speed, playing } = this.replay;
    return `${this.#base()}/events?at=${at}&speed=${playing ? speed : 0}`;
  }

  detailsUrl(hex) {
    const code = encodeURIComponent(hex);
    return this.replay ? `${this.#base()}/aircraft/${code}?at=${this.replay.at}` : `/api/aircraft/${code}`;
  }

  #base() {
    return this.replay.id === null ? "/api/timeline" : `/api/replay/${this.replay.id}`;
  }

  // Reproduz a linha do tempo inteira a partir de um instante, também durante outra reprodução.
  goTo(ts) {
    this.#start({ id: null, start: ts, end: ts, at: ts });
  }

  onStatus(recording) {
    this.recording = recording ?? null;
    const button = $("record");
    button.classList.toggle("on", Boolean(this.recording));
    setText($("record-text"), this.recording ? "Parar gravação" : "Gravar");
    setText($("record-info"), this.recording && isNum(this.recording.started_at)
      ? [duration(Date.now() / 1000 - this.recording.started_at), this.recording.bytes && size(this.recording.bytes)].filter(Boolean).join(" · ") : "");
  }

  // Devolve true quando a gravação chegou ao fim e a conexão deve ser encerrada.
  onReplay(data) {
    if (!this.replay || data.id !== this.replay.id) return false;
    Object.assign(this.replay, { start: data.start, end: data.end });
    if (!this.dragging) this.replay.at = data.at;
    if (data.ended) Object.assign(this.replay, { playing: false, ended: true });
    this.#render();
    return data.ended === true;
  }

  #play(jump) {
    this.#render();
    this.onSource(jump);
  }

  #togglePlay() {
    const r = this.replay;
    const restart = r.ended;
    if (restart) Object.assign(r, { at: r.from, ended: false });
    r.playing = !r.playing;
    this.#play(restart);
  }

  #goLive() {
    this.replay = null;
    $("player").hidden = true;
    document.body.classList.remove("replaying");
    this.onSource(true);
    $("recordings-open").focus();
  }

  #open(item) {
    this.#start({ id: item.id, start: item.started_at, end: item.ended_at ?? Date.now() / 1000, at: item.started_at });
  }

  #start(replay) {
    this.replay = { ...replay, from: replay.at, speed: Number($("speed").value), playing: true, ended: false };
    this.dragging = false;
    $("player").hidden = false;
    document.body.classList.add("replaying");
    if ($("recordings").open) $("recordings").close();
    this.#play(true);
    $("play").focus();
  }

  #render() {
    const { at, playing, ended } = this.replay;
    const [start, end] = this.#range();
    setText($("play"), playing ? "Pausar" : ended ? "Repetir" : "Continuar");
    const seek = $("seek");
    seek.min = start;
    seek.max = end;
    if (!this.dragging) seek.value = at;
    seek.setAttribute("aria-valuetext", formatInstant(at));
    setText($("replay-time"), formatInstant(at));
    setText($("replay-progress"), this.replay.id === null ? "" : `${duration(at - start)} de ${duration(end - start)}`);
  }

  // Na linha do tempo, a barra cobre o dia mostrado: em meses de gravação, um toque pularia horas.
  #range() {
    const { id, start, end, at } = this.replay;
    if (id !== null) return [start, end];
    const day = new Date(at * 1000);
    const midnight = (days) => new Date(day.getFullYear(), day.getMonth(), day.getDate() + days).getTime() / 1000;
    return [Math.max(start, midnight(0)), Math.min(end, midnight(1))];
  }

  async #toggleRecording() {
    const button = $("record");
    button.disabled = true;
    try {
      await request("POST", this.recording ? "/api/recordings/stop" : "/api/recordings");
      this.onError(null);
    } catch (error) {
      this.onError(`Não foi possível mudar a gravação. ${error.message}`);
      // Com a gravação contínua, nenhum pedido seguinte dá certo para tirar o aviso.
      clearTimeout(this.errorTimer);
      this.errorTimer = setTimeout(() => this.onError(null), ERROR_MS);
    } finally {
      button.disabled = false;
    }
  }

  async #openList() {
    if (!$("recordings").open) $("recordings").showModal();
    await this.#loadList();
  }

  async #loadList() {
    const list = $("recordings-list");
    const note = $("recordings-note");
    try {
      const { recordings } = await request("GET", "/api/recordings");
      list.replaceChildren(...recordings.map((item) => this.#row(item)));
      setText(note, recordings.length ? "" : "Nenhuma gravação ainda. Use o botão Gravar para começar.");
    } catch (error) {
      setText(note, `Não foi possível ler as gravações. ${error.message}`);
    }
    note.hidden = !note.textContent;
  }

  #row(item) {
    const row = el("li", "recording");
    const about = el("div");
    const ended = item.ended_at ?? Date.now() / 1000;
    const title = item.ended_at ? `${formatInstant(item.started_at)} até ${clock.format(new Date(ended * 1000))}`
      : `${formatInstant(item.started_at)}, gravando agora`;
    const planes = item.aircraft === 1 ? "1 aeronave" : `${item.aircraft} aeronaves`;
    about.append(
      el("p", "recording-title", title),
      el("p", "note", [duration(ended - item.started_at), planes, size(item.bytes), item.simulated && "dados simulados"].filter(Boolean).join(" · ")),
    );
    const play = el("button", "", "Reproduzir");
    play.type = "button";
    play.disabled = !item.bytes;
    play.addEventListener("click", () => this.#open(item));
    row.append(about, play);
    if (item.ended_at && !$("record").hidden) { // só o admin vê o botão Gravar e pode excluir
      const remove = el("button", "", "Excluir");
      remove.type = "button";
      remove.addEventListener("click", () => this.#remove(item));
      row.append(remove);
    }
    return row;
  }

  async #remove(item) {
    if (!window.confirm(`Excluir a gravação de ${formatInstant(item.started_at)}? Não é possível desfazer.`)) return;
    try {
      await request("DELETE", `/api/recordings/${item.id}`);
      if (this.replay?.id === item.id) this.#goLive();
      await this.#loadList();
    } catch (error) {
      const count = error.data?.protected;
      const kept = count && ` ${count === 1 ? "Há 1 passagem protegida" : `Há ${count} passagens protegidas`}: em Pesquisar, use o filtro "Só as protegidas".`;
      setText($("recordings-note"), `Não foi possível excluir. ${error.message}${kept || ""}`);
      $("recordings-note").hidden = false;
    }
  }
}
