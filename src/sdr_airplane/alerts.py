"""Regras de alerta e avisos."""

import math
import os
import re
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import Aircraft
from .web_base import Level

GAP = 30 * 60.0  # sem sinal por mais tempo, é outra passagem
KEEP = 90 * 86400
MAX_RULES = 50  # por pessoa
MAX_EVENTS = 1000  # por pessoa
MAX_KM = 1000
SAVE_EVERY = 30.0
CLEAN_EVERY = 3600.0
KINDS = ("aircraft", "helicopter", "agency")
MATCH = re.compile(r"[A-Z0-9][A-Z0-9 -]{0,14}[A-Z0-9]")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user INTEGER NOT NULL, kind TEXT NOT NULL,
    match TEXT, max_km REAL, enabled INTEGER NOT NULL DEFAULT 1
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT, user INTEGER NOT NULL, rule INTEGER NOT NULL, ts REAL NOT NULL,
    hex TEXT NOT NULL, flight TEXT, registration TEXT, type TEXT, kind TEXT, agency TEXT,
    alt_ft INTEGER, speed_kt REAL, track REAL, distance_km REAL, ranged INTEGER NOT NULL, simulated INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS events_user ON events(user, id);
CREATE TABLE IF NOT EXISTS fired (
    rule INTEGER, hex TEXT, simulated INTEGER, last REAL NOT NULL, PRIMARY KEY (rule, hex, simulated)
) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS seen (user INTEGER PRIMARY KEY, until INTEGER NOT NULL);
"""
_EVENT = "id, rule, ts, hex, flight, registration, type, kind, agency, alt_ft, speed_kt, track, distance_km"
# Avisos por raio ficam escondidos de quem deixou de ser admin: a hora e a posição
# da aeronave ao entrar no raio permitiriam calcular onde está a antena.
_VISIBLE = "user = ? AND simulated = ? AND (? OR NOT ranged)"


class AlertError(Exception):
    """Pedido recusado. `status` é o código HTTP e o texto é para o usuário."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status


@dataclass
class Rule:
    id: int
    user: int
    kind: str
    match: str | None
    max_km: float | None
    enabled: bool


@dataclass
class _Passage:
    """Passagem que já gerou aviso."""

    last: float  # último sinal, no relógio de `uptime`
    rules: set[int] = field(default_factory=set)


def _uptime() -> float:
    """Tempo desde que o computador ligou. Não muda quando alguém acerta a hora."""
    return time.clock_gettime(time.CLOCK_BOOTTIME)


class Alerts:
    """Pode ser usada por várias threads, sempre fora do laço assíncrono."""

    def __init__(
        self, path: Path, *, simulated: bool = False,
        clock: Callable[[], float] = time.time, uptime: Callable[[], float] = _uptime,
    ) -> None:  # fmt: skip
        self._simulated = simulated
        self._clock = clock
        self._uptime = uptime
        self._lock = threading.RLock()
        self._saved_at = self._cleaned_at = float("-inf")
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        self._db = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        try:
            self._db.row_factory = sqlite3.Row
            self._db.executescript(_SCHEMA)
            self._rules = {
                row["id"]: Rule(**{**dict(row), "enabled": bool(row["enabled"])})
                for row in self._db.execute("SELECT * FROM rules")
            }
            self._people = {
                row[0] for row in self._db.execute("SELECT user FROM rules UNION SELECT user FROM events")
            }
            self._passages = self._load_passages()
        except BaseException:
            self._db.close()
            raise

    def _load_passages(self) -> dict[str, _Passage]:
        now, up = self._clock(), self._uptime()
        passages: dict[str, _Passage] = {}
        # Um aviso da simulação não pode calar o da aeronave real, nem o contrário.
        rows = self._db.execute("SELECT rule, hex, last FROM fired WHERE simulated = ?", (self._simulated,))
        for rule, hex_code, last in rows:
            # Último sinal no futuro: a hora voltou enquanto o programa estava parado.
            at = up - max(0.0, now - last)
            passage = passages.setdefault(hex_code, _Passage(at))
            passage.last = max(passage.last, at)
            passage.rules.add(rule)
        return passages

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        self._db.execute("BEGIN IMMEDIATE")
        try:
            yield self._db
            self._db.execute("COMMIT")
        except BaseException:
            if self._db.in_transaction:
                self._db.execute("ROLLBACK")
            raise

    def close(self) -> None:
        with self._lock:
            try:
                self._save_passages()
            finally:
                self._db.close()

    # --- Regras ---------------------------------------------------------------

    def rules(self, user: int, *, admin: bool, antenna: bool) -> list[dict[str, Any]]:
        """`paused`: por que uma regra com distância está parada, "level" ou "antenna"."""
        with self._lock:
            return [
                {
                    "id": rule.id, "kind": rule.kind, "match": rule.match,
                    "max_km": rule.max_km if admin else None, "enabled": rule.enabled,
                    "paused": None if rule.max_km is None else "level" if not admin else None if antenna else "antenna",
                }
                for rule in self._rules.values() if rule.user == user
            ]  # fmt: skip

    def create(self, user: int, kind: str, match: str | None = None, max_km: float | None = None) -> int:
        if kind not in KINDS:
            raise AlertError(400, "Tipo de alerta inexistente.")
        match, max_km = _match(kind, match), _distance(max_km)
        with self._lock:
            if sum(rule.user == user for rule in self._rules.values()) >= MAX_RULES:
                raise AlertError(409, f"O limite é de {MAX_RULES} alertas por pessoa. Exclua um para criar outro.")
            rule_id = self._db.execute(
                "INSERT INTO rules (user, kind, match, max_km) VALUES (?, ?, ?, ?)", (user, kind, match, max_km)
            ).lastrowid
            self._rules[rule_id] = Rule(rule_id, user, kind, match, max_km, True)
            self._people.add(user)
            return rule_id

    def update(self, user: int, rule_id: int, changes: dict[str, Any]) -> None:
        with self._lock:
            rule = self._own(user, rule_id)
            match = _match(rule.kind, changes["match"]) if "match" in changes else rule.match
            max_km = _distance(changes["max_km"]) if "max_km" in changes else rule.max_km
            enabled = changes.get("enabled", rule.enabled)
            self._db.execute(
                "UPDATE rules SET match = ?, max_km = ?, enabled = ? WHERE id = ?", (match, max_km, enabled, rule_id)
            )
            rule.match, rule.max_km, rule.enabled = match, max_km, enabled

    def delete(self, user: int, rule_id: int) -> None:
        with self._lock:
            self._own(user, rule_id)
            with self._write() as db:
                db.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
                db.execute("DELETE FROM fired WHERE rule = ?", (rule_id,))
            self._forget_rules({rule_id})

    def _own(self, user: int, rule_id: int) -> Rule:
        rule = self._rules.get(rule_id)
        if rule is None or rule.user != user:
            raise AlertError(404, "Alerta inexistente.")
        return rule

    def _forget_rules(self, ids: set[int]) -> None:
        for rule_id in ids:
            self._rules.pop(rule_id, None)
        for passage in self._passages.values():
            passage.rules -= ids

    # --- Avisos ---------------------------------------------------------------

    def events(self, user: int, *, admin: bool, after: int = 0, limit: int = 50) -> dict[str, Any]:
        """Do mais novo para o mais antigo. Só os `unread` primeiros da lista completa não foram lidos."""
        visible = (user, self._simulated, admin)
        with self._lock:
            rows = self._db.execute(
                f"SELECT {_EVENT} FROM events WHERE {_VISIBLE} AND id > ? ORDER BY id DESC LIMIT ?",
                (*visible, after, limit),
            ).fetchall()
            unread = self._db.execute(
                f"SELECT count(*) FROM events WHERE {_VISIBLE}"
                " AND id > coalesce((SELECT until FROM seen WHERE seen.user = ?), 0)",
                (*visible, user),
            ).fetchone()[0]
        events = [dict(row) if admin else {**dict(row), "distance_km": None} for row in rows]
        return {"events": events, "unread": unread}

    def read(self, user: int, until: int) -> None:
        with self._lock:
            # Um número maior que o último aviso marcaria como lidos os que ainda vão chegar.
            self._db.execute(
                "INSERT INTO seen SELECT ?1, min(?2, coalesce(max(id), 0)) FROM events WHERE user = ?1"
                " ON CONFLICT (user) DO UPDATE SET until = max(until, excluded.until)",
                (user, until),
            )

    @property
    def idle(self) -> bool:
        """Não há nada para avaliar."""
        return not self._people

    def check(
        self, planes: list[Aircraft], levels: dict[int, Level], antenna: tuple[float, float] | None,
        *, clock_ok: bool = True,
    ) -> None:  # fmt: skip
        """Avalia as aeronaves no ar. `planes`: já identificadas. `levels`: nível das pessoas, 0 se desativadas."""
        with self._lock:
            now, up = self._clock(), self._uptime()
            if gone := self._people - levels.keys():
                self._forget_people(gone)
            self._track(planes, up)
            self._fire(planes, levels, antenna, now)
            if up - self._saved_at >= SAVE_EVERY:
                self._save_passages()
                self._saved_at = up
            # Com a hora errada, os avisos novos pareceriam vencidos.
            if clock_ok and up - self._cleaned_at >= CLEAN_EVERY:
                self._db.execute("DELETE FROM events WHERE ts < ?", (now - KEEP,))
                self._cleaned_at = up

    def _forget_people(self, gone: set[int]) -> None:
        rules = {rule.id for rule in self._rules.values() if rule.user in gone}
        with self._write() as db:
            db.executemany("DELETE FROM fired WHERE rule = ?", [(rule,) for rule in rules])
            for table in ("rules", "events", "seen"):
                db.executemany(f"DELETE FROM {table} WHERE user = ?", [(user,) for user in gone])
        self._forget_rules(rules)
        self._people -= gone

    def _track(self, planes: list[Aircraft], up: float) -> None:
        """Atualiza o último sinal e encerra as passagens que terminaram."""
        signals = {plane.hex: up - max(0.0, plane.seen_s) for plane in planes}
        over = []
        for hex_code, passage in self._passages.items():
            if signals.get(hex_code, up) - passage.last > GAP:
                over.append(hex_code)
            elif hex_code in signals:
                passage.last = max(passage.last, signals[hex_code])
        if over:
            with self._write() as db:
                db.executemany(
                    "DELETE FROM fired WHERE hex = ? AND simulated = ?",
                    [(hex_code, self._simulated) for hex_code in over],
                )
            for hex_code in over:
                del self._passages[hex_code]

    def _fire(
        self, planes: list[Aircraft], levels: dict[int, Level], antenna: tuple[float, float] | None, now: float
    ) -> None:
        by_key: dict[str, list[Rule]] = {}
        by_kind: dict[str, list[Rule]] = {"helicopter": [], "agency": []}
        for rule in self._rules.values():
            level = levels.get(rule.user, 0)
            if not rule.enabled or level < Level.RESEARCH:
                continue
            if rule.max_km is not None and (level < Level.ADMIN or antenna is None):
                continue
            if rule.kind == "aircraft":
                by_key.setdefault(_key(rule.match), []).append(rule)
            else:
                by_kind[rule.kind].append(rule)

        found: list[tuple[Rule, Aircraft, float | None]] = []
        for plane in planes:
            rules: list[Rule] = []
            for key in {_key(plane.hex), _key(plane.registration), _key(plane.flight)}:
                rules += by_key.get(key, ())
            if plane.kind == "helicopter":
                rules += by_kind["helicopter"]
            if plane.agency:
                rules += by_kind["agency"]
            if not rules:
                continue
            passage = self._passages.get(plane.hex)
            distance = _distance_to(antenna, plane)
            for rule in rules:
                if passage and rule.id in passage.rules:
                    continue
                if rule.max_km is None or (distance is not None and distance <= rule.max_km):
                    found.append((rule, plane, distance))
        if found:
            self._save_events(found, now)

    def _save_events(self, found: list[tuple[Rule, Aircraft, float | None]], now: float) -> None:
        up = self._uptime()
        with self._write() as db:
            db.executemany(
                "INSERT INTO events (user, rule, ts, hex, flight, registration, type, kind, agency,"
                " alt_ft, speed_kt, track, distance_km, ranged, simulated) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    (
                        rule.user, rule.id, now, *map(_text, (plane.hex, plane.flight, plane.registration, plane.type)),
                        plane.kind, plane.agency, *map(_number, (plane.alt_ft, plane.speed_kt, plane.track)),
                        None if distance is None else round(distance, 1), rule.max_km is not None, self._simulated,
                    )
                    for rule, plane, distance in found
                ],
            )  # fmt: skip
            db.executemany(
                "INSERT OR REPLACE INTO fired VALUES (?, ?, ?, ?)",
                [
                    (rule.id, _text(plane.hex), self._simulated, now - max(0.0, plane.seen_s))
                    for rule, plane, _ in found
                ],
            )
            for user in {rule.user for rule, _, _ in found}:
                db.execute(
                    "DELETE FROM events WHERE user = ?1 AND id <="
                    " (SELECT id FROM events WHERE user = ?1 ORDER BY id DESC LIMIT 1 OFFSET ?2)",
                    (user, MAX_EVENTS),
                )
        # Só depois de gravado: se o disco falhar, a próxima avaliação tenta de novo.
        for rule, plane, _ in found:
            passage = self._passages.setdefault(plane.hex, _Passage(up - max(0.0, plane.seen_s)))
            passage.rules.add(rule.id)

    def _save_passages(self) -> None:
        now, up = self._clock(), self._uptime()
        if self._passages:
            with self._write() as db:
                db.executemany(
                    "UPDATE fired SET last = ? WHERE hex = ? AND simulated = ?",
                    [
                        (now - (up - passage.last), _text(hex_code), self._simulated)
                        for hex_code, passage in self._passages.items()
                    ],
                )


def _key(value: str | None) -> str:
    return re.sub(r"[ ~-]", "", value or "").upper()  # "~": endereço que não é da ICAO


def _match(kind: str, value: str | None) -> str | None:
    if kind != "aircraft":
        if value is not None:
            raise AlertError(400, "Só o alerta de uma aeronave usa matrícula, indicativo ou código.")
        return None
    text = " ".join((value or "").upper().split())
    if not MATCH.fullmatch(text):
        raise AlertError(400, "Informe a matrícula, o indicativo ou o código ICAO completo, só com letras, números e hífen.")
    return text


def _distance(value: float | None) -> float | None:
    if value is not None and not 0 < value <= MAX_KM:  # NaN também é recusado
        raise AlertError(400, f"A distância deve ser maior que 0 e de até {MAX_KM} km.")
    return value


def _distance_to(antenna: tuple[float, float] | None, plane: Aircraft) -> float | None:
    """Quilômetros até a antena. None sem posição recente."""
    if antenna is None or plane.lat is None or plane.lon is None or plane.stale:
        return None
    if not (abs(plane.lat) <= 90 and abs(plane.lon) <= 180):
        return None
    lat1, lon1, lat2, lon2 = map(math.radians, (*antenna, plane.lat, plane.lon))
    a = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(min(1.0, a)))


def _text(value: str | None) -> str | None:
    """Texto do rádio que cabe no banco: um caractere inválido não pode impedir os outros avisos."""
    return value[:40].encode("utf-8", "replace").decode() if value else None


def _number(value: float | None) -> float | None:
    return value if value is not None and abs(value) < 1e9 else None
