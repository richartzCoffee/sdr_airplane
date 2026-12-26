"""Garante que a proteção dos próprios testes funciona."""

import socket

import aiohttp
import pytest


async def test_internet_bloqueada(session):
    with pytest.raises(aiohttp.ClientConnectionError):
        await session.get("https://api.adsbdb.com/v0/aircraft/E4F001")
    with socket.socket() as s, pytest.raises(OSError):
        s.connect(("192.0.2.1", 80))
