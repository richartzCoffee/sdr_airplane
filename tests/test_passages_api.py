"""Pesquisa, proteção e exportação de passagens pela API."""

import json
import time
from urllib.parse import quote

import pytest

from airspace import Flight, Sky, passages
from flights import T0
from helpers import DAY
from sdr_airplane.config import Config
from sdr_airplane.models import Aircraft
from sdr_airplane.server import create_app

EVIL = "=1+1;\"<b>"
FLEET = [
    # hex, matrícula, indicativo, tipo, kind, agency, altitude, lat, lon, dia
    ("e40001", "PR-ABC", "AZU7305", "E295", None, None, 35000, -23.5, -46.6, 0),
    ("e40002", "PS-HLC", "PSHLC", "AS50", "helicopter", None, 1500, -23.6, -46.7, 1),
    ("e40003", "PT-PMX", "AGUIA1", "AS50", "helicopter", "police", 1200, -22.0, -43.0, 2),
    ("e40004", "PP-BOM", "BOMB_01", "B407", "helicopter", "fire", 900, -10.0, -40.0, 3),
    ("e40005", None, "100%", None, None, None, None, None, None, 4),
    ("e40006", "PR-XSS", EVIL, "C172", None, None, 5000, 10.0, 20.0, 5),
]


@pytest.fixture
def config(tmp_path):
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


@pytest.fixture
def sky(config):
    result = Sky(config.data_dir / "recordings.sqlite")
    yield result
    result.close()


@pytest.fixture
def fleet(sky) -> dict[str, int]:
    """{hex: id da passagem}"""
    for hex_code, reg, flight, type_, kind, agency, alt, lat, lon, day in FLEET:
        for t in range(0, 61, 10):
            plane = Aircraft(
                hex_code, flight=flight, registration=reg, type=type_, kind=kind, agency=agency,
                alt_ft=alt, lat=lat, lon=lon, seen_pos_s=None if lat is None else 0.0,
            )  # fmt: skip
            sky.index.add(T0 + day * DAY + t, [plane], 1)
    sky.index.flush()
    return {p["hex"]: p["id"] for p in sky.passages()}


@pytest.fixture
async def radar(browse, config):
    return await browse(create_app(config, simulate=True))


async def search(radar, query="", expect=200):
    return await radar.json(f"/api/passages?{query}", expect=expect)


async def found(radar, query="") -> list[str]:
    return [p["hex"][-1] for p in (await search(radar, query))["passages"]]


# --- pesquisa ---------------------------------------------------------------


async def test_mais_recentes_primeiro(fleet, radar):
    data = await search(radar)
    assert [p["hex"][-1] for p in data["passages"]] == list("654321")
    assert data["next"] is None
    first = data["passages"][-1]
    assert (first["id"], first["registration"], first["flight"]) == (
        fleet["e40001"], "PR-ABC", "AZU7305",
    )  # fmt: skip
    assert first["start"] == pytest.approx(T0, abs=1)
    assert first["end"] == pytest.approx(T0 + 60, abs=1)


@pytest.mark.parametrize(
    ("text", "want"),
    [
        ("PR-ABC", "1"), ("prabc", "1"), ("pr", "61"), ("PR-", "61"), ("azu73", "1"),
        ("AZU7305", "1"), ("E40003", "3"), ("e400", "654321"), ("abc", ""), ("7305", ""),
        ("ps-h", "2"), ("P-SHLC", "2"), ("nada", ""),
        # % e _ são texto comum
        ("%", ""), ("_", ""), ("100%", "5"), ("1%", ""), ("bomb_", "4"), ("bomb_01", "4"),
        ("a_u", ""), ("%abc", ""),
        # tentativas de injeção
        ("' OR 1=1 --", ""), ("'; DROP TABLE passages; --", ""), ('" OR ""="', ""), ("\\", ""),
        ("*", ""), ("=1+1", "6"), ("\x00", ""), ("é", ""),
    ],
)  # fmt: skip
async def test_texto_da_pesquisa(fleet, radar, text, want):
    assert await found(radar, f"q={quote(text)}") == list(want)
    assert len(await found(radar)) == len(FLEET)


async def test_filtros(fleet, radar):
    cases = {
        "q=": "654321",
        "type=AS50": "32",
        "kind=helicopter": "432",
        "agency=police": "3",
        "kind=helicopter&agency=fire": "4",
        "type=AS50&q=ps": "2",
        "min_alt=30000": "1",
        "max_alt=1000": "4",
        "min_alt=1000&max_alt=2000": "32",
        f"from={T0 + 2.5 * DAY}": "654",
        f"to={T0 + 1.5 * DAY}": "21",
        f"from={T0 + 0.5 * DAY}&to={T0 + 2.5 * DAY}": "32",
        "bbox=-24,-47,-23,-46": "21",  # sul, oeste, norte, leste
        "bbox=5,15,15,25": "6",
        "bbox=-24,-47,-23,-46&kind=helicopter": "2",
        "protected=1": "",
    }
    got = {query: "".join(await found(radar, query)) for query in cases}
    assert got == cases


async def test_periodo_que_corta_a_passagem_a_inclui(fleet, radar):
    assert await found(radar, f"from={T0 + 30}&to={T0 + 40}") == ["1"]


async def test_area_considera_o_trajeto_inteiro(sky, radar):
    """A passagem cruza a área, mesmo sem começar nem terminar nela."""
    sky.record(T0, 600, [Flight("e40009", lat=-23.5, lon=-46.6)])
    [row] = sky.passages("e40009")
    assert row["min_lon"] < -46.4 < -46.35 < row["max_lon"]
    assert await found(radar, "bbox=-24,-46.4,-23,-46.35") == ["9"]


@pytest.mark.parametrize(
    "query",
    ["limit=0", "limit=-1", "limit=abc", "limit=201", "from=abc", "to=nan", "from=inf",
     "min_alt=abc", "max_alt=nan", "bbox=1,2,3", "bbox=a,b,c,d", "bbox=1,2,3,4,5",
     "bbox=nan,0,1,1", "bbox=", "cursor=lixo", "cursor=%00", "cursor=-1"],
)  # fmt: skip
async def test_parametro_invalido(fleet, radar, query):
    """400, ou o parâmetro limitado; nunca erro interno nem resposta sem limite."""
    async with radar.request("GET", f"/api/passages?{query}") as response:
        assert response.status in (200, 400), await response.text()
        if response.status == 200:
            assert query.startswith(("limit", "cursor=-1", "bbox=")), query
            assert len((await response.json())["passages"]) <= 200


async def pages(radar, query):
    result, cursor = [], ""
    for _ in range(50):
        data = await search(radar, f"{query}{cursor}")
        result.append([p["id"] for p in data["passages"]])
        if data["next"] is None:
            return result
        assert isinstance(data["next"], str)
        cursor = f"&cursor={quote(data['next'], safe='')}"
    raise AssertionError("o cursor não termina")


async def test_paginas_sem_repetir_nem_pular(sky, radar):
    """Muitas passagens começam no mesmo segundo: o horário sozinho não serve de cursor."""
    index = passages.PassageIndex(sky.store)
    for start in (T0, T0 + DAY):
        for hex_code in (f"e4{i:04x}" for i in range(30)):
            index.add(start, [Aircraft(hex_code)], 1)
    index.flush()
    whole = [p["id"] for p in (await search(radar, "limit=200"))["passages"]]
    assert len(whole) == 60
    for size in (7, 30, 59, 60):
        got = await pages(radar, f"limit={size}")
        assert [len(page) for page in got[:-1]] == [size] * (len(got) - 1)
        assert [i for page in got for i in page] == whole
    assert len((await search(radar))["passages"]) == 50


async def test_passagem_nova_nao_desloca_as_paginas(fleet, sky, radar):
    first = await search(radar, "limit=3")
    sky.index.add(T0 + 30 * DAY, [Aircraft("ffffff")], 1)
    sky.index.flush()
    rest = await search(radar, f"limit=3&cursor={quote(first['next'], safe='')}")
    assert [p["hex"][-1] for p in rest["passages"]] == list("321")


async def test_um_milhao_de_passagens(sky, radar):
    """Meta do contrato: até 1 s neste computador."""
    count = 1_000_000
    with sky.store.connection() as conn:
        # Recriar os índices depois é mais rápido do que mantê-los durante a carga.
        kinds = "FROM sqlite_master WHERE type = 'index' AND tbl_name = 'passages' AND sql NOT NULL"
        indexes = conn.execute(f"SELECT name, sql {kinds}").fetchall()
        for name, _ in indexes:
            conn.execute(f'DROP INDEX "{name}"')
        conn.execute(
            "INSERT INTO passages (hex, flight, registration, type, kind, agency, start, \"end\","
            " min_alt, max_alt, min_lat, max_lat, min_lon, max_lon, recording, simulated) "
            "WITH RECURSIVE n(i) AS (SELECT 0 UNION ALL SELECT i + 1 FROM n WHERE i < ?) "
            "SELECT printf('%06x', i * 7919 % 16777216), printf('AZU%d', i * 31 % 10000),"
            " printf('PR-%c%c%c', 65 + i % 26, 65 + i / 26 % 26, 65 + i / 676 % 26), 'E295',"
            " CASE WHEN i % 5000 = 0 THEN 'helicopter' END, CASE WHEN i % 90000 = 0 THEN 'fire' END,"
            " ? + i * 60, ? + i * 60 + 900, 1000 + i % 30000, 2000 + i % 30000,"
            " -30 + i % 20, -29 + i % 20, -50 + i % 20, -49 + i % 20, 1, 0 FROM n",
            (count - 1, T0 - count * 60, T0 - count * 60),
        )
        for _, sql in indexes:
            conn.execute(sql)
    queries = ["", "q=PR-ABC", "q=azu7305", "q=0000", "q=nada", "kind=helicopter", "agency=fire",
               "type=XXXX", f"from={T0 - 9e6}&to={T0 - 8e6}", "min_alt=30999", "protected=1",
               f"to={T0 - count * 60 + 5000}", "bbox=40,40,41,41", "q=pr&kind=helicopter"]  # fmt: skip
    slow = {}
    for query in queries:
        began = time.perf_counter()
        await search(radar, f"limit=50&{query}")
        elapsed = time.perf_counter() - began
        if elapsed > 1:
            slow[query] = round(elapsed, 2)
    assert slow == {}


# --- uma passagem -----------------------------------------------------------


async def test_ficha_da_passagem(sky, radar):
    sky.record(T0, 900, [Flight("e4f001", silent=range(301, 500)), Flight("e4f002", lat=-10)])
    [row] = sky.passages("e4f001")
    data = await radar.json(f"/api/passages/{row['id']}")
    assert data.keys() == {"passage", "points", "info", "route"}
    assert (data["passage"]["id"], data["passage"]["hex"]) == (row["id"], "e4f001")
    fields = {"ts", "lat", "lon", "alt_ft", "speed_kt", "track", "on_ground", "gap"}
    assert all(p.keys() == fields for p in data["points"])
    assert all(p["lat"] < -20 for p in data["points"])
    assert data["points"][0]["ts"] == pytest.approx(T0, abs=1)
    assert data["points"][-1]["ts"] == pytest.approx(T0 + 900, abs=1)
    assert [p["gap"] for p in data["points"][1:]].count(True) == 1
    assert data["route"] is None  # simulação: sem consulta à internet


@pytest.mark.parametrize("path", ["999", "0", "abc", "-1", "9" * 30, "1%20OR%201=1"])
async def test_passagem_inexistente(fleet, radar, path):
    assert await radar.status("GET", f"/api/passages/{path}") in (400, 404)
    url = f"/api/passages/{path}/protection"
    assert await radar.status("PUT", url, json={"scope": "track"}) in (400, 404)


# --- proteção ---------------------------------------------------------------


async def test_marcar_e_desfazer(fleet, radar):
    bia = await radar.person("bia", "pesquisa")
    url = f"/api/passages/{fleet['e40003']}/protection"
    await bia.json(url, method="PUT", json={"scope": "track"}, expect=204)
    [marked] = (await search(bia, "protected=1"))["passages"]
    assert (marked["hex"], marked["protection"]) == ("e40003", "track")
    assert marked["protected_by"] == "bia"
    assert marked["protected_at"] == pytest.approx(time.time(), abs=60)
    await bia.json(url, method="PUT", json={"scope": "airspace"}, expect=204)
    await bia.json(url, method="DELETE", expect=204)
    assert await found(bia, "protected=1") == []


async def test_marca_de_outra_pessoa(fleet, radar):
    ana, bia = await radar.person("ana", "pesquisa"), await radar.person("bia", "pesquisa")
    url = f"/api/passages/{fleet['e40003']}/protection"
    await ana.json(url, method="PUT", json={"scope": "airspace"}, expect=204)

    async def marks():
        return [p["protection"] for p in (await search(ana, "protected=1"))["passages"]]

    assert await bia.status("DELETE", url) == 403
    assert await marks() == ["airspace"]
    # Marcar por cima não pode servir de atalho para desfazer.
    await bia.status("PUT", url, json={"scope": "track"})
    assert await marks() == ["airspace"]
    await bia.status("DELETE", url)
    assert await marks() == ["airspace"]
    await radar.json(url, method="DELETE", expect=204)  # o admin pode
    assert await marks() == []


@pytest.mark.parametrize(
    "body", [{}, {"scope": "tudo"}, {"scope": None}, {"scope": 1}, {"scope": "track", "user": "x"},
             [], None, "track"], ids=str
)  # fmt: skip
async def test_marca_invalida(fleet, radar, body):
    url = f"/api/passages/{fleet['e40003']}/protection"
    assert await radar.status("PUT", url, json=body) == 400
    assert await found(radar, "protected=1") == []


# --- exportação -------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "mime"),
    [("csv", "text/csv"), ("geojson", "application/geo+json"),
     ("kml", "application/vnd.google-earth.kml+xml")],
)  # fmt: skip
async def test_baixar(sky, radar, name, mime):
    sky.record(T0, 300, [Flight("e4f001", fields={"flight": EVIL}), Flight("e4f002", lat=-10)])
    antenna = {"antenna_lat": -12.3456789, "antenna_lon": -45.6789123}
    await radar.json("/api/settings", method="PATCH", json=antenna)
    ids = ",".join(str(p["id"]) for p in sky.passages())
    bia = await radar.person("bia", "pesquisa")
    async with bia.request("GET", f"/api/passages/export?ids={ids}&format={name}") as response:
        assert response.status == 200
        assert response.content_type == mime
        header = response.headers["Content-Disposition"]
        text = await response.text("utf-8")
    assert header.startswith("attachment")
    assert f".{name}" in header
    assert not set("<>/\\") & set(header) and "\n" not in header
    assert "e4f001" in text.lower() and "e4f002" in text.lower()
    assert "12.345" not in text and "45.678" not in text  # posição da antena
    if name == "geojson":
        assert json.loads(text)["type"] == "FeatureCollection"


@pytest.mark.parametrize(
    "query",
    ["", "ids=", "ids=1", "format=csv", "ids=abc&format=csv", "ids=1,,2&format=csv",
     "ids=1&format=exe", "ids=1&format=../../x", "ids=-1&format=csv", "ids=1;2&format=csv",
     "ids=1,2,3,4,5,6,7,8,9,10,11&format=csv", "ids=999&format=csv", "ids=1,999&format=csv",
     "ids=" + "9" * 40 + "&format=csv"],
)  # fmt: skip
async def test_pedido_de_exportacao_invalido(fleet, radar, query):
    status = await radar.status("GET", f"/api/passages/export?{query}")
    assert status in ((200, 400) if query == "ids=1" else (400, 404)), status
