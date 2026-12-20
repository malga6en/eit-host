from __future__ import annotations

import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from math import isclose, isfinite
from pathlib import Path

from .protocol import SerialBridge

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.json"

with SETTINGS_FILE.open("r", encoding="utf-8") as f:
    SETTINGS = json.load(f)

CALIBRATION_FREQUENCY_FILE = (
    PROJECT_ROOT / SETTINGS["calibration"]["frequency_file"]
)

CALIBRATION_PROFILE_DIR = (
    PROJECT_ROOT / SETTINGS["calibration"]["profile_directory"]
)


AC_CALIBRATION_COEFFICIENTS = (
    "Ro", "Xo", "Go", "Bo", "Rs", "Xs", "Gs", "Bs", "Rg", "Xg", "Gg", "Bg",
)
DC_CALIBRATION_COEFFICIENTS = ("Rdg", "Rdo")
CALIBRATION_COEFFICIENTS = AC_CALIBRATION_COEFFICIENTS + DC_CALIBRATION_COEFFICIENTS
CALIBRATION_COEFFICIENT_RE = re.compile(
    r"^\s*(Ro|Xo|Go|Bo|Rs|Xs|Gs|Bs|Rg|Xg|Gg|Bg|Rdg|Rdo)\s*=\s*"
    r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)\s*$"
)
VOLT_GAIN_RE = re.compile(r"^\s*voltGain\s*=\s*([0-3])\s*$", re.IGNORECASE | re.MULTILINE)
CURR_GAIN_RE = re.compile(r"^\s*currGain\s*=\s*([0-3])\s*$", re.IGNORECASE | re.MULTILINE)
AUTORANGE_RE = re.compile(r"^\s*Autorange\s+(enabled|disabled)\s*$", re.IGNORECASE | re.MULTILINE)
AUTORANGE_GAINS = frozenset((v, i) for v in range(4) for i in range(4) if v == 0 or i == 0)
FREQUENCY_REPLY = re.compile(rb"^\s*frequency\s*=\s*([0-9.e+-]+)\s*kHz\b", re.IGNORECASE | re.MULTILINE)


@dataclass(frozen=True)
class CalibrationProfile:
    path: Path
    name: str
    frequencies: dict[float, dict[tuple[int, int], dict[str, float]]]


@dataclass(frozen=True)
class GainState:
    gains: tuple[int, int]
    autorange: bool | None


def common_profile_gains(profile: CalibrationProfile, frequencies: list[float]) -> set[tuple[int, int]]:
    return set.intersection(*(set(profile.frequencies.get(f, {})) for f in frequencies)) if frequencies else set()


def load_calibration_frequencies(path: Path) -> list[float]:
    """Load and validate the frequencies used by the autocalib command."""
    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Frequenzdatei nicht gefunden: {path}") from exc
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError(f"Frequenzdatei kann nicht gelesen werden: {path}") from exc

    return validate_frequencies(data.get("frequencies") if isinstance(data, dict) else None)


def validate_frequencies(frequencies: object) -> list[float]:
    if not isinstance(frequencies, list) or not frequencies:
        raise RuntimeError(
            "Die Frequenzdatei muss eine nicht leere Liste unter "
            "'frequencies' enthalten."
        )

    validated: list[float] = []
    for index, frequency in enumerate(frequencies, start=1):
        if isinstance(frequency, bool) or not isinstance(frequency, (int, float)):
            raise RuntimeError(f"Frequenz {index} ist keine Zahl: {frequency!r}")
        try:
            frequency_khz = float(frequency)
        except OverflowError as exc:
            raise RuntimeError(f"Frequenz {index} liegt außerhalb des Zahlenbereichs.") from exc
        if not isfinite(frequency_khz) or frequency_khz <= 0:
            raise RuntimeError(f"Frequenz {index} muss endlich und größer als 0 sein: {frequency}")
        validated.append(frequency_khz)

    return validated

def format_frequency(frequency: float) -> str:
    """Avoid sending integer frequencies with an unnecessary decimal point."""
    return str(int(frequency)) if frequency.is_integer() else format(frequency, "g")


def select_admx_frequency(bridge: SerialBridge, frequency: float) -> None:
    requested = format_frequency(frequency)
    reply = bridge.send_admx(f"frequency {requested}", timeout=30.0)
    match = FREQUENCY_REPLY.search(reply)
    if not match or not isclose(float(match[1]), frequency, rel_tol=0, abs_tol=0.00005):
        raise RuntimeError(f"ADMX2001 hat {requested} kHz nicht bestätigt.")


def calibration_profile_path(profile_name: str) -> Path:
    if not re.fullmatch(r"[A-Za-z0-9_-]+", profile_name):
        raise RuntimeError(
            "Profilname darf nur Buchstaben, Zahlen, '-' und '_' enthalten."
        )
    return CALIBRATION_PROFILE_DIR / f"{profile_name}.json"

def extract_calibration_coefficients(text: str) -> dict[str, float]:
    coefficients: dict[str, float] = {}

    for raw_line in text.splitlines():
        match = CALIBRATION_COEFFICIENT_RE.match(raw_line)
        if match:
            coefficients[match.group(1)] = float(match.group(2))

    # The 12 AC coefficients are required. Rdg/Rdo are DC coefficients and
    # are absent from rdcal output on firmware/configurations without DC cal.
    missing = [name for name in AC_CALIBRATION_COEFFICIENTS if name not in coefficients]
    if missing:
        raise RuntimeError(
            "Unvollständige rdcal-Antwort; fehlende Koeffizienten: "
            + ", ".join(missing)
        )

    return {
        name: coefficients[name]
        for name in CALIBRATION_COEFFICIENTS
        if name in coefficients
    }

def read_gain_state(bridge: SerialBridge) -> GainState:
    raw = bridge.send_admx("setgain", timeout=30.0)
    text = raw.decode("utf-8", errors="replace")
    voltage_match = VOLT_GAIN_RE.search(text)
    current_match = CURR_GAIN_RE.search(text)
    if voltage_match is None or current_match is None:
        raise RuntimeError("voltGain/currGain konnten nicht ausgelesen werden.")
    autorange_match = AUTORANGE_RE.search(text)
    autorange = autorange_match[1].lower() == "enabled" if autorange_match else None
    return GainState((int(voltage_match[1]), int(current_match[1])), autorange)


def read_active_gains(bridge: SerialBridge) -> tuple[int, int]:
    return read_gain_state(bridge).gains


def set_fixed_gains(bridge: SerialBridge, gains: tuple[int, int]) -> GainState:
    for channel, gain in enumerate(gains):
        bridge.send_admx(f"setgain ch{channel} {gain}", timeout=5)
    state = read_gain_state(bridge)
    if state.gains != gains or state.autorange is True:
        raise RuntimeError(f"ADMX2001 hat den festen Gain {gains[0]}/{gains[1]} nicht bestätigt.")
    # Setting an explicit channel gain switches the firmware to manual range.
    return GainState(state.gains, False)


def enable_autorange(bridge: SerialBridge) -> GainState:
    bridge.send_admx("setgain auto", timeout=5)
    state = read_gain_state(bridge)
    if state.autorange is not True:
        raise RuntimeError("ADMX2001 hat Autorange nicht bestätigt.")
    return state

def save_calibration_profile(
    bridge: SerialBridge,
    profile_name: str,
    frequency_file: Path = CALIBRATION_FREQUENCY_FILE,
) -> None:
    frequencies = load_calibration_frequencies(frequency_file)
    profile_path = calibration_profile_path(profile_name)
    frequency_sets = []
    voltage_gain, current_gain = read_active_gains(bridge)

    print(
        f"[SAVECAL] Sichere Profil {profile_name!r}: "
        f"{len(frequencies)} Frequenzen, "
        f"Gain {voltage_gain}/{current_gain}."
    )

    for frequency_index, frequency in enumerate(frequencies, start=1):
        frequency_text = format_frequency(frequency)
        print(
            f"\n[SAVECAL] Frequenz {frequency_index}/{len(frequencies)}: "
            f"{frequency_text} kHz"
        )

        bridge.send_admx(f"frequency {frequency_text}", timeout=30.0)
        bridge.send_admx("calibrate reload", timeout=30.0)

        gain_key = f"{voltage_gain}_{current_gain}"
        print(f"[SAVECAL] rdcal {voltage_gain} {current_gain}")
        raw = bridge.send_admx(
            f"rdcal {voltage_gain} {current_gain}",
            timeout=30.0,
        )
        gains = {
            gain_key: extract_calibration_coefficients(
                raw.decode("utf-8", errors="replace")
            )
        }

        frequency_sets.append(
            {
                "frequency_khz": frequency,
                "gains": gains,
            }
        )

    profile = {
        "format_version": 1,
        "profile_name": profile_name,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "frequencies": frequency_sets,
    }

    profile_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = profile_path.with_suffix(profile_path.suffix + ".tmp")
    with tmp_path.open("w", encoding="utf-8") as file:
        json.dump(profile, file, indent=2, ensure_ascii=False)
        file.write("\n")
    tmp_path.replace(profile_path)

    print(f"\n[SAVECAL] Profil gespeichert: {profile_path}")

def read_calibration_file(profile_path: Path) -> CalibrationProfile:
    """Validate a saved file before sending any device commands."""
    try:
        with profile_path.open("r", encoding="utf-8") as file:
            profile = json.load(file)
    except FileNotFoundError as exc:
        raise RuntimeError(f"Kalibrierprofil nicht gefunden: {profile_path}") from exc
    except (json.JSONDecodeError, OSError) as exc:
        raise RuntimeError(f"Kalibrierprofil kann nicht gelesen werden: {profile_path}") from exc

    frequency_sets = profile.get("frequencies") if isinstance(profile, dict) else None
    if not isinstance(frequency_sets, list) or not frequency_sets:
        raise RuntimeError("Kalibrierprofil enthält keine Frequenzsätze.")

    normalized = {}
    for frequency_index, frequency_set in enumerate(frequency_sets, start=1):
        if not isinstance(frequency_set, dict):
            raise RuntimeError(f"Ungültiger Frequenzsatz {frequency_index}.")

        try:
            if isinstance(frequency_set["frequency_khz"], bool):
                raise ValueError
            frequency = float(frequency_set["frequency_khz"])
        except (KeyError, OverflowError, TypeError, ValueError) as exc:
            raise RuntimeError(f"Ungültige Frequenz in Satz {frequency_index}.") from exc
        if not isfinite(frequency) or frequency <= 0 or frequency in normalized:
            raise RuntimeError(f"Ungültige oder doppelte Frequenz in Satz {frequency_index}.")

        gains = frequency_set.get("gains")
        if not isinstance(gains, dict) or not gains:
            raise RuntimeError(f"Gain-Daten fehlen bei {frequency} kHz.")

        frequency_text = format_frequency(frequency)
        normalized_gains = {}
        for gain_key, coefficients in gains.items():
            gain_match = re.fullmatch(r"([0-3])_([0-3])", gain_key)
            if gain_match is None or not isinstance(coefficients, dict):
                raise RuntimeError(
                    f"Ungültige Gain-Daten bei {frequency_text} kHz: {gain_key!r}."
                )
            gain = (int(gain_match.group(1)), int(gain_match.group(2)))
            missing_ac = [
                name
                for name in AC_CALIBRATION_COEFFICIENTS
                if name not in coefficients
            ]
            if missing_ac:
                raise RuntimeError(
                    f"AC-Koeffizienten fehlen bei {frequency_text} kHz, "
                    f"Gain {gain_key}: {', '.join(missing_ac)}"
                )

            values = {}
            for coefficient_name in CALIBRATION_COEFFICIENTS:
                if coefficient_name not in coefficients:
                    continue
                try:
                    if isinstance(coefficients[coefficient_name], bool):
                        raise ValueError
                    coefficient_value = float(coefficients[coefficient_name])
                    if not isfinite(coefficient_value):
                        raise ValueError
                except (OverflowError, TypeError, ValueError) as exc:
                    raise RuntimeError(
                        f"Ungültiger Koeffizient {coefficient_name} bei "
                        f"{frequency_text} kHz, Gain {gain_key}."
                    ) from exc
                values[coefficient_name] = coefficient_value
            normalized_gains[gain] = values
        normalized[frequency] = normalized_gains
    return CalibrationProfile(profile_path, str(profile.get("profile_name") or profile_path.stem), normalized)


def apply_calibration_profile(
    bridge: SerialBridge,
    profile: CalibrationProfile,
    on_progress: Callable[[int, int, float], None] | None = None,
) -> None:
    total = len(profile.frequencies)
    for index, (frequency, gains) in enumerate(profile.frequencies.items(), start=1):
        if on_progress is not None:
            on_progress(index, total, frequency)
        print(f"[LOADCAL] {index}/{total} | {frequency:g} kHz")
        select_admx_frequency(bridge, frequency)
        for (voltage_gain, current_gain), coefficients in gains.items():
            for name, value in coefficients.items():
                bridge.send_admx(
                    f"storecal {voltage_gain} {current_gain} {name} {value:.17g}", timeout=30.0,
                )
            reply = bridge.send_admx(f"rdcal {voltage_gain} {current_gain}", timeout=30.0)
            actual = extract_calibration_coefficients(reply.decode("utf-8", errors="replace"))
            if any(name not in actual or not isclose(actual[name], value, rel_tol=1e-7, abs_tol=1e-16)
                   for name, value in coefficients.items()):
                raise RuntimeError(f"Rückleseprüfung der Kalibrierung bei {frequency:g} kHz fehlgeschlagen.")
        reply = bridge.send_admx("calibrate commit", timeout=60.0)
        if not re.search(rb"commit\s*:\s*success\b", reply, re.IGNORECASE):
            raise RuntimeError(f"ADMX2001 hat das Speichern bei {frequency:g} kHz nicht bestätigt.")


def load_calibration_profile(bridge: SerialBridge, profile_name: str) -> None:
    profile = read_calibration_file(calibration_profile_path(profile_name))
    print("[LOADCAL] Vorhandene Kalibrierwerte für die Profilfrequenzen werden überschrieben.")
    apply_calibration_profile(bridge, profile)
    print(f"\n[LOADCAL] Profil {profile_name!r} vollständig geladen.")

def run_automatic_calibration(
    bridge: SerialBridge,
    frequency_file: Path = CALIBRATION_FREQUENCY_FILE,
    wait_seconds: float = 4.0,
) -> None:
    frequencies = load_calibration_frequencies(frequency_file)

    print(
        f"[AUTOCALIB] Starte Kalibrierung für {len(frequencies)} "
        f"Frequenz(en) aus {frequency_file}."
    )
    print("[AUTOCALIB] Abbruch jederzeit mit Strg+C.")

    bridge.send_admx("average 200", timeout=30.0)

    for index, frequency in enumerate(frequencies, start=1):
        frequency_text = format_frequency(frequency)
        print(
            f"\n[AUTOCALIB] Frequenz {index}/{len(frequencies)}: "
            f"{frequency_text} kHz"
        )

        commands = (
            (f"frequency {frequency_text}", 0.0),
            ("calibrate open", wait_seconds),
            ("calibrate short", wait_seconds),
            ("calibrate rt 47", 0.0),
            # The ESP32 enters the password automatically; the completed
            # commit returns the regular ADMX prompt afterwards.
            ("calibrate commit", wait_seconds),
        )

        for command, delay_after in commands:
            print(f"[AUTOCALIB] {command}")
            bridge.send_admx(command, timeout=30.0)

            if delay_after > 0:
                print(f"[AUTOCALIB] Warte {delay_after:g} Sekunden ...")
                time.sleep(delay_after)

        print(f"[AUTOCALIB] {frequency_text} kHz abgeschlossen.")

    print(f"\n[AUTOCALIB] Alle {len(frequencies)} Frequenzen abgeschlossen.")
