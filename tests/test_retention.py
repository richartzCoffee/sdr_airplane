"""Prazo e proteção: o que está marcado nunca se perde, nem com uma queda no meio."""

import json
import os
import shutil
import signal
import sqlite3
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

import sdr_airplane
from airspace import Flight, Sky, assert_same_plane, assert_same_points
from helpers import DAY, Module
from sdr_airplane.recording import RecordingStore
from sdr_airplane.settings import Settings

retention = Module("retention")
NOW = float(int(time.time()) // 100 * 100)
OLD, RECENT = NOW - 10 * DAY, NOW - DAY
MINUTE = 60
KEPT, LOST, LATER = "e40001", "e40002", "e40003"


@pytest.fixture
def folder(tmp_path):
    path = tmp_path / "gravacoes"
    path.mkdir()
    return path


@pytest.fixture
def settings(tmp_path):
    result = Settings(tmp_path / "opcoes" / "settings.json")
    result.update(retention_days=5)
    return result


@pytest.fixture
def sky(folder):
    result = Sky(folder / "recordings.sqlite")
    yield result
    result.close()


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    """10 dias atrás: KEPT por 20 min e LOST pela hora inteira. Ontem: KEPT e LATER."""
    result = Sky(tmp_path_factory.mktemp("base") / "recordings.sqlite")
    result.record(OLD, 3600, [Flight(KEPT, last=1200), Flight(LOST, lat=-22.0)])
    result.record(RECENT, 1200, [Flight(KEPT), Flight(LATER, lat=-21.0)])
    result.close()
    return result.path.parent


@pytest.fixture
def busy(recorded, folder):
    shutil.copytree(recorded, folder, dirs_exist_ok=True)
    result = Sky(folder / "recordings.sqlite")
    yield result
    result.close()


def cleaner(sky, settings, clock_ok=lambda: True):
    return retention.Retention(sky.store, settings, clock_ok)


def protect(sky, hex=KEPT, scope="track", number=0) -> int:
    passage_id = sky.passages(hex)[number]["id"]
    assert sky.index.protect(passage_id, scope, "ana")
    return passage_id


def expired_chunks(sky, cutoff) -> int:
    return sky.rows("SELECT COUNT(*) AS n FROM chunks WHERE last < ?", cutoff)[0]["n"]


# --- sem proteção -----------------------------------------------------------


def test_apaga_so_o_que_venceu(busy, settings):
    recent = busy.points(LATER, RECENT, RECENT + 1200)
    before = busy.frame(RECENT + 600)
    assert set(busy.frame(OLD + 600)) == {KEPT, LOST}
    result = cleaner(busy, settings).run(NOW)
    assert isinstance(result, dict)
    assert expired_chunks(busy, NOW - 5 * DAY) == 0
    assert busy.frame(OLD + 600) == {}
    assert busy.points(LOST, OLD, OLD + 3600) == []
    assert [p["start"] >= RECENT for p in busy.passages()] == [True, True]
    assert_same_points(busy.points(LATER, RECENT, RECENT + 1200), recent)
    after = busy.frame(RECENT + 600)
    assert after.keys() == before.keys() == {KEPT, LATER}
    for hex_code, plane in before.items():
        assert_same_plane(after[hex_code], plane)


def test_para_sempre_nao_apaga(busy, settings):
    settings.update(retention_days=None)
    before = busy.rows("SELECT * FROM chunks")
    cleaner(busy, settings).run(NOW + 40_000 * DAY)
    assert busy.rows("SELECT * FROM chunks") == before
    assert len(busy.passages()) == 4


@pytest.mark.parametrize("now", [NOW, NOW + 3650 * DAY], ids=["agora", "ano-errado"])
def test_hora_nao_confiavel_nao_apaga(busy, settings, now):
    """O Raspberry Pi pode ligar com qualquer data."""
    before = busy.rows("SELECT * FROM chunks")
    cleaner(busy, settings, lambda: False).run(now)
    assert busy.rows("SELECT * FROM chunks") == before
    assert len(busy.passages()) == 4


def test_hora_no_passado_nao_apaga(busy, settings):
    before = busy.rows("SELECT * FROM chunks")
    cleaner(busy, settings).run(0.0)
    assert busy.rows("SELECT * FROM chunks") == before


@pytest.mark.parametrize(
    "content", [b"", b'{"retention_days": 1', b'{"retention_days": "1"}', b'{"retention_days": 0}',
                b'{"retention_days": 1, "min_free_gb": -1}'], ids=repr
)  # fmt: skip
def test_opcoes_danificadas_nao_apagam(busy, tmp_path, content):
    path = tmp_path / "settings.json"
    path.write_bytes(content)
    before = busy.rows("SELECT * FROM chunks")
    cleaner(busy, Settings(path)).run(NOW)
    assert busy.rows("SELECT * FROM chunks") == before
    assert len(busy.passages()) == 4


def test_prazo_novo_vale_na_proxima_limpeza(busy, settings):
    work = cleaner(busy, settings)
    settings.update(retention_days=30)
    work.run(NOW)
    assert len(busy.passages()) == 4
    settings.update(retention_days=5)
    work.run(NOW)
    assert len(busy.passages()) == 2


def test_devolve_o_espaco_ao_disco(busy, settings, folder):
    size = busy.rows("SELECT SUM(LENGTH(data)) AS n FROM chunks WHERE last < ?", RECENT)[0]["n"]

    def used():
        return sum(f.stat().st_size for f in folder.iterdir() if not f.name.endswith("-shm"))

    before = used()
    cleaner(busy, settings).run(NOW)
    with busy.store.connection() as conn:
        free = conn.execute("PRAGMA freelist_count").fetchone()[0]
    assert used() <= before - size * 0.5 or free == 0


# --- proteção do trajeto ----------------------------------------------------


def assert_only_kept(sky, points, plane):
    assert_same_points(sky.points(KEPT, OLD, OLD + 3600), points)
    frame = sky.frame(OLD + 600)
    assert set(frame) == {KEPT}  # as outras do mesmo período saíram
    assert_same_plane(frame[KEPT], plane)
    [first, *_] = sky.passages(KEPT)
    assert (first["protection"], first["protected_by"]) == ("track", "ana")
    assert sky.passages(LOST) == []


def test_trajeto_protegido_sobrevive(busy, settings):
    protect(busy)
    points, plane = busy.points(KEPT, OLD, OLD + 3600), busy.frame(OLD + 600)[KEPT]
    trail = busy.timeline().trail(KEPT, OLD + 900)
    work = cleaner(busy, settings)
    for _ in range(3):  # repetir não duplica nem perde
        work.run(NOW)
        assert expired_chunks(busy, NOW - 5 * DAY) == 0
        assert_only_kept(busy, points, plane)
    assert [round(p.ts) for p in busy.timeline().trail(KEPT, OLD + 900)] == [
        round(p.ts) for p in trail
    ]
    assert busy.timeline().span()[0] == pytest.approx(OLD, abs=1)
    work.run(NOW + 400 * DAY)  # a proteção não vence
    assert_only_kept(busy, points, plane)


def test_trajeto_protegido_sobrevive_ao_reabrir(busy, settings, folder):
    protect(busy)
    points, plane = busy.points(KEPT, OLD, OLD + 3600), busy.frame(OLD + 600)[KEPT]
    cleaner(busy, settings).run(NOW)
    busy.close()
    again = Sky(folder / "recordings.sqlite")
    try:
        assert_only_kept(again, points, plane)
    finally:
        again.close()


def test_passagem_cortada_pelo_prazo(sky, settings):
    """O prazo avança pelo meio do voo: parte guardada, parte ainda nos blocos."""
    sky.record(OLD, 3600, [Flight(KEPT), Flight(LOST, lat=-22.0)])
    protect(sky)
    points = sky.points(KEPT, OLD, OLD + 3600)
    frames = {t: sky.frame(OLD + t)[KEPT] for t in range(30, 3600, 210)}
    work = cleaner(sky, settings)
    for minutes in (7, 16, 25, 45, 61, 90):
        work.run(OLD + 5 * DAY + minutes * MINUTE)
        assert expired_chunks(sky, OLD + minutes * MINUTE) == 0
        assert_same_points(sky.points(KEPT, OLD, OLD + 3600), points)
        for t, plane in frames.items():
            assert_same_plane(sky.frame(OLD + t).get(KEPT), plane)
    assert sky.points(LOST, OLD, OLD + 3600) == []


def test_so_a_passagem_marcada_e_guardada(sky, settings):
    """Dois voos da mesma aeronave no mesmo bloco: o outro voo não está protegido."""
    first = Flight(KEPT, last=900, fields={"flight": "AZU1111"})
    second = Flight(KEPT, first=905, lon=-45.0, fields={"flight": "AZU2222"})
    sky.record(OLD, 1800, [first, second], chunk=3600)
    assert len(sky.passages(KEPT)) == 2
    protect(sky)
    want = sky.points(KEPT, OLD, OLD + 900)
    cleaner(sky, settings).run(NOW)
    assert_same_points(sky.points(KEPT, OLD, OLD + 900), want)
    assert len(sky.points(KEPT, OLD + 960, OLD + 1800)) == 0
    assert [p["flight"] for p in sky.passages(KEPT)] == ["AZU1111"]


def test_duas_passagens_protegidas_no_mesmo_bloco(sky, settings):
    sky.record(OLD, 900, [Flight(KEPT), Flight(LOST, lat=-22.0), Flight(LATER)], chunk=3600)
    protect(sky, KEPT)
    protect(sky, LOST)
    want = {hex_code: sky.points(hex_code, OLD, OLD + 900) for hex_code in (KEPT, LOST)}
    cleaner(sky, settings).run(NOW)
    for hex_code, points in want.items():
        assert_same_points(sky.points(hex_code, OLD, OLD + 900), points)
    assert set(sky.frame(OLD + 300)) == {KEPT, LOST}


def test_silencio_no_trajeto_protegido(sky, settings):
    """Falha de sinal na troca de bloco: o trecho sem dados continua marcado."""
    sky.record(OLD, 1200, [Flight(KEPT, silent=range(230, 500))])
    protect(sky)
    want = sky.points(KEPT, OLD, OLD + 1200)
    assert [p.gap for p in want[1:]].count(True) == 1
    cleaner(sky, settings).run(NOW)
    assert_same_points(sky.points(KEPT, OLD, OLD + 1200), want)


# --- proteção do espaço aéreo -----------------------------------------------


def test_espaco_aereo_protegido(busy, settings):
    protect(busy, scope="airspace")
    moments = (60, 600, 1150)
    want = {t: busy.frame(OLD + t) for t in moments}
    work = cleaner(busy, settings)
    for now in (NOW, NOW, NOW + 400 * DAY):
        work.run(now)
        for t in moments:
            frame = busy.frame(OLD + t)
            assert set(frame) == {KEPT, LOST}, t
            for hex_code, plane in want[t].items():
                assert_same_plane(frame[hex_code], plane)
    # O bloco que não cruza a passagem segue o prazo.
    assert busy.frame(OLD + 3000) == {}
    assert busy.passages(KEPT)[0]["protection"] == "airspace"


def test_de_espaco_aereo_para_trajeto(busy, settings):
    passage_id = protect(busy, scope="airspace")
    points, plane = busy.points(KEPT, OLD, OLD + 3600), busy.frame(OLD + 600)[KEPT]
    work = cleaner(busy, settings)
    work.run(NOW)
    assert busy.index.protect(passage_id, "track", "ana")
    work.run(NOW)
    assert_only_kept(busy, points, plane)
    assert expired_chunks(busy, NOW - 5 * DAY) == 0


@pytest.mark.parametrize("scope", ["track", "airspace"])
def test_sem_a_marca_volta_a_seguir_o_prazo(busy, settings, scope):
    passage_id = protect(busy, scope=scope)
    work = cleaner(busy, settings)
    work.run(NOW)
    assert KEPT in busy.frame(OLD + 600)
    assert busy.index.protect(passage_id, None, "ana")
    work.run(NOW)
    assert busy.frame(OLD + 600) == {}
    assert busy.points(KEPT, OLD, OLD + 3600) == []
    assert passage_id not in [p["id"] for p in busy.passages()]
    assert busy.rows("SELECT * FROM kept") == []
    assert expired_chunks(busy, NOW - 5 * DAY) == 0


# --- queda e falha no meio --------------------------------------------------


def snapshots_during(sky, work, target: Path) -> list[Path]:
    """Copia os arquivos antes de cada comando SQL: é o que resta no disco se o processo morrer."""
    copies = []

    def copy(_sql):
        folder = target / str(len(copies))
        shutil.copytree(sky.path.parent, folder)
        copies.append(folder)

    with sky.store.connection() as conn:
        conn.set_trace_callback(copy)
    try:
        work()
    finally:
        with sky.store.connection() as conn:
            conn.set_trace_callback(None)
    return copies


@pytest.mark.parametrize("scope", ["track", "airspace"])
def test_queda_em_qualquer_ponto_da_limpeza(sky, settings, tmp_path, scope):
    sky.record(OLD, 900, [Flight(KEPT, last=600), Flight(LOST, lat=-22.0)], chunk=240)
    protect(sky, scope=scope)
    points = sky.points(KEPT, OLD, OLD + 900)
    others = {t: sky.frame(OLD + t)[LOST] for t in (60, 500)} if scope == "airspace" else {}
    copies = snapshots_during(sky, lambda: cleaner(sky, settings).run(NOW), tmp_path / "copias")
    assert len(copies) > 3, "a limpeza não usou a conexão do RecordingStore"

    def check(again):
        assert_same_points(again.points(KEPT, OLD, OLD + 900), points)
        assert again.passages(KEPT)[0]["protection"] == scope
        for t, plane in others.items():
            assert_same_plane(again.frame(OLD + t).get(LOST), plane)

    step = max(1, len(copies) // 40)
    for folder in copies[::step]:
        again = Sky(folder / sky.path.name)
        try:
            check(again)
            cleaner(again, settings).run(NOW)  # a próxima limpeza termina o trabalho
            check(again)
            if scope == "track":
                assert expired_chunks(again, NOW - 5 * DAY) == 0
        finally:
            again.close()


KILLED = """
import os, signal, sys
from pathlib import Path
from sdr_airplane.passages import PassageIndex
from sdr_airplane.recording import RecordingStore
from sdr_airplane.retention import Retention
from sdr_airplane.settings import Settings

base, opcoes, now, limit = sys.argv[1], sys.argv[2], float(sys.argv[3]), int(sys.argv[4])
store = RecordingStore(Path(base))
PassageIndex(store)
left = limit
def count(_sql):
    global left
    left -= 1
    if left < 0:
        os.kill(os.getpid(), signal.SIGKILL)
with store.connection() as conn:
    conn.set_trace_callback(count)
Retention(store, Settings(Path(opcoes)), lambda: True).run(now)
print(limit - left)
"""


def test_processo_morto_durante_a_limpeza(sky, settings, tmp_path):
    """Como a anterior, com um processo de verdade."""
    sky.record(OLD, 900, [Flight(KEPT, last=600), Flight(LOST, lat=-22.0)], chunk=240)
    protect(sky)
    points = sky.points(KEPT, OLD, OLD + 900)
    options = tmp_path / "opcoes" / "settings.json"
    env = os.environ | {"PYTHONPATH": str(Path(sdr_airplane.__file__).parents[1])}

    def run(limit):
        folder = tmp_path / f"limite-{limit}"
        shutil.copytree(sky.path.parent, folder)
        base = folder / sky.path.name
        command = [sys.executable, "-c", KILLED, str(base), str(options), str(NOW), str(limit)]
        return base, subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)

    _, complete = run(10**9)
    assert complete.returncode == 0, complete.stderr
    total = int(complete.stdout)
    for limit in {total // 3, total * 2 // 3, total - 1}:
        base, killed = run(limit)
        assert killed.returncode == -signal.SIGKILL, killed.stderr
        again = Sky(base)
        try:
            assert_same_points(again.points(KEPT, OLD, OLD + 900), points)
            cleaner(again, settings).run(NOW)
            assert_same_points(again.points(KEPT, OLD, OLD + 900), points)
        finally:
            again.close()


@pytest.mark.parametrize("table", ["kept", "chunks", "passages"])
def test_erro_do_banco_nao_perde_o_protegido(busy, settings, table):
    """Disco cheio ou erro de escrita em uma das tabelas."""
    protect(busy)
    points = busy.points(KEPT, OLD, OLD + 3600)
    work = cleaner(busy, settings)
    event = "INSERT" if table == "kept" else "DELETE"
    with busy.store.connection() as conn:
        conn.execute(
            f"CREATE TRIGGER falha BEFORE {event} ON {table} "
            "BEGIN SELECT RAISE(ABORT, 'disco cheio (teste)'); END"
        )
    try:
        work.run(NOW)
    except sqlite3.Error:
        pass
    assert_same_points(busy.points(KEPT, OLD, OLD + 3600), points)
    with busy.store.connection() as conn:
        conn.execute("DROP TRIGGER falha")
    work.run(NOW)
    assert_same_points(busy.points(KEPT, OLD, OLD + 3600), points)
    assert expired_chunks(busy, NOW - 5 * DAY) == 0


def test_marcar_durante_a_limpeza(sky, settings):
    """A marca feita com a limpeza em curso vale, ou a passagem já tinha saído por inteiro."""
    flights = [Flight(f"e4{i:04x}", lat=-23 + i / 10) for i in range(8)]
    for day in range(3):
        sky.record(OLD - day * DAY, 600, flights, chunk=100)
    targets = [p["id"] for p in sky.passages()][-12:]
    want = {i: sky.index.get(i) for i in targets}
    done, errors = [], []

    def mark():
        try:
            for i in targets:
                if sky.index.protect(i, "track", "ana"):
                    done.append(i)
        except Exception as error:
            errors.append(error)

    thread = threading.Thread(target=mark)
    thread.start()
    cleaner(sky, settings).run(NOW)
    thread.join()
    assert errors == []
    cleaner(sky, settings).run(NOW)
    for i in done:
        found = sky.index.get(i)
        assert found and found["protection"] == "track"
        points = sky.points(found["hex"], found["start"], found["end"])
        assert points and points[-1].ts - points[0].ts >= (want[i]["end"] - want[i]["start"]) * 0.9


# --- prévia -----------------------------------------------------------------


# A gravação vencida dura uma hora: a segunda atravessa a meia-noite local.
@pytest.mark.parametrize(("start", "days"), [("12:00", 1), ("23:30", 2)])
def test_previa_igual_ao_que_e_apagado(busy, settings, local_time, start, days):
    local_time(OLD, start)
    protect(busy)
    work = cleaner(busy, settings)
    preview = work.preview(5)
    assert preview.keys() == {"passages", "days", "bytes", "before"}
    assert json.dumps(preview)
    assert preview["before"] == pytest.approx(time.time() - 5 * DAY, abs=300)
    assert (preview["passages"], preview["days"]) == (1, days)  # a protegida não conta
    assert preview["bytes"] > 0
    count = len(busy.passages())
    assert expired_chunks(busy, NOW - 5 * DAY) > 0  # a prévia não apaga
    work.run(NOW)
    assert len(busy.passages()) == count - preview["passages"]
    again = work.preview(5)
    assert (again["passages"], again["days"], again["bytes"]) == (0, 0, 0)


def test_previa_sem_nada_a_apagar(busy, settings):
    preview = cleaner(busy, settings).preview(3650)
    assert (preview["passages"], preview["days"], preview["bytes"]) == (0, 0, 0)


def test_base_vazia(sky, settings):
    work = cleaner(sky, settings)
    assert isinstance(work.run(NOW), dict)
    assert work.preview(1)["passages"] == 0


def test_gravacao_ativa_continua_durante_a_limpeza(busy, settings):
    from sdr_airplane.recording import Recorder

    recorder = Recorder(busy.store, chunk_seconds=100, flush_seconds=50)
    recording_id = recorder.start(NOW)
    flight = Flight("abcdef")
    for t in range(0, 600, 5):
        recorder.add(NOW + t, [flight.at(t)])
        if t % 100 == 0:
            cleaner(busy, settings).run(NOW + t)
    recorder.stop(NOW + 600)
    assert recording_id in [r["id"] for r in busy.store.list()]
    points = busy.points("abcdef", NOW, NOW + 600)
    assert points[0].ts == pytest.approx(NOW, abs=1)
    assert points[-1].ts == pytest.approx(NOW + 595, abs=1)


def test_banco_continua_integro(busy, settings):
    protect(busy)
    cleaner(busy, settings).run(NOW)
    busy.close()
    again = RecordingStore(busy.path)
    with again.connection() as conn:
        assert conn.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    again.close()
