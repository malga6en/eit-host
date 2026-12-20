from __future__ import annotations

import re
import time
from dataclasses import dataclass, replace
from datetime import datetime
from math import isclose, isfinite
from pathlib import Path
from threading import TIMEOUT_MAX, Event
import json

from .calibration import (
    CALIBRATION_FREQUENCY_FILE,
    format_frequency,
    load_calibration_frequencies,
    select_admx_frequency,
    validate_frequencies,
)
from .logging_utils import JsonLogger, extract_environment_values, extract_measurements
from .patterns import (
    ADJACENT, ADJACENT_PAIRS, ELECTRODES_PER_RING, RING_PAIRS, ElectrodeTuple, adjacent_pattern, opposite_pattern,
)
from .protocol import SerialBridge

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.json"

with SETTINGS_FILE.open("r", encoding="utf-8") as f:
    SETTINGS = json.load(f)

MEASUREMENT_MODE = SETTINGS["measurement"]["mode"]

CALIBRATION_FREQUENCY_FILE = (
    PROJECT_ROOT / SETTINGS["calibration"]["frequency_file"]
)

IMPEDANCE_DISPLAY_MODE = 6
# ESP32 firmware's ADMX_READ_TIMEOUT_MS for commands forwarded over UART.
ADMX_FORWARD_TIMEOUT_MS = 10_000

def read_environment(bridge: SerialBridge, *, stop: Event | None = None) -> tuple[float, float] | None:
    for attempt in range(3):
        if stop is not None and stop.is_set():
            return None
        try:
            raw = bridge.send_and_wait_for(
                "env",
                markers=("ENV ",),
                timeout=5.0,
                complete_line=True,
            )
        except TimeoutError as exc:
            print(f"[WARN] ENV Timeout: {exc}")
            raw = ""

        env = extract_environment_values(raw)
        if env is not None and all(isfinite(value) for value in env):
            temperature, humidity = env
            # The ESP32 conversion at zero temperature input is -66.875 °C.
            if temperature <= -66.875:
                print(f"[WARN] ENV: Temperatursignal am ADC-Minimum ({temperature:.2f} °C).")
                return None
            if 0 <= humidity <= 100:
                print(f"[ENV] T={temperature:.2f} RH={humidity:.2f}")
                return env

        print(f"[WARN] Keine ENV Werte gefunden. Versuch {attempt + 1}/3")
        if attempt < 2:
            if stop is None:
                time.sleep(0.3)
            elif stop.wait(0.3):
                return None

    return None

def run_save(
    bridge: SerialBridge,
    logger: JsonLogger,
    measurement_mode: str = "sweep",
    pattern: str = "single",
) -> None:

    print(
        f"[SAVE] Einzelmessung starten "
        f"(mode={MEASUREMENT_MODE})"
    )

    start_timestamp = datetime.now().isoformat(timespec="seconds")

    try:
        raw = bridge.send_admx(
            "z",
            timeout=30.0,
        )

    except (TimeoutError, RuntimeError) as exc:
        print(f"[ERR] ADMX: {exc}")
        return

    samples = extract_measurements(
        raw.decode(
            "utf-8",
            errors="replace",
        ),
        mode=measurement_mode,
    )

    if not samples:
        print("[WARN] Keine Messwerte gefunden.")
        return

    print(f"[SAVE] {len(samples)} Samples empfangen")

    end_timestamp = datetime.now().isoformat(timespec="seconds")

    measurements = [
        {
            "point": 1,
            "samples": samples,
        }
    ]

    saved_run_id = logger.write_run(
        pattern=pattern,
        measurement_mode=measurement_mode,
        start_timestamp=start_timestamp,
        end_timestamp=end_timestamp,
        measurements=measurements,
    )

    print(
        f"[SAVE] Gespeichert: {saved_run_id}"
    )

def run_frequency_list_measurement(
    bridge: SerialBridge,
    logger: JsonLogger,
    frequency_file: Path = CALIBRATION_FREQUENCY_FILE,
) -> None:
    """Measure once at every configured frequency and save one JSON run."""
    frequencies = load_calibration_frequencies(frequency_file)
    start_timestamp = datetime.now().isoformat(timespec="seconds")
    frequency_samples = []
    errors = []

    print(
        f"[SAVEFREQ] Starte {len(frequencies)} Einzelmessungen "
        f"aus {frequency_file}."
    )

    for command in ("average 10", "count 1"):
        print(f"[SAVEFREQ] {command}")
        bridge.send_admx(command, timeout=30.0)

    for point, frequency in enumerate(frequencies, start=1):
        frequency_text = format_frequency(frequency)
        print(
            f"\n[SAVEFREQ] Frequenz {point}/{len(frequencies)}: "
            f"{frequency_text} kHz"
        )

        try:
            bridge.send_admx(f"frequency {frequency_text}", timeout=30.0)
            raw = bridge.send_admx("z", timeout=30.0)
            samples = extract_measurements(
                raw.decode("utf-8", errors="replace"),
                mode="normal",
            )

            if not samples:
                raise RuntimeError("Keine Messwerte in der ADMX-Antwort gefunden.")

            # count 1 should return exactly one measurement line. Store the
            # configured frequency instead of the ADMX sample index so that
            # the result has the same shape as an ordinary sweep run.
            frequency_samples.append(
                {
                    # Configuration values are in kHz; sweep JSON data is
                    # stored in Hz for the existing viewer and data format.
                    "frequency": frequency * 1000.0,
                    "values": samples[0]["values"],
                }
            )
            print(f"[SAVEFREQ] {len(samples)} Sample(s) empfangen.")

        except (TimeoutError, RuntimeError) as exc:
            errors.append(
                {
                    "point": point,
                    "frequency_khz": frequency,
                    "error": str(exc),
                }
            )
            print(f"[SAVEFREQ][ERR] {frequency_text} kHz: {exc}")

    end_timestamp = datetime.now().isoformat(timespec="seconds")
    measurement = {
        "point": 1,
        "samples": frequency_samples,
    }
    if errors:
        measurement["errors"] = errors

    saved_run_id = logger.write_run(
        pattern="frequency_list",
        measurement_mode="sweep",
        start_timestamp=start_timestamp,
        end_timestamp=end_timestamp,
        measurements=[measurement],
    )

    print(
        f"\n[SAVEFREQ] Gespeichert: {saved_run_id} "
        f"({len(frequency_samples)}/{len(frequencies)} erfolgreich)"
    )

def run_pattern(
    bridge: SerialBridge,
    name: str,
    logger: JsonLogger | None = None,
    measurement_mode: str = "normal",
) -> None:

    if name == "adj":
        pairs = adjacent_pattern(8)
    elif name == "adj2":
        # Zweiter Elektrodenring: 9–16
        pairs = (
            (
                h_cur + 8,
                l_cur + 8,
                h_pot + 8,
                l_pot + 8,
            )
            for h_cur, l_cur, h_pot, l_pot in adjacent_pattern(8)
        )
    elif name == "opp":
        pairs = opposite_pattern(8)
    else:
        print(f"Unbekanntes Muster: {name}")
        return

    start_timestamp = datetime.now().isoformat(timespec="seconds")
    read_environment(bridge)

    time.sleep(0.2)

    measurements = []

    total = 0

    for h_cur, l_cur, h_pot, l_pot in pairs:
        total += 1

        print(
            f"\n[{total}] el "
            f"{h_cur} {l_cur} {h_pot} {l_pot}"
        )

        # ---------------------------------------------------------
        # 1. MUX schalten und auf Bestätigung des ESP32 warten
        # ---------------------------------------------------------
        mux_command = (
            f"el {h_cur} {l_cur} "
            f"{h_pot} {l_pot}"
        )

        try:
            mux_response = bridge.send_and_wait_for(
                mux_command,
                markers=("EL HCUR=", "ERR"),
                timeout=2.0,
            )

        except (TimeoutError, RuntimeError) as exc:
            print(f"[ERR] MUX keine Antwort: {exc}")
            continue

        # Fehler vom ESP32
        if "ERR" in mux_response:
            print(f"[ERR] MUX: {mux_response.strip()}")
            continue

        # Prüfen, ob die erwartete Konfiguration bestätigt wurde
        expected = (
            f"HCUR=S{h_cur} "
            f"LCUR=S{l_cur} "
            f"HPOT=S{h_pot} "
            f"LPOT=S{l_pot}"
        )

        if expected not in mux_response:
            print(
                "[ERR] MUX-Bestätigung stimmt nicht: "
                f"{mux_response.strip()}"
            )
            continue

        print(
            f"[MUX OK] "
            f"HCUR=S{h_cur} "
            f"LCUR=S{l_cur} "
            f"HPOT=S{h_pot} "
            f"LPOT=S{l_pot}"
        )

        # ---------------------------------------------------------
        # 2. Erst nach bestätigter MUX-Schaltung messen
        # ---------------------------------------------------------
        try:
            raw = bridge.send_admx(
                "z",
                timeout=1800.0,
            )

        except (TimeoutError, RuntimeError) as exc:
            print(f"[ERR] ADMX: {exc}")
            continue

        # ---------------------------------------------------------
        # 3. ADMX-Messwerte abhängig vom Messmodus parsen
        # ---------------------------------------------------------
        samples = extract_measurements(
            raw.decode(
                "utf-8",
                errors="replace",
            ),
            mode=measurement_mode,
        )

        if not samples:
            print("[WARN] Keine Messungen gefunden.")
            continue

        print(
            f"[MEAS] {len(samples)} Samples empfangen"
        )

        # ---------------------------------------------------------
        # 4. Messpunkt mit MUX-Konfiguration speichern
        # ---------------------------------------------------------
        measurements.append(
            {
                "point": total,
                "mux": {
                    "cur_hi": h_cur,
                    "cur_lo": l_cur,
                    "pot_hi": h_pot,
                    "pot_lo": l_pot,
                },
                "samples": samples,
            }
        )

    # -------------------------------------------------------------
    # 5. Umgebungsdaten am Ende
    # -------------------------------------------------------------
    end_timestamp = datetime.now().isoformat(timespec="seconds")
    read_environment(bridge)

    time.sleep(0.2)

    # -------------------------------------------------------------
    # 6. JSON speichern
    # -------------------------------------------------------------
    if logger is not None:
        saved_run_id = logger.write_run(
            pattern=name,
            measurement_mode=measurement_mode,
            start_timestamp=start_timestamp,
            end_timestamp=end_timestamp,
            measurements=measurements,
        )

        print(
            f"[DONE] {name} gespeichert: {saved_run_id}"
        )

@dataclass
class RingFrame:
    frequency_khz: float
    start_unix_s: float
    duration_s: float
    measurements: list[dict]
    errors: list[dict]
    pattern: str = ADJACENT


@dataclass(frozen=True)
class MeasurementSettings:
    magnitude_vpk: float | None = None
    average: int = 10
    admx_delay_ms: float | None = None
    mux_settle_ms: float = 0.0

    def __post_init__(self) -> None:
        if self.magnitude_vpk is not None and not 0.15 <= self.magnitude_vpk <= 2.25:
            raise ValueError("Amplitude muss zwischen 0,15 und 2,25 V Spitze liegen.")
        if type(self.average) is not int or not 1 <= self.average <= 65536:
            raise ValueError("Mittelung muss eine ganze Zahl zwischen 1 und 65536 sein.")
        if self.admx_delay_ms is not None and not 0 <= self.admx_delay_ms <= ADMX_FORWARD_TIMEOUT_MS - 0.0001:
            raise ValueError(f"ADMX-Einschwingzeit muss von 0 bis unter {ADMX_FORWARD_TIMEOUT_MS:g} ms reichen.")
        if not isfinite(self.mux_settle_ms) or not 0 <= self.mux_settle_ms / 1000 < TIMEOUT_MAX:
            raise ValueError("MUX-Wartezeit liegt außerhalb des unterstützten Zeitbereichs.")


class AcquisitionStopped(Exception):
    """A cooperative stop between measurement points."""


def configure_adjacent_measurements(bridge: SerialBridge) -> None:
    for command in ("average 10", "count 1"):
        bridge.send_admx(command, timeout=30.0)


def _set_measurement_parameter(bridge: SerialBridge, command: str, label: bytes, value: int | float) -> float:
    argument = str(value) if isinstance(value, int) else f"{value:.4f}".rstrip("0").rstrip(".")
    reply = bridge.send_admx(f"{command} {argument}", timeout=30.0)
    assignment = re.search(
        rb"^[ \t]*(?:" + label + rb")[ \t]*(?:=|:)[ \t]*([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)(?=\s|$)",
        reply,
        re.IGNORECASE | re.MULTILINE,
    )
    if assignment is not None:
        confirmed = float(assignment[1])
        if isclose(confirmed, float(argument), rel_tol=6e-8, abs_tol=0.00005):
            return confirmed
    response = reply.decode("utf-8", errors="replace").replace("ADMX2001>", "")
    response = " ".join(response.split())[:180]
    raise RuntimeError(f"ADMX2001 hat {command} {argument} nicht bestätigt. {response}")


def configure_impedance_measurements(
    bridge: SerialBridge, settings: MeasurementSettings | None = None,
) -> MeasurementSettings | None:
    reply = bridge.send_admx(f"display {IMPEDANCE_DISPLAY_MODE}", timeout=30.0)
    model = re.search(rb"Measurement model\s*:\s*(\d+)\b", reply, re.IGNORECASE)
    if model is None or int(model[1]) != IMPEDANCE_DISPLAY_MODE:
        raise RuntimeError(f"ADMX2001 hat den Impedanzmodus (display {IMPEDANCE_DISPLAY_MODE}) nicht bestätigt.")
    if settings is None:
        configure_adjacent_measurements(bridge)
        return None
    magnitude = settings.magnitude_vpk
    if magnitude is not None:
        magnitude = _set_measurement_parameter(bridge, "magnitude", rb"magnitude", magnitude)
    _set_measurement_parameter(bridge, "average", rb"average", settings.average)
    admx_delay = settings.admx_delay_ms
    if admx_delay is not None:
        admx_delay = _set_measurement_parameter(
            bridge, "mdelay", rb"mdelay|meas(?:ure(?:ment)?)?[ _-]*delay", admx_delay,
        )
    _set_measurement_parameter(bridge, "count", rb"sample[ _-]*count|count", 1)
    return replace(settings, magnitude_vpk=magnitude, admx_delay_ms=admx_delay)


def _measure_impedance_point(
    bridge: SerialBridge, point: dict, *, require_single_sample: bool = False,
    mux_settle_ms: float = 0.0, stop: Event | None = None,
) -> None:
    mux = point["mux"]
    h_cur, l_cur = mux["cur_hi"], mux["cur_lo"]
    h_pot, l_pot = mux["pot_hi"], mux["pot_lo"]
    expected = f"EL HCUR=S{h_cur} LCUR=S{l_cur} HPOT=S{h_pot} LPOT=S{l_pot}"
    mux_response = bridge.send_and_wait_for(
        f"el {h_cur} {l_cur} {h_pot} {l_pot}",
        markers=(expected + "\r\n", "ERR"),
        timeout=2.0,
    )
    if "ERR" in mux_response or expected not in mux_response.splitlines():
        raise RuntimeError(f"MUX-Schaltung nicht bestätigt: {mux_response.strip()}")

    if stop is not None:
        if stop.wait(mux_settle_ms / 1000):
            raise AcquisitionStopped
    elif mux_settle_ms:
        time.sleep(mux_settle_ms / 1000)

    point["request_unix_s"] = time.time()
    try:
        raw = bridge.send_admx("z", timeout=30.0)
    finally:
        point["response_unix_s"] = time.time()
    response = raw.decode("utf-8", errors="replace")
    samples = extract_measurements(response, mode="normal")
    if not samples or not all(isfinite(value) for value in samples[0]["values"]):
        point["admx_response"] = response.strip()[:500]
        raise RuntimeError("Kein gültiger Messwert in der ADMX-Antwort.")
    if require_single_sample and (len(samples) != 1 or samples[0]["index"] != 0):
        raise RuntimeError("ADMX2001 hat keine einzelne Impedanzmessung bestätigt.")
    frequency_hz = point["frequency_khz"] * 1000.0
    point["frequency"] = frequency_hz
    point["samples"] = [{"frequency": frequency_hz, "values": samples[0]["values"]}]


def measure_single_impedance(
    bridge: SerialBridge, frequency_khz: float, electrodes: ElectrodeTuple,
    *, settings: MeasurementSettings | None = None, stop: Event | None = None,
) -> complex:
    """Apply an explicit multiplexer setting and measure one complex impedance."""
    frequency_khz, = validate_frequencies([frequency_khz])
    if any(type(electrode) is not int or not 1 <= electrode <= 2 * ELECTRODES_PER_RING for electrode in electrodes):
        raise ValueError(f"Elektroden zwischen S1 und S{2 * ELECTRODES_PER_RING} wählen.")
    h_cur, l_cur, h_pot, l_pot = electrodes
    point = {
        "frequency_khz": frequency_khz,
        "mux": {"cur_hi": h_cur, "cur_lo": l_cur, "pot_hi": h_pot, "pot_lo": l_pot},
    }
    configure_impedance_measurements(bridge, settings)
    select_admx_frequency(bridge, frequency_khz)
    if stop is not None and stop.is_set():
        raise AcquisitionStopped
    _measure_impedance_point(
        bridge, point, require_single_sample=True, mux_settle_ms=settings.mux_settle_ms if settings else 0.0, stop=stop,
    )
    return complex(*point["samples"][0]["values"])


def measure_ring_frame(
    bridge: SerialBridge,
    frequency_khz: float,
    electrode_offset: int,
    point_offset: int,
    stop: Event | None = None,
    *, pattern: str = ADJACENT, mux_settle_ms: float = 0.0,
) -> RingFrame:
    """Acquire one ring at the frequency already selected on the ADMX2001."""
    measurements = []
    errors = []
    pairs = RING_PAIRS[pattern]
    index_field = "adj_index" if pattern == ADJACENT else "channel_index"
    started_at = time.time()
    started_monotonic = time.monotonic()
    for index, electrodes in enumerate(pairs, start=1):
        if stop is not None and stop.is_set():
            raise AcquisitionStopped
        h_cur, l_cur, h_pot, l_pot = (electrode + electrode_offset for electrode in electrodes)
        mux_command = f"el {h_cur} {l_cur} {h_pot} {l_pot}"
        print(f"[AUTO] {pattern} {index}/{len(pairs)} | {mux_command}")
        point = {
            "point": point_offset + index,
            "frequency_khz": frequency_khz,
            index_field: index,
            "mux": {
                "cur_hi": h_cur,
                "cur_lo": l_cur,
                "pot_hi": h_pot,
                "pot_lo": l_pot,
            },
        }
        try:
            _measure_impedance_point(bridge, point, mux_settle_ms=mux_settle_ms, stop=stop)
            measurements.append(point)
        except (TimeoutError, RuntimeError, OverflowError) as exc:
            point["error"] = str(exc)
            errors.append(point)
            print(f"[AUTO][ERR] {pattern} / {frequency_khz:g} kHz / {mux_command}: {exc}")

    return RingFrame(
        frequency_khz, started_at, time.monotonic() - started_monotonic, measurements, errors, pattern,
    )


def save_ring_run(
    logger: JsonLogger,
    pattern_name: str,
    frames: list[RingFrame],
    run_metadata: dict | None,
) -> None:
    """Store one ring in the existing multifrequency JSON format."""
    start = frames[0].start_unix_s
    end = frames[-1].start_unix_s + frames[-1].duration_s
    measurements = [point for frame in frames for point in frame.measurements]
    errors = [point for frame in frames for point in frame.errors]
    valid = len(measurements)
    if errors:
        measurements.append({"point": valid + len(errors) + 1, "errors": errors, "samples": []})

    saved_run_id = logger.write_run(
        pattern=pattern_name,
        measurement_mode="sweep",
        start_timestamp=datetime.fromtimestamp(start).isoformat(timespec="seconds"),
        end_timestamp=datetime.fromtimestamp(end).isoformat(timespec="seconds"),
        measurements=measurements,
        metadata=run_metadata,
    )

    print(
        f"\n[AUTO] {pattern_name} gespeichert: {saved_run_id} "
        f"({valid}/{valid + len(errors)} erfolgreich, {len(errors)} Fehler)"
    )


def run_auto_adjacent(
    bridge: SerialBridge,
    logger: JsonLogger,
    frequency_file: Path = CALIBRATION_FREQUENCY_FILE,
    run_metadata: dict | None = None,
    electrode_offset: int = 0,
    pattern_name: str = "autoadj",
) -> None:
    """Run the configured frequency list for one ring."""
    frequencies = load_calibration_frequencies(frequency_file)
    read_environment(bridge)
    print(f"[AUTOADJ] Frequenzdatei: {frequency_file}")
    configure_adjacent_measurements(bridge)
    frames = []
    for index, frequency in enumerate(frequencies):
        print(f"\n[AUTOADJ] {pattern_name}: {frequency:g} kHz")
        bridge.send_admx(f"frequency {format_frequency(frequency)}", timeout=30.0)
        frames.append(measure_ring_frame(bridge, frequency, electrode_offset, index * len(ADJACENT_PAIRS)))
    read_environment(bridge)
    save_ring_run(logger, pattern_name, frames, run_metadata)


def run_auto_adjacent2(
    bridge: SerialBridge,
    logger: JsonLogger,
    frequency_file: Path = CALIBRATION_FREQUENCY_FILE,
    run_metadata: dict | None = None,
) -> None:
    """Multifrequency adjacent measurement for ring 2 (S9..S16)."""
    run_auto_adjacent(
        bridge,
        logger,
        frequency_file=frequency_file,
        run_metadata=run_metadata,
        electrode_offset=8,
        pattern_name="autoadj2",
    )
