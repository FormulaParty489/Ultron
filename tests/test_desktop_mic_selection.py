"""The saved microphone name wins even when MME truncates its display label."""

import sys
from types import SimpleNamespace

from ultron import ultron_desktop


class _SoundDevice:
    default = SimpleNamespace(device=[2])

    @staticmethod
    def query_devices(index=None):
        devices = [
            {"name": "System output", "max_input_channels": 0, "hostapi": 0},
            {
                "name": "Micrófono de los auriculares co",
                "max_input_channels": 1,
                "hostapi": 0,
            },
            {
                "name": "Interfaz de sonido digital (UGREEN 15389)",
                "max_input_channels": 2,
                "hostapi": 0,
            },
            {
                "name": "Micrófono de los auriculares con micrófono (2- A50 X Mic)",
                "max_input_channels": 1,
                "hostapi": 1,
            },
        ]
        return devices if index is None else devices[index]


def test_saved_full_name_matches_device_outside_mme(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", _SoundDevice)
    monkeypatch.setattr(ultron_desktop, "_mic_api", lambda: 0)

    assert ultron_desktop.pick_mic("2- A50 X Mic") == 3


def test_mme_match_still_selects_the_requested_device(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", _SoundDevice)
    monkeypatch.setattr(ultron_desktop, "_mic_api", lambda: 0)

    assert ultron_desktop.pick_mic("UGREEN 15389") == 2


def test_missing_saved_device_keeps_existing_default_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", _SoundDevice)
    monkeypatch.setattr(ultron_desktop, "_mic_api", lambda: 0)

    assert ultron_desktop.pick_mic("disconnected microphone") == 2
