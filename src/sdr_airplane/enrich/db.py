"""Base local de aeronaves em SQLite: tar1090-db e registro da ANAC."""

import csv
import gzip
import itertools
import json
import re
import sqlite3
import threading
import time
import unicodedata
import zlib
from collections.abc import Iterable, Iterator
from datetime import datetime
from pathlib import Path

from ..models import AircraftInfo

TAR1090 = "tar1090"
RAB = "rab"

_HEX = re.compile(r"[0-9A-Fa-f]{6}")
_RAB_COLUMNS = (
    "MARCAS",
    "DS_MODELO",
    "NM_FABRICANTE",
    "NR_ANO_FABRICACAO",
    "NR_ASSENTOS",
    "DT_VALIDADE_CVA",
    "DT_CANC",
    "CD_CLS",
    "CD_TIPO_ICAO",
    "OPERADORES",
)
_SCHEMA = """
CREATE TABLE IF NOT EXISTS aircraft (
    hex TEXT PRIMARY KEY, registration TEXT, mark TEXT, type TEXT, model TEXT,
    year INTEGER
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS rab (
    mark TEXT PRIMARY KEY, model TEXT, manufacturer TEXT, year INTEGER,
    seats INTEGER, cva_valid_until TEXT, type TEXT, class_code TEXT,
    agency TEXT, agency_name TEXT
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS imports (source TEXT PRIMARY KEY, imported_at REAL NOT NULL);
"""
# Com os nomes das colunas: numa base migrada, a ordem delas é outra.
_INSERT_RAB = """
INSERT INTO rab (mark, model, manufacturer, year, seats, cva_valid_until, type, class_code, agency, agency_name)
VALUES (?,?,?,?,?,?,?,?,?,?)
"""
_LOOKUP = """
SELECT a.registration, COALESCE(a.type, r.type), COALESCE(r.model, a.model), r.manufacturer,
       COALESCE(r.year, a.year), r.seats, r.cva_valid_until, r.class_code, r.agency, r.agency_name
FROM aircraft a LEFT JOIN rab r ON r.mark = a.mark WHERE a.hex = ?
"""
_LOOKUP_MARK = """
SELECT mark, type, model, manufacturer, year, seats, cva_valid_until, class_code, agency, agency_name
FROM rab WHERE mark = ?
"""
_RAB_EXTRA_COLUMNS = {
    "type": "TEXT",
    "class_code": "TEXT",
    "agency": "TEXT",
    "agency_name": "TEXT",
}
_BRAZILIAN_MARK = re.compile(r"P[PRSTU][A-Z]{3}")
_POLICE = re.compile(r"\bPOLICIA\s+(?:MILITAR|MIL|CIVIL|FEDERAL|RODOVIARIA|RODOV|CIENTIFICA)\b")
# Entidades privadas que citam um órgão no nome.
_PRIVATE = re.compile(
    r"\b(?:ASSOCIAC\w*|COOPERATIV\w*|SINDICATO\w*|CLUBE|GREMIO|FUNDACAO|INSTITUTO|CAIXA|BANCO|BENEFICENTE|AMIGOS|"
    r"EVENTOS|SERVICOS|COMERCIO|INDUSTRIA|TAXI|AEROTAXI|SEGUROS|PREVIDENCIA|CONSORCIO|LTDA|EIRELI|EPP|ME|MEI|S A|SA)\b"
)
_SECURITY = re.compile(r"\b(?:SEGURANCA|SEG)\s+(?:PUBLICA|PUBLIC|PUB)\b|\b(?:DEFESA|DEF)\s+SOCIAL\b")


class ImportCancelled(Exception):
    """A base foi fechada durante a importação."""


def normalize_hex(value: str) -> str | None:
    """Código ICAO em minúsculas; None se não for um código válido."""
    return value.lower() if _HEX.fullmatch(value) else None


def open_database(path: Path, schema: str, *, timeout: float = 5.0) -> sqlite3.Connection:
    """Abre a base em modo WAL. Um arquivo corrompido é renomeado e a base é recriada."""
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        return _connect(path, schema, timeout)
    except sqlite3.OperationalError:
        raise  # bloqueio, permissão ou disco: o arquivo não está corrompido
    except sqlite3.DatabaseError:
        path.replace(path.with_name(path.name + ".corrompido"))
        for suffix in ("-wal", "-shm"):
            path.with_name(path.name + suffix).unlink(missing_ok=True)
        return _connect(path, schema, timeout)


def _connect(path: Path, schema: str, timeout: float) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=timeout, check_same_thread=False)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA journal_size_limit=1000000")
        conn.executescript(schema)
    except BaseException:
        conn.close()
        raise
    return conn


class AircraftDB:
    """Pode ser usada por várias threads.

    A leitura e a importação usam conexões separadas. No modo WAL, a leitura vê a
    base anterior até o fim da transação e não espera a importação.
    """

    def __init__(self, path: Path) -> None:
        self._path = path
        self._reader = open_database(path, _SCHEMA)
        self._migrate_rab()
        self._read_lock = threading.Lock()
        self._import_lock = threading.Lock()
        self._closed = False

    def import_tar1090(self, gz_path: Path) -> int:
        """Substitui os dados do tar1090-db. Retorna a quantidade de aeronaves."""
        try:
            with gzip.open(gz_path, "rt", encoding="utf-8", errors="replace") as file:
                return self._replace(
                    TAR1090, "INSERT OR REPLACE INTO aircraft VALUES (?,?,?,?,?,?)", "aircraft", _tar1090_rows(file)
                )
        except (EOFError, gzip.BadGzipFile, zlib.error) as exc:
            raise ValueError(f"Arquivo do tar1090-db inválido ou incompleto: {exc}") from exc

    def import_rab(self, csv_path: Path) -> int:
        """Substitui os dados da ANAC. Retorna a quantidade de matrículas."""
        try:
            with open(csv_path, encoding="utf-8-sig", newline="") as file:
                return self._replace(RAB, _INSERT_RAB, "rab", _rab_rows(file))
        except (csv.Error, UnicodeDecodeError) as exc:
            raise ValueError(f"Arquivo da ANAC inválido: {exc}") from exc

    def lookup(self, hex: str) -> AircraftInfo | None:
        key = normalize_hex(hex)
        if key is None:
            return None
        row = self._read(_LOOKUP, key)
        return _info(key, row) if row else None

    def lookup_mark(self, mark: str, *, hex_code: str) -> AircraftInfo | None:
        """Procura a matrícula na ANAC para um endereço ICAO já validado."""
        key = normalize_hex(hex_code)
        normalized = _normalize_mark(mark)
        if key is None or normalized is None:
            return None
        row = self._read(_LOOKUP_MARK, normalized)
        return _info(key, row, registration=_display_mark(normalized)) if row else None

    def imported_at(self, source: str) -> float | None:
        """Hora UTC da última importação de TAR1090 ou RAB."""
        row = self._read("SELECT imported_at FROM imports WHERE source = ?", source)
        return row[0] if row else None

    def close(self) -> None:
        """Interrompe uma importação em curso, sem perder a base anterior, e fecha."""
        self._closed = True
        with self._import_lock, self._read_lock:
            self._reader.close()

    def _read(self, sql: str, key: str) -> tuple | None:
        with self._read_lock:
            return None if self._closed else self._reader.execute(sql, (key,)).fetchone()

    def _migrate_rab(self) -> None:
        """Uma ANAC importada antes da classificação recebe as colunas novas e é baixada de novo."""
        columns = {row[1] for row in self._reader.execute("PRAGMA table_info(rab)")}
        missing = _RAB_EXTRA_COLUMNS.keys() - columns
        if not missing:
            return
        with self._reader:
            for name in missing:
                self._reader.execute(f"ALTER TABLE rab ADD COLUMN {name} {_RAB_EXTRA_COLUMNS[name]}")
            self._reader.execute("DELETE FROM imports WHERE source = ?", (RAB,))

    def _replace(self, source: str, insert: str, table: str, rows: Iterable[tuple]) -> int:
        with self._import_lock:
            self._check_open()
            conn = sqlite3.connect(self._path, timeout=30)
            try:
                with conn:  # desfaz tudo se houver exceção
                    conn.execute(f"DELETE FROM {table}")
                    conn.executemany(insert, self._until_closed(rows))
                    count = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    if not count:
                        raise ValueError("Arquivo vazio ou sem linhas válidas")
                    conn.execute("INSERT OR REPLACE INTO imports VALUES (?, ?)", (source, time.time()))
                return count
            finally:
                conn.close()

    def _until_closed(self, rows: Iterable[tuple]) -> Iterator[tuple]:
        for row in rows:
            self._check_open()
            yield row

    def _check_open(self) -> None:
        if self._closed:
            raise ImportCancelled("Base de dados fechada")


def _tar1090_rows(lines: Iterable[str]) -> Iterator[tuple]:
    for line in lines:
        # Sem módulo csv: aspas no arquivo são texto comum.
        fields = [field.strip() or None for field in line.rstrip("\r\n").split(";")]
        if len(fields) < 6 or not fields[0]:
            continue
        key = normalize_hex(fields[0])
        if key is None:
            continue
        # O campo do operador é ignorado: contém nomes de pessoas físicas.
        registration, type_, model, year = fields[1], fields[2], fields[4], fields[5]
        mark = registration.replace("-", "").upper() if registration else None
        yield key, registration, mark, type_, model, _year(year)


def _rab_rows(file: Iterable[str]) -> Iterable[tuple]:
    # A linha 1 tem somente a data de atualização.
    reader = csv.reader(itertools.islice(file, 1, None), delimiter=";")
    header = next(reader, [])
    missing = [name for name in _RAB_COLUMNS if name != "DT_CANC" and name not in header]
    if missing:
        raise ValueError(f"Arquivo da ANAC sem as colunas: {', '.join(missing)}")
    index = {name: header.index(name) for name in _RAB_COLUMNS if name in header}

    # Há matrículas repetidas: vale a não cancelada e, depois, a mais completa.
    best: dict[str, tuple[tuple[bool, int], tuple]] = {}
    complete = True
    for row in reader:
        if not row:
            continue
        complete = len(row) == len(header)
        if not complete:
            continue
        value = {name: row[position].strip() for name, position in index.items()}
        mark = _normalize_mark(value["MARCAS"])
        if not mark:
            continue
        agency, agency_name = _public_agency(value["OPERADORES"])
        data = (
            value["DS_MODELO"] or None,
            value["NM_FABRICANTE"] or None,
            _year(value["NR_ANO_FABRICACAO"]),
            _positive(value["NR_ASSENTOS"]),
            _date(value["DT_VALIDADE_CVA"]),
            value["CD_TIPO_ICAO"] or None,
            value["CD_CLS"] or None,
            agency,
            agency_name,
        )
        score = (not value.get("DT_CANC"), sum(item is not None for item in data))
        if mark not in best or score > best[mark][0]:
            best[mark] = (score, (mark, *data))
    if not complete:
        raise ValueError("Arquivo da ANAC incompleto: a última linha está cortada")
    return (row for _, row in best.values())


def _positive(text: str | None) -> int | None:
    if not text or not (text.isascii() and text.isdigit()) or len(text) > 6:
        return None
    return int(text) or None


def _year(text: str | None) -> int | None:
    year = _positive(text)
    return year if year and 1900 <= year <= 2100 else None


def _date(text: str) -> str | None:
    """DDMMAAAA para ISO. Textos como ABORDO e ISENTA não são datas."""
    if len(text) != 8 or not (text.isascii() and text.isdigit()):
        return None
    try:
        return datetime.strptime(text, "%d%m%Y").date().isoformat()
    except ValueError:
        return None


def _normalize_mark(mark: str) -> str | None:
    value = mark.replace("-", "").strip().upper()
    return value or None


def _display_mark(mark: str) -> str:
    return f"{mark[:2]}-{mark[2:]}" if _BRAZILIAN_MARK.fullmatch(mark) else mark


def _info(hex_code: str, row: tuple, registration: str | None = None) -> AircraftInfo:
    """Converte a linha local sem expor os operadores que não são órgãos públicos."""
    reg, type_, model, manufacturer, year, seats, cva, class_code, agency, agency_name = row
    if registration is not None:
        reg = registration
    kind = "helicopter" if isinstance(class_code, str) and class_code.startswith("H") else None
    return AircraftInfo(
        hex=hex_code,
        registration=reg,
        type=type_,
        model=model,
        manufacturer=manufacturer,
        year=year,
        seats=seats,
        cva_valid_until=cva,
        kind=kind,
        kind_source="anac" if kind else None,
        agency=agency,
        agency_name=agency_name,
    )


def _public_agency(raw: str) -> tuple[str | None, str | None]:
    """Aceita somente nomes institucionais previstos no contrato, nunca pessoas."""
    try:
        operators = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return None, None
    if not isinstance(operators, list):
        return None, None
    for item in operators:
        if not isinstance(item, dict) or not isinstance(item.get("NOME"), str):
            continue
        name = " ".join(item["NOME"].split())
        folded = _fold(name)
        if _PRIVATE.search(folded):
            continue
        if "CORPO DE BOMBEIRO" in folded:
            return "fire", name
        if _POLICE.search(folded):
            return "police", name
        if "SECRETARIA" in folded and _SECURITY.search(folded):
            return "security", name
    return None, None


def _fold(value: str) -> str:
    value = "".join(
        char for char in unicodedata.normalize("NFD", value.upper()) if unicodedata.category(char) != "Mn"
    )
    return " ".join(re.sub(r"[^A-Z0-9]+", " ", value).split())
