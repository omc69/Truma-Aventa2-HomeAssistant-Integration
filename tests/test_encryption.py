"""Tests for encrypting the link before the first protected access.

An ESPHome proxy stores the bond but does not apply it by itself on a
reconnect. Subscribing straight away then fails with GATT error 15, on every
attempt, while the pairing that created the entry worked perfectly well.
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path
from typing import Any

import pytest
from bleak import BleakError
from bleak.backends.device import BLEDevice

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from custom_components.truma_aventa.truma_ble import device as device_module
from custom_components.truma_aventa.truma_ble.device import TrumaBleDevice


class _LocalBackend:
    """Stands in for BlueZ, which encrypts without being asked."""


class _ProxyBackend:
    """Stands in for the client a Bluetooth proxy provides."""


_ProxyBackend.__module__ = "bleak_esphome.backend.client"


class _Client:
    """A link whose characteristics refuse an unencrypted subscription."""

    mtu_size = 247

    def __init__(self, backend: object, pair_error: Exception | None = None) -> None:
        self._backend = backend
        self._pair_error = pair_error
        self.encrypted = isinstance(backend, _LocalBackend)
        self.is_connected = True
        self.calls: list[str] = []

    async def pair(self) -> None:
        self.calls.append("pair")
        if self._pair_error is not None:
            raise self._pair_error
        self.encrypted = True

    async def start_notify(self, _uuid: str, _callback: Any) -> None:
        self.calls.append("start_notify")
        if not self.encrypted:
            raise BleakError("error=15 description=Insufficient encryption")

    async def disconnect(self) -> None:
        self.is_connected = False


def _connect(client: _Client, monkeypatch: pytest.MonkeyPatch) -> None:
    """Run one connection up to the end of its setup, raising what it raises."""

    async def establish(*_args: Any, **_kwargs: Any) -> _Client:
        return client

    async def nothing(*_args: Any) -> tuple[int, ...]:
        return ()

    async def last_step(*_args: Any) -> None:
        client.is_connected = False

    monkeypatch.setattr(device_module, "establish_connection", establish)
    for step in (
        "_async_register",
        "_async_subscribe",
        "_async_announce_identity",
        "_async_list_devices",
    ):
        monkeypatch.setattr(TrumaBleDevice, step, nothing)
    monkeypatch.setattr(TrumaBleDevice, "_async_discover_parameters", last_step)

    async def run() -> None:
        device = TrumaBleDevice(
            BLEDevice("FC:DE:C5:F0:A6:35", "Truma iNetX-F0A635", None),
            identity={"UserName": "t", "Muid": "m", "Uuid": "u"},
        )
        try:
            await device._async_connect_and_hold()
        finally:
            await device._async_disconnect()

    asyncio.run(run())


def test_a_proxy_link_is_encrypted_before_subscribing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The order is the point: after the first subscription it is too late."""
    client = _Client(_ProxyBackend())
    _connect(client, monkeypatch)
    assert client.calls == ["pair", "start_notify", "start_notify"]


def test_a_local_adapter_is_not_asked_to_pair(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """BlueZ encrypts by itself, and pairing again can drop the link."""
    client = _Client(_LocalBackend())
    _connect(client, monkeypatch)
    assert client.calls == ["start_notify", "start_notify"]


def test_a_refused_bond_is_reported_as_such(monkeypatch: pytest.MonkeyPatch) -> None:
    """Stop there, rather than fail later on a characteristic."""
    client = _Client(_ProxyBackend(), BleakError("Pairing failed due to error: 97"))
    with pytest.raises(BleakError, match=r"encryption refused.*97"):
        _connect(client, monkeypatch)
    assert client.calls == ["pair"]


def test_an_unanswered_request_ends_the_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Raised as a BleakError, so the usual back-off applies."""
    client = _Client(_ProxyBackend(), TimeoutError())
    with pytest.raises(BleakError, match="encryption was not answered"):
        _connect(client, monkeypatch)


def test_old_proxy_firmware_is_not_blocked(monkeypatch: pytest.MonkeyPatch) -> None:
    """A proxy that cannot be asked may still hold an encrypted link."""
    client = _Client(_ProxyBackend(), NotImplementedError())
    client.encrypted = True
    _connect(client, monkeypatch)
    assert client.calls == ["pair", "start_notify", "start_notify"]


def test_the_real_proxy_client_is_recognised() -> None:
    """Fails here if bleak-esphome ever moves its client elsewhere."""
    module = pytest.importorskip("bleak_esphome.backend.client")
    backend = object.__new__(module.ESPHomeClient)
    assert device_module._is_proxy_client(backend)
