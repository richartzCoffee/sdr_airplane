// Partes opcionais da página. Cada módulo cria os próprios elementos em #panels e usa só este contexto.
import * as admin from "./admin.js";
import * as alerts from "./alerts.js";
import { el } from "./format.js";
import * as health from "./health.js";
import * as history from "./history.js";
import { sessionEnded } from "./session.js";

const LEVELS = { viewer: 1, research: 2, admin: 3 };

// Contexto dos módulos:
//   user {name, level}; LEVELS
//   api(method, path, body): JSON da resposta (null em 204). Erro: Error com message para o usuário, status e data.
//   addAction({label, level, onClick}): botão no topo; null se a pessoa não tem o nível.
//   addDetailAction({label, level, onClick(aircraft, button)}): botão na ficha da aeronave aberta.
//   notice(key, message, tone, onClick): aviso no topo; message vazia remove.
//   select(hex); goTo(ts, hex): volta a um instante gravado; aircraft(): aeronaves na tela; map: mapa Leaflet.
//   on("aircraft" | "status", (data) => ...): dados novos. "aircraft" só ao vivo.
export function mountFeatures(base) {
  const app = {
    ...base,
    LEVELS,
    api,
    addDetailAction({ label, level = LEVELS.viewer, onClick }) {
      return base.user.level < level ? null : base.detail.addAction(label, onClick);
    },
    addAction({ label, level = LEVELS.viewer, onClick }) {
      if (base.user.level < level) return null;
      const button = el("button", "action", label);
      button.type = "button";
      button.addEventListener("click", onClick);
      document.getElementById("actions").append(button);
      return button;
    },
  };
  for (const feature of [history, alerts, health, admin]) feature.mount(app);
}

export async function api(method, path, body) {
  const headers = { "X-Radar": "1" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  const response = await fetch(path, { method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: "no-store" });
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (response.ok) return data;
  if (response.status === 401) sessionEnded();
  throw Object.assign(new Error(data?.error ?? `O servidor respondeu com o código ${response.status}.`), { status: response.status, data });
}
