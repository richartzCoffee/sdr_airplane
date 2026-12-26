"""Helicópteros, segurança pública e matrícula pelo indicativo.

Todas as pessoas, empresas e associações são inventadas, e os estados não existem.
"""

import asyncio
import sqlite3
import time

import pytest

from helpers import (
    DOCUMENT,
    OPERATOR,
    OWNER,
    RAB_COLUMNS,
    FakeBases,
    rab_bytes,
    sse_events,
    tar1090_bytes,
    wait_event,
    wait_until,
    write_rab,
    write_tar1090,
)
from sdr_airplane.classify import identify
from sdr_airplane.config import Config
from sdr_airplane.enrich.db import AircraftDB
from sdr_airplane.enrich.service import EnrichmentService
from sdr_airplane.models import Aircraft, AircraftInfo
from sdr_airplane.server import create_app
from sdr_airplane.web_base import RADAR

HEX = "e40001"


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "db"
    path.mkdir()
    return path


@pytest.fixture
def load(folder, tmp_path):
    """Importa uma aeronave com o modelo e a linha da ANAC pedidos e devolve a consulta."""
    opened = []

    def _load(type="ZZZZ", mark="PRTST", **row) -> AircraftInfo:
        base = AircraftDB(folder / "aircraft.sqlite")
        opened.append(base)
        line = f"{HEX.upper()};{mark[:2]}-{mark[2:]};{type};00;MODELO;;;"
        base.import_tar1090(write_tar1090(tmp_path / "a.csv.gz", [line]))
        row = {"MARCAS": mark, "DS_MODELO": "MODELO", "NM_FABRICANTE": "FABRICA", **row}
        base.import_rab(write_rab(tmp_path / "r.csv", [row]))
        return base.lookup(HEX)

    _load.close = lambda: [base.close() for base in opened]
    yield _load
    _load.close()


def classified(info: AircraftInfo, category: str | None = None) -> tuple[str | None, str | None]:
    """Tipo e fonte, como aparecem na ficha da aeronave."""
    plane = identify(Aircraft(HEX, category=category), info)
    assert plane.kind == info.kind
    return info.kind, info.kind_source


def assert_not_stored(folder, *texts: str) -> None:
    """Procura em todos os arquivos, inclusive -wal, -shm e -journal."""
    files = [f for f in folder.rglob("*") if f.is_file()]
    assert files
    for file in files:
        content = file.read_bytes().lower()
        for text in texts:
            for encoding in ("utf-8", "latin-1", "utf-16-le"):
                assert text.lower().encode(encoding) not in content, (file.name, text)


# --- helicópteros -----------------------------------------------------------


@pytest.mark.parametrize("code", ["H1T", "H2T", "H1P"])
def test_helicoptero_pela_anac(load, code):
    info = load(CD_CLS=code)
    assert (info.kind, info.kind_source) == ("helicopter", "anac")
    assert identify(Aircraft(HEX), info).kind == "helicopter"


@pytest.mark.parametrize("code", ["L1P", "L2J", "A1P", "", "PH1"])
def test_aviao_pela_anac(load, code):
    info = load(CD_CLS=code, type="E295")
    assert info.kind is None
    assert identify(Aircraft(HEX, category="A3"), info).kind is None


HELICOPTERS = [
    "R22", "R44", "R66", "AS50", "AS55", "AS65", "EC20", "EC30", "EC35", "EC45", "A109", "A139",
    "B06", "B407", "B412", "B429", "H60", "S76", "S92",
]  # fmt: skip


@pytest.mark.parametrize("model", HELICOPTERS)
def test_helicoptero_pelo_modelo(load, model):
    assert classified(load(type=model)) == ("helicopter", "tipo")


@pytest.mark.parametrize(
    "model",
    ["A320", "A20N", "B738", "B77W", "E295", "C172", "AT76", "PA34", "BE20", "GLF5", "SR22", "ZZZZ"],
)
def test_modelos_de_aviao(load, model):
    assert classified(load(type=model)) == (None, None)


def test_ordem_das_fontes(load):
    """ANAC antes do modelo, e o modelo antes da categoria."""
    assert classified(load(CD_CLS="H1T", type="AS50"), "A7") == ("helicopter", "anac")
    assert classified(load(CD_CLS="", type="AS50"), "A7") == ("helicopter", "tipo")
    assert classified(load(CD_CLS="", type="ZZZZ"), "A7") == ("helicopter", "categoria")
    # Uma categoria errada não desfaz o que veio das bases.
    assert classified(load(CD_CLS="H1T", type="ZZZZ"), "A3") == ("helicopter", "anac")
    assert classified(load(CD_CLS="", type="AS50"), "A3") == ("helicopter", "tipo")


@pytest.mark.parametrize(("category", "kind"), [("A7", "helicopter"), ("A3", None), (None, None)])
def test_helicoptero_pela_categoria(category, kind):
    assert identify(Aircraft(HEX, category=category), None).kind == kind
    assert identify(Aircraft(HEX, category=category), AircraftInfo(HEX)).kind == kind


def test_identify_completa_e_devolve_o_mesmo_objeto():
    plane = Aircraft(HEX, registration="ANTIGA", category="A3")
    info = AircraftInfo(HEX, "PR-TST", "AS50", kind="helicopter", agency="fire")
    assert identify(plane, info) is plane
    assert (plane.registration, plane.type) == ("PR-TST", "AS50")
    assert (plane.kind, plane.agency) == ("helicopter", "fire")


# --- segurança pública ------------------------------------------------------

AGENCIES = {
    "POLICIA MILITAR DO ESTADO DE TERRA FICTICIA": "police",
    "Polícia Militar do Estado de Serra Inventada": "police",
    "POLICIA CIVIL DO ESTADO DE TERRA FICTICIA": "police",
    "POLÍCIA CIVIL DO ESTADO DE SERRA INVENTADA": "police",
    "DEPARTAMENTO DE POLICIA FEDERAL": "police",
    "POLICIA FEDERAL": "police",
    "DEPARTAMENTO DE POLÍCIA RODOVIÁRIA FEDERAL": "police",
    "POLICIA CIENTIFICA DO ESTADO DE TERRA FICTICIA": "police",
    "CORPO DE BOMBEIROS MILITAR DO ESTADO DE TERRA FICTICIA": "fire",
    "CORPO DE BOMBEIROS MILITAR DE SERRA INVENTADA": "fire",
    "SECRETARIA DE ESTADO DA SEGURANCA PUBLICA": "security",
    "SECRETARIA DE SEGURANÇA PÚBLICA DO ESTADO DE TERRA FICTICIA": "security",
    "SECRETARIA DA SEGURANCA PUBLICA E DEFESA SOCIAL": "security",
}


@pytest.mark.parametrize(("name", "agency"), AGENCIES.items())
def test_orgao_publico(load, name, agency):
    info = load(operator=name)
    assert info.agency == agency
    assert info.agency_name.casefold() == name.casefold()
    assert identify(Aircraft(HEX), info).agency == agency
    assert info.operator is None


# Só parecem órgãos públicos: sobrenomes, associações, sindicatos e empresas.
IMPOSTORS = [
    "FULANO POLICIA IMAGINARIO", "BELTRANA BOMBEIROS FICTICIA", "SICRANO MILITAR DE TESTE",
    "FULANA POLICIANO INVENTADA", "SICRANO FEDERAL FICTICIO",
    "ASSOCIACAO DOS OFICIAIS DA POLICIA MILITAR DE TERRA FICTICIA",
    "ASSOCIAÇÃO DE CABOS E SOLDADOS DA POLÍCIA MILITAR DE SERRA INVENTADA",
    "CLUBE DOS OFICIAIS DO CORPO DE BOMBEIROS DE TERRA FICTICIA",
    "SINDICATO DOS POLICIAIS CIVIS DE TERRA FICTICIA",
    "SINDICATO DA POLICIA CIVIL DE SERRA INVENTADA",
    "COOPERATIVA DE CREDITO DA POLICIA MILITAR FICTICIA LTDA",
    "FUNDACAO DE APOIO A POLICIA MILITAR FICTICIA",
    "CAIXA BENEFICENTE DA POLICIA MILITAR FICTICIA",
    "BOMBEIROS CIVIS FICTICIOS LTDA", "POLICIA MILITAR EVENTOS FICTICIOS S.A.",
    "SEGURANCA PUBLICA CONSULTORIA FICTICIA LTDA", "BANCO DA POLICIA MILITAR FICTICIO S/A",
]  # fmt: skip


@pytest.mark.parametrize("name", [*IMPOSTORS, OPERATOR])
def test_quem_so_parece_orgao_publico(load, folder, name):
    info = load(operator=name)
    assert (info.agency, info.agency_name) == (None, None)
    assert_not_stored(folder, name, OWNER, DOCUMENT)
    load.close()
    assert_not_stored(folder, name, OWNER, DOCUMENT)


def test_orgao_e_pessoa_na_mesma_aeronave(load, folder):
    """Entre vários operadores, só o órgão é guardado."""
    police = "POLICIA MILITAR DO ESTADO DE TERRA FICTICIA"
    person = "FULANO POLICIA IMAGINARIO"
    info = load(operator=[OPERATOR, police, person])
    assert (info.agency, info.agency_name) == ("police", police)
    assert_not_stored(folder, OPERATOR, OWNER, person, DOCUMENT)
    load.close()
    assert_not_stored(folder, OPERATOR, OWNER, person, DOCUMENT)


def test_proprietario_nunca_e_usado(load, folder):
    owner = "POLICIA CIVIL DO ESTADO DE SERRA INVENTADA"
    info = load(owner=owner, operator=OPERATOR)
    assert (info.agency, info.agency_name) == (None, None)
    assert_not_stored(folder, owner)


def test_nova_importacao_apaga_o_orgao_anterior(load):
    assert load(operator="POLICIA FEDERAL").agency == "police"
    info = load(operator=OPERATOR)
    assert (info.agency, info.agency_name) == (None, None)


@pytest.mark.parametrize(
    "content", ["", "[]", "[{}]", "null", "{", '[{"NOME": null}]', '["POLICIA FEDERAL"]', "5"]
)
def test_operadores_em_formato_inesperado(folder, tmp_path, content):
    """Um campo estranho não derruba a importação."""
    row = {"MARCAS": "PRTST", "DS_MODELO": "MODELO", "NM_FABRICANTE": "FABRICA", "CD_CLS": "H1T"}
    row["OPERADORES"] = content.replace('"', '""')
    lines = ["Atualizado em: 2026-12-25", ";".join(RAB_COLUMNS)]
    lines.append(";".join(f'"{row.get(c, "")}"' for c in RAB_COLUMNS))
    path = tmp_path / "r.csv"
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8-sig")
    base = AircraftDB(folder / "aircraft.sqlite")
    try:
        base.import_tar1090(write_tar1090(tmp_path / "a.csv.gz", [f"{HEX};PR-TST;ZZZZ;00;M;;;"]))
        assert base.import_rab(path) == 1
        assert base.lookup(HEX).kind == "helicopter"
    finally:
        base.close()


# --- serviço ----------------------------------------------------------------

ANAC = [
    {"MARCAS": "PRHLC", "DS_MODELO": "HELI TESTE", "NM_FABRICANTE": "FABRICA H", "CD_CLS": "H1T",
     "operator": "POLICIA MILITAR DO ESTADO DE TERRA FICTICIA"},
    {"MARCAS": "PSZZA", "DS_MODELO": "ERJ 190-400", "NM_FABRICANTE": "EMBRAER S.A.",
     "CD_CLS": "L2J"},
]  # fmt: skip
TAR = ["E4F001;PS-ZZA;E295;00;EMBRAER ERJ-190-400;;;"]


@pytest.fixture
async def service(aiohttp_server, session, tmp_path):
    bases = FakeBases(tar1090_bytes(TAR), rab_bytes(ANAC))
    server = await aiohttp_server(bases.app())
    made = []

    def make():
        result = EnrichmentService(
            Config(runtime_dir=tmp_path / "run", data_dir=tmp_path / "data", adsbdb_enabled=False),
            session, tar1090_url=str(server.make_url("/aircraft.csv.gz")),
            rab_url=str(server.make_url("/rab.csv")), adsbdb_url=str(server.make_url("/api")),
        )  # fmt: skip
        made.append(result)
        return result

    make.bases = bases
    yield make
    for item in made:
        await item.stop()


async def ready(make):
    result = make()
    await result.start()

    def complete():
        info = result.lookup_local("e4f001")
        return info and info.manufacturer

    await wait_until(complete)
    return result


@pytest.mark.parametrize("hex", ["e40000", "e7ffff", "E51234"])
@pytest.mark.parametrize("flight", ["PRHLC", "PR-HLC"])
async def test_matricula_pelo_indicativo(service, hex, flight):
    base = await ready(service)
    info = base.lookup_local(hex, flight)
    assert (info.hex, info.registration) == (hex.lower(), "PR-HLC")
    assert (info.model, info.manufacturer) == ("HELI TESTE", "FABRICA H")
    assert (info.kind, info.kind_source, info.agency) == ("helicopter", "anac", "police")
    details, _ = await base.details(hex, flight)
    assert (details.registration, details.agency) == ("PR-HLC", "police")


@pytest.mark.parametrize(
    ("hex", "flight"),
    [
        # fora da faixa brasileira
        ("e3ffff", "PRHLC"), ("e80000", "PRHLC"), ("a12345", "PRHLC"), ("~e40000", "PRHLC"),
        # não é uma marca existente na ANAC
        ("e40000", "PRZZZ"), ("e40000", "PRHL"), ("e40000", "PRHLC1"), ("e40000", "XPRHLC"),
        ("e40000", "TST7305"), ("e40000", "PRF01"), ("e40000", None), ("e40000", ""),
        ("e40000", "PR%"), ("e40000", "PR___"),
    ],
)  # fmt: skip
async def test_indicativo_que_nao_e_matricula(service, hex, flight):
    base = await ready(service)
    info = base.lookup_local(hex, flight)
    assert info is None or (info.registration, info.kind, info.agency) == (None, None, None)


async def test_a_matricula_da_base_prevalece(service):
    base = await ready(service)
    info = base.lookup_local("e4f001", "PRHLC")
    assert (info.registration, info.kind, info.agency) == ("PS-ZZA", None, None)


async def test_consulta_rapida(service):
    """Roda a cada segundo para cada aeronave no ar."""
    base = await ready(service)
    began = time.perf_counter()
    for i in range(2000):
        base.lookup_local(f"e4{i % 200:04x}", ("PRHLC", "TST7305", "PRZZZ", None)[i % 4])
    assert time.perf_counter() - began < 1


async def test_servico_nao_guarda_nomes(service, tmp_path):
    """Inclui o arquivo baixado, que traz os nomes e precisa ser apagado."""
    base = await ready(service)
    names = (OWNER, OPERATOR, DOCUMENT)

    def downloaded():
        return not list((tmp_path / "data").glob("*.part"))

    await wait_until(downloaded)
    assert_not_stored(tmp_path / "data", *names)
    await base.stop()
    assert_not_stored(tmp_path / "data", *names)


# Esquema da versão anterior, sem as colunas de classificação.
OLD_BASE = """
CREATE TABLE aircraft (hex TEXT PRIMARY KEY, registration TEXT, mark TEXT, type TEXT, model TEXT,
    year INTEGER) WITHOUT ROWID;
CREATE TABLE rab (mark TEXT PRIMARY KEY, model TEXT, manufacturer TEXT, year INTEGER,
    seats INTEGER, cva_valid_until TEXT) WITHOUT ROWID;
CREATE TABLE imports (source TEXT PRIMARY KEY, imported_at REAL NOT NULL);
INSERT INTO aircraft VALUES ('e4f001', 'PS-ZZA', 'PSZZA', 'E295', 'ANTIGO', 2019);
INSERT INTO rab VALUES ('PRHLC', 'ANTIGO', 'ANTIGA', 2019, 5, NULL);
"""


async def test_base_antiga_e_reimportada_sozinha(service, tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    conn = sqlite3.connect(data / "aircraft.sqlite")
    conn.executescript(OLD_BASE)
    for source in ("tar1090", "rab"):  # recente: pela idade, não seria baixada
        conn.execute("INSERT INTO imports VALUES (?, ?)", (source, time.time()))
    conn.commit()
    conn.close()
    base = service()
    await base.start()

    def imported():
        info = base.lookup_local("e40000", "PRHLC")
        return info and info.kind and info

    info = await wait_until(imported)
    assert (info.kind_source, info.agency) == ("anac", "police")
    assert base.lookup_local("e4f001").registration == "PS-ZZA"
    await base.stop()
    hits = len(service.bases.hits)
    again = service()
    await again.start()
    await asyncio.sleep(0.3)
    assert len(service.bases.hits) == hits  # só uma vez


# --- correções do admin -----------------------------------------------------

FIELDS = ("registration", "kind", "agency")


@pytest.fixture
def config(tmp_path):
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


@pytest.fixture
async def radar(browse, config):
    return await browse(create_app(config, simulate=True))


async def live(radar, accept) -> dict:
    """Primeira aeronave ao vivo que atende à condição."""

    def found(data):
        return [a for a in data["aircraft"] if accept(a)]

    async with radar.request("GET", "/api/events") as response:
        return found(await wait_event(sse_events(response), "aircraft", found))[0]


async def test_correcao_do_admin(browse, radar, config):
    before = await live(radar, lambda a: a["lat"] and not a["hex"].startswith("~"))
    hex_code = before["hex"]
    url, page = f"/api/identity/{hex_code}", f"/api/aircraft/{hex_code}"
    body = {"registration": "PR-ADM", "kind": "helicopter", "agency": "fire"}
    assert await radar.status("PUT", url, json=body) in (200, 201, 204)
    want = [body[name] for name in FIELDS]

    async def check(radar):
        plane = await live(radar, lambda a: a["hex"] == hex_code)
        assert [plane[name] for name in FIELDS] == want
        data = await radar.json(page)
        assert [data["aircraft"][name] for name in FIELDS] == want
        assert [data["info"][name] for name in FIELDS] == want
        assert data["info"]["kind_source"] == "admin"
        assert hex_code in str(await radar.json("/api/identity"))

    await check(radar)
    await radar.client.close()
    radar = await browse(create_app(config, simulate=True))  # a correção fica guardada
    await check(radar)
    assert await radar.status("DELETE", url) == 204
    plane = await live(radar, lambda a: a["hex"] == hex_code)
    assert [plane[name] for name in FIELDS] == [before[name] for name in FIELDS]
    assert hex_code not in str(await radar.json("/api/identity"))


async def test_correcao_prevalece_sobre_as_bases(load, config, browse, folder):
    """A primeira fonte é o admin, mesmo contra a ANAC."""
    assert load(CD_CLS="H1T", type="AS50").kind_source == "anac"
    load.close()
    config.data_dir = folder
    radar = await browse(create_app(config, simulate=True))
    enrich = radar.app[RADAR].enrich
    assert enrich.lookup_local(HEX).registration == "PR-TST"
    url = f"/api/identity/{HEX.upper()}"
    body = {"registration": "PR-ADM", "kind": "helicopter", "agency": "security"}
    assert await radar.status("PUT", url, json=body) in (200, 201, 204)
    info = enrich.lookup_local(HEX)
    assert (info.registration, info.kind_source, info.agency) == ("PR-ADM", "admin", "security")
    assert await radar.status("DELETE", url) == 204
    info = enrich.lookup_local(HEX)
    assert (info.registration, info.kind_source, info.agency) == ("PR-TST", "anac", None)


@pytest.mark.parametrize(
    "body",
    [{"kind": "foguete"}, {"agency": "exercito"}, {"kind": 1}, {"agency": True}, {"outro": "x"},
     {"registration": 5}, {"registration": "x" * 500}, {"registration": "<b>PR</b>"}, [], None],
    ids=str,
)  # fmt: skip
async def test_correcao_invalida(radar, body):
    before = await radar.json("/api/identity")
    assert await radar.status("PUT", f"/api/identity/{HEX}", json=body) == 400
    assert await radar.json("/api/identity") == before


@pytest.mark.parametrize("hex", ["xyz", "e4000", "e400011", "%27%20OR%201"])
async def test_correcao_com_codigo_invalido(radar, hex):
    url = f"/api/identity/{hex}"
    assert await radar.status("PUT", url, json={"kind": "helicopter"}) in (400, 404)
    assert await radar.status("DELETE", url) in (400, 404)


async def test_so_o_admin_corrige(radar):
    url = f"/api/identity/{HEX}"
    body = {"kind": "helicopter"}
    people = [(await radar.another(), 401)]
    people += [(await radar.person(name, name), 403) for name in ("visualizacao", "pesquisa")]
    for person, refusal in people:
        assert await person.status("PUT", url, json=body) == refusal
        assert await person.status("DELETE", url) == refusal
        assert await person.status("GET", "/api/identity") == refusal
    assert HEX not in str(await radar.json("/api/identity"))
