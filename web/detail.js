import {
  MISSING, agencyLabel, ago, altitudeFull, displayName, el, emergency, heading, hasPosition, httpsUrl, icao, isoDate, isNum,
  position, setText, signal, speedFull, text, verticalRate,
} from "./format.js";

const LIVE = [
  ["alt", "Altitude"], ["speed", "Velocidade"], ["track", "Proa"], ["vrate", "Razão de subida"],
  ["squawk", "Transponder"], ["signal", "Sinal"], ["position", "Posição"], ["posAge", "Posição recebida"], ["seen", "Última mensagem"],
];
const INFO = [
  ["registration", "Matrícula"], ["model", "Modelo"], ["type", "Tipo ICAO"], ["kind", "Classificação"], ["kindSource", "Fonte da classificação"],
  ["agency", "Segurança pública"], ["agencyName", "Órgão"], ["maker", "Fabricante"], ["year", "Ano"], ["seats", "Assentos"],
  ["operator", "Operador"], ["cva", "Validade do CVA"], ["hex", "Código ICAO"],
];
const KIND_SOURCE = {
  admin: "Correção do administrador",
  anac: "Registro da ANAC (classe)",
  tipo: "Tipo ICAO",
  categoria: "Categoria ADS-B A7",
};

export class DetailView {
  constructor(root, { onClose, onCenter }) {
    this.root = root;
    this.fields = {};

    const head = el("div", "detail-head");
    const names = el("div");
    this.title = el("h2");
    this.title.id = "detail-title";
    this.subtitle = el("p", "subtitle");
    names.append(this.title, this.subtitle);
    const close = el("button", "close", "Fechar");
    close.type = "button";
    close.addEventListener("click", onClose);
    head.append(names, close);

    const body = el("div", "detail-body");
    this.alarm = el("p", "detail-alarm");
    this.state = el("p", "detail-state");
    this.photo = el("img", "photo");
    this.photo.referrerPolicy = "no-referrer";
    this.photo.addEventListener("load", () => { this.photo.hidden = false; });
    this.photo.addEventListener("error", () => { this.photo.hidden = true; });

    this.route = el("p", "route");
    this.airline = el("p", "airline");
    const routeNote = el("p", "note", "Estimada pelo indicativo. Pode não ser a deste voo.");
    this.centerButton = el("button", "center", "Centralizar no mapa");
    this.centerButton.type = "button";
    this.centerButton.addEventListener("click", onCenter);
    this.infoNote = el("p", "note");
    this.actions = el("div", "detail-actions"); // botões das partes opcionais
    this.aircraft = null;

    body.append(
      this.alarm, this.state,
      el("h3", "", "Rota provável"), this.route, this.airline, routeNote,
      el("h3", "", "Voo"), this.#table(LIVE), this.centerButton, this.actions,
      el("h3", "", "Aeronave"), this.photo, this.#table(INFO), this.infoNote,
    );
    this.body = body;
    root.append(head, body);
  }

  #table(rows) {
    const dl = el("dl");
    for (const [key, label] of rows) {
      const dd = el("dd");
      dl.append(el("dt", "", label), dd);
      this.fields[key] = dd;
    }
    return dl;
  }

  #set(node, value, fallback = MISSING) {
    setText(node, value ?? fallback);
    node.classList.toggle("missing", value === null || value === undefined);
  }

  addAction(label, onClick) {
    const button = el("button", "center", label);
    button.type = "button";
    button.addEventListener("click", () => onClick(this.aircraft, button));
    this.actions.append(button);
    return button;
  }

  open() {
    this.root.hidden = false;
    this.body.scrollTop = 0;
    this.photo.hidden = true;
    this.photo.removeAttribute("src");
  }

  close() {
    this.root.hidden = true;
    this.photo.removeAttribute("src");
  }

  // phase: "loading" | "ready" | "error". gone: fora da lista ao vivo. elapsed: segundos desde o último dado.
  render({ aircraft: a, info, route, phase, gone, elapsed, enrich }) {
    const set = (key, value, fallback) => this.#set(this.fields[key], value, fallback);
    this.aircraft = a;
    const pending = phase === "loading" ? "consultando…" : MISSING;
    const name = displayName(a);
    setText(this.title, name);
    const model = text(info?.model) ?? text(a.type);
    const registration = text(info?.registration) ?? text(a.registration);
    setText(this.subtitle, [registration, model].filter((v) => v && v !== name).join(" · ") || `ICAO ${icao(a)}`);

    const alarm = emergency(a);
    this.alarm.hidden = !alarm;
    setText(this.alarm, alarm ? `Transponder ${text(a.squawk)}: ${alarm}` : "");

    const seen = isNum(a.seen_s) ? a.seen_s + elapsed : null;
    const state = gone ? "Aeronave fora de alcance. Estes são os últimos dados recebidos."
      : !hasPosition(a) ? "Esta aeronave ainda não enviou a posição. Por isso não aparece no mapa."
        : a.stale ? "Posição antiga: a aeronave pode não estar mais neste ponto." : "";
    this.state.hidden = !state;
    setText(this.state, state);

    set("alt", a.on_ground ? "no solo" : altitudeFull(a.alt_ft));
    set("speed", speedFull(a.speed_kt));
    set("track", heading(a.track));
    set("vrate", verticalRate(a.vrate_fpm));
    set("squawk", text(a.squawk));
    set("signal", signal(a.rssi));
    set("position", position(a));
    set("posAge", hasPosition(a) && isNum(a.seen_pos_s) ? ago(a.seen_pos_s + elapsed) : null);
    set("seen", ago(seen));
    this.centerButton.hidden = gone || !hasPosition(a);

    set("registration", registration, pending);
    set("model", text(info?.model), pending);
    set("type", text(info?.type) ?? text(a.type), pending);
    const kind = a.kind === "helicopter" ? "Helicóptero" : null;
    const kindSource = text(info?.kind_source) ?? (kind && text(a.category) === "A7" ? "categoria" : null);
    set("kind", kind, pending);
    set("kindSource", KIND_SOURCE[kindSource] ?? null, pending);
    const agency = agencyLabel(info?.agency ?? a.agency);
    set("agency", agency, pending);
    set("agencyName", text(info?.agency_name), pending);
    set("maker", text(info?.manufacturer), pending);
    set("year", info?.year ? text(info.year) : null, pending);
    set("seats", info?.seats ? text(info.seats) : null, pending);
    set("operator", text(info?.operator), pending);
    set("cva", isoDate(info?.cva_valid_until), pending);
    set("hex", icao(a));

    const place = (code, label) => [text(label), text(code) && `(${text(code)})`].filter(Boolean).join(" ") || null;
    const from = place(route?.origin_icao, route?.origin_name);
    const to = place(route?.destination_icao, route?.destination_name);
    this.#set(this.route, from || to ? `${from ?? "origem não informada"} → ${to ?? "destino não informado"}` : null, pending);
    const airline = text(route?.airline);
    this.airline.hidden = !airline;
    setText(this.airline, airline ? `Companhia: ${airline}` : "");

    const note = phase === "error" ? "Não foi possível consultar os dados. O sistema tentará de novo."
      : phase === "ready" && !info && enrich?.ready === false ? "As bases públicas ainda estão em preparação."
        : phase === "ready" && !info ? "Aeronave não encontrada nas bases públicas." : "";
    this.infoNote.hidden = !note;
    setText(this.infoNote, note);

    this.#showPhoto(httpsUrl(info?.photo_url), registration ?? name);
  }

  #showPhoto(url, name) {
    this.photo.alt = `Foto da aeronave ${name}`;
    if (!url) {
      this.photo.hidden = true;
      this.photo.removeAttribute("src");
    } else if (this.photo.getAttribute("src") !== url) {
      this.photo.hidden = true;
      this.photo.src = url;
    }
  }
}
