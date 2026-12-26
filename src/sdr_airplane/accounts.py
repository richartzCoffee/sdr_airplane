"""Pessoas, senhas, sessões e registro de ações."""

import hashlib
import hmac
import ipaddress
import os
import re
import secrets
import sqlite3
import threading
import time
import unicodedata
from base64 import b64decode, b64encode
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .web_base import Level

DAY = 86400
SESSION_IDLE = 30 * DAY
SESSIONS_PER_USER = 20
AUDIT_KEEP = 365 * DAY
CHECK_AFTER = 10.0  # se `maintain` atrasar, `session` confere as mudanças feitas por outro processo
SAVE_USE_EVERY = 3600  # o último uso da sessão vai ao disco no máximo uma vez por hora

# scrypt: 16 MB por cálculo, com tempo aumentado por P. Cabe na memória de um Raspberry Pi 3.
LOG_N, R, P = 14, 8, 5
MAX_MEMORY = 64 * 1024 * 1024
HASHES_AT_ONCE = 2

NAME = re.compile(r"(?:[^\W_]|[._-]){2,40}")
CODE_LETTERS = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"  # 5 bits por letra, sem 0/O e 1/I
CODE_LENGTH = 8

WINDOW = 15 * 60.0
FIRST_BLOCK = 30.0
MAX_BLOCK = 15 * 60.0
NAME_LIMIT = 5
ADDRESS_LIMIT = 20
LEVELS = {"visualizacao": Level.VIEWER, "pesquisa": Level.RESEARCH, "admin": Level.ADMIN}
LEVEL_NAMES = {level: name for name, level in LEVELS.items()}
WRONG_LOGIN = "Nome ou senha incorretos."

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, key TEXT NOT NULL UNIQUE,
    level INTEGER NOT NULL, password TEXT NOT NULL, must_change INTEGER NOT NULL,
    active INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL, last_login_at REAL
);
CREATE TABLE IF NOT EXISTS sessions (digest BLOB PRIMARY KEY, user INTEGER NOT NULL, used REAL NOT NULL) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS audit (
    id INTEGER PRIMARY KEY, ts REAL NOT NULL, user TEXT NOT NULL, action TEXT NOT NULL, detail TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS setup (id INTEGER PRIMARY KEY CHECK (id = 1), code TEXT NOT NULL);
"""


class AccountError(Exception):
    """Pedido recusado. `status` é o código HTTP e o texto é para o usuário."""

    def __init__(self, status: int, message: str, retry_after: int | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


@dataclass(frozen=True)
class User:
    id: int
    name: str
    level: Level
    must_change: bool
    active: bool


@dataclass
class _Session:
    user: int
    used: float
    saved: float


@dataclass
class _Failures:
    count: int = 0
    last: float = 0.0
    until: float = 0.0


class _Limiter:
    """Conta erros por chave. Do limite em diante, cada erro dobra a espera, até MAX_BLOCK."""

    def __init__(self) -> None:
        self._entries: dict[tuple, _Failures] = {}

    def _current(self, key: tuple, now: float) -> _Failures | None:
        entry = self._entries.get(key)
        # last > now: o relógio voltou, e a espera ficaria longa demais.
        if entry and (entry.last > now or now > max(entry.last, entry.until) + WINDOW):
            del self._entries[key]
            return None
        return entry

    def wait(self, key: tuple, now: float) -> float:
        entry = self._current(key, now)
        return max(0.0, entry.until - now) if entry else 0.0

    def hit(self, key: tuple, limit: int, now: float) -> bool:
        """Soma um erro. Verdadeiro se a chave ficou bloqueada."""
        if len(self._entries) > 1000:
            for old in list(self._entries):
                self._current(old, now)
        entry = self._current(key, now) or self._entries.setdefault(key, _Failures())
        entry.count += 1
        entry.last = now
        if entry.count < limit:
            return False
        entry.until = now + min(FIRST_BLOCK * 2 ** min(entry.count - limit, 10), MAX_BLOCK)
        return True

    def undo(self, key: tuple) -> None:
        if entry := self._entries.get(key):
            entry.count -= 1
            entry.until = 0.0

    def clear(self, key: tuple) -> None:
        self._entries.pop(key, None)

    def clear_all(self) -> None:
        self._entries.clear()


def _key(name: str) -> str:
    return unicodedata.normalize("NFKC", name).strip().casefold()


def _clean_name(name: str) -> str:
    name = unicodedata.normalize("NFKC", name).strip(" ")
    if not NAME.fullmatch(name):
        raise AccountError(400, "O nome precisa ter de 2 a 40 caracteres: letras, números, ponto, hífen ou sublinhado.")
    return name


def _check_password(password: str) -> None:
    if not 10 <= len(password) <= 200:
        raise AccountError(400, "A senha precisa ter de 10 a 200 caracteres.")


def _digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


def _is_loopback(address: str) -> bool:
    try:
        return ipaddress.ip_address(address).is_loopback
    except ValueError:
        return False


def _new_code() -> str:
    code = "".join(secrets.choice(CODE_LETTERS) for _ in range(CODE_LENGTH))
    return f"{code[:4]}-{code[4:]}"


def _same_code(typed: str, code: str) -> bool:
    plain = "".join(letter for letter in typed.upper() if letter in CODE_LETTERS)
    return hmac.compare_digest(plain, code.replace("-", ""))


class Accounts:
    """Pode ser usada por várias threads. `needs_setup` só lê a memória."""

    def __init__(self, path: Path, *, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self._lock = threading.RLock()
        self._hashing = threading.BoundedSemaphore(HASHES_AT_ONCE)
        self._limiter = _Limiter()
        self._known: set[tuple[str, str]] = set()  # (nome, endereço) que já entraram
        self._users: dict[int, User] = {}
        self._sessions: dict[bytes, _Session] = {}
        self._next_cleanup = 0.0
        self._checked = 0.0
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
        os.chmod(path, 0o600)
        self._db = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._db.executescript(_SCHEMA)
        # Nome inexistente é comparado com esta senha, para gastar o mesmo tempo.
        self._decoy = self._hash(secrets.token_urlsafe())
        with self._write() as db:
            if not db.execute("SELECT 1 FROM users WHERE level = ?", (Level.ADMIN,)).fetchone():
                db.execute("INSERT OR IGNORE INTO setup VALUES (1, ?)", (_new_code(),))
        self._version = self._data_version()
        self.maintain()

    # --- Banco ----------------------------------------------------------------

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield self._db
                self._db.execute("COMMIT")
            except BaseException:
                if self._db.in_transaction:
                    self._db.execute("ROLLBACK")
                raise
            self._load()

    def _load(self) -> None:
        users = {
            row["id"]: User(row["id"], row["name"], Level(row["level"]), bool(row["must_change"]), bool(row["active"]))
            for row in self._db.execute("SELECT * FROM users")
        }
        sessions = {}
        for row in self._db.execute("SELECT * FROM sessions"):
            old = self._sessions.get(row["digest"])
            used = max(old.used, row["used"]) if old else row["used"]
            sessions[row["digest"]] = _Session(row["user"], used, row["used"])
        self._users, self._sessions = users, sessions

    def _data_version(self) -> int:
        return self._db.execute("PRAGMA data_version").fetchone()[0]

    def _log(self, user: str, action: str, detail: str = "") -> None:
        self._db.execute(
            "INSERT INTO audit (ts, user, action, detail) VALUES (?, ?, ?, ?)",
            (self._clock(), user[:40], action[:80], detail[:300]),
        )

    def _refresh(self) -> None:
        with self._lock:
            self._checked = self._clock()
            version = self._data_version()
            if version != self._version:
                self._version = version
                self._load()
                self._limiter.clear_all()  # a senha pode ter sido redefinida pelo terminal

    def maintain(self) -> None:
        """Chamada a cada poucos segundos: vê mudanças feitas por outro processo e limpa o que venceu."""
        with self._lock:
            self._refresh()
            now = self._clock()
            used = [(s.used, digest) for digest, s in self._sessions.items() if s.used - s.saved > SAVE_USE_EVERY]
            clean = now >= self._next_cleanup
            if not used and not clean:
                return
            with self._write() as db:
                db.executemany("UPDATE sessions SET used = ? WHERE digest = ?", used)
                if clean:
                    db.execute("DELETE FROM sessions WHERE used < ?", (now - SESSION_IDLE,))
                    db.execute("DELETE FROM audit WHERE ts < ?", (now - AUDIT_KEEP,))
                    self._next_cleanup = now + DAY

    def close(self) -> None:
        used = [(s.used, digest) for digest, s in self._sessions.items() if s.used > s.saved]
        if used:
            with self._write() as db:
                db.executemany("UPDATE sessions SET used = max(used, ?) WHERE digest = ?", used)
        with self._lock:
            self._db.close()

    # --- Senha ----------------------------------------------------------------

    def _scrypt(self, password: str, salt: bytes, log_n: int, r: int, p: int) -> bytes:
        # A mesma letra acentuada pode chegar em formas diferentes, conforme o aparelho.
        data = unicodedata.normalize("NFKC", password).encode("utf-8", "surrogatepass")
        with self._hashing:
            return hashlib.scrypt(data, salt=salt, n=2**log_n, r=r, p=p, maxmem=MAX_MEMORY, dklen=32)

    def _hash(self, password: str) -> str:
        salt = secrets.token_bytes(16)
        digest = self._scrypt(password, salt, LOG_N, R, P)
        return f"scrypt${LOG_N}${R}${P}${b64encode(salt).decode()}${b64encode(digest).decode()}"

    def _matches(self, password: str, stored: str) -> bool:
        _, log_n, r, p, salt, digest = stored.split("$")
        if len(password) > 200:
            password = ""  # nunca é válida, mas gasta o mesmo tempo
        found = self._scrypt(password, b64decode(salt), int(log_n), int(r), int(p))
        return hmac.compare_digest(found, b64decode(digest))

    # --- Primeiro acesso ------------------------------------------------------

    @property
    def needs_setup(self) -> bool:
        return not any(user.level == Level.ADMIN for user in self._users.values())

    def setup_code(self) -> str | None:
        with self._lock:
            row = self._db.execute("SELECT code FROM setup").fetchone()
        return row["code"] if row else None

    def create_admin(self, name: str, password: str, code: str | None, address: str = "") -> User:
        """Cria o primeiro admin. `code=None` só para pedido feito no próprio computador."""
        attempt = ("code", address)
        with self._lock:
            expected = self.setup_code()
            if not self.needs_setup or expected is None:
                raise AccountError(409, "O admin já foi cadastrado. Entre com o nome e a senha.")
            if code is not None:
                self._refuse_if_blocked(attempt)
                if not _same_code(code, expected):
                    self._limiter.hit(attempt, NAME_LIMIT, self._clock())
                    raise AccountError(403, "Código de instalação incorreto.")
        name = _clean_name(name)
        _check_password(password)
        hashed = self._hash(password)
        with self._write() as db:
            # Conferido de novo dentro da transação: dois pedidos podem chegar juntos.
            if db.execute("SELECT 1 FROM users WHERE level = ?", (Level.ADMIN,)).fetchone():
                raise AccountError(409, "O admin já foi cadastrado. Entre com o nome e a senha.")
            user_id = self._insert(name, Level.ADMIN, hashed, must_change=False)
            db.execute("DELETE FROM setup")
            self._log(name, "primeiro acesso", "admin cadastrado")
        return self._users[user_id]

    def _insert(self, name: str, level: Level, hashed: str, *, must_change: bool) -> int:
        try:
            return self._db.execute(
                "INSERT INTO users (name, key, level, password, must_change, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (name, _key(name), level, hashed, must_change, self._clock()),
            ).lastrowid
        except sqlite3.IntegrityError:
            raise AccountError(409, "Já existe uma pessoa com este nome.") from None

    # --- Entrada e sessões ----------------------------------------------------

    def _refuse_if_blocked(self, *keys: tuple) -> None:
        now = self._clock()
        wait = max(self._limiter.wait(key, now) for key in keys)
        if wait > 0:
            seconds = int(wait) + 1
            when = f"{seconds} segundos" if seconds < 90 else f"{(seconds + 59) // 60} minutos"
            raise AccountError(429, f"Muitas tentativas erradas. Tente de novo em {when}.", seconds)

    def login(self, name: str, password: str, address: str) -> tuple[User, str]:
        key = _key(name)[:41]
        by_address = ("address", address)
        with self._lock:
            # Quem já entrou deste endereço, ou está no computador do radar, tem contagem
            # própria: erros feitos de outros aparelhos não trancam a pessoa para fora.
            trusted = (key, address) in self._known or _is_loopback(address)
            by_name = ("name", key, address if trusted else "")
            self._refuse_if_blocked(by_name, by_address)
            # O erro é contado antes do cálculo, senão tentativas simultâneas passariam do limite.
            now = self._clock()
            blocked = [self._limiter.hit(by_name, NAME_LIMIT, now), self._limiter.hit(by_address, ADDRESS_LIMIT, now)]
            row = self._db.execute("SELECT * FROM users WHERE key = ?", (key,)).fetchone()
        right = self._matches(password, row["password"] if row else self._decoy)
        if not (right and row and row["active"]):
            if any(blocked):
                # O nome digitado só é registrado se existir: às vezes é a senha, no campo errado.
                self.audit(row["name"] if row else "", "falhas em série", f"tentativas de entrar, de {address}")
            raise AccountError(401, WRONG_LOGIN)
        token = secrets.token_urlsafe(32)
        with self._write() as db:
            # A conta pode ter mudado durante o cálculo.
            same = db.execute(
                "UPDATE users SET last_login_at = ? WHERE id = ? AND active AND password = ?",
                (self._clock(), row["id"], row["password"]),
            ).rowcount
            if not same:
                raise AccountError(401, WRONG_LOGIN)
            self._insert_session(row["id"], token)
            self._log(row["name"], "entrou", f"de {address}")
            self._limiter.clear(by_name)
            self._limiter.undo(by_address)
            if len(self._known) > 1000:
                self._known.clear()
            self._known.add((key, address))
        return self._users[row["id"]], token

    def _insert_session(self, user_id: int, token: str) -> None:
        self._db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (_digest(token), user_id, self._clock()))
        self._db.execute(
            "DELETE FROM sessions WHERE user = ?1 AND digest NOT IN"
            " (SELECT digest FROM sessions WHERE user = ?1 ORDER BY used DESC LIMIT ?2)",
            (user_id, SESSIONS_PER_USER),
        )

    def open_session(self, user_id: int) -> str:
        token = secrets.token_urlsafe(32)
        with self._write():
            self._insert_session(user_id, token)
        return token

    def session(self, token: str) -> User | None:
        """Só memória enquanto `maintain` roda: pode ser chamada no laço assíncrono, a cada pedido."""
        now = self._clock()
        if abs(now - self._checked) > CHECK_AFTER:
            self._refresh()
        session = self._sessions.get(_digest(token))
        if session is None or now - session.used > SESSION_IDLE:
            return None
        user = self._users.get(session.user)
        if user is None or not user.active:
            return None
        session.used = now
        return user

    def logout(self, token: str) -> None:
        digest = _digest(token)
        if digest in self._sessions:
            with self._write() as db:
                db.execute("DELETE FROM sessions WHERE digest = ?", (digest,))

    def change_password(self, user_id: int, current: str, new: str, token: str) -> None:
        """Troca feita pela própria pessoa. Encerra as outras sessões dela."""
        _check_password(new)
        attempt = ("password", user_id)
        with self._lock:
            self._refuse_if_blocked(attempt)
            blocked = self._limiter.hit(attempt, NAME_LIMIT, self._clock())
            row = self._db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None or not self._matches(current, row["password"]):
            if blocked and row:
                self.audit(row["name"], "falhas em série", "senha atual incorreta ao trocar a senha")
            raise AccountError(403, "A senha atual está incorreta.")
        self._limiter.clear(attempt)
        if unicodedata.normalize("NFKC", new) == unicodedata.normalize("NFKC", current):
            raise AccountError(400, "A senha nova precisa ser diferente da atual.")
        hashed = self._hash(new)
        with self._write() as db:
            changed = db.execute(
                "UPDATE users SET password = ?, must_change = 0 WHERE id = ? AND active AND password = ?",
                (hashed, user_id, row["password"]),
            ).rowcount
            if not changed:
                raise AccountError(409, "A senha foi mudada por outra pessoa. Entre de novo.")
            db.execute("DELETE FROM sessions WHERE user = ? AND digest <> ?", (user_id, _digest(token)))
            self._log(row["name"], "trocou a senha")

    def reset_password(self, name: str, password: str) -> None:
        """Usada no terminal do computador do radar. Encerra as sessões da pessoa."""
        _check_password(password)
        hashed = self._hash(password)
        with self._write() as db:
            row = db.execute("SELECT id, name FROM users WHERE key = ?", (_key(name),)).fetchone()
            if row is None:
                raise AccountError(404, "Pessoa inexistente.")
            db.execute("UPDATE users SET password = ?, must_change = 0 WHERE id = ?", (hashed, row["id"]))
            db.execute("DELETE FROM sessions WHERE user = ?", (row["id"],))
            self._log("", "senha redefinida no terminal", row["name"])
            self._limiter.clear_all()

    # --- Pessoas --------------------------------------------------------------

    def users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT id, name, level, active, must_change, created_at, last_login_at FROM users ORDER BY key"
            ).fetchall()
        return [{**dict(row), "active": bool(row["active"]), "must_change": bool(row["must_change"])} for row in rows]

    def create_user(self, actor: User, name: str, level: Level, password: str) -> int:
        name = _clean_name(name)
        _check_password(password)
        hashed = self._hash(password)
        with self._write():
            self._check_actor(actor)
            user_id = self._insert(name, level, hashed, must_change=True)
            self._log(actor.name, "criou pessoa", f"{name}, nível {LEVEL_NAMES[level]}")
        return user_id

    def update_user(
        self, actor: User, user_id: int, *,
        level: Level | None = None, active: bool | None = None, password: str | None = None,
    ) -> None:  # fmt: skip
        if password is not None:
            _check_password(password)
        if user_id == actor.id and (active is False or (level is not None and level < actor.level)):
            raise AccountError(409, "Você não pode rebaixar nem desativar a própria conta.")
        hashed = self._hash(password) if password is not None else None
        with self._write() as db:
            self._check_actor(actor)
            row = self._target(user_id)
            changes = []
            if level is not None:
                db.execute("UPDATE users SET level = ? WHERE id = ?", (level, user_id))
                changes.append(f"nível {LEVEL_NAMES[level]}")
            if active is not None:
                db.execute("UPDATE users SET active = ? WHERE id = ?", (active, user_id))
                changes.append("conta ativada" if active else "conta desativada")
            if hashed is not None:
                db.execute("UPDATE users SET password = ?, must_change = 1 WHERE id = ?", (hashed, user_id))
                changes.append("senha provisória nova")
            self._require_admin()
            db.execute("DELETE FROM sessions WHERE user = ?", (user_id,))
            self._log(actor.name, "mudou pessoa", f"{row['name']}: {', '.join(changes)}")
            if hashed is not None:
                self._limiter.clear(("name", row["key"], ""))

    def delete_user(self, actor: User, user_id: int) -> None:
        if user_id == actor.id:
            raise AccountError(409, "Você não pode excluir a própria conta.")
        with self._write() as db:
            self._check_actor(actor)
            row = self._target(user_id)
            db.execute("DELETE FROM users WHERE id = ?", (user_id,))
            self._require_admin()
            db.execute("DELETE FROM sessions WHERE user = ?", (user_id,))
            self._log(actor.name, "excluiu pessoa", row["name"])

    def _target(self, user_id: int) -> sqlite3.Row:
        row = self._db.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if row is None:
            raise AccountError(404, "Pessoa inexistente.")
        return row

    def _check_actor(self, actor: User) -> None:
        """Quem pediu pode ter perdido o nível depois que o pedido começou."""
        if not self._db.execute(
            "SELECT 1 FROM users WHERE id = ? AND level = ? AND active", (actor.id, Level.ADMIN)
        ).fetchone():
            raise AccountError(403, "O seu nível de acesso não permite esta ação.")

    def _require_admin(self) -> None:
        """Chamada após a mudança, na mesma transação: sem admin ativo, tudo é desfeito."""
        if not self._db.execute("SELECT 1 FROM users WHERE level = ? AND active", (Level.ADMIN,)).fetchone():
            raise AccountError(409, "O sistema precisa de ao menos um admin ativo.")

    # --- Registro de ações ----------------------------------------------------

    def audit(self, user: str, action: str, detail: str = "") -> None:
        with self._write():
            self._log(user, action, detail)

    def entries(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._db.execute(
                "SELECT ts, user, action, detail FROM audit ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(row) for row in rows]
