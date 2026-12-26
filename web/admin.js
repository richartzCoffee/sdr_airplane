// Painel Admin: gravação, prazo, espaço em disco, pessoas, antena, correções de identificação e registro.
import { AGENCY, agencyLabel, el, isNum, setText, text } from "./format.js";
import { sessionEnded } from "./session.js";

const TIMEOUT_MS = 20000;
const CLOCK_TOLERANCE = 300; // segundos; o servidor recusa diferença maior
const LEVELS = [
  ["visualizacao", "Visualização", "vê o radar ao vivo"],
  ["pesquisa", "Pesquisa", "também pesquisa, reproduz, exporta e cria alertas"],
  ["admin", "Admin", "controla tudo"],
];
const LEVEL_TEXT = Object.fromEntries(LEVELS.map(([value, label]) => [value, label]));
const LETTERS = "abcdefghjkmnpqrstuvwxyz23456789"; // 31, sem 0/o e 1/l/i
const AUDIT_STEP = 100;
const AUDIT_MAX = 1000;
const SECTIONS = [
  ["Gravação", recordingSection], ["Espaço", storageSection], ["Pessoas", peopleSection],
  ["Antena", antennaSection], ["Identificação", identitySection], ["Registro", auditSection],
];

const dateTime = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "short" });
const exactTime = new Intl.DateTimeFormat("pt-BR", { dateStyle: "short", timeStyle: "medium" });
const when = (seconds) => (isNum(seconds) ? dateTime.format(new Date(seconds * 1000)) : null);
const count = (n, one, many) => `${(n ?? 0).toLocaleString("pt-BR")} ${n === 1 ? one : many}`;
const inDays = (n) => count(n, "dia", "dias");

function size(bytes) {
  if (!isNum(bytes)) return "tamanho desconhecido";
  if (bytes < 1000) return `${bytes} bytes`;
  const [value, unit] = bytes < 1e6 ? [bytes / 1e3, "KB"] : bytes < 1e9 ? [bytes / 1e6, "MB"] : [bytes / 1e9, "GB"];
  return `${value.toLocaleString("pt-BR", { maximumFractionDigits: 1 })} ${unit}`;
}

// Recebe o contexto descrito em web/features.js.
export function mount(app) {
  const level = app.LEVELS.admin;
  const button = app.addAction({ label: "Admin", level, onClick: () => openAdmin(app) });
  button?.setAttribute("aria-haspopup", "dialog");
  const correct = app.addDetailAction({ label: "Corrigir identificação", level, onClick: (aircraft) => aircraft && openCorrection(aircraft) });
  correct?.setAttribute("aria-haspopup", "dialog");
}

// --- Pedidos ------------------------------------------------------------------

// Diferente de app.api: desiste após um tempo, e `lost` avisa que não se sabe se o pedido foi atendido.
async function send(method, path, body) {
  const lost = () => Object.assign(new Error(method === "GET"
    ? "O radar não respondeu. Verifique a conexão e tente de novo."
    : "O radar não respondeu. Não dá para saber se a mudança foi feita. Confira antes de tentar de novo."), { lost: true });
  const headers = { "X-Radar": "1" };
  if (body !== undefined) headers["Content-Type"] = "application/json";
  let response;
  let data = null;
  try {
    response = await fetch(path, {
      method, headers, cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS),
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    if (response.status !== 204) data = await response.json();
  } catch {
    if (!response || response.ok) throw lost();
  }
  if (response.ok) return data;
  if (response.status === 401) sessionEnded();
  throw Object.assign(new Error(data?.error ?? `O radar respondeu com o código ${response.status}.`), { status: response.status, data });
}

// --- Peças --------------------------------------------------------------------

let nextId = 0;

function action(label, onClick, danger = false) {
  const button = el("button", danger ? "action admin-danger" : "action", label);
  button.type = "button";
  if (onClick) button.addEventListener("click", () => onClick(button));
  return button;
}

function box(className, ...content) {
  const node = el("div", className);
  node.append(...content.filter(Boolean));
  return node;
}

// Texto livre em vez de type=number: a roda do mouse mudaria o prazo sem a pessoa notar.
function field(label, props = {}, hint) {
  const input = el("input");
  Object.assign(input, { type: "text", autocomplete: "off", spellcheck: false }, props);
  return labelled(label, input, hint);
}

function choice(label, options, value, hint) {
  const input = el("select");
  for (const [key, name] of options) {
    const option = el("option", null, name);
    option.value = key;
    input.append(option);
  }
  input.value = value;
  return labelled(label, input, hint);
}

function labelled(label, input, hint) {
  const caption = el("label", null, label);
  caption.htmlFor = input.id = `admin-${++nextId}`;
  const node = box("admin-field", caption, input);
  if (hint) {
    const note = el("p", "note", hint);
    note.id = `${input.id}-hint`;
    input.setAttribute("aria-describedby", note.id);
    node.append(note);
  }
  return { node, input };
}

function option(type, name, label, checked) {
  const node = el("label", "admin-option");
  const input = el("input");
  Object.assign(input, { type, name, checked });
  node.append(input, el("span", null, label));
  return { node, input };
}

function form(submitLabel, content, onSubmit) {
  const node = el("form", "admin-form");
  node.method = "post"; // sem isto, uma falha do script poria os campos no endereço da página
  node.noValidate = true;
  const submit = el("button", "action", submitLabel);
  submit.type = "submit";
  node.append(...content.filter(Boolean), submit);
  node.addEventListener("submit", (e) => {
    e.preventDefault();
    onSubmit(submit);
  });
  return node;
}

function group(title, ...content) {
  const node = el("section", "admin-group");
  node.append(el("h3", null, title), ...content.filter(Boolean));
  return node;
}

function facts(rows) {
  const list = el("dl");
  for (const [name, value] of rows) list.append(el("dt", null, name), el("dd", null, value));
  return list;
}

function invalid(message, input) {
  return Object.assign(new Error(message), { input });
}

function decimal(input, name, low, high, places = 9) {
  const typed = input.value.trim().replace("−", "-");
  const value = Number(typed.replace(",", "."));
  // Com 2 casas no máximo, "1.000 GB" é recusado, e não lido como 1 GB.
  if (!new RegExp(`^-?\\d{1,6}([.,]\\d{1,${places}})?$`).test(typed) || value < low || value > high) {
    throw invalid(`${name}: informe um número de ${String(low).replace(".", ",")} a ${high}, sem ponto de milhar.`, input);
  }
  return value;
}

// Troca o conteúdo de `host` pela pergunta. Cancelar devolve o que havia antes.
function ask(ui, host, question, yes, onYes) {
  const before = [...host.childNodes];
  const message = el("p", "admin-question", question);
  message.tabIndex = -1;
  const back = () => {
    host.replaceChildren(...before);
    host.querySelector("button, summary, input")?.focus();
  };
  host.replaceChildren(message, box("admin-buttons",
    action("Cancelar", () => { if (!ui.busy) back(); }),
    action(yes, (button) => ui.run(button, onYes), true)));
  message.focus(); // e não o botão: um segundo Enter não pode confirmar
}

// --- Janela -------------------------------------------------------------------

function openWindow(title) {
  const dialog = el("dialog", "admin-dialog");
  const heading = el("h2", null, title);
  heading.id = "admin-title";
  dialog.setAttribute("aria-labelledby", heading.id);
  const body = el("div", "admin-body");
  const status = el("p", "admin-status");
  status.setAttribute("role", "status");
  status.tabIndex = -1;
  const ui = {
    dialog, body, busy: false,
    say(message, tone = "ok") {
      status.dataset.tone = tone;
      setText(status, message);
    },
    // Um pedido por vez. Até a resposta, a janela não fecha nem troca de parte.
    async run(button, task) {
      if (ui.busy) return;
      ui.busy = true;
      dialog.setAttribute("aria-busy", "true");
      const label = button.textContent;
      button.textContent = "Aguarde…";
      button.setAttribute("aria-disabled", "true"); // disabled tiraria o foco do botão
      ui.say("");
      for (const input of body.querySelectorAll("[aria-invalid]")) input.removeAttribute("aria-invalid");
      try {
        await task();
      } catch (failure) {
        ui.say(failure.message, "error");
        failure.input?.setAttribute("aria-invalid", "true");
        failure.input?.focus();
      } finally {
        ui.busy = false;
        dialog.removeAttribute("aria-busy");
        button.textContent = label;
        button.removeAttribute("aria-disabled");
        // O botão usado saiu da tela: sem isto, o teclado recomeçaria do início da página.
        if (dialog.open && !ui.body.contains(document.activeElement)) status.focus();
      }
    },
  };
  dialog.append(box("admin-head", heading, action("Fechar", () => { if (!ui.busy) dialog.close(); })), body, status);
  dialog.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    e.stopPropagation(); // não fecha também a ficha da aeronave
    if (ui.busy) e.preventDefault();
  });
  dialog.addEventListener("cancel", (e) => { if (ui.busy) e.preventDefault(); });
  dialog.addEventListener("close", () => dialog.remove()); // leva junto uma senha que esteja na tela
  document.getElementById("panels").append(dialog);
  dialog.showModal();
  return ui;
}

// Resposta atrasada escreve em um nó já retirado da página, e nunca na parte aberta depois.
async function load(host, paths, render) {
  host.replaceChildren(el("p", "note", "Carregando…"));
  try {
    const data = await Promise.all(paths.map((path) => send("GET", path)));
    host.replaceChildren();
    render(...data);
  } catch (failure) {
    const message = el("p", "admin-problem", failure.message);
    message.setAttribute("role", "alert");
    host.replaceChildren(message, action("Tentar de novo", () => load(host, paths, render)));
  }
}

function openAdmin(app) {
  const ui = openWindow("Admin");
  const tabs = el("div", "admin-tabs");
  tabs.setAttribute("role", "tablist");
  tabs.setAttribute("aria-label", "Partes do painel");
  const open = (tab, section) => {
    if (ui.busy) return;
    for (const other of tabs.children) {
      other.setAttribute("aria-selected", String(other === tab));
      other.tabIndex = other === tab ? 0 : -1;
    }
    ui.say("");
    const panel = el("div", "admin-panel");
    panel.id = "admin-panel";
    panel.setAttribute("role", "tabpanel");
    panel.setAttribute("aria-labelledby", tab.id);
    ui.body.replaceChildren(panel);
    ui.body.scrollTop = 0;
    section(ui, panel, app);
  };
  SECTIONS.forEach(([label, section], index) => {
    const tab = el("button", "admin-tab", label);
    Object.assign(tab, { type: "button", id: `admin-tab-${index}` });
    tab.setAttribute("role", "tab");
    tab.setAttribute("aria-controls", "admin-panel");
    tab.addEventListener("click", () => open(tab, section));
    tabs.append(tab);
  });
  tabs.addEventListener("keydown", (e) => {
    const all = [...tabs.children];
    const at = all.indexOf(document.activeElement);
    const next = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: all.length - 1 }[e.key];
    if (next === undefined || ui.busy) return;
    e.preventDefault();
    const tab = all[(next + all.length) % all.length];
    tab.focus();
    tab.click();
  });
  ui.dialog.insertBefore(tabs, ui.body);
  tabs.firstChild.click();
  tabs.firstChild.focus();
}

// --- Gravação -----------------------------------------------------------------

// Cada opção tem o próprio botão: confirmar o prazo nunca leva junto outra mudança.
function recordingSection(ui, panel) {
  const reload = () => load(panel, ["/api/settings", "/api/storage"], (settings, storage) => {
    panel.append(modeGroup(ui, settings, reload), retentionGroup(ui, settings, reload), spaceGroup(ui, settings, storage, reload));
  });
  reload();
}

async function save(ui, changes, message, reload) {
  await send("PATCH", "/api/settings", changes);
  await reload();
  ui.say(message);
}

function modeGroup(ui, settings, reload) {
  const always = option("radio", "admin-mode", "Gravar sempre", settings.record_always);
  const manual = option("radio", "admin-mode", "Manual: só quando um admin usar o botão Gravar", !settings.record_always);
  return group("Quando gravar",
    form("Salvar modo", [always.node, manual.node, el("p", "note", "Ao trocar para manual, a gravação contínua em andamento termina.")],
      (button) => ui.run(button, () => {
        const wanted = always.input.checked;
        return save(ui, { record_always: wanted }, wanted ? "Salvo: gravar sempre." : "Salvo: gravação manual.", reload);
      })));
}

const retentionText = (days) => (days === null ? "guardar para sempre" : `excluir após ${inDays(days)}`);

function retentionGroup(ui, settings, reload) {
  const current = settings.retention_days;
  const forever = option("radio", "admin-keep", "Guardar para sempre", current === null);
  const limited = option("radio", "admin-keep", "Excluir os dados antigos", current !== null);
  const days = field("Excluir após quantos dias", { inputMode: "numeric", maxLength: 5, value: current ?? "" });
  const show = () => { days.node.hidden = !limited.input.checked; };
  for (const { input } of [forever, limited]) input.addEventListener("change", show);
  show();
  const host = el("div");
  host.append(form("Salvar prazo", [
    el("p", "admin-now", `Valendo agora: ${retentionText(current)}.`), forever.node, limited.node, days.node,
    el("p", "note", "A limpeza roda uma vez por dia e ao iniciar o programa. A exclusão não pode ser desfeita. Se o prazo diminuir, você vê antes o que será excluído."),
  ], (button) => ui.run(button, async () => {
    let wanted = null;
    if (limited.input.checked) {
      const typed = days.input.value.trim();
      wanted = Number(typed);
      if (!/^\d{1,5}$/.test(typed) || wanted < 1 || wanted > 36500) throw invalid("Informe o prazo em dias, de 1 a 36500, só com números.", days.input);
    }
    try {
      await save(ui, { retention_days: wanted }, `Salvo: ${retentionText(wanted)}.`, reload);
    } catch (failure) {
      if (failure.status !== 409 || !failure.data?.preview) throw failure;
      await requireClock();
      confirmRetention(ui, host, wanted, failure.data.preview, reload);
    }
  })));
  return group("Por quanto tempo guardar", host);
}

// Com a hora errada, a prévia mostraria menos do que a limpeza vai excluir depois.
async function requireClock() {
  const { clock_ok: ok } = await send("GET", "/api/storage");
  if (!ok) throw new Error("O prazo não mudou: a hora do radar ainda não foi confirmada, e a prévia estaria errada. Veja a parte Espaço.");
}

function confirmRetention(ui, host, days, preview, reload, previous = null) {
  const before = previous ?? [...host.childNodes];
  const nothing = !preview.passages && !preview.days && !preview.bytes;
  const title = el("p", "admin-question", nothing
    ? `Hoje, nenhum dado passa do prazo de ${inDays(days)}. Daqui em diante, tudo que completar esse prazo será excluído.`
    : `Com o prazo de ${inDays(days)}, estes dados serão excluídos:`);
  title.tabIndex = -1;
  const understood = option("checkbox", "admin-understood", "Entendi: a exclusão não pode ser desfeita.", false);
  const yes = action(nothing ? `Usar o prazo de ${inDays(days)}` : `Excluir e usar ${inDays(days)}`, () => ui.run(yes, async () => {
    if (!understood.input.checked) throw invalid("Para continuar, marque que a exclusão não pode ser desfeita.", understood.input);
    // O que será excluído pode ter aumentado desde que a prévia apareceu.
    await requireClock();
    const fresh = await send("GET", `/api/retention/preview?days=${days}`);
    if (["passages", "days", "bytes"].some((key) => !(fresh[key] <= preview[key]))) {
      return confirmRetention(ui, host, days, fresh, reload, before);
    }
    try {
      await send("PATCH", "/api/settings", { retention_days: days, confirm: true });
    } catch (failure) {
      if (!failure.lost) throw failure;
      const now = await send("GET", "/api/settings").catch(() => null);
      if (now?.retention_days !== days) {
        throw new Error(now
          ? `O radar não respondeu a tempo. Por enquanto continua a valer: ${retentionText(now.retention_days)}. Abra esta parte de novo e confira.`
          : "O radar não respondeu. O prazo novo pode ou não estar valendo. Confira assim que a conexão voltar.");
      }
    }
    await reload();
    ui.say(`Salvo: ${retentionText(days)}. Os dados vencidos serão excluídos na próxima limpeza.`);
  }), true);
  const cancel = action("Cancelar, não mudar nada", () => {
    if (ui.busy) return;
    host.replaceChildren(...before);
    host.querySelector("button").focus();
    ui.say("O prazo não mudou.");
  });
  const card = box("admin-warning",
    previous && el("p", "admin-problem", "Os números mudaram desde a última prévia. Confira de novo."),
    title,
    !nothing && facts([
      ["Passagens de aeronaves", count(preview.passages, "passagem", "passagens")],
      ["Dias com dados", inDays(preview.days)],
      ["Tamanho", size(preview.bytes)],
      ["Dados anteriores a", when(preview.before) ?? "data desconhecida"],
    ]),
    el("p", "note", "O que está marcado com “Não excluir” fica guardado. A limpeza roda uma vez por dia e ao iniciar o programa."),
    understood.node, box("admin-buttons", cancel, yes));
  host.replaceChildren(card);
  title.focus();
}

function spaceGroup(ui, settings, storage, reload) {
  const limit = field("Espaço livre mínimo, em GB", { inputMode: "decimal", maxLength: 9, value: String(settings.min_free_gb).replace(".", ",") },
    `Abaixo disso, a gravação para e avisa. Nada é excluído para liberar espaço. Livre agora: ${size(storage.free)}.`);
  const host = el("div");
  host.append(form("Salvar mínimo", [limit.node], (button) => ui.run(button, async () => {
    const wanted = decimal(limit.input, "Espaço livre mínimo", 0.1, 100000, 2);
    const apply = () => save(ui, { min_free_gb: wanted }, `Salvo: mínimo de ${wanted.toLocaleString("pt-BR")} GB livres.`, reload);
    if (wanted * 1e9 <= storage.free) return apply();
    ask(ui, host, `O disco tem só ${size(storage.free)} livres. Com este mínimo, a gravação vai parar.`, "Usar mesmo assim", apply);
  })));
  return group("Espaço livre no disco", host);
}

// --- Espaço -------------------------------------------------------------------

function storageSection(ui, panel) {
  const reload = () => load(panel, ["/api/storage"], (data) => {
    const cleanup = data.last_cleanup;
    if (data.problem) panel.append(el("p", "admin-problem", data.problem));
    if (!data.clock_ok) panel.append(clockGroup(ui, data.now, reload));
    panel.append(
      group("Uso do disco", facts([
        ["Tamanho das gravações", size(data.bytes)],
        ["Livre no disco", size(data.free)],
        ["Período guardado", isNum(data.start) ? `${when(data.start)} a ${when(data.end)}` : "nada gravado ainda"],
        ["Passagens de aeronaves", (data.passages ?? 0).toLocaleString("pt-BR")],
        ["Marcadas com “Não excluir”", (data.protected ?? 0).toLocaleString("pt-BR")],
        ["Última limpeza", cleanup
          ? `${when(cleanup.at)}: ${cleanup.passages || cleanup.bytes ? `${count(cleanup.passages, "passagem excluída", "passagens excluídas")}, ${size(cleanup.bytes)}` : "nada a excluir"}`
          : "nenhuma desde que o programa iniciou"],
      ])),
      action("Atualizar", () => { if (!ui.busy) reload(); }));
  });
  return reload();
}

function clockGroup(ui, radarNow, reload) {
  const ahead = radarNow - Date.now() / 1000;
  const radar = el("dd");
  const device = el("dd");
  const tick = () => {
    setText(radar, exactTime.format(new Date(Date.now() + ahead * 1000)));
    setText(device, exactTime.format(new Date()));
  };
  tick();
  const timer = setInterval(() => (radar.isConnected ? tick() : clearInterval(timer)), 1000);
  const list = el("dl");
  list.append(el("dt", null, "Hora do radar"), radar, el("dt", null, "Hora deste aparelho"), device);
  const same = Math.abs(ahead) <= CLOCK_TOLERANCE;
  return group("Confirme a hora do radar",
    el("p", null, "O radar não conseguiu acertar a hora pela internet. Até a confirmação, a gravação contínua e a exclusão pelo prazo ficam paradas."),
    list,
    same
      ? el("p", "note", "Confirme só se as duas horas estiverem certas. Se houver um prazo, a exclusão dos dados vencidos volta a funcionar.")
      : el("p", "admin-problem", "As horas são diferentes. Acerte a hora do computador do radar, ou a deste aparelho, e atualize."),
    same && action("A hora está certa", (button) => ui.run(button, async () => {
      await send("POST", "/api/clock/confirm", { now: Date.now() / 1000 });
      await reload();
      ui.say("Hora confirmada.");
    })));
}

// --- Pessoas ------------------------------------------------------------------

function newPassword() {
  let result = "";
  while (result.length < 15) {
    const [byte] = crypto.getRandomValues(new Uint8Array(1));
    if (byte >= 248) continue; // 248 = 8 × 31: todas as letras com a mesma chance
    result += LETTERS[byte % 31];
  }
  return result.replace(/(.{5})(?=.)/g, "$1-");
}

function peopleSection(ui, panel, app) {
  const secret = el("div");
  const list = el("div");
  const reload = () => load(list, ["/api/users"], ({ users }) => {
    const rows = el("ul");
    rows.append(...users.map((person) => personRow(ui, person, app.user, reload, (password) => showSecret(ui, secret, person.name, password))));
    list.append(rows);
  });

  const name = field("Nome", { maxLength: 60, autocapitalize: "none" }, "De 2 a 40 caracteres: letras, números, ponto, hífen ou sublinhado.");
  const level = choice("Nível de acesso", LEVELS.map(([value, label, about]) => [value, `${label}: ${about}`]), "visualizacao");
  const password = passwordChoice();
  const create = el("details", "admin-details");
  create.append(el("summary", null, "Cadastrar pessoa"), form("Cadastrar", [name.node, level.node, password.node], (button) => ui.run(button, async () => {
    const person = name.input.value.trim();
    if (!person) throw invalid("Informe o nome.", name.input);
    const code = password.read();
    await send("POST", "/api/users", { name: person, level: level.input.value, password: code });
    name.input.value = "";
    level.input.value = "visualizacao";
    password.clear();
    create.open = false;
    showSecret(ui, secret, person, code);
    reload();
  })));
  panel.append(secret, create, group("Pessoas com acesso", list));
  reload();
}

function passwordChoice() {
  const own = option("checkbox", "admin-own", "Quero digitar a senha provisória", false);
  // Campo de texto comum: o navegador não oferece guardar a senha de outra pessoa.
  const typed = field("Senha provisória", { maxLength: 200, autocapitalize: "none" }, "Pelo menos 10 caracteres. A pessoa escolhe outra ao entrar.");
  typed.node.hidden = true;
  own.input.addEventListener("change", () => {
    typed.node.hidden = !own.input.checked;
    typed.input.value = "";
  });
  return {
    node: box("admin-field", own.node, typed.node),
    read() {
      if (!own.input.checked) return newPassword();
      if ([...typed.input.value].length < 10) throw invalid("A senha precisa ter pelo menos 10 caracteres.", typed.input);
      return typed.input.value;
    },
    clear() {
      own.input.checked = false;
      typed.input.value = "";
      typed.node.hidden = true;
    },
  };
}

function showSecret(ui, host, name, password) {
  const shown = field(`Senha provisória de ${name}`, { readOnly: true, value: password },
    "Entregue à pessoa agora: esta senha não aparece de novo. Ao entrar, ela escolhe outra. Se perder, crie uma nova senha provisória.");
  shown.input.classList.add("admin-secret");
  shown.input.addEventListener("focus", () => shown.input.select());
  host.replaceChildren(box("admin-warning", shown.node, box("admin-buttons",
    action("Copiar", async () => {
      const copied = await copy(shown.input);
      ui.say(copied ? "Senha copiada." : "Não foi possível copiar. A senha está selecionada: copie pelo teclado ou pelo menu do aparelho.", copied ? "ok" : "error");
    }),
    action("Já entreguei, esconder", () => {
      host.replaceChildren();
      ui.say("");
      ui.dialog.querySelector('[role="tab"][aria-selected="true"]').focus();
    }))));
  ui.body.scrollTop = 0;
  shown.input.focus({ preventScroll: true });
}

// Em HTTP na rede local, navigator.clipboard não existe.
async function copy(input) {
  try {
    await navigator.clipboard.writeText(input.value);
    return true;
  } catch {
    input.focus();
    input.select();
    input.setSelectionRange(0, input.value.length);
    return document.execCommand("copy");
  }
}

function personRow(ui, person, me, reload, onPassword) {
  const self = person.id === me.id;
  const row = el("li", "admin-row");
  const state = [
    LEVEL_TEXT[person.level] ?? person.level,
    !person.active && "desativada",
    person.must_change && "ainda com a senha provisória",
  ].filter(Boolean).join(" · ");
  row.append(
    el("p", "admin-name", self ? `${person.name} (você)` : person.name),
    el("p", null, state));
  if (!self) row.append(el("p", "note", person.last_login_at ? `Última entrada: ${when(person.last_login_at)}` : "Nunca entrou"));
  else {
    row.append(el("p", "note", "Para trocar a sua senha, use o botão com o seu nome, no topo."));
    return row;
  }
  const path = `/api/users/${person.id}`;
  const change = async (body, message) => {
    await send("PATCH", path, body);
    await reload();
    ui.say(message);
  };
  const level = choice("Nível de acesso", LEVELS.map(([value, label]) => [value, label]), person.level);
  const host = el("div");
  const password = passwordChoice();
  const renew = el("details", "admin-details");
  renew.append(el("summary", null, "Nova senha provisória"),
    form("Trocar a senha", [el("p", null, "A senha atual deixa de valer e a pessoa sai de todos os aparelhos."), password.node], (button) => ui.run(button, async () => {
      const code = password.read();
      await send("PATCH", path, { password: code });
      onPassword(code);
      reload();
    })));
  host.append(
    form("Salvar nível", [level.node], (button) => ui.run(button, () =>
      change({ level: level.input.value }, `${person.name}: nível ${LEVEL_TEXT[level.input.value]}.`))),
    renew,
    box("admin-buttons",
      person.active
        ? action("Desativar", () => !ui.busy && ask(ui, host, `Desativar ${person.name}? A pessoa sai de todos os aparelhos e não entra mais, até você ativar de novo.`, "Desativar",
          () => change({ active: false }, `${person.name}: conta desativada.`)))
        : action("Ativar", (button) => ui.run(button, () => change({ active: true }, `${person.name}: conta ativada.`))),
      action("Excluir", () => !ui.busy && ask(ui, host, `Excluir ${person.name}? A conta não pode ser recuperada. As gravações continuam.`, "Excluir a pessoa", async () => {
        await send("DELETE", path);
        await reload();
        ui.say(`${person.name}: pessoa excluída.`);
      }), true)));
  const details = el("details", "admin-details");
  const summary = el("summary", null, "Alterar");
  summary.setAttribute("aria-label", `Alterar ${person.name}`);
  details.append(summary, host);
  row.append(details);
  return row;
}

// --- Antena -------------------------------------------------------------------

function antennaSection(ui, panel, app) {
  const reload = () => load(panel, ["/api/settings"], (settings) => {
    const saved = isNum(settings.antenna_lat);
    const typed = (value) => (isNum(value) ? String(value).replace(".", ",") : "");
    const lat = field("Latitude", { value: typed(settings.antenna_lat), maxLength: 12 }, "Em graus. Negativa ao sul do equador. Exemplo: -23,55052");
    const lon = field("Longitude", { value: typed(settings.antenna_lon), maxLength: 12 }, "Em graus. Negativa no Brasil. Exemplo: -46,63331");
    const host = el("div");
    host.append(
      form("Salvar posição", [
        lat.node, lon.node,
        action("Usar o centro do mapa", () => {
          const center = app.map.getCenter().wrap();
          lat.input.value = typed(Number(center.lat.toFixed(5)));
          lon.input.value = typed(Number(center.lng.toFixed(5)));
          ui.say("Campos preenchidos com o centro do mapa. Confira e salve.");
        }),
      ], (button) => ui.run(button, () => save(ui, {
        antenna_lat: decimal(lat.input, "Latitude", -90, 90),
        antenna_lon: decimal(lon.input, "Longitude", -180, 180),
      }, "Posição da antena salva.", reload))));
    if (saved) {
      const erase = el("div", "admin-erase");
      erase.append(action("Apagar a posição", () => !ui.busy && ask(ui, erase, "Apagar a posição da antena? Os alertas por distância param de funcionar.", "Apagar",
        () => save(ui, { antenna_lat: null, antenna_lon: null }, "Posição da antena apagada.", reload)), true));
      host.append(erase);
    }
    panel.append(group("Posição da antena",
      el("p", "admin-now", saved ? "Posição informada." : "Nenhuma posição informada."),
      el("p", null, "Opcional. Serve só para os alertas por distância. A posição fica guardada no computador do radar, e só um admin pode ver."),
      host));
  });
  reload();
}

// --- Identificação ------------------------------------------------------------

function correctionText(item) {
  return [
    "registration" in item && `matrícula ${text(item.registration) ?? "retirada"}`,
    "kind" in item && (item.kind === "helicopter" ? "é helicóptero" : "não é helicóptero"),
    "agency" in item && (agencyLabel(item.agency) ?? "não é de segurança pública"),
  ].filter(Boolean).join(" · ");
}

function undoCorrection(ui, host, hex, done) {
  return action("Desfazer", () => !ui.busy && ask(ui, host, `Desfazer a correção de ${hex.toUpperCase()}? A identificação volta a ser automática.`, "Desfazer a correção", async () => {
    await send("DELETE", `/api/identity/${encodeURIComponent(hex)}`);
    await done();
    ui.say(`${hex.toUpperCase()}: identificação automática de novo.`);
  }));
}

function identitySection(ui, panel) {
  const reload = () => load(panel, ["/api/identity"], ({ identities }) => {
    const rows = el("ul");
    for (const item of identities) {
      const row = el("li", "admin-row");
      const host = el("div");
      host.append(undoCorrection(ui, host, item.hex, reload));
      row.append(el("p", "admin-name", item.hex.toUpperCase()), el("p", null, correctionText(item)), host);
      rows.append(row);
    }
    panel.append(group("Correções feitas",
      el("p", "note", "Para corrigir uma aeronave, abra a ficha dela e use “Corrigir identificação”."),
      identities.length ? rows : el("p", null, "Nenhuma correção.")));
  });
  reload();
}

function openCorrection(aircraft) {
  const { hex } = aircraft;
  const ui = openWindow("Corrigir identificação");
  const reload = () => load(ui.body, ["/api/identity"], ({ identities }) => {
    const saved = identities.find((item) => item.hex === hex.toLowerCase());
    // O servidor não desfaz um campo só: "não mudar" existe apenas no que ainda é automático.
    const automatic = (key) => (saved && key in saved ? [] : [["", "Não corrigir"]]);
    const registration = field("Matrícula", { maxLength: 12, autocapitalize: "characters", value: text(saved?.registration) ?? "" },
      `Atual: ${text(aircraft.registration) ?? "não informada"}. Deixe vazio para não corrigir.`);
    const kind = choice("Helicóptero", [...automatic("kind"), ["helicopter", "É helicóptero"], ["none", "Não é helicóptero"]],
      saved && "kind" in saved ? saved.kind ?? "none" : "");
    const agency = choice("Segurança pública", [...automatic("agency"), ...Object.entries(AGENCY).map(([value, label]) => [value, value === "security" ? "Outro órgão de segurança" : label]), ["none", "Não é de segurança pública"]],
      saved && "agency" in saved ? saved.agency ?? "none" : "");
    ui.body.append(
      el("p", "admin-now", [text(aircraft.flight), `código ICAO ${hex.toUpperCase()}`].filter(Boolean).join(" · ")),
      form("Salvar correção", [registration.node, kind.node, agency.node], (button) => ui.run(button, async () => {
        const changes = {};
        const typed = registration.input.value.trim();
        if (typed) {
          if (typed !== saved?.registration) changes.registration = typed;
        } else if (text(saved?.registration)) {
          throw invalid("Para voltar à matrícula automática, use “Desfazer”.", registration.input);
        }
        for (const [key, { input }] of [["kind", kind], ["agency", agency]]) {
          const value = input.value === "none" ? null : input.value;
          if (value !== "" && !(saved && key in saved && saved[key] === value)) changes[key] = value;
        }
        if (!Object.keys(changes).length) throw new Error("Nada para corrigir: nenhum campo mudou.");
        await send("PUT", `/api/identity/${encodeURIComponent(hex)}`, changes);
        await reload();
        ui.say("Correção salva. A ficha mostra a mudança em alguns segundos.");
      })));
    if (!saved) return;
    const undo = el("div", "admin-erase");
    undo.append(undoCorrection(ui, undo, hex, reload));
    ui.body.append(undo);
  });
  reload();
}

// --- Registro -----------------------------------------------------------------

// O servidor registra as opções pelo nome interno: "retention_days = 30, posição da antena".
function auditDetail(entry) {
  const detail = text(entry.detail);
  if (!detail || entry.action !== "mudou opções") return detail;
  return detail.split(", ").map((change) => {
    const [name, value] = change.split(" = ");
    if (name === "record_always") return value === "True" ? "gravar sempre" : "gravação manual";
    if (name === "retention_days") return value === "None" ? "guardar para sempre" : `excluir após ${inDays(Number(value))}`;
    if (name === "min_free_gb") return `espaço livre mínimo de ${value.replace(".", ",")} GB`;
    return change;
  }).join(", ");
}

function auditSection(ui, panel) {
  const host = el("div");
  panel.append(group("Últimas ações", host));
  const show = (limit) => load(host, [`/api/audit?limit=${limit}`], ({ entries }) => {
    if (!entries.length) return host.append(el("p", null, "Nenhuma ação registrada."));
    const rows = el("ul");
    for (const entry of entries) {
      const row = el("li", "admin-row admin-entry");
      row.append(
        el("p", "admin-time", when(entry.ts) ?? ""),
        el("p", null, [text(entry.user) ?? "sistema", entry.action].join(": ")));
      const detail = auditDetail(entry);
      if (detail) row.append(el("p", "note", detail));
      rows.append(row);
    }
    host.append(rows);
    if (entries.length === limit && limit < AUDIT_MAX) {
      host.append(action("Mostrar mais", () => show(Math.min(limit + 4 * AUDIT_STEP, AUDIT_MAX))));
    } else if (entries.length === AUDIT_MAX) {
      host.append(el("p", "note", `Só as ${AUDIT_MAX} ações mais recentes aparecem aqui.`));
    }
  });
  show(AUDIT_STEP);
}
