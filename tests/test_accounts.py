"""Contas, sessões e código de instalação, sem servidor."""

import dataclasses
import hashlib
import math
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from helpers import ADMIN, DAY, PASSWORD, Module, refused
from sdr_airplane.web_base import Level

accounts = Module("accounts")
LOCAL, PHONE = "127.0.0.1", "192.168.0.50"
WRONG = "senha-errada-123"


@pytest.fixture
def path(tmp_path):
    folder = tmp_path / "contas"
    folder.mkdir()
    return folder / "users.sqlite"


@pytest.fixture
def make(path, clock):
    opened = []

    def _make(file=path):
        opened.append(accounts.Accounts(file, clock=clock))
        return opened[-1]

    yield _make
    for item in opened:
        item.close()


@pytest.fixture
def base(make):
    """Contas com o admin já criado."""
    result = make()
    result.create_admin(ADMIN, PASSWORD, None)
    return result


def stored(path) -> bytes:
    """Tudo o que está no disco, com os arquivos auxiliares do SQLite."""
    return b"".join(file.read_bytes() for file in sorted(path.parent.iterdir()))


def blocked(base, name, password, address) -> bool:
    try:
        base.login(name, password, address)
    except Exception:
        return True
    return False


# --- primeiro admin ---------------------------------------------------------


def test_primeiro_admin(make):
    base = make()
    assert base.needs_setup is True
    assert base.setup_code()
    user = base.create_admin(ADMIN, PASSWORD, None)
    assert (user.name, user.level, user.active, user.must_change) == (
        ADMIN, Level.ADMIN, True, False,
    )  # fmt: skip
    assert base.needs_setup is False
    assert base.setup_code() is None
    with pytest.raises(dataclasses.FrozenInstanceError):
        user.level = Level.VIEWER
    again = make()
    assert again.needs_setup is False
    assert again.setup_code() is None
    assert again.login(ADMIN, PASSWORD, LOCAL)[0] == user


def test_segundo_admin_pelo_cadastro_e_recusado(make):
    base = make()
    code = base.setup_code()
    base.create_admin(ADMIN, PASSWORD, code)
    for value in (None, code, "", "XXXX"):
        refused(base.create_admin, "invasor", PASSWORD, value)
    refused(base.login, "invasor", PASSWORD, LOCAL)


def test_codigo_de_instalacao(tmp_path, make):
    codes = []
    for i in range(60):
        (tmp_path / str(i)).mkdir()
        codes.append(make(tmp_path / str(i) / "users.sqlite").setup_code())
    assert len(set(codes)) == len(codes)
    typed = ["".join(c for c in code.upper() if c.isalnum()) for code in codes]
    alphabet = set("".join(typed))
    assert not alphabet & set("0O1I"), "caracteres fáceis de confundir"
    assert min(map(len, typed)) * math.log2(len(alphabet)) >= 40


def test_codigo_continua_igual_ao_reabrir(make):
    code = make().setup_code()
    assert make().setup_code() == code


def test_codigo_errado(make):
    base = make()
    code = base.setup_code()
    swapped = ("A" if code[0] != "A" else "B") + code[1:]
    for wrong in ("", " ", swapped, code[:-1], code + "A"):
        refused(base.create_admin, ADMIN, PASSWORD, wrong)
    assert base.needs_setup is True


def test_dois_cadastros_ao_mesmo_tempo(make):
    base = make()

    def create(i):
        try:
            return base.create_admin(f"chefe{i}", PASSWORD, None)
        except Exception:
            return None

    with ThreadPoolExecutor(4) as pool:
        created = [user for user in pool.map(create, range(4)) if user]
    assert len(created) == 1
    assert [not blocked(base, f"chefe{i}", PASSWORD, LOCAL) for i in range(4)].count(True) == 1


# --- senhas -----------------------------------------------------------------


@pytest.fixture
def scrypt(monkeypatch):
    """Registra os parâmetros de cada cálculo de senha."""
    calls = []
    original = hashlib.scrypt

    def spy(password, **options):
        calls.append(options)
        return original(password, **options)

    accounts.Accounts  # noqa: B018  importa antes da troca
    import sdr_airplane.accounts as module

    monkeypatch.setattr(hashlib, "scrypt", spy)
    if getattr(module, "scrypt", None) is original:
        monkeypatch.setattr(module, "scrypt", spy)
    return calls


def test_senha_protegida_no_arquivo(make, path, scrypt, tmp_path):
    (tmp_path / "outra").mkdir()
    for file in (path, tmp_path / "outra" / "users.sqlite"):
        make(file).create_admin(ADMIN, PASSWORD, None)
        assert PASSWORD.encode() not in stored(file)
    first, second = scrypt[0], scrypt[-1]
    assert first["salt"] != second["salt"]
    assert min(len(first["salt"]), len(second["salt"])) >= 16
    memory = 128 * first["n"] * first["r"]
    # Forte o bastante e, com 2 cálculos ao mesmo tempo, folgado em 1 GB de memória.
    assert 16 * 2**20 <= memory <= 64 * 2**20
    assert first["r"] >= 8


def test_arquivo_so_para_o_dono(base, path):
    base.login(ADMIN, PASSWORD, LOCAL)
    for file in path.parent.iterdir():
        assert file.stat().st_mode & 0o077 == 0, file.name


def test_nome_inexistente_gasta_o_mesmo(base, scrypt):
    def cost(name):
        scrypt.clear()
        error = refused(base.login, name, WRONG, LOCAL)
        return [(c["n"], c["r"], c["p"]) for c in scrypt], type(error), str(error)

    known = cost(ADMIN)
    assert known[0]
    assert cost("ninguem") == known


def test_nome_sem_diferenciar_maiusculas(base):
    assert base.login(ADMIN.upper(), PASSWORD, LOCAL)[0].name == ADMIN
    refused(base.login, ADMIN, PASSWORD.upper(), LOCAL)


@pytest.mark.parametrize("name", ["", "a", "a" * 41, "ana maria", "ana/bia", "<b>ana</b>",
                                  "ana\n", "\tana", "ana\x00", "ana;", "../ana"])  # fmt: skip
def test_nome_invalido(make, name):
    base = make()
    refused(base.create_admin, name, PASSWORD, None)
    assert base.needs_setup is True


@pytest.mark.parametrize("name", ["ab", "a" * 40, "ana.maria-2_B"])
def test_nome_valido(make, name):
    assert make().create_admin(name, PASSWORD, None).name == name


@pytest.mark.parametrize("size", [0, 9, 201])
def test_tamanho_de_senha_recusado(make, size):
    base = make()
    refused(base.create_admin, ADMIN, "s" * size, None)
    assert base.needs_setup is True


@pytest.mark.parametrize("password", ["s" * 10, "s" * 200, "ação çã ñ 💡 longa"])
def test_senha_aceita(make, password):
    base = make()
    base.create_admin(ADMIN, password, None)
    assert base.login(ADMIN, password, LOCAL)[0].name == ADMIN
    refused(base.login, ADMIN, password[:-1], LOCAL)  # nada é cortado


def test_redefinir_a_senha_pelo_computador(base, make):
    """`python -m sdr_airplane senha NOME` roda em outro processo, com o radar aberto."""
    _, token = base.login(ADMIN, PASSWORD, LOCAL)
    assert base.session(token)
    command = make()
    command.reset_password(ADMIN.upper(), "senha-recuperada")
    refused(base.login, ADMIN, PASSWORD, LOCAL)
    user, new = base.login(ADMIN, "senha-recuperada", LOCAL)
    assert user.level == Level.ADMIN
    assert base.session(new)
    assert command.session(token) is None
    refused(command.reset_password, "ninguem", "senha-recuperada")
    refused(command.reset_password, ADMIN, "curta")
    assert base.login(ADMIN, "senha-recuperada", LOCAL)


def test_redefinir_a_senha_encerra_a_sessao_no_radar_aberto(base, make, clock):
    _, token = base.login(ADMIN, PASSWORD, LOCAL)
    assert base.session(token)
    make().reset_password(ADMIN, "senha-recuperada")
    clock.advance(300)  # tolera um cache curto
    assert base.session(token) is None


# --- sessões ----------------------------------------------------------------


def test_sessao(base, path):
    user, token = base.login(ADMIN, PASSWORD, LOCAL)
    other = base.login(ADMIN, PASSWORD, PHONE)[1]
    assert token != other
    assert len(token) >= 43  # 256 bits em base64
    assert base.session(token) == base.session(other) == user
    # No disco, só o resumo: quem copia o arquivo não consegue entrar.
    assert token.encode() not in stored(path)
    digest = hashlib.sha256(token.encode())
    data = stored(path)
    assert digest.digest() in data or digest.hexdigest().encode() in data
    refused_token = digest.hexdigest()
    assert base.session(refused_token) is None

    base.logout(token)
    base.logout(token)
    assert base.session(token) is None
    assert base.session(other) == user


@pytest.mark.parametrize("token", ["", "x", "a" * 43, "é", "' OR 1=1 --", "a" * 100_000])
def test_sessao_desconhecida(base, token):
    assert base.session(token) is None
    base.logout(token)


def test_sessao_continua_ao_reabrir(base, make):
    user, token = base.login(ADMIN, PASSWORD, LOCAL)
    base.close()
    assert make().session(token) == user


def test_sessao_vence_sem_uso(base, clock):
    _, token = base.login(ADMIN, PASSWORD, LOCAL)
    for _ in range(3):  # cada uso renova
        clock.advance(29 * DAY)
        assert base.session(token)
    clock.advance(31 * DAY)
    assert base.session(token) is None


def test_consultar_a_sessao_nao_regrava_a_base(base, path, clock):
    _, token = base.login(ADMIN, PASSWORD, LOCAL)
    base.session(token)
    watcher = sqlite3.connect(path)
    try:
        def version():
            return watcher.execute("PRAGMA data_version").fetchone()[0]

        before = version()
        for _ in range(100):
            clock.advance(1)
            assert base.session(token)
        assert version() == before
    finally:
        watcher.close()


# --- tentativas erradas -----------------------------------------------------


def test_limite_por_nome(base, clock):
    for _ in range(5):
        refused(base.login, ADMIN, WRONG, PHONE)
    # Bloqueado mesmo com a senha certa: senão o limite não protegeria nada.
    refused(base.login, ADMIN, PASSWORD, PHONE)
    clock.advance(DAY)
    assert base.login(ADMIN, PASSWORD, PHONE)


def test_menos_de_cinco_erros_nao_bloqueiam(base):
    for _ in range(4):
        refused(base.login, ADMIN, WRONG, PHONE)
    assert base.login(ADMIN, PASSWORD, PHONE)


def test_limite_por_endereco(base):
    for i in range(20):
        refused(base.login, f"nome{i}", WRONG, PHONE)
    refused(base.login, ADMIN, PASSWORD, PHONE)
    assert base.login(ADMIN, PASSWORD, "192.168.0.51")  # os outros aparelhos continuam


def test_ataque_continuo_nao_deixa_o_admin_de_fora(base, clock):
    """Um aparelho da rede erra a senha do admin sem parar, de vários endereços."""
    base.login(ADMIN, PASSWORD, LOCAL)
    for attempt in range(720):  # 2 horas
        clock.advance(10)
        blocked(base, ADMIN, WRONG, f"192.168.0.{attempt % 200 + 20}")
        if attempt > 30 and attempt % 5 == 0 and not blocked(base, ADMIN, PASSWORD, LOCAL):
            return
    pytest.fail("o admin não conseguiu entrar no próprio computador em 2 horas")


def test_bloqueio_nao_faz_o_calculo_da_senha(base, scrypt):
    """Bloqueado, o pedido é barato: não serve para ocupar o processador."""
    for _ in range(6):
        refused(base.login, ADMIN, WRONG, PHONE)
    scrypt.clear()
    for _ in range(10):
        refused(base.login, ADMIN, WRONG, PHONE)
    assert scrypt == []
