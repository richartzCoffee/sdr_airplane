"""Verificações estáticas da interface: sem navegador e sem rede."""

import re
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

WEB = Path(__file__).resolve().parents[1] / "web"
MODULES = sorted(WEB.glob("*.js"))  # código próprio; vendor/ fica de fora


def read(name: str) -> str:
    return (WEB / name).read_text(encoding="utf-8")


def scripts() -> str:
    assert WEB / "app.js" in MODULES
    return "\n".join(path.read_text(encoding="utf-8") for path in MODULES)


@pytest.fixture
def tags():
    found = []

    class Parser(HTMLParser):
        def handle_starttag(self, tag, attrs):
            found.append((tag, dict(attrs)))

    Parser().feed(read("index.html"))
    return found


def resources(tags) -> list[str]:
    """Endereços que o navegador carrega sozinho (links <a> ficam de fora)."""
    refs = [attrs["src"] for _, attrs in tags if attrs.get("src")]
    refs += [attrs["href"] for tag, attrs in tags if tag == "link" and attrs.get("href")]
    return [r for r in refs if not r.startswith("data:")]


def test_recursos_da_pagina_sao_locais_e_existem(tags):
    refs = resources(tags)
    paths = {r.split("?")[0].split("#")[0] for r in refs}
    assert {
        "/static/app.js",
        "/static/style.css",
        "/static/vendor/leaflet/leaflet.js",
        "/static/vendor/leaflet/leaflet.css",
    } <= paths
    for path in paths:
        assert path.startswith("/static/"), f"recurso fora do projeto: {path}"
        assert (WEB / path.removeprefix("/static/")).is_file(), f"arquivo ausente: {path}"


def test_estilo_nao_carrega_nada_de_fora():
    css = "\n".join(path.read_text(encoding="utf-8") for path in sorted(WEB.glob("*.css")))
    for ref in re.findall(r"url\(\s*['\"]?([^'\")]+)", css):
        assert not re.match(r"(https?:)?//", ref), ref
    assert not re.search(r"@import\s+(url\()?\s*['\"]?(https?:)?//", css)


def test_sem_cdn_nem_acesso_direto_ao_mapa():
    text = read("index.html") + scripts() + read("style.css")
    assert not re.search(r"unpkg|jsdelivr|cdnjs|googleapis|gstatic|//cdn\.", text, re.I)
    assert "tile.openstreetmap.org" not in text  # as imagens passam pelo cache local
    assert not re.search(r"(fetch|EventSource|import)\s*\(\s*['\"`](https?:)?//", text)


def test_usa_a_api_do_contrato():
    js = scripts()
    for route in ("/api/events", "/api/aircraft/", "/tiles/{z}/{x}/{y}.png"):
        assert route in js
    assert "EventSource" in js


def test_atribuicao_do_openstreetmap():
    text = read("index.html") + scripts()
    sign = r"(©|&copy;|\\u00a9|\\xa9)"
    assert re.search(
        sign + r"\s*(<a[^>]*>)?\s*OpenStreetMap\s*(</a>)?\s*contributors", text, re.I
    )


def test_codigos_de_emergencia_e_rota_provavel():
    text = read("index.html") + scripts()
    assert all(code in text for code in ("7500", "7600", "7700"))
    assert re.search("prov[aá]vel", text, re.I)


def test_dados_externos_nao_viram_html():
    js = scripts()
    assert not re.search(r"insertAdjacentHTML|document\.write|\beval\s*\(", js)
    fixed = re.compile(r"""\s*('[^'\n]*'|"[^"\n]*"|`[^`$]*`)\s*(;|\n|$)""")
    for match in re.finditer(r"\.(?:inner|outer)HTML\s*\+?=(?!=)", js):
        # Só texto fixo é aceito.
        assert fixed.match(js, match.end()), js[match.start() : match.end() + 80]


def test_imports_sao_relativos_e_existem():
    for module in MODULES:
        source = module.read_text(encoding="utf-8")
        for ref in re.findall(r"""\b(?:from|import)\s*\(?\s*["'`]([^"'`]+)["'`]""", source):
            assert ref.startswith(("./", "../")), f"{module.name}: {ref}"
            target = (module.parent / ref.split("?")[0]).resolve()
            assert target.is_relative_to(WEB) and target.is_file(), f"{module.name}: {ref}"


@pytest.mark.skipif(not shutil.which("node"), reason="node não instalado")
@pytest.mark.parametrize("module", MODULES, ids=lambda path: path.name)
def test_sintaxe_do_javascript(module):
    result = subprocess.run(
        ["node", "--input-type=module", "--check", "-"],
        input=module.read_text(encoding="utf-8"),
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_tela_de_entrada():
    js = read("session.js")
    for name in ("signIn", "sessionEnded"):
        assert re.search(rf"export\s+(async\s+)?function\s+{name}\b|export\s*\{{[^}}]*\b{name}\b", js)
    for route in ("/api/session", "/api/setup", "/api/login", "/api/logout", "/api/password"):
        assert route in js
    assert "X-Radar" in js or re.search(r"from\s*[\"']\./", js)


def test_senha_e_sessao_nao_ficam_no_navegador():
    """A sessão fica só no cookie HttpOnly, que o JavaScript não lê."""
    js = read("session.js")
    assert not re.search(r"localStorage|sessionStorage|indexedDB|document\.cookie", js)
    assert not re.search(r"console\.\w+\(", js)
