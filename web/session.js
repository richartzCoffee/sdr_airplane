// Entrada, primeiro acesso, troca de senha e conta atual.
import { el } from "./format.js";

const LEVELS = { visualizacao: 1, pesquisa: 2, admin: 3 };
const LEVEL_TEXT = { visualizacao: "Visualização", pesquisa: "Pesquisa", admin: "Admin" };
const RETRY_MS = 3000;
const ENDED = "#sessao-encerrada"; // no endereço, para o aviso sobreviver ao recarregamento
const NAME_HINT = "De 2 a 40 caracteres: letras, números, ponto, hífen ou sublinhado.";
const PASSWORD_HINT = "Pelo menos 10 caracteres.";

let gate = null;
let leaving = false;

// Espera a pessoa entrar. Devolve {id, name, level}, com level 1 (visualização), 2 (pesquisa) ou 3 (admin).
export async function signIn() {
  let state = await loadSession();
  let password = "";
  while (!state.user || state.user.must_change) {
    if (state.user) {
      const user = await provisionalScreen(state.user, password);
      state = user ? { user } : await loadSession();
    } else if (state.setup) {
      const user = await setupScreen(state.code_required);
      state = user ? { user } : await loadSession();
    } else {
      ({ user: state.user, password } = await loginScreen());
    }
  }
  password = "";
  closeGate();
  const { id, name, level } = state.user;
  addAccount(state.user);
  return { id, name, level: LEVELS[level] ?? 1 };
}

// Um pedido devolveu 401: recomeça a página, sem nada na tela da sessão anterior.
export function sessionEnded() {
  if (leaving) return;
  leaving = true;
  location.hash = ENDED;
  location.reload();
}

// O EventSource não informa o código HTTP. Depois de uma queda, confere se a sessão ainda vale.
export async function checkSession() {
  const state = await call("GET", "/api/session").catch(() => null);
  if (state && (!state.user || state.user.must_change)) sessionEnded();
}

// --- Pedidos ------------------------------------------------------------------

async function call(method, path, body) {
  const headers = { "X-Radar": "1" };
  if (body) headers["Content-Type"] = "application/json";
  let response;
  try {
    response = await fetch(path, { method, headers, body: body && JSON.stringify(body), cache: "no-store" });
  } catch {
    throw new Error("Não foi possível falar com o servidor. Verifique a conexão e tente de novo.");
  }
  const data = response.status === 204 ? null : await response.json().catch(() => null);
  if (response.ok) return data;
  throw Object.assign(new Error(data?.error ?? `O servidor respondeu com o código ${response.status}.`), { status: response.status });
}

async function loadSession() {
  for (;;) {
    try {
      return await call("GET", "/api/session");
    } catch {
      openGate("Radar ADS-B", el("p", "gate-text", "Não foi possível falar com o servidor. Verifique se o programa está em execução. Tentando de novo…"));
      await new Promise((resolve) => setTimeout(resolve, RETRY_MS));
    }
  }
}

// --- Telas --------------------------------------------------------------------

// Cobre a página inteira. O resto fica fora do alcance do teclado e do leitor de tela.
function openGate(title, ...content) {
  if (!gate) {
    gate = el("div", "gate");
    gate.setAttribute("role", "dialog");
    gate.setAttribute("aria-modal", "true");
    gate.setAttribute("aria-labelledby", "gate-title");
    for (const node of document.body.children) {
      if (node.inert) continue;
      node.inert = true;
      node.dataset.behindGate = "";
    }
    document.body.append(gate);
  }
  const heading = el("h2", "gate-title", title);
  heading.id = "gate-title";
  const card = el("div", "gate-card");
  card.append(el("p", "gate-brand", "Radar ADS-B"), heading, ...content);
  gate.replaceChildren(card);
  const first = [...gate.querySelectorAll("input")].find((input) => !input.hidden && !input.value);
  first?.focus();
}

function closeGate() {
  gate?.remove();
  gate = null;
  for (const node of document.querySelectorAll("[data-behind-gate]")) {
    node.inert = false;
    delete node.dataset.behindGate;
  }
}

function loginScreen() {
  const ended = location.hash === ENDED;
  if (ended) history.replaceState(null, "", location.pathname + location.search);
  return new Promise((resolve) => {
    const name = nameField();
    const password = passwordField("Senha", "current-password");
    openGate("Entrar",
      ...(ended ? [message("A sessão terminou. Entre de novo.", "status")] : []),
      form([name, password], "Entrar", async () => {
        const { user } = await call("POST", "/api/login", { name: name.input.value, password: password.input.value });
        resolve({ user, password: password.input.value });
      }));
  });
}

// Devolve null se outra pessoa cadastrou o admin antes.
function setupScreen(codeRequired) {
  return new Promise((resolve) => {
    const code = codeRequired && field("Código de instalação", { name: "code", autocomplete: "off", autocapitalize: "characters", spellcheck: false, maxLength: 20 },
      "O instalador mostra este código. Para ver de novo, use no computador do radar: sudo sdr-airplane codigo");
    const name = nameField(NAME_HINT);
    const password = passwordField("Senha", "new-password", PASSWORD_HINT);
    const repeat = passwordField("Repita a senha", "new-password");
    openGate("Primeiro acesso",
      el("p", "gate-text", "Cadastre o admin, que controla todo o sistema e cadastra as outras pessoas."),
      form([code, name, password, repeat], "Cadastrar e entrar", async () => {
        checkNew(password, repeat);
        const body = { name: name.input.value, password: password.input.value };
        if (code) body.code = code.input.value;
        try {
          resolve((await call("POST", "/api/setup", body)).user);
        } catch (failure) {
          if (failure.status !== 409) throw failure;
          resolve(null);
        }
      }));
  });
}

// Devolve null se a sessão terminou durante a troca ou se a pessoa preferiu sair.
function provisionalScreen(user, known) {
  return new Promise((resolve) => {
    const leave = el("button", "action", "Sair");
    leave.type = "button";
    leave.addEventListener("click", () => call("POST", "/api/logout").then(() => resolve(null), () => resolve(null)));
    openGate("Troque a senha provisória",
      el("p", "gate-text", `Olá, ${user.name}. Escolha uma senha que só você conheça.`),
      passwordForm(user, known, "Senha provisória", () => resolve({ ...user, must_change: false }), () => resolve(null)),
      leave);
  });
}

// --- Conta atual --------------------------------------------------------------

function addAccount(user) {
  const button = el("button", "action account", user.name);
  button.type = "button";
  button.setAttribute("aria-haspopup", "dialog");
  button.setAttribute("aria-label", `Conta de ${user.name}`);
  button.title = user.name;
  button.addEventListener("click", () => openAccount(user));
  document.getElementById("actions").append(button);
}

function openAccount(user) {
  const dialog = el("dialog", "account-dialog");
  dialog.setAttribute("aria-labelledby", "account-title");
  const title = el("h2", null, user.name);
  title.id = "account-title";
  const close = el("button", "action", "Fechar");
  close.type = "button";
  close.addEventListener("click", () => dialog.close());
  const head = el("div", "account-head");
  head.append(title, close);

  const status = message("", "alert");
  const leave = el("button", "action", "Sair");
  leave.type = "button";
  leave.addEventListener("click", async () => {
    try {
      await call("POST", "/api/logout");
      leaving = true;
      location.reload();
    } catch (failure) {
      show(status, failure.message);
    }
  });
  const change = el("section", "account-password");
  const renderForm = (note) => {
    const done = note && message(note, "status");
    if (done) done.tabIndex = -1;
    change.replaceChildren(el("h3", null, "Trocar a senha"), ...(done ? [done] : []),
      passwordForm(user, "", "Senha atual", () => renderForm("Senha trocada. Os outros aparelhos precisam entrar de novo."), sessionEnded));
    done?.focus();
  };
  renderForm();
  const body = el("div", "account-body");
  body.append(el("p", "gate-text", `Nível de acesso: ${LEVEL_TEXT[user.level] ?? user.level}`), leave, status, change);
  dialog.append(head, body);
  dialog.addEventListener("close", () => dialog.remove());
  // Escape fecha só esta janela, e não também a ficha da aeronave.
  dialog.addEventListener("keydown", (e) => { if (e.key === "Escape") e.stopPropagation(); });
  document.body.append(dialog);
  dialog.showModal();
}

function passwordForm(user, known, currentLabel, onDone, onEnded) {
  // Campo oculto: informa ao gerenciador de senhas de quem é a senha nova.
  const owner = el("input", "gate-owner");
  Object.assign(owner, { type: "text", name: "username", value: user.name, readOnly: true, hidden: true });
  owner.autocomplete = "username";
  const current = passwordField(currentLabel, "current-password");
  current.input.value = known;
  const fresh = passwordField("Senha nova", "new-password", PASSWORD_HINT);
  const repeat = passwordField("Repita a senha nova", "new-password");
  const node = form([current, fresh, repeat], "Trocar a senha", async () => {
    checkNew(fresh, repeat);
    try {
      await call("POST", "/api/password", { current: current.input.value, new: fresh.input.value });
    } catch (failure) {
      if (failure.status !== 401) throw failure;
      return onEnded();
    }
    onDone();
  });
  node.prepend(owner);
  return node;
}

// --- Peças dos formulários ----------------------------------------------------

let nextId = 0;

function field(label, props, hint) {
  const node = el("div", "gate-field");
  const input = el("input");
  Object.assign(input, { type: "text", required: true, id: `gate-${++nextId}` }, props);
  const caption = el("label", null, label);
  caption.htmlFor = input.id;
  node.append(caption, input);
  if (hint) {
    const note = el("p", "gate-hint", hint);
    note.id = `${input.id}-hint`;
    input.setAttribute("aria-describedby", note.id);
    node.append(note);
  }
  return { node, input };
}

function nameField(hint) {
  return field("Nome", { name: "username", autocomplete: "username", autocapitalize: "none", spellcheck: false, maxLength: 60 }, hint);
}

function passwordField(label, autocomplete, hint) {
  return field(label, { type: "password", name: autocomplete, autocomplete, maxLength: 200 }, hint);
}

function checkNew(password, repeat) {
  const fail = (target, text) => { throw Object.assign(new Error(text), { input: target.input }); };
  if ([...password.input.value].length < 10) fail(password, "A senha precisa ter pelo menos 10 caracteres.");
  if (password.input.value !== repeat.input.value) fail(repeat, "As duas senhas não são iguais.");
}

function message(text, role) {
  const node = el("p", role === "alert" ? "gate-error" : "gate-status", text);
  node.setAttribute("role", role);
  node.hidden = !text;
  return node;
}

function show(node, text) {
  node.hidden = !text;
  node.textContent = text;
}

function form(fields, action, onSubmit) {
  const present = fields.filter(Boolean);
  const node = el("form", "gate-form");
  node.method = "post"; // sem isto, uma falha do script poria a senha no endereço da página
  node.noValidate = true;
  const failed = message("", "alert");
  failed.id = `gate-${++nextId}`;

  const reveal = el("label", "gate-reveal");
  const box = el("input");
  box.type = "checkbox";
  const secrets = present.filter(({ input }) => input.type === "password");
  box.addEventListener("change", () => secrets.forEach(({ input }) => { input.type = box.checked ? "text" : "password"; }));
  reveal.append(box, secrets.length > 1 ? "Mostrar as senhas" : "Mostrar a senha");

  const submit = el("button", "gate-submit", action);
  submit.type = "submit";
  const parts = [...present.map((item) => item.node), reveal, failed, submit];
  // HTTP na rede local: o navegador só considera seguro o próprio computador ou HTTPS.
  if (!window.isSecureContext && secrets.length > 1) {
    parts.push(el("p", "gate-hint", "Na rede local, a senha passa sem criptografia. Não repita uma senha usada em outro lugar."));
  }
  node.append(...parts);

  const fail = (text, input) => {
    show(failed, text);
    if (!input) return;
    input.setAttribute("aria-invalid", "true");
    input.setAttribute("aria-errormessage", failed.id);
    input.focus();
  };
  let busy = false;
  node.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (busy) return;
    show(failed, "");
    for (const { input } of present) input.removeAttribute("aria-invalid");
    const empty = present.find(({ input }) => !input.value.trim());
    if (empty) return fail(`Preencha o campo “${empty.node.querySelector("label").textContent}”.`, empty.input);
    busy = true;
    submit.setAttribute("aria-disabled", "true"); // disabled tiraria o foco do botão
    submit.textContent = "Aguarde…";
    try {
      await onSubmit();
    } catch (failure) {
      fail(failure.message, failure.input);
    } finally {
      busy = false;
      submit.removeAttribute("aria-disabled");
      submit.textContent = action;
    }
  });
  return node;
}
