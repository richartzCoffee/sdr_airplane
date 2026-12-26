"""Pacote .deb: conteúdo, configuração, serviço e scripts de instalação.

Os scripts rodam em uma pasta de teste, com programas do sistema falsos. A instalação de
verdade, em um contêiner limpo, é conferida por packaging/test.sh.
"""

import configparser
import hashlib
import io
import os
import re
import shutil
import subprocess
import sys
import tarfile
import tomllib
from pathlib import Path

import pytest

from sdr_airplane.config import Config

ROOT = Path(__file__).resolve().parents[1]
SOURCES = ["src", "web", "docs", "tests", "packaging", "pyproject.toml", "config.example.toml",
           "README.md", "run.sh", "CLAUDE.md"]  # fmt: skip
SECRET = "SEGREDO-QUE-NAO-PODE-SER-EMPACOTADO"
UNTRACKED = ["data/users.sqlite", "config.toml", "web/nao-versionado.js", "senha.env",
             "src/sdr_airplane/rascunho.py", "src/sdr_airplane/__pycache__/x.cpython-313.pyc",
             "packaging/anotacao.txt"]  # fmt: skip
ALLOWED = re.compile(
    r"usr/lib/sdr-airplane/(src|web)/|usr/bin/sdr-airplane$|etc/sdr-airplane/config\.toml$"
    r"|(usr/)?lib/systemd/system/sdr-airplane\.service$|usr/share/(doc|man|lintian)/"
)
PROGRAM = "usr/lib/sdr-airplane"
SCRIPTS = ("preinst", "postinst", "prerm", "postrm")

pytestmark = pytest.mark.skipif(not shutil.which("dpkg-deb"), reason="dpkg-deb não instalado")


def run(*command, cwd=None, env=None, check=True, **options) -> subprocess.CompletedProcess:
    result = subprocess.run(
        [str(c) for c in command], cwd=cwd, env=env, capture_output=True, timeout=120, **options
    )
    assert not check or result.returncode == 0, (command, result.stdout[-2000:], result.stderr[-2000:])
    return result


def git(folder: Path, *command) -> str:
    identity = ("-c", "user.name=Teste", "-c", "user.email=teste@example.invalid")
    return run("git", "-C", folder, *identity, "-c", "commit.gpgsign=false", *command).stdout.decode()


class Package:
    def __init__(self, path: Path, folder: Path):
        self.path = path
        self.files: dict[str, tuple[tarfile.TarInfo, bytes]] = {}
        archive = run("dpkg-deb", "--fsys-tarfile", path).stdout
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            self.members = tar.getmembers()
            for member in self.members:
                if member.isfile():
                    data = tar.extractfile(member).read()
                    self.files[member.name.removeprefix("./")] = (member, data)
        self.control = folder / "controle"
        run("dpkg-deb", "-e", path, self.control)
        self.tree = folder / "arquivos"
        run("dpkg-deb", "-x", path, self.tree)

    def field(self, name: str) -> str:
        return run("dpkg-deb", "-f", self.path, name).stdout.decode().strip()

    def text(self, name: str) -> str:
        return self.files[name][1].decode()

    @property
    def unit(self) -> str:
        return next(data.decode() for name, (_, data) in self.files.items() if name.endswith(".service"))


def build(project: Path, **env) -> Path:
    shutil.rmtree(project / "dist", ignore_errors=True)
    # Sem proxy válido: uma tentativa de usar a rede falha.
    offline = dict.fromkeys(("http_proxy", "https_proxy", "ALL_PROXY"), "http://127.0.0.1:9")
    base = {k: v for k, v in os.environ.items() if k != "SOURCE_DATE_EPOCH"}
    run("bash", project / "packaging" / "build.sh", cwd=project, env=base | offline | env)
    [package] = (project / "dist").glob("*.deb")
    return package


@pytest.fixture(scope="module")
def project(tmp_path_factory) -> Path:
    """Cópia do projeto em um repositório novo, com arquivos não versionados que são segredo."""
    if not shutil.which("git"):
        pytest.skip("git não instalado")
    if not (ROOT / "packaging" / "build.sh").is_file():
        pytest.fail("packaging/build.sh ausente")
    folder = tmp_path_factory.mktemp("pacote") / "projeto"
    folder.mkdir()
    ignore = shutil.ignore_patterns("__pycache__", "*.pyc", "dist")
    for name in SOURCES:
        source = ROOT / name
        if source.is_dir():
            shutil.copytree(source, folder / name, ignore=ignore)
        elif source.exists():
            shutil.copy(source, folder / name)
    (folder / ".gitignore").write_text("/data/\n/config.toml\n__pycache__/\n/dist/\n")
    git(folder, "init", "-q")
    git(folder, "add", "-A")
    git(folder, "commit", "-q", "-m", "teste")
    for name in UNTRACKED:
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"{SECRET}\n")
    return folder


@pytest.fixture(scope="module")
def package(project, tmp_path_factory) -> Package:
    built = build(project)
    folder = tmp_path_factory.mktemp("extraido")
    path = Path(shutil.copy(built, folder))
    return Package(path, folder)


@pytest.fixture(scope="module")
def version() -> str:
    return tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["version"]


# --- pacote -----------------------------------------------------------------


def test_nome_versao_e_dependencias(package, version):
    assert package.path.name == f"sdr-airplane_{version}_all.deb"
    assert package.field("Package") == "sdr-airplane"
    assert package.field("Version") == version
    assert package.field("Architecture") == "all"
    assert package.field("Description") and package.field("Maintainer")
    depends = [d.strip() for d in package.field("Depends").split(",")]
    for name in ("readsb", "rtl-sdr", "adduser"):
        assert any(re.match(rf"{name}\b(?!-)", d) for d in depends), name
    assert "python3 (>= 3.12)" in depends
    [aiohttp] = [d for d in depends if d.startswith("python3-aiohttp")]
    # O Debian 13 traz a 3.11.16: exigir mais impediria a instalação.
    assert re.fullmatch(r"python3-aiohttp \(>= 3\.11(\.\d|\.1[0-6])?\)", aiohttp)


def test_mesma_entrada_gera_o_mesmo_arquivo(project, package, tmp_path):
    """Outra pasta, outro idioma, outro fuso, outras permissões e outra hora."""
    clone = tmp_path / "outra-pasta"
    git(project, "clone", "-q", project, clone)
    for path in clone.rglob("*"):
        if path.is_file() and ".git" not in path.parts:
            os.utime(path, (1_000_000_000, 1_000_000_000))
    old = os.umask(0o077)
    try:
        other = build(clone, TZ="Asia/Tokyo", LC_ALL="C")
    finally:
        os.umask(old)
    digests = [hashlib.sha256(p.read_bytes()).hexdigest() for p in (package.path, other)]
    assert digests[0] == digests[1]


def test_data_definida_por_source_date_epoch(project, tmp_path):
    clone = tmp_path / "outra-pasta"
    git(project, "clone", "-q", project, clone)
    epoch = 1_600_000_000
    path = build(clone, SOURCE_DATE_EPOCH=str(epoch))
    built = Package(path, tmp_path)
    assert max(m.mtime for m in built.members) <= epoch


def test_versao_vem_do_pyproject(project, tmp_path):
    clone = tmp_path / "outra-pasta"
    git(project, "clone", "-q", project, clone)
    file = clone / "pyproject.toml"
    file.write_text(re.sub(r'(?m)^version = ".*"', 'version = "9.8.7"', file.read_text()))
    git(clone, "commit", "-q", "-am", "versão")
    assert build(clone).name == "sdr-airplane_9.8.7_all.deb"


def test_nada_fora_dos_lugares_previstos(package):
    for name, (member, data) in package.files.items():
        assert ALLOWED.match(name), name
        assert SECRET.encode() not in data, name
        assert not re.search(r"__pycache__|\.pyc$|\.sqlite|\.git|/tests?/|\.deb$", name), name
    for member in package.members:
        assert (member.uid, member.gid) == (0, 0), member.name
        assert member.isfile() or member.isdir() or member.issym(), member.name
        assert member.mode & 0o7022 == 0, (member.name, oct(member.mode))
        assert member.mode & 0o444 == 0o444, member.name  # o serviço não é root
        if member.isdir():
            assert member.mode & 0o555 == 0o555, member.name


def test_programa_completo(project, package):
    listed = git(project, "ls-files", "-z", "src", "web").split("\0")
    expected = {name for name in listed if name}
    packed = {n.removeprefix(f"{PROGRAM}/") for n in package.files if n.startswith(f"{PROGRAM}/")}
    assert packed == expected
    for name in expected:
        assert package.files[f"{PROGRAM}/{name}"][1] == (project / name).read_bytes(), name


def test_programa_extraido_funciona(package):
    """Confere os módulos e a pasta `web`, que o código procura dois níveis acima."""
    code = (
        "from sdr_airplane.config import Config; import sdr_airplane.__main__; "
        "assert (Config().web_dir / 'index.html').is_file(); print(Config().web_dir)"
    )
    env = os.environ | {"PYTHONPATH": str(package.tree / PROGRAM / "src"), "PYTHONDONTWRITEBYTECODE": "1"}
    result = run(sys.executable, "-c", code, env=env, cwd="/")
    assert Path(result.stdout.decode().strip()) == package.tree / PROGRAM / "web"


def test_configuracao(package):
    listed = (package.control / "conffiles").read_text().split()
    assert listed == ["/etc/sdr-airplane/config.toml"]
    config = Config.load(package.tree / "etc/sdr-airplane/config.toml")
    assert config.data_dir == Path("/var/lib/sdr-airplane")
    assert config.runtime_dir == Path("/run/sdr-airplane")
    assert (config.host, config.port, config.tile_contact) == (Config.host, Config.port, "")


# --- serviço ----------------------------------------------------------------


@pytest.fixture
def service(package) -> dict[str, list[str]]:
    """Seção [Service]: cada opção com todos os valores, na ordem."""
    section, found = None, {}
    for line in package.unit.replace("\\\n", " ").splitlines():
        line = line.strip()
        if line.startswith("["):
            section = line
        elif section == "[Service]" and "=" in line and line[0] not in "#;":
            key, value = line.split("=", 1)
            found.setdefault(key.strip(), []).append(value.strip())
    return found


def enabled(service, option: str) -> bool:
    return service.get(option, ["no"])[-1].lower() in ("yes", "true", "1", "on")


def test_servico(package, service):
    parser = configparser.ConfigParser(strict=False, interpolation=None)
    parser.read_string(package.unit)
    assert parser["Install"]["WantedBy"] == "multi-user.target"
    assert service["User"] == ["sdr-airplane"]
    assert service["Restart"] == ["always"]
    [command] = service["ExecStart"]
    assert "--no-browser" in command and "--simulate" not in command
    assert "sdr_airplane" in command and "/etc/sdr-airplane/config.toml" in command
    assert service["RuntimeDirectory"] == ["sdr-airplane"]
    assert service["StateDirectory"] == ["sdr-airplane"]
    assert service["StateDirectoryMode"] in (["0700"], ["700"])
    assert enabled(service, "NoNewPrivileges")
    assert "ProtectSystem" in service


def test_protecoes_nao_impedem_usb_rede_nem_temperatura(service):
    for option in ("PrivateDevices", "PrivateNetwork", "PrivateUsers"):
        assert not enabled(service, option), option
    # `ProtectClock` acrescenta um DeviceAllow implícito, que passa a negar os demais dispositivos.
    allowed = " ".join(service.get("DeviceAllow", []))
    restricted = service.get("DevicePolicy", ["auto"])[-1] in ("closed", "strict")
    if restricted or allowed or enabled(service, "ProtectClock"):
        assert re.search(r"char-usb_device|/dev/bus/usb|char-\*", allowed), "USB bloqueado"
    if families := " ".join(service.get("RestrictAddressFamilies", [])):
        # A libusb usa AF_NETLINK, pelo udev, para achar o receptor.
        needed = {"AF_INET", "AF_INET6", "AF_UNIX", "AF_NETLINK"}
        if families.startswith("~"):  # lista do que é proibido
            assert not needed & set(families[1:].split())
        else:
            assert needed <= set(families.split())
    if "IPAddressDeny" in service:
        pytest.fail("os aparelhos da rede e os mapas ficariam sem acesso")
    hidden = " ".join(service.get("InaccessiblePaths", []) + service.get("TemporaryFileSystem", []))
    assert not re.search(r"/sys|/dev|/run/udev", hidden)


# --- scripts ----------------------------------------------------------------


def shebang(text: str) -> str:
    return text.splitlines()[0]


def test_scripts_tem_sintaxe_correta(package):
    paths = [package.control / name for name in SCRIPTS if (package.control / name).exists()]
    assert {"preinst", "postinst", "postrm"} <= {p.name for p in paths}
    for path in paths:
        text = path.read_text()
        assert re.match(r"#!\s*/bin/sh\b", shebang(text)), path.name
        assert re.search(r"(?m)^\s*set -e|^#!\s*/bin/sh -e", text), path.name
        assert path.stat().st_mode & 0o111 == 0o111, path.name
        run("sh", "-n", path)


def test_comando_do_usuario(package):
    member, data = package.files["usr/bin/sdr-airplane"]
    assert member.mode & 0o111 == 0o111
    text = data.decode()
    if re.search(r"sh\b", shebang(text)):
        run("sh" if shebang(text).endswith("/sh") else "bash", "-n", "-", input=data)
    assert "/etc/sdr-airplane/config.toml" in text


FAKE = """#!/bin/sh
name=$(basename "$0")
echo "$name $*" >> "$LOG"
case "$name" in
  systemctl) exec "$SYSTEMCTL" "$@" ;;
  id|getent) [ -e "$HAS_USER" ] || exit 2; echo "sdr-airplane:x:990:990::/var/lib/sdr-airplane:/usr/sbin/nologin" ;;
  adduser|useradd|systemd-sysusers) : > "$HAS_USER" ;;
  runuser|su|setpriv|sudo|sdr-airplane|python3) echo "ABCD-EFGH" ;;
  dpkg-query) [ "$READSB" != ausente ] || exit 1; echo "install ok installed" ;;
  dpkg) [ "$1" = --compare-versions ] && exec /usr/bin/dpkg "$@"; [ "$READSB" != ausente ] ;;
esac
exit 0
"""
# Responde pelo `readsb.service` conforme $READSB: ausente, parado ou ativo.
FAKE_SYSTEMCTL = """#!/bin/sh
case " $* " in
  *" is-active "*readsb*) [ "$READSB" = ativo ] && echo active && exit 0; echo inactive; exit 3 ;;
  *" is-enabled "*readsb*) [ "$READSB" = ativo ] && echo enabled && exit 0; echo disabled; exit 1 ;;
  *" is-active "*|*" is-enabled "*) exit 1 ;;
  *" show "*|*" cat "*|*" list-unit"*)
    [ "$READSB" = ausente ] && exit 1
    [ "$READSB" = ativo ] && echo "ActiveState=active UnitFileState=enabled readsb.service enabled"
    [ "$READSB" = parado ] && echo "ActiveState=inactive UnitFileState=disabled readsb.service disabled" ;;
esac
exit 0
"""
COMMANDS = ("systemctl id getent adduser addgroup useradd usermod groupadd gpasswd deluser delgroup userdel "
            "groupdel systemd-sysusers systemd-tmpfiles runuser su setpriv sudo sdr-airplane python3 dpkg-query dpkg "
            "deb-systemd-helper deb-systemd-invoke invoke-rc.d update-rc.d service chown chgrp udevadm "
            "hostname ip pkill killall sleep").split()  # fmt: skip


class Machine:
    """Pasta que faz o papel de `/` para os scripts do pacote."""

    def __init__(self, package: Package, root: Path, *, systemd: bool, readsb: str):
        self.package, self.root, self.readsb = package, root, readsb
        self.bin, self.log_file = root / "falsos", root / "registro"
        for name in ("falsos", "etc", "run", "tmp", "var/lib", "var/cache", "usr/lib/systemd/system"):
            (root / name).mkdir(parents=True)
        for name in COMMANDS:
            (self.bin / name).write_text(FAKE)
            (self.bin / name).chmod(0o755)
        self.systemctl = root / "systemctl-falso"
        self.systemctl.write_text(FAKE_SYSTEMCTL)
        self.systemctl.chmod(0o755)
        if systemd:
            (root / "run/systemd/system").mkdir(parents=True)
        self.set_readsb(readsb)

    def set_readsb(self, state: str) -> None:
        self.readsb = state
        unit = self.root / "usr/lib/systemd/system/readsb.service"
        unit.unlink(missing_ok=True) if state == "ausente" else unit.write_text("[Service]\n")

    def unpack(self) -> None:
        for name in ("etc", "usr"):
            if (self.package.tree / name).exists():
                shutil.copytree(self.package.tree / name, self.root / name, dirs_exist_ok=True)

    def script(self, name: str, *arguments: str, check=True) -> list[str]:
        """Roda o script com os caminhos do sistema trocados. Devolve os comandos chamados."""
        text = (self.package.control / name).read_text()
        head, _, body = text.partition("\n")
        body = re.sub(r"(?<![\w.}/-])/(var|etc|run|tmp|usr/lib/systemd|lib/systemd)\b", rf"{self.root}/\1", body)
        body = re.sub(
            r"(?<![\w.}])/(?:usr/)?s?bin/([\w.-]+)",
            lambda m: f"{self.bin}/{m[1]}" if m[1] in COMMANDS else m[0], body,
        )  # fmt: skip
        path = self.root / f"{name}.teste"
        path.write_text(f"{head}\n{body}")
        path.chmod(0o755)
        self.log_file.write_text("")
        env = {
            "PATH": f"{self.bin}:/usr/bin:/bin", "LOG": str(self.log_file), "READSB": self.readsb,
            "SYSTEMCTL": str(self.systemctl), "HAS_USER": str(self.root / "usuario"),
            "DPKG_MAINTSCRIPT_NAME": name, "DPKG_MAINTSCRIPT_PACKAGE": "sdr-airplane", "LC_ALL": "C.UTF-8",
        }  # fmt: skip
        result = run(path, *arguments, cwd=self.root, env=env, check=check, stdin=subprocess.DEVNULL)
        self.output = (result.stdout + result.stderr).decode()
        return self.log_file.read_text().splitlines()

    def install(self, then: str | None = None) -> tuple[str, str]:
        """Instala. `then`: estado do readsb depois que o apt instala as dependências."""
        self.script("preinst", "install")
        if then:
            self.set_readsb(then)
        self.unpack()
        log = "\n".join(self.script("postinst", "configure", ""))
        (self.root / "var/lib/sdr-airplane").mkdir(exist_ok=True)
        (self.root / "var/lib/sdr-airplane/users.sqlite").write_text("contas")
        return log, self.output

    def exists(self, name: str) -> bool:
        return (self.root / name).exists()


@pytest.fixture
def machine(package, tmp_path):
    if os.geteuid() == 0 and not Path("/.dockerenv").exists():
        pytest.skip("os scripts não são testados como root fora de um contêiner")

    def create(*, systemd=True, readsb="ausente"):
        return Machine(package, tmp_path / "raiz", systemd=systemd, readsb=readsb)

    return create


STARTS = r"\b(start|restart|enable|reload-or-restart|try-restart)\b.*\bsdr-airplane\b"
STOPS = r"\b(stop|disable|mask|kill)\b.*\breadsb\b"


def test_instala_sem_systemd_ativo(machine):
    m = machine(systemd=False)
    log, _ = m.install()
    assert re.search(r"(adduser|useradd|systemd-sysusers)", log)
    assert not re.search(r"(?m)^systemctl .*\bstart\b", log)


def test_usuario_sem_shell_e_com_acesso_ao_usb(package):
    text = "".join((package.control / n).read_text() for n in SCRIPTS if (package.control / n).exists())
    assert "plugdev" in text + package.unit
    if "adduser" in text and "--system" in text:  # --system: sem senha e com nologin
        assert not re.search(r"--shell\s+/bin/(ba)?sh", text)
    else:
        assert "nologin" in text


def test_instalacao_nova_inicia_e_desliga_o_readsb_que_veio_junto(machine):
    m = machine()
    log, output = m.install(then="ativo")
    assert re.search(STARTS, log), log
    assert re.search(STOPS, log), log
    assert "ABCD-EFGH" in output  # o código de instalação
    assert re.search(r"http://", output)


def test_readsb_que_ja_estava_em_uso_nao_e_parado(machine):
    m = machine(readsb="ativo")
    log, output = m.install()
    assert not re.search(STOPS, log), log
    assert not re.search(r"(?m)\b(start|restart)\b.*\bsdr-airplane\b", log), log
    assert "systemctl" in output and "readsb" in output  # os comandos para trocar


def test_atualizar_mantem_dados_e_reinicia(machine, version):
    m = machine()
    m.install()
    config = m.root / "etc/sdr-airplane/config.toml"
    config.write_text("# mudado pelo admin\n")
    if m.exists("usr/lib/systemd/system") and (m.package.control / "prerm").exists():
        m.script("prerm", "upgrade", version)
    m.script("preinst", "upgrade", version, version)
    m.script("postrm", "upgrade", version)
    log = "\n".join(m.script("postinst", "configure", version))
    assert re.search(r"\b(restart|try-restart|start|reload-or-restart)\b.*\bsdr-airplane\b", log), log
    assert (m.root / "var/lib/sdr-airplane/users.sqlite").read_text() == "contas"
    assert config.read_text() == "# mudado pelo admin\n"


def test_so_purge_apaga_os_dados(machine, version):
    m = machine()
    m.install()
    if (m.package.control / "prerm").exists():
        m.script("prerm", "remove")
    for arguments in (("remove",), ("upgrade", version), ("failed-upgrade", version),
                      ("abort-install",), ("abort-upgrade", version), ("disappear", "outro", version)):  # fmt: skip
        log = "\n".join(m.script("postrm", *arguments))
        assert (m.root / "var/lib/sdr-airplane/users.sqlite").read_text() == "contas", arguments
        assert m.exists("etc/sdr-airplane/config.toml"), arguments
        assert not re.search(r"\b(deluser|userdel)\b", log), arguments

    log = "\n".join(m.script("postrm", "purge"))
    assert not m.exists("var/lib/sdr-airplane")
    assert not m.exists("etc/sdr-airplane")
    assert re.search(r"(?m)^(deluser|userdel)\b.*sdr-airplane", log)
    assert m.exists("var/lib") and m.exists("etc")
    m.script("postrm", "purge")  # repetir não falha
