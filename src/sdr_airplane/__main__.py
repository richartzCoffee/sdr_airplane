"""Ponto de entrada: python -m sdr_airplane"""

import argparse
import asyncio
import errno
import ipaddress
import logging
import socket
import sys
import webbrowser
from getpass import getpass
from pathlib import Path

from aiohttp import web

from .accounts import AccountError, Accounts
from .api_accounts import ACCOUNTS
from .config import Config
from .server import ANY_ADDRESS, TAILSCALE, create_app, is_local


def bind(host: str, port: int, attempts: int = 20) -> socket.socket:
    """Abre a porta pedida ou a próxima livre."""
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    for candidate in range(port, port + attempts):
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, candidate))
            # Sem listen(), dois processos poderiam ocupar a mesma porta.
            sock.listen(128)
            return sock
        except OSError as error:
            sock.close()
            if error.errno != errno.EADDRINUSE:
                raise
    raise SystemExit(f"Nenhuma porta livre entre {port} e {port + attempts - 1}.")


def own_address(target: str) -> str | None:
    """Endereço deste computador na rota até `target`. Conectar UDP só consulta a rota: nada é enviado."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
        try:
            probe.connect((target, 9))
        except OSError:
            return None
        address = probe.getsockname()[0]
    return address if is_local(address) and not address.startswith("127.") else None


def manage_accounts(config: Config, command: str, name: str | None) -> None:
    """Comandos `codigo` e `senha NOME`, usados no computador do radar."""
    accounts = Accounts(config.data_dir / "users.sqlite")
    try:
        if command == "codigo":
            print(accounts.setup_code() or "O admin já foi cadastrado.")
            return
        password = getpass("Senha nova: ")
        if password != getpass("Repita a senha nova: "):
            raise SystemExit("As duas senhas não são iguais.")
        accounts.reset_password(name or "", password)
        print("Senha trocada.")
    except AccountError as refused:
        raise SystemExit(str(refused)) from None
    finally:
        accounts.close()


def main() -> None:
    parser = argparse.ArgumentParser(prog="sdr_airplane", description="Radar ADS-B com mapa web.")
    parser.add_argument("command", nargs="?", choices=["codigo", "senha"],
                        help="codigo: mostra o código do primeiro acesso; senha: troca a senha de uma pessoa")  # fmt: skip
    parser.add_argument("name", nargs="?", help="pessoa que terá a senha trocada")
    parser.add_argument("--simulate", action="store_true", help="usa aeronaves simuladas, sem o receptor")
    parser.add_argument("--no-browser", action="store_true", help="não abre o navegador")
    parser.add_argument("--record", action="store_true", help="começa a gravar ao iniciar")
    parser.add_argument("--port", type=int, help="porta web")
    parser.add_argument("--config", type=Path, help="arquivo de configuração")
    args = parser.parse_args()
    if (args.command == "senha") != (args.name is not None):
        parser.error("use: senha NOME")

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)
    config = Config.load(args.config)
    if args.command:
        return manage_accounts(config, args.command, args.name)
    config.record_auto = config.record_auto or args.record
    sock = bind(config.host, args.port or config.port)
    shared = config.host == ANY_ADDRESS
    port = sock.getsockname()[1]
    url = f"http://{'127.0.0.1' if shared else config.host}:{port}/"
    app = create_app(config, simulate=args.simulate)

    async def announce(_: web.Application) -> None:
        print(f"Radar em {url}  (Ctrl+C para encerrar)", flush=True)
        if shared:
            address = own_address("192.0.2.1")  # endereço de documentação: segue a rota padrão
            if address is None:
                print("Sem rede local no momento.", flush=True)
            elif ipaddress.ip_address(address) not in TAILSCALE:  # com nó de saída, a rota padrão é a VPN
                print(f"Na mesma rede: http://{address}:{port}/", flush=True)
            vpn = own_address("100.100.100.100")  # serviço interno do Tailscale
            if vpn and ipaddress.ip_address(vpn) in TAILSCALE:
                print(f"Pelo Tailscale: http://{vpn}:{port}/", flush=True)
        # Só no terminal: em um serviço, o código iria para o registro do sistema.
        if sys.stdout.isatty() and (code := app[ACCOUNTS].setup_code()):
            print(f"Primeiro acesso por outro aparelho: use o código {code}", flush=True)
        if not args.no_browser:
            asyncio.get_running_loop().run_in_executor(None, webbrowser.open, url)

    app.on_startup.append(announce)
    web.run_app(app, sock=sock, print=None, shutdown_timeout=3)


if __name__ == "__main__":
    main()
