from ultron.speech import diagnostics


class _SD:
    default = type("Default", (), {"hostapi": 0, "device": [1, 2]})()

    @staticmethod
    def query_hostapis():
        return ({"name": "MME"}, {"name": "Windows WASAPI"})

    @staticmethod
    def query_devices():
        return [
            {"name": "system", "max_input_channels": 0, "hostapi": 0},
            {"name": "A50 X Mic", "max_input_channels": 1, "hostapi": 0},
            {"name": "Cable Input", "max_input_channels": 2, "hostapi": 0},
            {"name": "Sound Mapper Input", "max_input_channels": 2, "hostapi": 0},
            {
                "name": "Asignador de sonido Microsoft - Input",
                "max_input_channels": 2,
                "hostapi": 0,
            },
            {"name": "Other API mic", "max_input_channels": 1, "hostapi": 1},
        ]


def test_selects_saved_mic_and_filters_virtual_devices(monkeypatch):
    monkeypatch.setattr(diagnostics, "_settings_mic", lambda: "A50")

    assert [index for index, _ in diagnostics._devices(_SD)] == [1]
    assert diagnostics._choose(_SD)[0] == 1


def test_explicit_device_name_selects_matching_input():
    selected = diagnostics._choose(_SD, "a50 x")

    assert selected is not None
    assert selected[1]["name"] == "A50 X Mic"


def test_settings_read_the_openultron_data_directory(monkeypatch, tmp_path):
    settings = tmp_path / "desktop.json"
    settings.write_text('{"mic": "A50 X Mic"}', encoding="utf-8")
    monkeypatch.setenv("OPENJARVIS_HOME", str(tmp_path))

    assert diagnostics._settings_mic() == "A50 X Mic"
