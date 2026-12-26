"""Pesquisa, painel Admin, painel do receptor e alertas: verificações sem navegador."""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from test_routes import ROUTES

WEB = Path(__file__).resolve().parents[1] / "web"
PANELS = ("history", "admin", "health", "alerts")
NODE = pytest.mark.skipif(not shutil.which("node"), reason="node não instalado")


def files(panel: str, suffix: str = "js") -> list[Path]:
    return sorted([*WEB.glob(f"{panel}.{suffix}"), *WEB.glob(f"{panel}-*.{suffix}")])


def code(panel: str) -> str:
    """Código do painel, sem comentários."""
    text = "\n".join(path.read_text(encoding="utf-8") for path in files(panel))
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"(?m)(^|\s)//.*$", "", text)


@pytest.fixture(params=PANELS)
def panel(request) -> str:
    return request.param


def test_painel_implementado(panel):
    text = code(panel)
    assert re.search(r"export\s+(async\s+)?function\s+mount\b|export\s*\{[^}]*\bmount\b", text)
    assert "/api/" in text, f"web/{panel}.js não usa a API"


def test_dados_nao_viram_html(panel):
    """Indicativos, nomes e textos de falha são hostis. Aqui nem o texto fixo é preciso."""
    text = code(panel)
    assert not re.search(r"\.(inner|outer)HTML\b|insertAdjacentHTML|createContextualFragment|DOMParser", text)
    assert not re.search(r"document\.write|\beval\s*\(|new\s+Function\b|\.srcdoc\b|javascript:", text)
    assert not re.search(r"setAttribute\(\s*[\"'`]on", text)
    # O Leaflet interpreta como HTML o texto de balões, dicas e ícones.
    for call in re.findall(r"\b(?:bindPopup|bindTooltip|setContent|setPopupContent|setTooltipContent)\(([^\n]*)", text):
        assert not re.match(r"\s*`[^`]*\$\{|\s*[\"'][^\"']*[\"']\s*\+", call), call
    for html in re.findall(r"\bhtml\s*:\s*([^\n]*)", text):
        assert not re.match(r"`[^`]*\$\{|[\"'][^\"']*[\"']\s*\+", html), html


def test_sem_recurso_externo(panel):
    text = code(panel) + "\n".join(p.read_text(encoding="utf-8") for p in files(panel, "css"))
    allowed = ("http://www.w3.org/", "https://www.openstreetmap.org/copyright")
    found = re.findall(r"(?:https?:)?//[\w-]+(?:\.[\w-]+)+[^\s\"'`)]*", text)
    assert [url for url in found if not url.startswith(allowed)] == []
    for source in re.findall(r"""\bimport\s*\(\s*([^)]*)\)""", text):
        assert re.match(r"[\"'`]\./", source), source


def test_so_usa_rotas_do_contrato(panel):
    known = {re.sub(r"\{\}", "x", path).rstrip("/") for _, path in ROUTES}
    text = code(panel)
    for path in re.findall(r"[\"'`](/(?:api|tiles)/[^\"'`\s]*)", text):
        path = path.split("?")[0]
        path = re.sub(r"\$\{(?:[^{}]|\{[^{}]*\})*\}?", "x", path)
        found = any(
            path == route or path.endswith("/") and route.startswith(path) or path == route + "x"
            for route in known
        ) or path == "/tiles/{z}/{x}/{y}.png"  # fmt: skip
        assert found, path


def test_estilos_tem_prefixo_proprio(panel):
    """Um painel não pode mudar a aparência dos outros."""
    for path in files(panel, "css"):
        text = re.sub(r"/\*.*?\*/", "", path.read_text(encoding="utf-8"), flags=re.S)
        for selector in re.findall(r"([^{};]+)\{", text):
            selector = selector.strip()
            if selector.startswith("@") or re.fullmatch(r"from|to|[\d.%,\s]+", selector):
                continue
            for part in re.sub(r"\([^()]*\)", "", selector).split(","):
                assert re.search(rf"[.#]{panel}\b|[.#]{panel}-", part), (path.name, part.strip())
        if re.search(r"@keyframes|\banimation\s*:", text):
            assert "prefers-reduced-motion" in text, path.name


def test_sem_segredo_no_navegador(panel):
    text = code(panel)
    assert not re.search(r"console\.(log|debug|info)\(", text)
    assert "document.cookie" not in text
    for call in re.findall(r"(?:localStorage|sessionStorage)\.setItem\(([^\n]*)", text):
        assert not re.search(r"senha|password|antenna|lat\b|lon\b", call, re.I), call


# --- cada painel ------------------------------------------------------------


def test_pesquisa_e_trajeto():
    text = code("history")
    for route in ("/api/passages", "/protection", "/api/passages/export"):
        assert route in text, route
    assert re.search(r"OpenStreetMap contributors", text)  # crédito na imagem PNG
    assert re.search(r"estimada", text, re.I)


def test_painel_admin():
    text = code("admin")
    for route in ("/api/settings", "/api/storage", "/api/users", "/api/audit", "/api/identity", "/api/clock/confirm"):
        assert route in text, route
    assert "getRandomValues" in text and "Math.random" not in text  # senha provisória
    assert re.search(r"confirm[\"']?\s*:\s*true", text)
    assert "preview" in text


def test_painel_do_receptor():
    text = code("health")
    for route in ("/api/health", "/api/health/report", "/api/receiver/restart"):
        assert route in text, route
    for word in ("tudo certo", "atenção", "falha"):  # nunca só a cor
        assert word in text.lower(), word


def test_painel_de_alertas():
    text = code("alerts")
    for route in ("/api/alerts", "/api/alerts/events", "/api/alerts/read"):
        assert route in text, route
    assert "speechSynthesis" in text and "pt-BR" in text and "localService" in text
    assert re.search(r"AudioContext", text) and "localStorage" in text
    assert not re.search(r"new\s+Audio\(", text)
    assert "captad" in text  # sem distância conhecida, não diz "por perto"


# --- montagem ---------------------------------------------------------------

# Página de mentira: qualquer elemento aceita qualquer chamada.
HARNESS = """
const empty = new Set(["firstChild", "lastChild", "firstElementChild", "lastElementChild", "nextSibling",
  "nextElementSibling", "previousSibling", "parentNode", "parentElement", "activeElement"]);
const store = new Map();
const any = new Proxy(function () {}, {
  get(_, key) {
    if (key === Symbol.toPrimitive) return (hint) => (hint === "number" ? 0 : "");
    if (key === Symbol.iterator) return function* () {};
    if (key === "then" || empty.has(key)) return key === "then" ? undefined : null;
    if (key === "length" || key === "childElementCount") return 0;
    if (key === "open" || key === "hidden" || key === "checked") return false;
    if (key === "value" || key === "textContent") return "";
    return any;
  },
  set: () => true, has: () => true, apply: () => any, construct: () => any, deleteProperty: () => true,
});
const define = (name, value) => Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
for (const name of ["document", "L", "HTMLElement", "speechSynthesis", "SpeechSynthesisUtterance", "AudioContext",
  "matchMedia", "ResizeObserver", "IntersectionObserver", "MutationObserver", "Image", "navigator", "location"]) define(name, any);
define("window", globalThis);
define("addEventListener", () => {});
define("requestAnimationFrame", () => 0);
const storage = { getItem: (k) => store.get(k) ?? null, setItem: (k, v) => store.set(k, String(v)), removeItem: (k) => store.delete(k) };
define("localStorage", storage);
define("sessionStorage", storage);
const calls = [], labels = [], spoken = [];
define("fetch", async (path) => { calls.push(`fetch ${path}`); return new Response("{}"); });
const problems = [];
process.on("unhandledRejection", (error) => problems.push(String(error?.stack ?? error)));

const [module, level, answer] = JSON.parse(process.argv[2]);
const LEVELS = { viewer: 1, research: 2, admin: 3 };
const button = (kind) => ({ label, level: needed = 1 }) => {
  if (level < needed) return null;
  labels.push([kind, String(label)]);
  return any;
};
const replies = {
  "/api/health": { level: "ok", summary: "Tudo certo.", ...(level === 3 ? { items: [], failures: [] } : {}) },
  "/api/alerts": { rules: [], antenna: false },
  "/api/alerts/events": { events: [], unread: 0 },
};
const app = {
  user: { id: 1, name: "pessoa", level }, LEVELS,
  api: async (method, path) => {
    calls.push(`${method} ${path}`);
    if (answer === "falha") throw Object.assign(new Error("fora do ar"), { status: 503, data: null });
    return replies[path.split("?")[0]] ?? {};
  },
  addAction: button("topo"), addDetailAction: button("ficha"),
  notice() {}, select() {}, goTo() {}, aircraft: () => [], on() {}, map: any,
};
const code = await import(`./${module}.js`);
code.mount(app);
await new Promise((resolve) => setTimeout(resolve, 150));
process.stdout.write(JSON.stringify({ calls, labels, problems }), () => process.exit(0));
"""


@pytest.fixture(scope="module")
def page(tmp_path_factory) -> Path:
    folder = tmp_path_factory.mktemp("pagina")
    for path in WEB.glob("*.js"):
        shutil.copy(path, folder)
    (folder / "package.json").write_text('{"type": "module"}')
    (folder / "montagem.js").write_text(HARNESS, encoding="utf-8")
    return folder


def mounted(page: Path, *options) -> dict:
    result = subprocess.run(
        ["node", "montagem.js", json.dumps(options)], cwd=page, capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr[-3000:]
    data = json.loads(result.stdout)
    assert data["problems"] == []
    return data


# O que cada nível usa, conforme a seção 1.3 do plano.
NEEDS = {"history": 2, "alerts": 2, "health": 1, "admin": 3}


@NODE
@pytest.mark.parametrize("answer", ["certo", "falha"])
@pytest.mark.parametrize("level", [1, 2, 3])
def test_montagem_em_cada_nivel(page, panel, level, answer):
    """Quem não tem o nível não vê o botão, não faz o pedido e não perde o resto da página."""
    data = mounted(page, panel, level, answer)
    if level >= NEEDS[panel]:
        assert any(kind == "topo" for kind, _ in data["labels"]), "falta o botão no topo"
    else:
        assert data["labels"] == [] and data["calls"] == []
    allowed = {
        path for (_, path), (needed, _) in ROUTES.items() if needed <= level and path.startswith("/api/")
    }  # fmt: skip
    for call in data["calls"]:
        path = re.sub(r"/\d+(?=/|$)", "/{}", call.split()[1].split("?")[0])
        assert path in allowed, (call, level)


@NODE
def test_botoes_do_contrato(page):
    labels = {name: mounted(page, name, 3, "certo")["labels"] for name in PANELS}
    for panel, word in {"history": "Pesquisar", "admin": "Admin", "health": "Receptor", "alerts": "Alertas"}.items():
        assert any(kind == "topo" and word in text for kind, text in labels[panel]), (panel, labels[panel])
    detail = {text for found in labels.values() for kind, text in found if kind == "ficha"}
    for word in ("Passagens anteriores", "Corrigir identificação", "Avisar sobre esta aeronave"):
        assert any(word in text for text in detail), (word, detail)
