import ctypes
import ctypes.util
import importlib
import sys
from pathlib import Path

import pytest

from sdr_airplane.detector import Dongle, choose, resolve_index, scan


def usb(root: Path, name: str, **attrs) -> Path:
    """Cria um dispositivo como o sysfs mostra: um arquivo por atributo, com quebra de linha."""
    base = {
        "idVendor": "0bda", "idProduct": "2838", "manufacturer": "RTLSDRBlog",
        "product": "Blog V4", "serial": "00000001", "busnum": "1", "devnum": "4",
    }  # fmt: skip
    path = root / name
    path.mkdir(parents=True)
    for key, value in (base | attrs).items():
        if value is not None:
            (path / key).write_text(f"{value}\n")
    return path


def dongle(bus=1, dev=1, *, man="Realtek", prod="RTL2838UHIDIR", serial="00000001", pid="2838"):
    return Dongle(Path(f"/sys/{bus}-{dev}"), "0bda", pid, man, prod, serial, bus, dev)


def test_scan_le_os_atributos(tmp_path):
    path = usb(tmp_path, "1-4", devnum="12")
    [d] = scan(tmp_path)
    assert Path(d.sysfs_path).resolve() == path.resolve()
    assert (d.vid, d.pid) == ("0bda", "2838")
    assert (d.manufacturer, d.product, d.serial) == ("RTLSDRBlog", "Blog V4", "00000001")
    assert (d.busnum, d.devnum) == (1, 12)


def test_scan_filtra_por_fabricante_e_produto(tmp_path):
    usb(tmp_path, "1-1", idProduct="2838", serial="A")
    usb(tmp_path, "1-2", idProduct="2832", serial="B")
    usb(tmp_path, "1-3", idProduct="8153", serial="C")
    usb(tmp_path, "1-4", idVendor="1d6b", serial="D")
    (tmp_path / "1-1:1.0").mkdir()  # interface USB: não tem idVendor
    assert {d.serial for d in scan(tmp_path)} == {"A", "B"}


def test_scan_sem_dispositivos(tmp_path):
    assert scan(tmp_path) == []


@pytest.mark.parametrize("attr", ["manufacturer", "product", "serial"])
def test_scan_atributo_ausente_vira_texto_vazio(tmp_path, attr):
    usb(tmp_path, "1-1", **{attr: None})
    [d] = scan(tmp_path)
    assert getattr(d, attr) == ""


def test_scan_ignora_dispositivo_que_sumiu(tmp_path):
    (tmp_path / "1-1").symlink_to(tmp_path / "removido")
    usb(tmp_path, "1-2", serial="fica")
    assert [d.serial for d in scan(tmp_path)] == ["fica"]


def test_choose_vazio():
    assert choose([]) is None


def test_choose_prefere_blog_v4():
    v4 = dongle(9, 9, prod="Blog V4")
    assert choose([dongle(1, 1), v4, dongle(1, 2)]) == v4


@pytest.mark.parametrize("prod", ["Blog V4", "RTL2838UHIDIR"])
def test_choose_desempata_pela_menor_posicao_numerica(prod):
    menor = dongle(2, 9, prod=prod)
    outros = [dongle(10, 1, prod=prod), dongle(2, 10, prod=prod)]
    assert choose([*outros, menor]) == menor


def strings(d):
    return (d.manufacturer, d.product, d.serial)


def test_indice_com_um_so_receptor():
    d = dongle()
    assert resolve_index(d, [d], [strings(d)]) == 0
    assert resolve_index(d, [d], []) == 0  # biblioteca ausente


def test_indice_segue_a_ordem_da_biblioteca():
    a, b = dongle(1, 1, serial="A"), dongle(1, 2, serial="B")
    ordem = [strings(b), strings(a)]
    assert resolve_index(a, [a, b], ordem) == 1
    assert resolve_index(b, [a, b], ordem) == 0


def test_indice_de_receptores_iguais_usa_a_ordem_relativa():
    a, outro, b = dongle(1, 2), dongle(1, 3, serial="X"), dongle(1, 10)
    todos = [b, outro, a]
    ordem = [strings(a), strings(outro), strings(b)]
    assert resolve_index(a, todos, ordem) == 0
    assert resolve_index(outro, todos, ordem) == 1
    assert resolve_index(b, todos, ordem) == 2


def test_indice_sem_par():
    a, b = dongle(1, 1, serial="A"), dongle(1, 2, serial="B")
    with pytest.raises(LookupError):
        resolve_index(a, [a, b], [strings(b), ("x", "y", "z")])


def test_librtlsdr_ausente(monkeypatch):
    def ausente(*args, **kwargs):
        raise OSError("biblioteca ausente")

    monkeypatch.setattr(ctypes, "CDLL", ausente)
    monkeypatch.setattr(ctypes.LibraryLoader, "LoadLibrary", ausente)
    monkeypatch.setattr(ctypes.util, "find_library", lambda name: None)
    # Módulo recarregado para a falta valer também para "from ctypes import CDLL".
    monkeypatch.delitem(sys.modules, "sdr_airplane.detector")
    pacote = sys.modules["sdr_airplane"]
    monkeypatch.setattr(pacote, "detector", pacote.detector)
    novo = importlib.import_module("sdr_airplane.detector")
    assert novo.librtlsdr_strings() == []


@pytest.mark.hardware
def test_receptor_real():
    assert choose(scan()) is not None
