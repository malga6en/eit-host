from __future__ import annotations

import json
import time
from datetime import datetime
from pathlib import Path

from .acquisition import run_auto_adjacent, run_auto_adjacent2
from .calibration import CALIBRATION_FREQUENCY_FILE, load_calibration_frequencies
from .logging_utils import JsonLogger
from .protocol import SerialBridge

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.json"

with SETTINGS_FILE.open("r", encoding="utf-8") as f:
    SETTINGS = json.load(f)

AUTO_DURATION_SECONDS = float(SETTINGS["auto"]["duration_seconds"])
AUTO_WAIT_SECONDS = float(SETTINGS["auto"]["wait_seconds"])
DEFAULT_MIST_ON_AFTER_SECONDS = 300.0


def _set_mist(bridge: SerialBridge, enabled: bool) -> None:
    command = "mist 1" if enabled else "mist 0"
    response = bridge.send_and_wait_for(
        command,
        markers=("MIST", "ERR"),
        timeout=5.0,
    )
    if "ERR" in response:
        raise RuntimeError(f"{command}: {response.strip()}")
    print(f"[AUTO] {command} -> {response.strip()}")


def run_automatic_measurements(
    bridge: SerialBridge,
    logger: JsonLogger,
    duration_seconds: float = AUTO_DURATION_SECONDS,
    wait_seconds: float = AUTO_WAIT_SECONDS,
    mist_on_after_seconds: float = DEFAULT_MIST_ON_AFTER_SECONDS,
) -> None:
    """Repeat complete ring-1 + ring-2 multifrequency ADJ cycles and control mist."""
    if duration_seconds <= 0:
        raise ValueError("duration_seconds must be > 0")
    if wait_seconds < 0:
        raise ValueError("wait_seconds must be >= 0")
    if mist_on_after_seconds < 0:
        raise ValueError("mist_on_after_seconds must be >= 0")
    if mist_on_after_seconds >= duration_seconds:
        raise ValueError("mist_on_after_seconds must be smaller than duration_seconds")

    frequencies = load_calibration_frequencies(CALIBRATION_FREQUENCY_FILE)
    start_monotonic = time.monotonic()
    end_monotonic = start_monotonic + duration_seconds
    experiment_started_at = datetime.now().isoformat(timespec="seconds")
    cycle = 0
    mist_active = False
    mist_event_elapsed = None
    mist_event_timestamp = None

    print(
        f"[AUTO] Start: Dauer={duration_seconds:.0f} s, Pause={wait_seconds:.0f} s, "
        f"Mist-Ziel={mist_on_after_seconds:.0f} s"
    )
    print("[AUTO] Pro Zyklus: AUTOADJ Ring 1 (S1-S8) + AUTOADJ2 Ring 2 (S9-S16).")
    print("[AUTO] MIST wird erst nach Abschluss BEIDER Ringe eines Zyklus geschaltet.")
    print("[AUTO] Abbruch jederzeit mit Strg+C.")

    _set_mist(bridge, False)

    try:
        while time.monotonic() < end_monotonic:
            cycle += 1
            frame_start_elapsed = time.monotonic() - start_monotonic

            metadata = {
                "experiment": {
                    "type": "humidity",
                    "experiment_started_at": experiment_started_at,
                    "duration_seconds": duration_seconds,
                    "pause_seconds": wait_seconds,
                    "mist_on_after_seconds_requested": mist_on_after_seconds,
                    "mist_on_elapsed_seconds_actual": mist_event_elapsed,
                    "mist_on_timestamp": mist_event_timestamp,
                    "cycle": cycle,
                    "frame_start_elapsed_seconds": frame_start_elapsed,
                    "mist_active_at_frame_start": mist_active,
                    "frequencies_khz": frequencies,
                }
            }

            print(
                f"\n========== AUTOADJ Zyklus {cycle} "
                f"(t={frame_start_elapsed:.1f} s, mist={'ON' if mist_active else 'OFF'}) =========="
            )

            # Ring 1: S1..S8
            metadata_ring1 = {
                "experiment": {**metadata["experiment"], "ring": 1, "electrodes": "S1-S8"}
            }
            run_auto_adjacent(bridge, logger, run_metadata=metadata_ring1)

            # Ring 2: S9..S16. The same 8-electrode ADJ geometry is shifted by +8.
            metadata_ring2 = {
                "experiment": {**metadata["experiment"], "ring": 2, "electrodes": "S9-S16"}
            }
            run_auto_adjacent2(bridge, logger, run_metadata=metadata_ring2)

            # Switch mist only after BOTH rings of the current cycle are complete.
            elapsed_after_frame = time.monotonic() - start_monotonic
            if not mist_active and elapsed_after_frame >= mist_on_after_seconds:
                _set_mist(bridge, True)
                mist_active = True
                mist_event_elapsed = elapsed_after_frame
                mist_event_timestamp = datetime.now().isoformat(timespec="seconds")
                print(
                    f"[AUTO] MIST ON nach abgeschlossenem Frame: "
                    f"t={mist_event_elapsed:.1f} s "
                    f"(Soll={mist_on_after_seconds:.1f} s)"
                )

            remaining = end_monotonic - time.monotonic()
            if remaining <= 0:
                break

            actual_wait = min(wait_seconds, remaining)
            if actual_wait > 0:
                print(f"[AUTO] Pause {actual_wait:.1f} s ...")
                time.sleep(actual_wait)
            else:
                print("[AUTO] Naechster Zyklus sofort.")

    finally:
        try:
            _set_mist(bridge, False)
        except Exception as exc:
            print(f"[AUTO][WARN] mist off fehlgeschlagen: {exc}")

    elapsed = time.monotonic() - start_monotonic
    print(
        f"\n[AUTO] Beendet nach {elapsed / 60:.1f} min, {cycle} Zyklen. "
        f"MIST ON t={mist_event_elapsed if mist_event_elapsed is not None else 'nicht erreicht'} s."
    )
