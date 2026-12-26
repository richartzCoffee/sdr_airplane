"""Confere se a hora do computador é confiável.

Um Raspberry Pi não tem relógio com bateria: sem internet, ele liga com a hora errada.
"""

import json
import logging
import subprocess
import threading
import time
from pathlib import Path

log = logging.getLogger(__name__)

SYNC_MARKER = Path("/run/systemd/timesync/synchronized")  # criado pelo systemd-timesyncd ao acertar a hora
BOOT_ID = Path("/proc/sys/kernel/random/boot_id")
OLDEST = 1_767_225_600  # 2026-01-01: antes disso, este programa não existia
STEP = 3600.0  # mudança da hora, em segundos, que exige nova conferência
CHECK_EVERY = 10.0


def clock_ok(marker: Path | None = SYNC_MARKER, confirmed: Path | None = None) -> bool:
    """A hora foi sincronizada, ou o admin a confirmou desde que o computador ligou."""
    if time.time() < OLDEST:
        return False
    return (
        (confirmed is not None and _confirmed(confirmed))
        or (marker is not None and marker.exists())
        or _output("timedatectl", "show", "--property=NTPSynchronized", "--value") == "yes"
        or _output("chronyc", "-c", "tracking").endswith(",Normal")
    )


def confirm(path: Path) -> None:
    """O admin conferiu a hora. Vale até o computador reiniciar ou a hora mudar."""
    path.write_text(json.dumps({"boot": _boot_id(), "offset": _offset()}), encoding="utf-8")


def _confirmed(path: Path) -> bool:
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        return saved["boot"] == _boot_id() and abs(_offset() - saved["offset"]) <= STEP
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _boot_id() -> str:
    return BOOT_ID.read_text(encoding="ascii").strip()


def _offset() -> float:
    """Diferença entre a hora e o tempo desde a inicialização. Só muda se alguém acertar a hora."""
    return time.time() - time.clock_gettime(time.CLOCK_BOOTTIME)


def _output(*command: str) -> str:
    try:
        return subprocess.run(command, capture_output=True, text=True, timeout=3).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return ""


class Clock:
    """Lembra a última conferência, que chama outros programas e é lenta."""

    def __init__(self, confirmed: Path) -> None:
        self._path = confirmed
        self._lock = threading.Lock()
        self._trusted: float | None = None  # _offset() quando a hora estava certa
        self._stepped = False
        self._checked_at = float("-inf")

    def ok(self) -> bool:
        """Resposta imediata. Sem internet, a hora já conferida continua a valer."""
        with self._lock:
            if self._trusted is None:
                return False
            offset = _offset()
            if abs(offset - self._trusted) <= STEP:
                self._trusted = offset  # acompanha os ajustes finos
                return True
            log.warning("A hora do computador mudou; aguardando nova sincronização")
            self._trusted, self._stepped, self._checked_at = None, True, float("-inf")
            return False

    def check(self) -> bool:
        """Confere de novo, se preciso. Pode demorar alguns segundos."""
        if self.ok():
            return True
        if time.monotonic() - self._checked_at < CHECK_EVERY:
            return False
        self._checked_at = time.monotonic()
        offset = _offset()
        # Depois de uma mudança brusca, o arquivo do timesyncd já não prova que a hora está certa.
        if not clock_ok(None if self._stepped else SYNC_MARKER, self._path):
            return False
        with self._lock:
            self._trusted, self._stepped = offset, False
        return self.ok()

    def confirm(self) -> bool:
        confirm(self._path)
        self._checked_at = float("-inf")
        return self.check()
