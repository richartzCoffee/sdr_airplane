import gzip

import pytest

from helpers import (
    OPERATOR,
    OWNER,
    RAB_COLUMNS,
    RAB_ROWS,
    TAR_LINES,
    TAR_OPERATOR,
    write_rab,
    write_tar1090,
)
from sdr_airplane.enrich.db import AircraftDB


@pytest.fixture
def path(tmp_path):
    folder = tmp_path / "db"
    folder.mkdir()
    return folder / "aircraft.sqlite"


@pytest.fixture
def db(path):
    base = AircraftDB(path)
    yield base
    base.close()


@pytest.fixture
def tar(tmp_path):
    return write_tar1090(tmp_path / "aircraft.csv.gz")


@pytest.fixture
def rab(tmp_path):
    return write_rab(tmp_path / "rab.csv")


def test_base_vazia(db):
    assert db.lookup("e4f001") is None


def test_tar1090(db, tar):
    assert db.import_tar1090(tar) == len(TAR_LINES)
    info = db.lookup("e4f002")
    assert (info.hex, info.registration, info.type) == ("e4f002", "PR-TST", "B738")
    assert (info.model, info.year) == ("BOEING 737-800", 2010)
    assert db.lookup("e4f001").year is None
    assert db.lookup("000001") is None


def test_busca_ignora_maiusculas(db, tar):
    db.import_tar1090(tar)
    assert db.lookup("E4F001") == db.lookup("e4f001")
    assert db.lookup("E4F001").hex == "e4f001"


def test_anac_completa_pela_matricula(db, tar, rab):
    db.import_tar1090(tar)
    assert db.import_rab(rab) > 0
    info = db.lookup("e4f001")
    assert info.registration == "PS-ZZA"
    assert info.type == "E295"
    assert info.model == "ERJ 190-400"
    assert info.manufacturer == "EMBRAER S.A."
    assert (info.year, info.seats) == (2019, 143)
    assert info.cva_valid_until == "2027-03-15"


def test_campos_vazios_da_anac_nao_apagam_os_dados(db, tar, rab):
    db.import_tar1090(tar)
    db.import_rab(rab)
    info = db.lookup("e4f002")
    assert info.manufacturer == "BOEING COMPANY"
    assert (info.model, info.year) == ("BOEING 737-800", 2010)
    assert (info.seats, info.cva_valid_until) == (None, None)


def test_aeronave_estrangeira_sem_par_na_anac(db, tar, rab):
    db.import_tar1090(tar)
    db.import_rab(rab)
    info = db.lookup("4b1234")
    assert (info.registration, info.year, info.manufacturer) == ("HB-TST", 2005, None)


def test_atualizar_uma_base_mantem_a_outra(db, tar, rab):
    db.import_tar1090(tar)
    db.import_rab(rab)
    write_tar1090(tar, ["E4F001;PS-ZZA;E290;00;MODELO NOVO;;;"])
    db.import_tar1090(tar)
    info = db.lookup("e4f001")
    assert info.type == "E290"
    assert (info.manufacturer, info.seats) == ("EMBRAER S.A.", 143)


def test_colunas_da_anac_sao_achadas_pelo_nome(db, tar, tmp_path):
    db.import_tar1090(tar)
    db.import_rab(write_rab(tmp_path / "r.csv", columns=RAB_COLUMNS[::-1]))
    info = db.lookup("e4f001")
    assert (info.manufacturer, info.seats) == ("EMBRAER S.A.", 143)


def test_dados_persistem(path, tar, rab):
    first = AircraftDB(path)
    first.import_tar1090(tar)
    first.import_rab(rab)
    expected = first.lookup("e4f001")
    first.close()
    second = AircraftDB(path)
    assert second.lookup("e4f001") == expected
    second.close()


@pytest.mark.parametrize("nome", [OWNER, OPERATOR, TAR_OPERATOR], ids=["dono", "operador", "tar"])
def test_nomes_de_pessoas_nunca_sao_gravados(path, tar, rab, nome):
    """Proprietário e operador da ANAC e a coluna `operador` do tar1090-db.

    O contrato 2 permite ler OPERADORES, mas só guarda nome de órgão público.
    """
    db = AircraftDB(path)
    db.import_tar1090(tar)
    db.import_rab(rab)
    assert [db.lookup(h).operator for h in ("e4f001", "e4f002", "4b1234")] == [None] * 3

    def conferir():
        # Inclui os arquivos auxiliares do SQLite (-wal, -journal).
        for file in path.parent.iterdir():
            assert nome.lower().encode() not in file.read_bytes().lower()

    conferir()
    db.close()
    assert path.exists()
    conferir()


def truncated_gzip() -> bytes:
    lines = "\n".join(f"{i:06X};N{i * 7919};B738;00;MODELO {i * 104729};;;" for i in range(20000))
    data = gzip.compress(lines.encode())
    return data[: len(data) // 2]


@pytest.mark.parametrize(
    "content",
    [b"", gzip.compress(b""), b"<html>erro</html>", gzip.compress(b"<html>erro</html>\n"),
     truncated_gzip()],
    ids=["zero-bytes", "gzip-vazio", "nao-gzip", "gzip-com-html", "gzip-cortado"],
)  # fmt: skip
def test_tar1090_invalido_mantem_a_base_anterior(db, tar, rab, content):
    db.import_tar1090(tar)
    db.import_rab(rab)
    before = [db.lookup(h) for h in ("e4f001", "e4f002", "4b1234")]
    tar.write_bytes(content)
    with pytest.raises(ValueError):
        db.import_tar1090(tar)
    assert [db.lookup(h) for h in ("e4f001", "e4f002", "4b1234")] == before
    assert db.lookup("000001") is None  # nada do arquivo cortado


@pytest.mark.parametrize("caso", ["zero-bytes", "html", "sem-linhas", "sem-coluna"])
def test_anac_invalido_mantem_a_base_anterior(db, tar, rab, caso):
    db.import_tar1090(tar)
    db.import_rab(rab)
    before = db.lookup("e4f001")
    if caso == "zero-bytes":
        rab.write_bytes(b"")
    elif caso == "html":
        rab.write_bytes(b"<html>\n<body>erro</body>\n</html>\n")
    elif caso == "sem-linhas":
        write_rab(rab, rows=[])
    else:
        write_rab(rab, RAB_ROWS, [c for c in RAB_COLUMNS if c != "MARCAS"])
    with pytest.raises(ValueError):
        db.import_rab(rab)
    assert db.lookup("e4f001") == before
