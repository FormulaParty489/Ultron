"""Read-only microphone diagnostics for the local desktop voice loop.

The optional meter keeps samples in memory for at most a few seconds and never
writes or uploads audio. Run with ``python -m ultron.speech.diagnostics --meter``.
"""

from __future__ import annotations

import argparse
import math
import os
import sys
from pathlib import Path


def _devices(sd) -> list[tuple[int, dict]]:
    devices = sd.query_devices()
    hosts = sd.query_hostapis()
    api = next(
        (i for i, host in enumerate(hosts) if host["name"].casefold() == "mme"),
        sd.default.hostapi,
    )
    return [
        (i, dict(device))
        for i, device in enumerate(devices)
        if device["max_input_channels"] > 0
        and device["hostapi"] == api
        and not any(
            word in device["name"].casefold()
            for word in (
                "virtual",
                "stereo mix",
                "voicemeeter",
                "cable",
                "sound mapper",
                "asignador de sonido",
            )
        )
    ]


def _choose(sd, wanted: str = "") -> tuple[int, dict] | None:
    devices = _devices(sd)
    if wanted.strip():
        found = next(
            (
                item
                for item in devices
                if wanted.casefold() in item[1]["name"].casefold()
            ),
            None,
        )
        if found:
            return found
    default = sd.default.device[0]
    return next((item for item in devices if item[0] == default), None) or next(
        iter(devices), None
    )


def _settings_mic() -> str:
    try:
        import json

        home = os.environ.get("OPENJARVIS_HOME", "").strip()
        if not home and sys.platform == "win32":
            local_app_data = os.environ.get("LOCALAPPDATA", "").strip()
            if local_app_data:
                home = str(Path(local_app_data) / "OpenUltronData")
        if not home:
            from ultron.core.paths import get_config_dir

            home = str(get_config_dir())
        settings = Path(home) / "desktop.json"
        return str(json.loads(settings.read_text(encoding="utf-8")).get("mic", ""))
    except (OSError, ValueError, TypeError):
        return ""


def run(*, meter: bool = False, seconds: float = 3.0) -> int:
    try:
        import numpy as np
        import sounddevice as sd
    except ImportError:
        print("No está instalado sounddevice/numpy en este entorno.")
        return 2

    wanted = os.environ.get("ULTRON_MIC", "").strip() or _settings_mic()
    devices = _devices(sd)
    selected = _choose(sd, wanted)
    print("Micrófonos de entrada visibles (API MME):")
    for index, device in devices:
        print(f"  {device['name']} ({device['default_samplerate']:.0f} Hz)")
        try:
            sd.check_input_settings(
                device=index, channels=1, dtype="int16", samplerate=16000
            )
        except Exception as exc:
            print(f"    no admite directamente 16 kHz mono: {type(exc).__name__}")
        else:
            print("    admite la configuración de Ultrón: 16 kHz, mono, PCM 16-bit")

    if selected is None:
        print("No se encontró un micrófono físico en la API MME.")
        return 1
    index, device = selected
    print(f"Seleccionado: {device['name']}")
    print("Ruta usada por Ultrón: 16 kHz, mono, PCM 16-bit; bloque de 80 ms.")
    if not meter:
        print("Para medir nivel en vivo, vuelve a ejecutar con --meter.")
        return 0

    seconds = min(10.0, max(1.0, seconds))
    blocksize = 1280
    readings: list[float] = []
    peaks: list[int] = []
    clipped = 0
    count = 0
    try:
        with sd.InputStream(
            samplerate=16000,
            channels=1,
            dtype="int16",
            blocksize=blocksize,
            device=index,
        ) as stream:
            for _ in range(math.ceil(seconds * 16000 / blocksize)):
                raw, overflowed = stream.read(blocksize)
                samples = np.asarray(raw, dtype=np.int16).reshape(-1)
                if samples.size:
                    values = samples.astype(np.float64)
                    rms = float(np.sqrt(np.mean(values * values)))
                    readings.append(rms)
                    peaks.append(int(np.max(np.abs(values))))
                    clipped += int(np.count_nonzero(np.abs(values) >= 32760))
                    count += samples.size
                if overflowed:
                    print("Aviso: PortAudio indicó un desbordamiento de búfer.")
    except Exception as exc:
        print(f"No se pudo abrir el micrófono: {type(exc).__name__}: {exc}")
        return 1

    level = math.sqrt(sum(value * value for value in readings) / max(1, len(readings)))
    dbfs = 20 * math.log10(max(level, 1) / 32768)
    print(f"Nivel RMS medio: {level:.0f}/32768 ({dbfs:.1f} dBFS)")
    print(f"Pico máximo: {max(peaks, default=0)}/32768; muestras recortadas: {clipped}")
    print(f"Duración medida: {count / 16000:.1f} s. Audio no guardado.")
    if dbfs < -45:
        print(
            "Nivel muy bajo: revisa mute, ganancia y micrófono seleccionado en Windows."
        )
    elif dbfs > -6 or clipped:
        print("Nivel muy alto: baja la ganancia del micrófono.")
    else:
        print(
            "El nivel parece utilizable; repite una frase desde tu distancia habitual."
        )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--meter",
        action="store_true",
        help="medir nivel unos segundos; no guarda audio",
    )
    parser.add_argument("--seconds", type=float, default=3.0)
    args = parser.parse_args()
    return run(meter=args.meter, seconds=args.seconds)


if __name__ == "__main__":
    sys.exit(main())
