"""Arquivos exportados, lidos de volta com leitores independentes. Os dados são fictícios."""

import csv
import io
import itertools
import json
import re
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime

import pytest

from airspace import Flight, Sky, recording
from flights import T0
from helpers import Module
from sdr_airplane.config import Config
from sdr_airplane.models import AircraftInfo, RouteInfo
from sdr_airplane.server import create_app

export = Module("export")
KML, GX = "{http://www.opengis.net/kml/2.2}", "{http://www.google.com/kml/ext/2.2}"
MIMES = {
    "csv": "text/csv",
    "geojson": "application/geo+json",
    "kml": "application/vnd.google-earth.kml+xml",
}
formats = pytest.mark.parametrize("name", MIMES)
PASSAGE = {
    "id": 7, "hex": "e4f001", "flight": "TST7305", "registration": "PS-TST", "type": "E295",
    "kind": None, "agency": None, "start": T0, "end": T0 + 210, "min_alt": 1000, "max_alt": 10000,
    "min_lat": -23.61, "max_lat": -23.5, "min_lon": -46.71, "max_lon": -46.6, "recording": 1,
    "protection": None, "protected_by": None, "protected_at": None, "simulated": 0,
}  # fmt: skip
INFO = AircraftInfo("e4f001", "PS-TST", "E295", "MODELO TESTE", "FABRICA TESTE", 2019, 143)
ROUTE = RouteInfo("TST7305", "Empresa Teste", "ZZAA", "Origem Teste", "ZZBB", "Destino Teste")


def point(t, lat, lon, alt=10000, **fields):
    base = {"speed_kt": 250.0, "track": 90.0, "on_ground": False, "gap": False}
    return recording.TrackPoint(ts=T0 + t, lat=lat, lon=lon, alt_ft=alt, **base | fields)


def points():
    """Dois trechos, com 3 e 2 pontos, separados por uma falha de sinal."""
    return [
        point(0, -23.5, -46.6), point(10, -23.51, -46.61), point(20, -23.52, -46.62),
        point(200, -23.6, -46.7, gap=True), point(210, -23.61, -46.71),
    ]  # fmt: skip


def track(pts=None, info=INFO, route=ROUTE, **passage):
    return export.Track(PASSAGE | passage, points() if pts is None else pts, info, route)


def run(name, *tracks) -> str:
    content, _, _ = export.export(name, list(tracks) or [track()])
    assert isinstance(content, bytes)
    return content.decode("utf-8-sig")


# --- leitores ---------------------------------------------------------------


def moment(text: str) -> float | None:
    """Instante de um texto ISO 8601, que precisa estar em UTC."""
    if not re.match(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d", text):
        return None
    value = datetime.fromisoformat(text)
    assert value.tzinfo is not None and value.utcoffset().total_seconds() == 0, text
    return value.astimezone(UTC).timestamp()


def cells(text: str) -> list[list[str]]:
    return list(csv.reader(io.StringIO(text, newline=""), delimiter=";"))


def table(text: str) -> list[dict[str, str]]:
    """Linhas de pontos, pelo cabeçalho. Linhas de aviso são aceitas."""
    rows = cells(text)
    first = next(i for i, row in enumerate(rows) if any(moment(c) for c in row))
    header = next(row for row in reversed(rows[:first]) if len(row) == len(rows[first]))
    found = [row for row in rows[first:] if any(moment(c) for c in row)]
    return [dict(zip(header, row, strict=True)) for row in found]


def column(row: dict[str, str], name: str) -> str:
    return next(value for key, value in row.items() if name in key.lower())


def parse(text: str) -> dict:
    def invalid(name):
        raise AssertionError(f"não é JSON válido: {name}")

    return json.loads(text, parse_constant=invalid)


def check_geojson(data: dict) -> list[list]:
    """Confere a estrutura da RFC 7946 e devolve as linhas."""
    assert data["type"] == "FeatureCollection"
    assert "crs" not in data
    lines = []
    for feature in data["features"]:
        assert feature["type"] == "Feature"
        assert feature.keys() >= {"properties", "geometry"}
        geometry = feature["geometry"]
        if geometry is None:
            continue
        kind, coordinates = geometry["type"], geometry["coordinates"]
        groups = {"Point": [[coordinates]], "MultiPoint": [coordinates],
                  "LineString": [coordinates], "MultiLineString": coordinates}[kind]  # fmt: skip
        for position in itertools.chain(*groups):
            assert 2 <= len(position) <= 3
            assert all(type(value) in (int, float) for value in position)
            assert -180 <= position[0] <= 180 and -90 <= position[1] <= 90
        if "Line" in kind:
            lines += groups
    for line in lines:
        assert len(line) >= 2
        for a, b in itertools.pairwise(line):
            assert abs(a[0] - b[0]) < 180, "risca o mapa inteiro"
    return lines


def check_kml(text: str) -> list[tuple[str | None, list[float], list[list[float]]]]:
    """(altitudeMode, instantes, coordenadas) de cada gx:Track."""
    root = ET.fromstring(text)
    assert root.tag == f"{KML}kml"
    result = []
    for item in root.iter(f"{GX}Track"):
        whens = [moment(e.text) for e in item.findall(f"{KML}when")]
        coords = [[float(v) for v in e.text.split()] for e in item.findall(f"{GX}coord")]
        assert len(whens) == len(coords) > 0
        assert None not in whens
        result.append((item.findtext(f"{KML}altitudeMode"), whens, coords))
    return result


# --- todos os formatos ------------------------------------------------------


@formats
def test_tipo_e_extensao(name):
    _, mime, extension = export.export(name, [track()])
    assert mime.split(";")[0].strip() == MIMES[name]
    assert extension.lstrip(".") == name


@pytest.mark.parametrize("name", ["", "exe", "csv ", "../csv", "png"])
def test_formato_inexistente(name):
    with pytest.raises(ValueError):
        export.export(name, [track()])


@formats
def test_origem_precisao_e_rota_estimada(name):
    text = " ".join(run(name).lower().split())
    assert "ads-b" in text
    # Escrita ("60 m") ou em um campo com a unidade no nome ("accuracy_m").
    if name == "csv":
        rows = table(run(name))
        assert {v for k, v in rows[0].items() if k.endswith("_m") and "acc" in k} == {"60"}
    else:
        assert re.search(r"\b60 ?m\b|accuracy_m\W+60\b", text)
    assert "estimada pelo indicativo" in text
    assert "não é plano de voo" in text
    assert "zzaa" in text and "zzbb" in text


@formats
def test_dados_ausentes(name):
    empty = track(
        [point(0, -23.5, -46.6, None, speed_kt=None, track=None), point(5, -23.6, -46.6, None)],
        info=None, route=None, flight=None, registration=None, type=None,
        min_alt=None, max_alt=None,
    )  # fmt: skip
    text = run(name, empty)
    assert "e4f001" in text.lower()
    assert not re.search(r"\b(None|nan|NaN)\b", text)


@formats
@pytest.mark.parametrize("count", [0, 1])
def test_trajeto_minimo(name, count):
    text = run(name, track(points()[:count]))
    if name == "geojson":
        check_geojson(parse(text))
    elif name == "kml":
        check_kml(text)
    else:
        assert sum(any(moment(c) for c in row) for row in cells(text)) >= count


@formats
def test_nao_altera_a_entrada(name):
    item = track()
    before = repr(item)
    run(name, item)
    assert repr(item) == before


@formats
def test_dez_trajetos_longos(name):
    pts = [point(i, -23.5 + i / 1e5, -46.6 + i / 1e5) for i in range(3000)]
    began = time.perf_counter()
    text = run(name, *(track(pts, id=i) for i in range(10)))
    assert time.perf_counter() - began < 5
    assert text.count("-23.49") > 100


# --- CSV --------------------------------------------------------------------


def test_csv():
    content, _, _ = export.export("csv", [track(), track(hex="e4f002", flight="OUTRO")])
    assert content.startswith(b"\xef\xbb\xbf") and not content.startswith(b"\xef\xbb\xbf" * 2)
    rows = table(content.decode("utf-8-sig"))
    assert len(rows) == 10
    for row, want in zip(rows, points() * 2, strict=True):
        assert want.ts in [moment(cell) for cell in row.values()]
        # Ponto decimal: float() recusaria a vírgula.
        position = float(column(row, "lat")), float(column(row, "lon"))
        assert position == pytest.approx((want.lat, want.lon), abs=1e-5)
    assert sum("OUTRO" in row.values() for row in rows) == 5


FORMULAS = ["=1+1", "+1+1", "-1+1", "@SUM(A1)", "\t=1", "\r=1", '=HYPERLINK("http://x";"y")']


@pytest.mark.parametrize("text", FORMULAS, ids=repr)
def test_csv_nao_executa_formulas(text):
    info = AircraftInfo("e4f001", text, text, text, text, operator=text, agency_name=text)
    route = RouteInfo(text, text, text, text, text, text)
    item = track(info=info, route=route, flight=text, registration=text, type=text)
    found = [cell for row in cells(run("csv", item)) for cell in row]
    for cell in found:
        if cell.startswith(("=", "+", "-", "@", "\t", "\r")):
            float(cell)  # só número, como a latitude negativa
    assert any(cell.startswith("'") for cell in found)


@pytest.mark.parametrize("text", ["a;b", 'a"b', "a\nb", 'a\r\nb;c"', "ação"], ids=repr)
def test_csv_com_separador_no_texto(text):
    rows = table(run("csv", track(flight=text)))
    assert len(rows) == 5
    assert float(column(rows[0], "lat")) == pytest.approx(-23.5)


# --- GeoJSON ----------------------------------------------------------------


def test_geojson():
    lines = check_geojson(parse(run("geojson")))
    assert [len(line) for line in lines] == [3, 2]
    for position, p in zip(sum(lines, []), points(), strict=True):
        assert position == pytest.approx([p.lon, p.lat, 3048], abs=0.5)  # 10.000 pés


def test_geojson_varias_passagens():
    data = parse(run("geojson", track(), track(hex="e4f002")))
    assert len(check_geojson(data)) == 4
    assert "e4f002" in json.dumps(data["features"]).lower()


@pytest.mark.parametrize("sign", [1, -1], ids=["leste", "oeste"])
def test_geojson_cruza_a_longitude_180(sign):
    lons = [sign * lon for lon in (179.8, 179.95, -179.9, -179.75)]
    pts = [point(i * 10, 5.0 + i / 10, lon) for i, lon in enumerate(lons)]
    lines = check_geojson(parse(run("geojson", track(pts))))
    assert len(lines) == 2
    found = [position[0] for line in lines for position in line]
    assert [lon for lon in lons if not any(abs(lon - f) < 1e-4 for f in found)] == []


def test_geojson_vai_e_volta_na_longitude_180():
    lons = [179.9, -179.9, 179.9, -179.9, -179.8]
    pts = [point(i * 10, 5.0, lon) for i, lon in enumerate(lons)]
    check_geojson(parse(run("geojson", track(pts))))


def test_geojson_altitude_ausente_no_meio():
    pts = [point(0, -23.5, -46.6), point(10, -23.51, -46.61, None), point(20, -23.52, -46.62)]
    lines = check_geojson(parse(run("geojson", track(pts))))
    assert sum(map(len, lines)) >= 3


# --- KML --------------------------------------------------------------------


def test_kml():
    tracks = check_kml(run("kml"))
    assert [len(coords) for _, _, coords in tracks] == [3, 2]
    assert {mode for mode, _, _ in tracks} == {"absolute"}
    got = [(w, *c) for _, whens, coords in tracks for w, c in zip(whens, coords, strict=True)]
    for values, p in zip(got, points(), strict=True):
        assert values == pytest.approx((p.ts, p.lon, p.lat, 3048), abs=0.5)


def test_kml_no_solo():
    pts = [point(i, -23.5, -46.6 + i / 1000, None, on_ground=True) for i in range(5)]
    tracks = check_kml(run("kml", track(pts)))
    assert sum(len(coords) for _, _, coords in tracks) == 5
    assert {mode for mode, _, _ in tracks} == {"clampToGround"}


def test_kml_altitude_ausente_nao_vira_nivel_do_mar():
    """Sem altitude conhecida, o ponto não pode aparecer a 0 m de altitude absoluta."""
    pts = [point(0, -23.5, -46.6), point(10, -23.51, -46.61, None), point(20, -23.52, -46.62)]
    for mode, _, coords in check_kml(run("kml", track(pts))):
        if mode == "absolute":
            assert all(len(c) == 3 and c[2] > 1000 for c in coords)


def test_kml_cruza_a_longitude_180():
    pts = [point(i * 10, 5.0, lon) for i, lon in enumerate((179.8, 179.95, -179.9, -179.75))]
    coords = [c for _, _, line in check_kml(run("kml", track(pts))) for c in line]
    assert all(-180 <= c[0] <= 180 for c in coords)


# --- texto hostil -----------------------------------------------------------

HOSTILE = ['<b>&"\'</b>', "]]><script>alert(1)</script>", "&amp;", "a\x00b\x0bc", "x\ufffey",
           "</description></Placemark>"]  # fmt: skip


@pytest.mark.parametrize("text", HOSTILE, ids=ascii)
def test_texto_hostil(text):
    """Indicativo e nomes vêm do rádio e da internet."""
    info = AircraftInfo("e4f001", text, text, text, text, operator=text, agency_name=text)
    item = track(info=info, route=RouteInfo(text, text, text, text, text, text),
                 flight=text, registration=text, type=text)  # fmt: skip
    content = run("kml", item)
    root = ET.fromstring(content)
    names = {e.tag.rsplit("}", 1)[-1].lower() for e in root.iter()}
    assert names.isdisjoint({"script", "b"})
    assert [len(coords) for _, _, coords in check_kml(content)] == [3, 2]
    assert len(list(root.iter(f"{KML}Placemark"))) == len(
        list(ET.fromstring(run("kml")).iter(f"{KML}Placemark"))
    )
    assert len(check_geojson(parse(run("geojson", item)))) == 2
    assert len(table(run("csv", item))) == 5


def test_descricao_do_kml_nao_vira_html():
    """O Google Earth mostra a descrição como HTML, mesmo com o XML bem escapado."""
    text = '<img src="http://exemplo.invalid/x"><script>alert(1)</script>'
    content = run("kml", track(route=RouteInfo(text, text, text, text, text, text), flight=text))
    for element in ET.fromstring(content).iter(f"{KML}description"):
        assert not re.search(r"<\s*(script|img)\b", element.text or "", re.I)


# --- download ---------------------------------------------------------------


@pytest.fixture
def config(tmp_path):
    return Config(
        readsb_path=str(tmp_path / "nao-existe"), runtime_dir=tmp_path / "run",
        data_dir=tmp_path / "data", tile_enabled=False, adsbdb_enabled=False,
    )  # fmt: skip


@formats
async def test_baixar(browse, config, name):
    """O arquivo baixado traz os trajetos pedidos, e nunca a posição da antena."""
    sky = Sky(config.data_dir / "recordings.sqlite")
    flights = [Flight("e4f001", silent=range(101, 200)), Flight("e4f002", lat=-10.0),
               Flight("e40009", lat=5.0)]  # fmt: skip
    sky.record(T0, 300, flights)
    ids = {p["hex"]: p["id"] for p in sky.passages()}
    sky.close()
    radar = await browse(create_app(config, simulate=True))
    antenna = {"antenna_lat": -12.3456789, "antenna_lon": -45.6789123}
    await radar.json("/api/settings", method="PATCH", json=antenna)
    url = f"/api/passages/export?ids={ids['e4f001']},{ids['e4f002']}&format={name}"
    for person in (radar, await radar.person("bia", "pesquisa")):
        async with person.request("GET", url) as response:
            assert response.status == 200
            assert response.content_type == MIMES[name]
            assert response.headers["Content-Disposition"].startswith("attachment")
            text = (await response.read()).decode("utf-8-sig")
        assert "12.345" not in text and "45.678" not in text
        assert "e4f001" in text.lower() and "e4f002" in text.lower()
        assert "e40009" not in text.lower()  # não foi pedida
        if name == "csv":
            latitudes = [float(column(row, "lat")) for row in table(text)]
        elif name == "geojson":
            lines = check_geojson(parse(text))
            assert len(lines) == 3  # a falha de sinal divide o primeiro trajeto
            latitudes = [p[1] for line in lines for p in line]
        else:
            tracks = check_kml(text)
            assert len(tracks) == 3
            latitudes = [c[1] for _, _, coords in tracks for c in coords]
        assert {round(lat) for lat in latitudes} <= {-24, -23, -10}
        assert min(latitudes) < -20 and max(latitudes) > -11
