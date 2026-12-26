// Mapa próprio dos trajetos pesquisados.
import { altClass, el, planeSvg, pointPlane } from "./format.js";

const REDUCED = window.matchMedia("(prefers-reduced-motion: reduce)");

// Trechos seguidos com a mesma cor. gap: sem sinal entre os dois pontos.
export function runs(track, single) {
  const result = [];
  let run = null;
  track.points.forEach((point, i) => {
    if (!i) return;
    const previous = track.points[i - 1];
    const cls = point.gap ? "gap" : single ? altClass(point.alt_ft, point.on_ground) : track.cls;
    if (run?.cls !== cls) {
      run = { cls, gap: Boolean(point.gap), points: [[previous.lat, previous.lon]] };
      result.push(run);
    }
    run.points.push([point.lat, point.lon]);
  });
  return result;
}

export class TrackMap {
  constructor(container, onTiles) {
    const L = window.L;
    const animate = !REDUCED.matches;
    this.map = L.map(container, { minZoom: 2, maxZoom: 19, zoomControl: false, zoomAnimation: animate, fadeAnimation: animate, inertia: animate })
      .setView([-15, -52], 4);
    this.map.attributionControl.setPrefix(false);
    this.map.attributionControl.addAttribution('<a href="https://www.openstreetmap.org/copyright" target="_blank" rel="noopener">© OpenStreetMap contributors</a>');
    L.control.zoom({ position: "topright", zoomInTitle: "Aproximar", zoomOutTitle: "Afastar" }).addTo(this.map);
    this.layer = L.layerGroup().addTo(this.map);
    this.cursors = L.layerGroup().addTo(this.map);
    this.onTiles = onTiles;
    new ResizeObserver(() => this.map.invalidateSize({ animate: false })).observe(container);
  }

  draw(tracks) {
    const L = window.L;
    const single = tracks.length === 1;
    this.layer.clearLayers();
    this.cursors.clearLayers();
    this.markers = tracks.map(() => null);
    const line = (points, className, weight, dashArray) =>
      L.polyline(points, { className, weight, dashArray, interactive: false }).addTo(this.layer);
    const all = [];
    for (const track of tracks) {
      const { points, number, cls } = track;
      if (!points.length) continue;
      all.push(...points.map((p) => [p.lat, p.lon]));
      const parts = runs(track, single);
      for (const part of parts) if (!part.gap) line(part.points, "trail-casing", 6);
      for (const part of parts) {
        if (part.gap) line(part.points, "history-gap", 2, "2 7");
        else line(part.points, `history-line ${part.cls}`, 3, single ? undefined : track.dash);
      }
      const flag = (point, end) => {
        const icon = L.divIcon({
          html: el("span", `history-flag ${end ? "end" : "start"} ${single ? "" : cls}`, single ? (end ? "Fim" : "Início") : String(number)),
          className: "history-flag-marker", iconSize: [0, 0],
        });
        L.marker([point.lat, point.lon], { icon, interactive: false, keyboard: false }).addTo(this.layer);
      };
      flag(points.at(-1), true);
      flag(points[0], false);
    }
    this.fitTo = all;
    this.fit();
    // As imagens começam aqui: antes do enquadramento, seriam pedidas as de outra área.
    if (!this.tiles) {
      this.tiles = L.tileLayer("/tiles/{z}/{x}/{y}.png", { maxZoom: 19 }).addTo(this.map);
      this.tiles.on("tileload", () => this.onTiles(true));
      this.tiles.on("tileerror", () => this.onTiles(false));
    }
  }

  fit() {
    this.map.invalidateSize({ animate: false });
    if (this.fitTo?.length) this.map.fitBounds(this.fitTo, { padding: [36, 36], maxZoom: 13, animate: false });
  }

  // Aeronave de cada trajeto no instante escolhido; null esconde.
  point(index, track, sample) {
    let item = this.markers[index];
    if (!sample) {
      item?.marker.remove();
      this.markers[index] = null;
      return;
    }
    if (!item) {
      const root = el("div");
      const svg = planeSvg();
      root.append(svg);
      const icon = window.L.divIcon({ html: root, className: "history-cursor", iconSize: [40, 40] });
      const marker = window.L.marker([sample.lat, sample.lon], { icon, interactive: false, keyboard: false, zIndexOffset: 1000 }).addTo(this.cursors);
      item = this.markers[index] = { marker, root, svg };
    }
    item.root.className = `plane ${this.markers.length === 1 ? altClass(sample.alt_ft, sample.on_ground) : track.cls}`;
    item.marker.setLatLng([sample.lat, sample.lon]);
    pointPlane(item.svg, sample.track, track.passage.kind);
  }
}
