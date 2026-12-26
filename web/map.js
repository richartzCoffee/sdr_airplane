import {
  ALT_BANDS, agencyLabel, altClass, displayName, el, emergency, feet, hasPosition, isNum, planeSvg, pointPlane, setText,
} from "./format.js";

const VIEW_KEY = "sdr-airplane.view";
const RETRY_MS = 20000;
// Painel embaixo do mapa: ao mudar de altura, mantém o centro. Ao lado: mantém o canto, sem deslocar o mapa.
const STACKED = window.matchMedia("(max-width: 719px)");

function savedView() {
  try {
    const v = JSON.parse(localStorage.getItem(VIEW_KEY));
    if (v && hasPosition(v) && isNum(v.zoom)) return v;
  } catch { /* armazenamento bloqueado ou valor inválido */ }
  return null;
}

export class MapView {
  constructor(container, { onSelect, onTiles }) {
    this.onSelect = onSelect;
    this.markers = new Map(); // hex -> {marker, root, svg, label}
    this.selected = null;
    this.trail = [];
    this.tilesEnabled = null;

    const L = window.L;
    const saved = savedView();
    this.viewOwned = Boolean(saved); // true: não centralizar mais sozinho
    this.map = L.map(container, { zoomControl: false, minZoom: 2, maxZoom: 19, worldCopyJump: false })
      .setView(saved ? [saved.lat, saved.lon] : [-15, -52], saved ? saved.zoom : 4);
    this.map.attributionControl.setPrefix(false);
    // HTML fixo, sem dado externo. Fica visível mesmo sem imagens de mapa.
    this.map.attributionControl.addAttribution(
      '<span class="nav-warning">Não use para navegação</span> · <a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a>');
    L.control.zoom({ position: "topright", zoomInTitle: "Aproximar", zoomOutTitle: "Afastar" }).addTo(this.map);
    this.#addFitButton();
    this.#addLegend();

    this.tiles = L.tileLayer("/tiles/{z}/{x}/{y}.png", { maxZoom: 19 }).addTo(this.map);
    this.tiles.on("tileload", () => onTiles(true));
    this.tiles.on("tileerror", ({ tile }) => {
      if (!this.tilesEnabled) return;
      onTiles(false);
      const { src } = tile;
      setTimeout(() => { if (tile.isConnected && this.tilesEnabled) tile.src = src; }, RETRY_MS);
    });
    this.trailLayer = L.layerGroup().addTo(this.map);

    const own = () => { this.viewOwned = true; };
    for (const type of ["pointerdown", "wheel", "keydown"]) container.addEventListener(type, own, { passive: true, capture: true });
    this.map.on("moveend", () => this.#saveView());
    this.map.on("zoomend", () => this.#updateLabels());
    new ResizeObserver(() => this.resize()).observe(container);
  }

  #addFitButton() {
    const control = window.L.control({ position: "topright" });
    control.onAdd = () => {
      const bar = el("div", "leaflet-bar");
      const button = el("button", "fit");
      button.type = "button";
      button.title = "Enquadrar todas as aeronaves";
      button.setAttribute("aria-label", button.title);
      button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 9V4h5M15 4h5v5M20 15v5h-5M9 20H4v-5"/><circle cx="12" cy="12" r="2.5"/></svg>';
      button.addEventListener("click", () => this.fitAll());
      bar.append(button);
      window.L.DomEvent.disableClickPropagation(bar);
      return bar;
    };
    control.addTo(this.map);
  }

  #addLegend() {
    const control = window.L.control({ position: "bottomleft" });
    control.onAdd = () => {
      const box = el("div", "legend");
      box.append(el("p", "", "Altitude em mil pés"));
      const list = el("ul");
      const bands = [{ cls: "alt-ground", label: "solo" }, ...ALT_BANDS, { cls: "alt-none", label: "sem dado" }];
      for (const { cls, label } of bands) {
        const item = el("li", cls);
        item.append(el("span", "swatch"), el("span", "", label));
        list.append(item);
      }
      box.append(list);
      return box;
    };
    control.addTo(this.map);
  }

  #saveView() {
    if (!this.viewOwned || this.resizing) return;
    const { lat, lng } = this.map.getCenter().wrap();
    try {
      localStorage.setItem(VIEW_KEY, JSON.stringify({ lat, lon: lng, zoom: this.map.getZoom() }));
    } catch { /* sem armazenamento: só perde a memória da vista */ }
  }

  resize() {
    // Abrir um painel ou aviso muda o centro, mas não é escolha do usuário: não salva.
    this.resizing = true;
    this.map.invalidateSize({ pan: STACKED.matches, animate: false });
    this.resizing = false;
  }

  setTilesEnabled(enabled) {
    if (this.tilesEnabled === false && enabled) this.tiles.redraw();
    this.tilesEnabled = enabled;
  }

  update(aircraft) {
    const present = new Set();
    for (const a of aircraft) {
      if (!hasPosition(a)) continue;
      present.add(a.hex);
      this.#updateMarker(a);
    }
    for (const [hex, item] of this.markers) {
      if (present.has(hex)) continue;
      item.marker.remove();
      this.markers.delete(hex);
    }
    this.#updateLabels();
    if (!this.viewOwned && this.markers.size) this.fitAll();
  }

  #updateMarker(a) {
    const name = displayName(a);
    let item = this.markers.get(a.hex);
    if (!item) {
      const root = el("div");
      const svg = planeSvg();
      const label = el("span", "tag");
      const agency = el("span", "badge");
      root.append(svg, label, agency);
      const icon = window.L.divIcon({ html: root, className: "plane-marker", iconSize: [40, 40] });
      const marker = window.L.marker([a.lat, a.lon], { icon, riseOnHover: true }).addTo(this.map);
      marker.on("click", () => this.onSelect(a.hex, marker.getElement()));
      marker.getElement().addEventListener("keydown", (e) => {
        if (e.key !== "Enter" && e.key !== " ") return;
        e.preventDefault();
        this.onSelect(a.hex, marker.getElement());
      });
      item = { marker, root, svg, label, agency, lat: a.lat, lon: a.lon };
      this.markers.set(a.hex, item);
    }
    if (item.lat !== a.lat || item.lon !== a.lon) {
      item.marker.setLatLng([a.lat, a.lon]);
      item.lat = a.lat;
      item.lon = a.lon;
    }
    const alarm = emergency(a);
    const cls = ["plane", altClass(a.alt_ft, a.on_ground)];
    if (a.on_ground) cls.push("ground");
    if (a.stale) cls.push("stale");
    if (alarm) cls.push("alarm");
    if (a.kind === "helicopter") cls.push("kind-helicopter");
    if (a.hex === this.selected) cls.push("selected");
    item.root.className = cls.join(" ");
    item.marker.setZIndexOffset(a.hex === this.selected ? 100000 : alarm ? 50000 : 0);
    pointPlane(item.svg, a.track, a.kind);
    setText(item.label, name);
    const agency = agencyLabel(a.agency);
    setText(item.agency, agency ?? "");
    item.agency.hidden = !agency;
    const about = [
      name, a.kind === "helicopter" && "helicóptero", agency, a.on_ground ? "no solo" : feet(a.alt_ft),
      a.stale && "posição antiga", alarm,
    ].filter(Boolean).join(", ");
    const node = item.marker.getElement();
    if (node.title !== about) {
      node.title = about;
      node.setAttribute("aria-label", about);
    }
  }

  #updateLabels() {
    const crowded = this.markers.size > 40 && this.map.getZoom() < 9;
    this.map.getContainer().classList.toggle("crowded", crowded);
  }

  fitAll() {
    const points = [...this.markers.values()].map((m) => [m.lat, m.lon]);
    if (!points.length) return;
    this.viewOwned = true;
    this.map.fitBounds(points, { padding: [60, 60], maxZoom: 9, animate: false });
  }

  select(hex) {
    this.markers.get(this.selected)?.root.classList.remove("selected");
    this.selected = hex;
    this.markers.get(hex)?.root.classList.add("selected");
    this.setTrail([]);
    this.resize();
    const item = this.markers.get(hex);
    if (item && !this.map.getBounds().pad(-0.12).contains([item.lat, item.lon])) this.center(hex);
  }

  center(hex) {
    const item = this.markers.get(hex);
    if (!item) return;
    this.viewOwned = true;
    this.map.panTo([item.lat, item.lon]);
  }

  setTrail(points) {
    this.trail = points.filter(hasPosition);
    this.#drawTrail();
  }

  extendTrail(a) {
    if (!hasPosition(a)) return;
    const last = this.trail.at(-1);
    if (last && last.lat === a.lat && last.lon === a.lon) return;
    this.trail.push({ lat: a.lat, lon: a.lon, alt_ft: a.alt_ft });
    if (this.trail.length > 500) this.trail.shift();
    this.#drawTrail();
  }

  #drawTrail() {
    this.trailLayer.clearLayers();
    if (this.trail.length < 2) return;
    const line = (points, className, weight) =>
      window.L.polyline(points, { className, weight, interactive: false, smoothFactor: 1 }).addTo(this.trailLayer);
    line(this.trail.map((p) => [p.lat, p.lon]), "trail-casing", 6);
    // Um traço por sequência de pontos na mesma faixa de altitude.
    let run = [[this.trail[0].lat, this.trail[0].lon]];
    let cls = null;
    for (const p of this.trail.slice(1)) {
      const next = altClass(p.alt_ft);
      if (cls && next !== cls) {
        line(run, `trail ${cls}`, 3);
        run = [run.at(-1)];
      }
      cls = next;
      run.push([p.lat, p.lon]);
    }
    line(run, `trail ${cls}`, 3);
  }
}
