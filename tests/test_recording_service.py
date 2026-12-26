"""Gravação contínua: quando grava, quando para e o que acontece com um banco antigo."""

import asyncio
import collections
import contextlib
import os
import shutil
import sqlite3
import threading
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path

import pytest

from airspace import Flight, Sky, assert_same_points
from flights import distance
from helpers import DAY, set_clock, wait_until
from sdr_airplane.config import Config
from sdr_airplane.recording import RecordingStore, Replay
from sdr_airplane.recording_service import RecordingService
from sdr_airplane.settings import Settings

HEX = "e4f001"
OLD_BASE = Path(__file__).parent / "fixtures" / "recordings-v1.sqlite"
GB = 10**9


class FakeState:
    """Uma aeronave sempre no ar, no lugar do receptor."""

    def __init__(self):
        self.flight = Flight(HEX)
        self.began = time.time()

    def snapshot(self, now=None):
        now = time.time() if now is None else now
        return [self.flight.at(max(0.0, now - self.began))]


@pytest.fixture
def config(tmp_path):
    return Config(data_dir=tmp_path / "data", runtime_dir=tmp_path / "run")


@pytest.fixture
def settings(config):
    return Settings(config.data_dir / "settings.json")


@pytest.fixture
async def make(config, settings):
    """Inicia o serviço como o radar faz. Encerrar também é como no radar."""
    running = []

    def identify(plane):
        return replace(plane, registration="PS-ZZA", type="E295", kind="helicopter", agency="police")

    async def _make():
        service = RecordingService(config, settings, FakeState(), identify, simulated=True)
        await service.start()
        task = asyncio.create_task(service.run())
        running.append((service, task))
        return service

    async def stop(service):
        for pair in list(running):
            if pair[0] is service:
                running.remove(pair)
                pair[1].cancel()
                await asyncio.gather(pair[1], return_exceptions=True)
                await service.stop()

    _make.stop = stop
    yield _make
    for service, _ in list(running):
        await stop(service)


@pytest.fixture
def disk(monkeypatch):
    """Espaço livre escolhido pelo teste."""
    state = {"free": 500 * GB}
    usage = collections.namedtuple("usage", "total used free")

    def disk_usage(_path):
        return usage(1000 * GB, 1000 * GB - state["free"], state["free"])

    real = os.statvfs

    def statvfs(path):
        blocks = state["free"] // 4096
        values = list(real(path))
        values[0:5] = [4096, 4096, 1000 * GB // 4096, blocks, blocks]
        return os.statvfs_result(values)

    monkeypatch.setattr(shutil, "disk_usage", disk_usage)
    monkeypatch.setattr(os, "statvfs", statvfs)
    return state


# --- gravação contínua ------------------------------------------------------


async def test_manual_por_padrao(make):
    service = await make()
    await asyncio.sleep(1.5)
    assert service.active is None
    assert service.problem is None
    recording_id = await service.begin()
    assert service.active["id"] == recording_id
    with pytest.raises(RuntimeError):
        await service.begin()
    assert await service.end() is True
    await asyncio.sleep(1.5)
    assert service.active is None  # não volta sozinha


async def test_continua_desde_o_inicio(make, settings):
    settings.update(record_always=True)
    service = await make()
    await wait_until(lambda: service.active)
    assert service.problem is None


async def test_reage_a_opcao_sem_reiniciar(make, settings):
    service = await make()
    assert service.active is None
    settings.update(record_always=True)
    await wait_until(lambda: service.active)
    settings.update(record_always=False)
    await asyncio.sleep(1.5)
    await service.end()  # no modo manual, a pessoa volta a decidir
    await asyncio.sleep(1.5)
    assert service.active is None


async def test_indexa_com_a_aeronave_identificada(make, settings, config):
    settings.update(record_always=True)
    service = await make()
    await wait_until(lambda: service.active)
    recording_id = service.active["id"]
    await asyncio.sleep(3.5)
    await make.stop(service)
    sky = Sky(config.data_dir / "recordings.sqlite")
    try:
        [passage] = sky.passages()
        assert passage["hex"] == HEX
        assert (passage["registration"], passage["type"]) == ("PS-ZZA", "E295")
        assert (passage["kind"], passage["agency"]) == ("helicopter", "police")
        assert passage["recording"] == recording_id
        assert passage["simulated"] == 1
        assert passage["end"] - passage["start"] >= 1
        assert sky.points(HEX, passage["start"] - 1, passage["end"] + 1)
    finally:
        sky.close()


async def test_falha_do_indice_nao_interrompe_a_gravacao(make, settings, monkeypatch):
    settings.update(record_always=True)
    service = await make()
    await wait_until(lambda: service.active)
    calls = []

    def broken(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("índice com defeito (teste)")

    monkeypatch.setattr(service.index, "add", broken)
    await wait_until(lambda: len(calls) >= 3)
    recording_id = service.active["id"]
    before = service.active
    assert before
    settings.update(record_always=False)
    await asyncio.sleep(1.2)
    await service.end()
    replay = Replay(service.store, recording_id)
    assert replay.end - replay.start >= 2
    assert replay.frame(replay.end - 0.5)


@pytest.fixture
def brazil(monkeypatch):
    monkeypatch.setenv("TZ", "America/Sao_Paulo")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


async def test_uma_gravacao_por_dia_na_meia_noite_local(brazil, make, settings, monkeypatch):
    real = time.time
    today = datetime.fromtimestamp(real())
    midnight = today.replace(hour=0, minute=0, second=0, microsecond=0).timestamp() + DAY
    assert midnight % DAY == 3 * 3600  # 0 h em São Paulo não é 0 h em UTC
    offset = midnight - 4 - real()
    monkeypatch.setattr(time, "time", lambda: real() + offset)
    settings.update(record_always=True)
    service = await make()
    await wait_until(lambda: service.active)
    first = service.active["id"]
    assert time.time() < midnight
    await wait_until(lambda: service.active and service.active["id"] != first)
    assert midnight - 0.01 <= time.time() <= midnight + 5
    await asyncio.sleep(2.5)
    new, old = service.store.list()
    assert old["id"] == first
    assert old["ended_at"] == pytest.approx(midnight, abs=3)
    assert new["ended_at"] is None
    # O voo não é cortado em dois.
    service.index.flush()
    with service.store.connection() as conn:
        assert conn.execute("SELECT COUNT(*) FROM passages").fetchone() == (1,)


async def test_sem_troca_na_meia_noite_utc(brazil, make, settings, monkeypatch):
    real = time.time
    offset = (real() // DAY + 1) * DAY - 2 - real()
    monkeypatch.setattr(time, "time", lambda: real() + offset)
    settings.update(record_always=True)
    service = await make()
    await wait_until(lambda: service.active)
    first = service.active["id"]
    await asyncio.sleep(4)
    assert service.active["id"] == first


async def test_hora_nao_confiavel(make, settings, monkeypatch):
    answer = {"ok": False}
    set_clock(monkeypatch, lambda: answer["ok"])
    settings.update(record_always=True)
    service = await make()
    problem = await wait_until(lambda: service.problem)
    assert "hora" in problem.lower() or "relógio" in problem.lower()
    assert service.active is None
    answer["ok"] = True
    await wait_until(lambda: service.active, timeout=30)
    await wait_until(lambda: service.problem is None)


# --- disco ------------------------------------------------------------------


async def test_disco_quase_cheio(make, settings, config, disk):
    """Para, avisa e volta sozinha com folga de 10%. Nunca apaga para liberar espaço."""
    sky = Sky(config.data_dir / "recordings.sqlite")
    sky.record(time.time() - 400 * DAY, 300, [Flight("e40001")])
    sky.close()
    settings.update(record_always=True, min_free_gb=10)
    service = await make()
    await wait_until(lambda: service.active)
    old = service.store.list()[-1]

    disk["free"] = 9 * GB
    await wait_until(lambda: service.active is None, timeout=40)
    problem = await wait_until(lambda: service.problem)
    assert "espaço" in problem.lower() or "disco" in problem.lower()
    disk["free"] = int(10.5 * GB)  # pouca folga: evita parar e voltar sem parar
    await asyncio.sleep(2.5)
    assert service.active is None
    disk["free"] = 12 * GB
    await wait_until(lambda: service.active, timeout=40)
    await wait_until(lambda: service.problem is None)
    assert old in service.store.list()


# --- limpeza ----------------------------------------------------------------


@pytest.mark.parametrize("trusted", [True, False], ids=["hora-certa", "hora-incerta"])
async def test_limpeza_ao_iniciar(make, settings, config, monkeypatch, trusted):
    set_clock(monkeypatch, trusted)
    now = time.time()
    sky = Sky(config.data_dir / "recordings.sqlite")
    sky.record(now - 10 * DAY, 300, [Flight("e40001"), Flight("e40002")])
    sky.record(now - DAY, 300, [Flight("e40003")])
    assert sky.index.protect(sky.passages("e40001")[0]["id"], "track", "ana")
    want = sky.points("e40001", now - 11 * DAY, now)
    sky.close()
    settings.update(retention_days=5)
    service = await make()

    def expired():
        with service.store.connection() as conn:
            sql = "SELECT COUNT(*) FROM chunks WHERE last < ?"
            return conn.execute(sql, (now - 5 * DAY,)).fetchone()[0]

    if trusted:
        await wait_until(lambda: expired() == 0)
    else:
        await asyncio.sleep(2.5)
        assert expired() > 0
        assert len(service.timeline.frame(now - 10 * DAY + 100)) == 2
    assert_same_points(service.timeline.points("e40001", now - 11 * DAY, now), want)
    assert service.timeline.frame(now - DAY + 100)


# --- banco antigo -----------------------------------------------------------
# recordings-v1.sqlite: criado pela versão anterior, com dados sintéticos. Duas gravações,
# em T e T + 1 dia; na primeira, e4f001 e e4f002; na segunda, só e4f001.


def raw(path, sql):
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


CONTENT = ("SELECT * FROM recordings ORDER BY id", "SELECT * FROM chunks ORDER BY recording, number",
           "SELECT * FROM seen ORDER BY recording, hex")  # fmt: skip


@pytest.fixture
def old_base(config):
    config.data_dir.mkdir(parents=True, exist_ok=True)
    path = config.data_dir / "recordings.sqlite"
    shutil.copy(OLD_BASE, path)
    return path


async def indexed(service) -> list[tuple[str, float, float]]:
    """Espera o fim da indexação: o índice é gravado aos poucos, e o fim da última cresce."""
    before, since = None, 0.0

    def finished():
        nonlocal before, since
        with service.store.connection() as conn:
            found = conn.execute('SELECT hex, start, "end" FROM passages ORDER BY start, hex')
            rows = found.fetchall()
        if rows != before:
            before, since = rows, time.monotonic()
        # As três aeronaves foram vistas pelos 300 s da gravação.
        complete = len(rows) >= 3 and all(end - begin >= 290 for _, begin, end in rows)
        return complete and time.monotonic() - since >= 0.5 and rows

    return await wait_until(finished, timeout=30, interval=0.05)


class Crashes:
    """Copia a pasta de dados antes de cada comando SQL: o que resta no disco em uma queda."""

    LIMIT = 400

    def __init__(self, folder: Path, target: Path):
        self.folder, self.target = folder, target
        self.copies: list[Path] = []
        self.errors: list[Exception] = []
        self._lock = threading.Lock()

    def install(self, monkeypatch) -> None:
        connect = sqlite3.connect

        def traced(database, *args, **kwargs):
            conn = connect(database, *args, **kwargs)
            if Path(str(database)).name == "recordings.sqlite":
                conn.set_trace_callback(self._copy)
            return conn

        monkeypatch.setattr(sqlite3, "connect", traced)

    def _files(self) -> dict[str, tuple[int, int]]:
        found = {}
        for path in self.folder.iterdir():
            with contextlib.suppress(FileNotFoundError):  # sumiu depois de listado
                stat = path.stat()
                found[path.name] = (stat.st_size, stat.st_mtime_ns)
        return found

    def _copy(self, _sql) -> None:
        with self._lock:
            if len(self.copies) >= self.LIMIT:
                return
            try:
                for _ in range(20):
                    target = self.target / str(len(self.copies))
                    shutil.rmtree(target, ignore_errors=True)
                    target.mkdir(parents=True)
                    before = self._files()
                    try:
                        for name in before:
                            shutil.copy2(self.folder / name, target / name)
                    except FileNotFoundError:
                        continue  # o journal sumiu: outra conexão concluiu uma transação
                    # Banco e journal têm de ser do mesmo instante.
                    if self._files() == before:
                        self.copies.append(target)
                        return
                shutil.rmtree(target)  # nunca usa uma cópia misturada
            except Exception as error:  # o sqlite3 esconderia o erro
                self.errors.append(error)

    def chosen(self) -> list[Path]:
        """Momentos espalhados pela atualização, metade deles no meio de uma transação."""

        def spread(items, count=4):
            return [items[i * (len(items) - 1) // (count - 1)] for i in range(count)] if items else []

        middle = [c for c in self.copies if (c / "recordings.sqlite-journal").exists()]
        return sorted({*spread(self.copies), *spread(middle)}, key=lambda c: int(c.name))


async def test_banco_antigo_e_atualizado_sem_perdas(make, old_base):
    want = [raw(old_base, sql) for sql in CONTENT]
    assert len(want[0]) == 2
    start = want[0][0][1]
    service = await make()
    rows = await indexed(service)
    assert [row[0] for row in rows] == ["e4f001", "e4f002", "e4f001"]
    assert rows[0][1] == pytest.approx(start, abs=60)
    assert rows[2][1] == pytest.approx(start + DAY, abs=60)
    assert [end - begin for _, begin, end in rows] == pytest.approx([300] * 3, abs=10)
    assert [raw(old_base, sql) for sql in CONTENT] == want
    assert len(service.store.list()) == 2
    assert {p.hex for p in service.timeline.frame(start + 200)} == {"e4f001", "e4f002"}
    # A cópia de segurança é o banco como era.
    copy = old_base.with_name("recordings.sqlite.antes-v2")
    assert [raw(copy, sql) for sql in CONTENT] == want
    tables = {name for (name,) in raw(copy, "SELECT name FROM sqlite_master WHERE type = 'table'")}
    assert tables.isdisjoint({"passages", "kept"})


async def test_banco_antigo_e_indexado_uma_vez(make, old_base):
    service = await make()
    rows = await indexed(service)
    [target, *_] = [r for r in range(1, 50) if service.index.get(r)]
    assert service.index.protect(target, "track", "ana")
    await make.stop(service)
    copy = old_base.with_name("recordings.sqlite.antes-v2")
    before = copy.read_bytes()
    service = await make()
    await asyncio.sleep(1.5)
    assert await indexed(service) == rows
    assert service.index.get(target)["protection"] == "track"
    assert copy.read_bytes() == before


async def test_indexacao_interrompida_recomeca(make, old_base):
    service = await make()
    await make.stop(service)  # encerrado logo ao abrir
    service = await make()
    rows = await indexed(service)
    await asyncio.sleep(1)
    assert await indexed(service) == rows
    assert len(rows) == 3


async def test_queda_durante_a_atualizacao(make, old_base, tmp_path, config, monkeypatch):
    """Abre cópias feitas em vários momentos, desde a primeira conexão com o banco antigo."""
    want = [raw(old_base, sql) for sql in CONTENT]
    crashes = Crashes(config.data_dir, tmp_path / "copias")
    with monkeypatch.context() as patch:
        crashes.install(patch)
        service = await make()
        rows = await indexed(service)
        await make.stop(service)
    assert crashes.errors == []
    assert len(crashes.copies) > 10
    for folder in crashes.chosen():
        config.data_dir = folder
        service = await make()
        assert await indexed(service) == rows, folder.name
        await make.stop(service)
        assert [raw(folder / "recordings.sqlite", sql) for sql in CONTENT] == want, folder.name


async def test_banco_novo_nao_gera_copia(make, config):
    service = await make()
    await asyncio.sleep(0.5)
    await make.stop(service)
    assert not (config.data_dir / "recordings.sqlite.antes-v2").exists()


async def test_limpeza_nao_apaga_o_que_ainda_nao_foi_indexado(make, old_base, settings):
    """Com prazo definido antes da atualização, o banco antigo segue o prazo por inteiro."""
    settings.update(retention_days=36500)
    service = await make()
    assert len(await indexed(service)) == 3
    assert len(service.store.list()) == 2


def test_base_antiga_de_teste_e_legivel(tmp_path):
    """Se o arquivo de teste se estragar, esta falha explica as demais."""
    path = tmp_path / "recordings.sqlite"
    shutil.copy(OLD_BASE, path)
    store = RecordingStore(path)
    try:
        newest, oldest = store.list()
        assert (newest["aircraft"], oldest["aircraft"]) == (1, 2)
        [plane, _] = Replay(store, oldest["id"]).frame(oldest["started_at"] + 100)
        want = Flight(HEX).at(100)
        assert plane.hex == HEX
        assert distance(plane.lat, plane.lon, want.lat, want.lon) <= 60
    finally:
        store.close()
