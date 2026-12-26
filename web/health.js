// Painel do receptor: falhas, causas e ações.

import { el, setText, text } from "./format.js";

const REFRESH_MS = 15000;
const LABELS = {
  ok: "Receptor: tudo certo",
  warning: "Receptor: atenção",
  error: "Receptor: falha",
};
const LEVELS = { ok: "Tudo certo", warning: "Atenção", error: "Falha", unknown: "Não foi possível medir" };

// Recebe o contexto descrito em web/features.js.
export function mount(app) {
  const admin = app.user.level >= app.LEVELS.admin;
  let health = null;
  let loading = false;
  let failure = null;
  let lastStatus = "";

  const button = app.addAction({ label: "Receptor: verificando…", onClick: open });
  button.classList.add("health-open");
  const dialog = panel();
  document.getElementById("panels").append(dialog.node);

  function renderButton() {
    const level = health?.level;
    button.dataset.tone = level === "warning" ? "warn" : level === "error" ? "error" : level === "ok" ? "ok" : "wait";
    setText(button, LABELS[level] ?? "Receptor: verificando…");
    button.title = text(health?.summary) ?? "Situação do receptor";
  }

  function render() {
    const data = health;
    dialog.body.replaceChildren();
    if (loading && !data) {
      dialog.body.append(el("p", "health-note", "Carregando a situação do receptor…"));
    } else if (failure && !data) {
      dialog.body.append(el("p", "health-note health-error", failure));
    } else if (!data) {
      dialog.body.append(el("p", "health-note", "A situação do receptor ainda não chegou."));
    } else {
      const summary = el("p", "health-summary", text(data.summary) ?? "Situação não informada.");
      summary.dataset.level = data.level;
      dialog.body.append(summary);
      if (admin && Array.isArray(data.items)) {
        const list = el("ul", "health-items");
        for (const item of data.items) list.append(itemNode(item));
        dialog.body.append(list);
        dialog.body.append(failuresNode(data.failures));
      } else {
        dialog.body.append(el("p", "health-note", "Entre como admin para ver os detalhes e as ações."));
      }
    }
    if (failure && data) dialog.body.append(el("p", "health-note health-error", failure));
  }

  function itemNode(item) {
    const row = el("li", "health-item");
    const heading = el("h3", "health-item-title");
    heading.append(el("span", "health-level", LEVELS[item?.level] ?? LEVELS.unknown), document.createTextNode(" "), el("span", "", text(item?.title) ?? "Item sem nome"));
    heading.dataset.level = item?.level;
    row.append(heading, el("p", "health-item-text", text(item?.text) ?? "Sem detalhes."));
    if (text(item?.cause)) row.append(detail("Causa provável", item.cause));
    if (text(item?.action)) row.append(detail("Ação", item.action));
    return row;
  }

  function detail(label, value) {
    const node = el("p", "health-detail");
    node.append(el("strong", "", `${label}: `), document.createTextNode(value));
    return node;
  }

  function failuresNode(failures) {
    const section = el("section", "health-failures");
    section.append(el("h3", "", "Falhas dos últimos 7 dias"));
    if (!Array.isArray(failures) || !failures.length) {
      section.append(el("p", "health-note", "Nenhuma falha registrada neste período."));
      return section;
    }
    const list = el("ul", "health-failure-list");
    for (const entry of failures) {
      const row = el("li", "health-failure");
      const start = when(entry?.start);
      const end = typeof entry?.end === "number" ? `até ${when(entry.end)}` : "em curso";
      const count = typeof entry?.count === "number" && entry.count > 1 ? ` (${entry.count} ocorrências)` : "";
      row.append(el("strong", "", text(entry?.title) ?? "Falha"), el("p", "", `${text(entry?.text) ?? "Sem detalhes."} ${start} — ${end}${count}`));
      list.append(row);
    }
    section.append(list);
    return section;
  }

  function when(value) {
    if (typeof value !== "number" || !Number.isFinite(value)) return "horário não informado";
    return new Date(value * 1000).toLocaleString("pt-BR", { dateStyle: "short", timeStyle: "short" });
  }

  async function load() {
    if (loading) return;
    loading = true;
    failure = null;
    render();
    try {
      health = await app.api("GET", "/api/health");
      renderButton();
    } catch (error) {
      failure = error.message;
    } finally {
      loading = false;
      render();
    }
  }

  function open() {
    render();
    if (!dialog.node.open) dialog.node.showModal();
    load();
  }

  dialog.close.addEventListener("click", () => dialog.node.close());
  dialog.refresh.addEventListener("click", load);
  // Escape fecha só esta janela, e não também a ficha da aeronave.
  dialog.node.addEventListener("keydown", (event) => { if (event.key === "Escape") event.stopPropagation(); });
  if (admin) {
    dialog.restart.addEventListener("click", () => confirmRestart(dialog, app, load));
    dialog.download.href = "/api/health/report";
  } else {
    dialog.adminActions.hidden = true;
  }

  app.on("status", (status) => {
    const receiver = status?.receiver ?? {};
    const signature = `${receiver.status ?? ""}\u0000${receiver.detail ?? ""}`;
    if (signature !== lastStatus) {
      lastStatus = signature;
      load();
    }
  });
  setInterval(load, REFRESH_MS);
  load();
}

function panel() {
  const node = el("dialog", "health-panel");
  node.setAttribute("aria-labelledby", "health-title");
  const head = el("div", "health-head");
  const title = el("h2", "", "Receptor");
  title.id = "health-title";
  const refresh = el("button", "action", "Atualizar");
  refresh.type = "button";
  const close = el("button", "action", "Fechar");
  close.type = "button";
  head.append(title, refresh, close);
  const body = el("div", "health-body");
  const adminActions = el("div", "health-actions");
  const restart = el("button", "action", "Reiniciar o receptor");
  restart.type = "button";
  const download = el("a", "action", "Baixar relatório");
  download.download = "diagnostico-sdr-airplane.txt";
  adminActions.append(restart, download);
  node.append(head, body, adminActions);
  return { node, body, refresh, close, adminActions, restart, download };
}

function confirmRestart(dialog, app, reload) {
  const old = dialog.adminActions;
  const confirm = el("div", "health-confirm");
  const yes = el("button", "action", "Confirmar reinício");
  const no = el("button", "action", "Cancelar");
  yes.type = no.type = "button";
  const note = el("p", "", "O radar fica alguns segundos sem receber aeronaves. Reiniciar agora?");
  note.setAttribute("role", "status");
  confirm.append(note, yes, no);
  old.replaceWith(confirm);
  no.focus();
  no.addEventListener("click", () => { confirm.replaceWith(old); dialog.restart.focus(); });
  yes.addEventListener("click", async () => {
    yes.disabled = true;
    try {
      await app.api("POST", "/api/receiver/restart");
      app.notice("health", "O receptor está reiniciando.", "warn");
      setTimeout(() => app.notice("health", null), 8000);
      confirm.replaceWith(old);
      dialog.restart.focus();
      await reload();
    } catch (error) {
      yes.disabled = false;
      setText(note, `Não foi possível reiniciar. ${error.message}`);
    }
  });
}
