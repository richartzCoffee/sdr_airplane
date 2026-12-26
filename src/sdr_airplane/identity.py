"""Correções locais feitas pelo administrador para a identificação."""

import re
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path

from .enrich.db import normalize_hex

KINDS = frozenset({"helicopter"})
AGENCIES = frozenset({"police", "fire", "security"})
_REGISTRATION = re.compile(r"[A-Z0-9][A-Z0-9 -]{1,10}[A-Z0-9]")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS identity (
    hex TEXT PRIMARY KEY,
    registration TEXT,
    kind TEXT,
    agency TEXT,
    registration_set INTEGER NOT NULL,
    kind_set INTEGER NOT NULL,
    agency_set INTEGER NOT NULL
) WITHOUT ROWID;
"""


@dataclass(frozen=True)
class Identity:
    """Valores escolhidos pelo administrador; ``*_set`` distingue nulo de ausente."""

    hex: str
    registration: str | None = None
    kind: str | None = None
    agency: str | None = None
    registration_set: bool = False
    kind_set: bool = False
    agency_set: bool = False

    def to_dict(self) -> dict[str, str | None]:
        result: dict[str, str | None] = {"hex": self.hex}
        for name in ("registration", "kind", "agency"):
            if getattr(self, f"{name}_set"):
                result[name] = getattr(self, name)
        return result


def normalize_registration(value: str) -> str | None:
    """Matrícula curta em maiúsculas, com hífen nas marcas brasileiras."""
    compact = re.sub(r"[ -]", "", value.upper())
    if re.fullmatch(r"P[PRSTU][A-Z]{3}", compact):
        return f"{compact[:2]}-{compact[2:]}"
    cleaned = " ".join(value.upper().split())
    return cleaned if _REGISTRATION.fullmatch(cleaned) else None


class IdentityStore:
    """Banco pequeno com cópia em memória para a identificação a cada segundo."""

    def __init__(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        self._path = path
        self._lock = threading.Lock()
        self._closed = False
        conn = sqlite3.connect(path)
        try:
            conn.executescript(_SCHEMA)
            self._items = {
                row[0]: Identity(
                    row[0], row[1], row[2], row[3], bool(row[4]), bool(row[5]), bool(row[6])
                )
                for row in conn.execute(
                    "SELECT hex, registration, kind, agency, registration_set, kind_set, agency_set FROM identity"
                )
            }
        finally:
            conn.close()

    def get(self, hex_code: str) -> Identity | None:
        key = normalize_hex(hex_code)
        if key is None:
            return None
        with self._lock:
            return self._items.get(key)

    def all(self) -> list[Identity]:
        with self._lock:
            return sorted(self._items.values(), key=lambda item: item.hex)

    def put(self, hex_code: str, values: dict[str, str | None]) -> Identity:
        """Atualiza só os campos presentes. Deve ser chamado fora do laço assíncrono."""
        key = normalize_hex(hex_code)
        if key is None:
            raise ValueError("Código ICAO inválido.")
        if not values or values.keys() - {"registration", "kind", "agency"}:
            raise ValueError("Correção inválida.")
        if "registration" in values and values["registration"] is not None:
            registration = normalize_registration(values["registration"])
            if registration is None:
                raise ValueError("Matrícula inválida.")
            values = values | {"registration": registration}
        if "kind" in values and values["kind"] not in KINDS | {None}:
            raise ValueError("Tipo de aeronave inválido.")
        if "agency" in values and values["agency"] not in AGENCIES | {None}:
            raise ValueError("Órgão de segurança inválido.")

        with self._lock:
            if self._closed:
                raise RuntimeError("Base de correções fechada.")
            item = self._items.get(key, Identity(key))
            changed = {
                name: values[name] if name in values else getattr(item, name)
                for name in ("registration", "kind", "agency")
            }
            present = {
                name: name in values or getattr(item, f"{name}_set")
                for name in ("registration", "kind", "agency")
            }
            result = Identity(key, **changed, **{f"{name}_set": present[name] for name in present})
            conn = sqlite3.connect(self._path)
            try:
                with conn:
                    conn.execute(
                        """INSERT OR REPLACE INTO identity VALUES (?,?,?,?,?,?,?)""",
                        (
                            result.hex, result.registration, result.kind, result.agency,
                            result.registration_set, result.kind_set, result.agency_set,
                        ),
                    )
            finally:
                conn.close()
            self._items[key] = result
            return result

    def delete(self, hex_code: str) -> bool:
        """Apaga uma correção. Deve ser chamado fora do laço assíncrono."""
        key = normalize_hex(hex_code)
        if key is None:
            return False
        with self._lock:
            if self._closed:
                return False
            conn = sqlite3.connect(self._path)
            try:
                with conn:
                    found = conn.execute("DELETE FROM identity WHERE hex = ?", (key,)).rowcount > 0
            finally:
                conn.close()
            self._items.pop(key, None)
            return found

    def close(self) -> None:
        with self._lock:
            if not self._closed:
                self._closed = True
