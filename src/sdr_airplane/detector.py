"""Localiza o RTL-SDR na USB, sem configuração."""

import ctypes
import ctypes.util
from dataclasses import dataclass
from pathlib import Path

VENDOR_ID = "0bda"
PRODUCT_IDS = ("2838", "2832")
PREFERRED_PRODUCT = "Blog V4"
LIBRARY_NAMES = ("librtlsdr.so.0", "librtlsdr.so.2", "librtlsdr.so")


@dataclass(frozen=True)
class Dongle:
    sysfs_path: Path
    vid: str
    pid: str
    manufacturer: str
    product: str
    serial: str
    busnum: int
    devnum: int


def _attr(device: Path, name: str) -> str:
    try:
        return (device / name).read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def scan(sysfs_root: Path = Path("/sys/bus/usb/devices")) -> list[Dongle]:
    """Lista os receptores RTL-SDR ligados, na ordem (busnum, devnum)."""
    try:
        devices = list(sysfs_root.iterdir())
    except OSError:
        return []
    found = []
    for device in devices:
        vid = _attr(device, "idVendor").lower()
        pid = _attr(device, "idProduct").lower()
        if vid != VENDOR_ID or pid not in PRODUCT_IDS:
            continue
        manufacturer, product, serial = (
            _attr(device, name) for name in ("manufacturer", "product", "serial")
        )
        try:
            busnum, devnum = int(_attr(device, "busnum")), int(_attr(device, "devnum"))
        except ValueError:  # retirado durante a leitura
            continue
        found.append(Dongle(device, vid, pid, manufacturer, product, serial, busnum, devnum))
    return sorted(found, key=_position)


def _position(dongle: Dongle) -> tuple[int, int]:
    return dongle.busnum, dongle.devnum


def choose(dongles: list[Dongle]) -> Dongle | None:
    """Prefere o Blog V4; depois, a menor posição na USB."""
    return min(
        dongles, key=lambda d: (d.product != PREFERRED_PRODUCT, *_position(d)), default=None
    )


def resolve_index(
    chosen: Dongle, dongles: list[Dongle], usb_strings: list[tuple[str, str, str]]
) -> int:
    """Converte o receptor escolhido no índice usado pela librtlsdr.

    A série não basta: "00000001" é o valor de fábrica e pode se repetir.
    """
    # A librtlsdr também lista outros fabricantes, que scan() não vê.
    if len(dongles) <= 1 and len(usb_strings) <= 1:
        return 0

    def names(d: Dongle) -> tuple[str, str, str]:
        return d.manufacturer, d.product, d.serial

    twins = sorted((d for d in dongles if names(d) == names(chosen)), key=_position)
    indexes = [i for i, strings in enumerate(usb_strings) if tuple(strings) == names(chosen)]
    if chosen not in twins or twins.index(chosen) >= len(indexes):
        raise LookupError("receptor não encontrado na lista da librtlsdr")
    return indexes[twins.index(chosen)]


def _load_library() -> "ctypes.CDLL | None":
    for name in (*LIBRARY_NAMES, ctypes.util.find_library("rtlsdr")):
        if name:
            try:
                return ctypes.CDLL(name)
            except OSError:
                continue
    return None


def librtlsdr_strings() -> list[tuple[str, str, str]]:
    """Lê (fabricante, produto, série) na ordem de índices da librtlsdr."""
    library = _load_library()
    if library is None:
        return []
    library.rtlsdr_get_device_count.argtypes = []
    library.rtlsdr_get_device_count.restype = ctypes.c_uint32
    read_strings = library.rtlsdr_get_device_usb_strings
    read_strings.argtypes = [ctypes.c_uint32, *[ctypes.c_char_p] * 3]
    read_strings.restype = ctypes.c_int
    result = []
    for index in range(library.rtlsdr_get_device_count()):
        buffers = [ctypes.create_string_buffer(256) for _ in range(3)]
        # Em caso de falha os textos ficam vazios, mas o índice continua ocupado.
        read_strings(index, *buffers)
        manufacturer, product, serial = (
            b.value.decode("utf-8", errors="replace").strip() for b in buffers
        )
        result.append((manufacturer, product, serial))
    return result
