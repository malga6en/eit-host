from __future__ import annotations

import csv
import json
import re
import time
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import asdict
from datetime import datetime
from math import inf, isfinite
from pathlib import Path
from threading import Event
from uuid import uuid4

from .acquisition import (
    AcquisitionStopped,
    MeasurementSettings,
    RingFrame,
    configure_impedance_measurements,
    measure_ring_frame,
    read_environment,
    save_ring_run,
)
from .calibration import CALIBRATION_FREQUENCY_FILE, load_calibration_frequencies, select_admx_frequency, validate_frequencies
from .eit_export import CHANNEL_MAP_IDS, EIT_FRAME_COLUMNS, write_eit_frame
from .logging_utils import JsonLogger
from .paths import PROJECT_ROOT
from .patterns import ADJACENT, ELECTRODES_PER_RING, OPPOSITE, RING_PAIRS
from .protocol import SerialBridge

SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.json"

with SETTINGS_FILE.open("r", encoding="utf-8") as f:
    AUTO_SETTINGS = json.load(f)["auto"]

AUTO_DURATION_SECONDS = float(AUTO_SETTINGS["duration_seconds"])
AUTO_WAIT_SECONDS = float(AUTO_SETTINGS["wait_seconds"])
DEFAULT_MIST_ON_AFTER_SECONDS = AUTO_SETTINGS.get("mist_on_after_seconds", 300.0)
AUTO_FREQUENCY_FILE = PROJECT_ROOT / AUTO_SETTINGS.get("frequency_file", CALIBRATION_FREQUENCY_FILE)
AUTO_FRAME_OUTPUT_DIRECTORY = PROJECT_ROOT / AUTO_SETTINGS.get("frame_output_directory", "data/eit_frames")
ENVIRONMENT_COLUMNS = (
    "experiment_id", "fill_id", "cycle_id", "phase", "env_time_unix_s", "env_time_local",
    "temperature_c", "humidity_rh", "status",
)


def _set_mist(bridge: SerialBridge, enabled: bool) -> None:
    command = "mist 1" if enabled else "mist 0"
    response = bridge.send_and_wait_for(command, markers=("MIST", "ERR"), timeout=5.0)
    if "ERR" in response:
        raise RuntimeError(f"{command}: {response.strip()}")
    print(f"[AUTO] {command} -> {response.strip()}")


def _record_cycle(
    bridge: SerialBridge,
    logger: JsonLogger,
    writer: csv.DictWriter,
    experiment: dict,
    metadata: dict,
    frequencies: list[float],
    stop: Event,
    on_frame: Callable[[dict], None] | None,
    mux_settle_ms: float,
    on_environment: Callable[[dict], None] | None,
    patterns: tuple[str, ...],
) -> None:
    cycle = metadata["cycle"]
    frames_by_ring_pattern: dict[tuple[int, str], list[RingFrame]] = {
        (ring, pattern): [] for ring in (1, 2) for pattern in patterns
    }
    frame_id = (cycle - 1) * len(frames_by_ring_pattern) * len(frequencies)

    def capture_environment(phase: str) -> None:
        values = read_environment(bridge, stop=stop)
        if on_environment is None or stop.is_set():
            return
        captured_at = time.time()
        temperature, humidity = values if values is not None else (None, None)
        on_environment({
            "experiment_id": experiment["experiment_id"],
            "fill_id": experiment["fill_id"],
            "cycle_id": cycle,
            "phase": phase,
            "env_time_unix_s": f"{captured_at:.6f}",
            "env_time_local": datetime.fromtimestamp(captured_at).astimezone().isoformat(timespec="milliseconds"),
            "temperature_c": temperature,
            "humidity_rh": humidity,
            "status": "ok" if values is not None else "unavailable",
        })

    capture_environment("start")
    try:
        for index, frequency in enumerate(frequencies):
            if stop.is_set():
                raise AcquisitionStopped
            select_admx_frequency(bridge, frequency)
            for (ring, pattern), frames in frames_by_ring_pattern.items():
                print(f"[AUTO] Zyklus {cycle} | {frequency:g} kHz | Ring {ring} | {pattern}")
                frame = measure_ring_frame(
                    bridge, frequency, (ring - 1) * ELECTRODES_PER_RING, index * len(RING_PAIRS[pattern]), stop,
                    pattern=pattern, mux_settle_ms=mux_settle_ms,
                )
                frames.append(frame)
                frame_id += 1
                row = write_eit_frame(writer, frame, experiment, ring, cycle, frame_id)
                if on_frame is not None:
                    on_frame(row)
        if not stop.is_set():
            capture_environment("end")
    finally:
        for (ring, pattern), frames in frames_by_ring_pattern.items():
            if not frames:
                continue
            frame_times = [
                {
                    "frequency_khz": frame.frequency_khz,
                    "frame_start_unix_s": frame.start_unix_s,
                    "frame_duration_s": frame.duration_s,
                    "frame_start_elapsed_seconds": frame.start_unix_s - metadata["experiment_start_unix_s"],
                }
                for frame in frames
            ]
            ring_metadata = {
                **metadata,
                "ring": ring,
                "electrodes": "S1-S8" if ring == 1 else "S9-S16",
                "pattern_id": pattern,
                "channel_map_id": CHANNEL_MAP_IDS[pattern],
                "frame_start_elapsed_seconds": frame_times[0]["frame_start_elapsed_seconds"],
                "frames": frame_times,
            }
            run_name = ("autoadj" if pattern == ADJACENT else "autoopp") + ("2" if ring == 2 else "")
            save_ring_run(logger, run_name, frames, {"experiment": ring_metadata})


def _record_experiment(
    bridge: SerialBridge,
    logger: JsonLogger,
    writer: csv.DictWriter,
    experiment: dict,
    frequencies: list[float],
    duration_seconds: float | None,
    wait_seconds: float,
    mist_on_after_seconds: float | None,
    stop: Event,
    on_frame: Callable[[dict], None] | None,
    settings: MeasurementSettings | None,
    *,
    cycle_count: int | None,
    environment_filename: str | None,
    on_environment: Callable[[dict], None] | None,
    gain_settings: dict | None,
    patterns: tuple[str, ...],
) -> None:
    experiment_start_unix_s = time.time()
    start_monotonic = time.monotonic()
    end_monotonic = start_monotonic + duration_seconds if duration_seconds is not None else inf
    experiment_started_at = datetime.fromtimestamp(experiment_start_unix_s).isoformat(timespec="seconds")
    cycle = 0
    mist_active = False if mist_on_after_seconds is not None else None
    mist_event_elapsed = None
    mist_event_timestamp = None
    measurement_metadata = {"measurement_settings": asdict(settings)} if settings is not None else {}
    if cycle_count is not None:
        measurement_metadata["cycle_count_requested"] = cycle_count
        limit = f"Zyklen={cycle_count}"
    elif duration_seconds is not None:
        limit = f"Dauer={duration_seconds:g} s"
    else:
        measurement_metadata["until_stopped"] = True
        limit = "Bis Stopp"
    if environment_filename is not None:
        measurement_metadata["environment_csv"] = environment_filename
    if gain_settings is not None:
        measurement_metadata["gain_settings"] = gain_settings
    mux_settle_ms = settings.mux_settle_ms if settings is not None else 0.0

    print(f"[AUTO] {limit}, Pause={wait_seconds:g} s.")
    print(f"[AUTO] Pro Frequenz: Ring 1 (S1-S8), dann Ring 2 (S9-S16), je Ring {' → '.join(patterns)}.")
    print("[AUTO] Abbruch jederzeit mit Strg+C.")

    try:
        if mist_on_after_seconds is not None:
            _set_mist(bridge, False)
        while not stop.is_set() and time.monotonic() < end_monotonic:
            cycle += 1
            metadata = {
                **experiment,
                **measurement_metadata,
                "type": "humidity" if mist_on_after_seconds is not None else "eit",
                "experiment_started_at": experiment_started_at,
                "experiment_start_unix_s": experiment_start_unix_s,
                "duration_seconds": duration_seconds,
                "pause_seconds": wait_seconds,
                "mist_on_after_seconds_requested": mist_on_after_seconds,
                "mist_on_elapsed_seconds_actual": mist_event_elapsed,
                "mist_on_timestamp": mist_event_timestamp,
                "cycle": cycle,
                "mist_active_at_frame_start": mist_active,
                "frequencies_khz": frequencies,
            }
            _record_cycle(
                bridge, logger, writer, experiment, metadata, frequencies, stop, on_frame, mux_settle_ms, on_environment,
                patterns,
            )
            if stop.is_set() or cycle == cycle_count:
                break

            elapsed = time.monotonic() - start_monotonic
            if mist_active is False and mist_on_after_seconds is not None and elapsed >= mist_on_after_seconds:
                _set_mist(bridge, True)
                mist_active = True
                mist_event_elapsed = time.monotonic() - start_monotonic
                mist_event_timestamp = datetime.now().isoformat(timespec="seconds")
                print(f"[AUTO] MIST ON nach abgeschlossenem Zyklus: t={mist_event_elapsed:.1f} s")

            remaining = end_monotonic - time.monotonic()
            if remaining <= 0:
                break
            if wait_seconds > 0:
                stop.wait(min(wait_seconds, remaining))

    except AcquisitionStopped:
        print("[AUTO] Durch Benutzer gestoppt.")
    finally:
        if mist_on_after_seconds is not None:
            try:
                _set_mist(bridge, False)
            except Exception as exc:
                print(f"[AUTO][WARN] mist off fehlgeschlagen: {exc}")

    elapsed = time.monotonic() - start_monotonic
    print(f"\n[AUTO] Beendet nach {elapsed / 60.0:.1f} min, {cycle} Zyklen.")


def run_automatic_measurements(
    bridge: SerialBridge,
    logger: JsonLogger,
    duration_seconds: float | None = None,
    wait_seconds: float = AUTO_WAIT_SECONDS,
    mist_on_after_seconds: float | None = DEFAULT_MIST_ON_AFTER_SECONDS,
    *,
    experiment_id: str | None = None,
    fill_id: str | None = None,
    analyte: str | None = None,
    frequency_file: Path = AUTO_FREQUENCY_FILE,
    frame_output_directory: Path = AUTO_FRAME_OUTPUT_DIRECTORY,
    frequencies_khz: list[float] | None = None,
    stop: Event | None = None,
    on_frame: Callable[[dict], None] | None = None,
    settings: MeasurementSettings | None = None,
    cycle_count: int | None = None,
    record_environment: bool = False,
    on_environment: Callable[[dict], None] | None = None,
    gain_settings: dict | None = None,
    include_opposite: bool = False,
    until_stopped: bool = False,
) -> Path:
    """Record both rings at each frequency until the selected limit or a stop request."""
    if until_stopped:
        if cycle_count is not None or duration_seconds is not None:
            raise ValueError("Für »Bis Stopp« darf keine Dauer oder Zykluszahl angegeben sein.")
    elif cycle_count is None and duration_seconds is None:
        duration_seconds = AUTO_DURATION_SECONDS
    if cycle_count is not None and (type(cycle_count) is not int or cycle_count < 1):
        raise ValueError("Anzahl der Zyklen muss eine ganze Zahl ab 1 sein.")
    if cycle_count is not None and duration_seconds is not None:
        raise ValueError("Bitte entweder eine Dauer oder eine Anzahl von Zyklen angeben.")
    if duration_seconds is not None and (not isfinite(duration_seconds) or duration_seconds <= 0):
        raise ValueError("Dauer muss endlich und größer als 0 sein.")
    if not isfinite(wait_seconds) or wait_seconds < 0:
        raise ValueError("Pause muss endlich und mindestens 0 sein.")
    if mist_on_after_seconds is not None and not 0 <= mist_on_after_seconds < (duration_seconds or inf):
        raise ValueError("Für MIST gilt: 0 <= mist_nach_s < Dauer.")
    if experiment_id is None:
        experiment_id = f"{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:8]}"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", experiment_id):
        raise ValueError("Versuchs-ID darf Buchstaben, Ziffern, Bindestriche und Unterstriche enthalten.")

    frequencies = (
        load_calibration_frequencies(frequency_file)
        if frequencies_khz is None else validate_frequencies(frequencies_khz)
    )
    if len(set(frequencies)) != len(frequencies):
        raise ValueError("Die EIT-Frequenzliste enthält doppelte Werte.")
    experiment = {
        "experiment_id": experiment_id,
        "fill_id": fill_id,
        "analyte": analyte,
    }

    frame_output_directory.mkdir(parents=True, exist_ok=True)
    output_path = frame_output_directory / f"eit_{experiment_id}.csv"
    environment_path = frame_output_directory / f"env_{experiment_id}.csv" if record_environment else None
    paths = [output_path, environment_path] if environment_path is not None else [output_path]
    for path in paths:
        if path.exists():
            raise RuntimeError(f"CSV für diesen Versuch existiert bereits: {path}. Neue Versuchs-ID verwenden.")
    with ExitStack() as stack:
        experiment_logger = stack.enter_context(logger.batch())
        settings = configure_impedance_measurements(bridge, settings)
        streams = {}
        try:
            for path in paths:
                streams[path] = stack.enter_context(path.open("x", encoding="utf-8-sig", newline="", buffering=1))
        except OSError as exc:
            stack.close()
            for created in streams:
                created.unlink(missing_ok=True)
            if isinstance(exc, FileExistsError):
                raise RuntimeError(f"CSV für diesen Versuch existiert bereits: {path}. Neue Versuchs-ID verwenden.") from exc
            raise

        writer = csv.DictWriter(streams[output_path], fieldnames=EIT_FRAME_COLUMNS.keys())
        writer.writeheader()
        environment_callback = on_environment
        if environment_path is not None:
            environment_writer = csv.DictWriter(streams[environment_path], fieldnames=ENVIRONMENT_COLUMNS)
            environment_writer.writeheader()
            print(f"[AUTO] Umgebungs-CSV: {environment_path}")

            def save_environment(row: dict) -> None:
                environment_writer.writerow(row)
                if on_environment is not None:
                    on_environment(row)

            environment_callback = save_environment

        print(f"[AUTO] Versuchs-ID: {experiment_id}")
        print(f"[AUTO] Frequenzen [kHz]: {frequencies}")
        print(f"[AUTO] EIT-CSV: {output_path}")
        _record_experiment(
            bridge, experiment_logger, writer, experiment, frequencies,
            duration_seconds, wait_seconds, mist_on_after_seconds, stop or Event(), on_frame, settings,
            cycle_count=cycle_count, environment_filename=environment_path.name if environment_path else None,
            on_environment=environment_callback, gain_settings=gain_settings,
            patterns=(ADJACENT, OPPOSITE) if include_opposite else (ADJACENT,),
        )
    return output_path
