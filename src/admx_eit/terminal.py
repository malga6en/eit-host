"""
ADMX-EIT TERMINAL – QUICK REFERENCE
===================================

Start from project root:
    pip install -e .                  # einmalig
    python -m admx_eit.terminal

Measurement:
    z                                # Einzelmessung
    adj                              # ADJ Ring 1 (S1-S8), aktuelle Frequenz
    adj2                             # ADJ Ring 2 (S9-S16), aktuelle Frequenz
    savefreq                         # Frequenzliste, aktuelle Elektroden
    autoadj                          # Frequenzliste x ADJ Ring 1
    autoadj2                         # Frequenzliste x ADJ Ring 2

EIT experiment:
    auto [duration_s pause_s [mist_on_s]]
    # Pro Frequenz erst Ring 1, dann Ring 2. Die CSV liegt unter data/eit_frames.

Example:
    auto 2100 0 300
    # 2100 s = 35 min Gesamtdauer
    #    0 s = keine Pause zwischen Zyklen
    #  300 s = MIST nach >= 5 min einschalten
    # MIST wird erst nach vollständigem ADJ + ADJ2 Zyklus eingeschaltet.

Mist:
    mist on                          # Feuchtluft EIN
    mist off                         # Feuchtluft AUS

Setup:
    elshow                           # aktuelle MUX-Konfiguration
    setgain ch0 1
    setgain ch1 0
    mdelay 1

Analysis (from project root):
    python analysis/analyze_autoadj.py data/DATEI.json --summary

Monday:
    python -m admx_eit.terminal
    auto 2100 0 300
"""

#!/usr/bin/env python3
from __future__ import annotations

import argparse
from pathlib import Path
import json

from serial.tools import list_ports

from .acquisition import run_auto_adjacent, run_auto_adjacent2, run_frequency_list_measurement, run_pattern, run_save
from .calibration import load_calibration_profile, run_automatic_calibration, save_calibration_profile
from .experiment import run_automatic_measurements
from .logging_utils import JsonLogger
from .protocol import SerialBridge, SerialConfig

PROJECT_ROOT = Path(__file__).resolve().parents[2]
SETTINGS_FILE = PROJECT_ROOT / "config" / "settings.json"

with SETTINGS_FILE.open("r", encoding="utf-8") as f:
    SETTINGS = json.load(f)

JSON_FILE = PROJECT_ROOT / SETTINGS["measurement"]["output_file"]

DEFAULT_BAUD = int(SETTINGS["serial"]["baud"])
DEFAULT_TIMEOUT = float(SETTINGS["serial"]["timeout"])

HOST_ALIASES = {
    "measure point": "z",
    "measure point --save": "save",
    "measure ring 1": "adj",
    "measure ring 2": "adj2",
    "measure ring 1 --pattern opposite": "opp",
    "scan ring 1": "autoadj",
    "scan ring 2": "autoadj2",
    "scan point": "savefreq",
    "mux show": "elshow",
    "calibrate run": "autocalib",
    "device env": "env",
    "device status": "*idn?",
    "mist on": "mist 1",
    "mist off": "mist 0",
    "mist status": "mistshow",
}
HOST_PREFIXES = {
    "experiment start": "auto",
    "calibrate load": "loadcal",
    "calibrate save": "savecal",
    "mux set": "el",
}


def host_command(line: str) -> str:
    lowered = line.lower()
    if lowered in HOST_ALIASES:
        return HOST_ALIASES[lowered]
    for action, old in HOST_PREFIXES.items():
        if lowered == action or lowered.startswith(action + " "):
            return old + line[len(action):]
    return line


def choose_port() -> str:
    ports = list(list_ports.comports())
    if not ports:
        raise RuntimeError("Keine seriellen Ports gefunden.")

    print("Gefundene Ports:")
    for i, p in enumerate(ports, start=1):
        print(f"  {i}: {p.device}  ({p.description})")

    while True:
        sel = input("Port-Nummer wählen: ").strip()
        if sel.isdigit():
            idx = int(sel)
            if 1 <= idx <= len(ports):
                return ports[idx - 1].device
        print("Ungültige Auswahl.")

def main() -> int:
    parser = argparse.ArgumentParser(description="ESP32 <-> ADMX2001 Terminal")
    parser.add_argument("--port", help="Serieller Port, z.B. COM5 oder /dev/ttyUSB0")
    parser.add_argument("--baud", type=int, default=DEFAULT_BAUD, help="Baudrate (Standard laut settings.json)")
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT, help="Serial read timeout")
    parser.add_argument("--experiment-id", help="Versuchs-ID für auto und LabControl")
    parser.add_argument("--fill-id", help="Optionale Befüllungs-ID für auto")
    parser.add_argument("--analyte", help="Optionales Prüfgas für auto")
    args = parser.parse_args()

    port = args.port or choose_port()

    config = SerialConfig(
        port=port,
        baud=args.baud,
        timeout=args.timeout,
    )

    try:
        bridge = SerialBridge(config)
    except Exception as e:
        print(f"Kann Port nicht öffnen: {e}")
        return 1

    bridge.start()
    logger = JsonLogger(JSON_FILE)

    print(f"Verbunden mit {port} @ {args.baud}")
    print(
        "Befehle: el ... | elshow | z | env | *idn? | help host | "
        "adj | adj2 | opp | save | savefreq | autoadj | autoadj2 | "
        "auto [dauer_s pause_s [mist_nach_s]] | autocalib | "
        "savecal <name> | loadcal <name> | exit"
    )

    try:
        while True:
            try:
                line = input("> ").strip()
            except EOFError:
                break
            except KeyboardInterrupt:
                break

            if not line:
                continue

            if line.lower() == "help host":
                print("Host-Befehle:")
                for action in HOST_ALIASES:
                    print(f"  {action}")
                print("  experiment start [dauer_s pause_s [mist_nach_s]]")
                print("  calibrate load <name> | calibrate save <name>")
                print("  mux set <HCUR LCUR HPOT LPOT> | device admx <befehl>")
                continue
            if line.lower().startswith("device admx "):
                try:
                    bridge.send_admx(line[len("device admx "):].strip(), timeout=15.0)
                except (TimeoutError, RuntimeError) as exc:
                    print(f"[ERR] ADMX: {exc}")
                continue

            save_normal = line.lower() == "measure point --save"
            line = host_command(line)

            if line.lower() in ("exit", "quit", "q"):
                break

            if line.lower() == "auto" or line.lower().startswith("auto "):
                parts = line.split()
                if len(parts) not in (1, 3, 4):
                    print("[AUTO][ERR] Verwendung: auto [dauer_s pause_s [mist_nach_s]]")
                    print("[AUTO] Beispiel: auto 2100 0 300")
                    continue
                try:
                    timings = {}
                    if len(parts) >= 3:
                        timings = {
                            "duration_seconds": float(parts[1]),
                            "wait_seconds": float(parts[2]),
                            "mist_on_after_seconds": float(parts[3]) if len(parts) == 4 else None,
                        }
                    run_automatic_measurements(
                        bridge, logger,
                        experiment_id=args.experiment_id,
                        fill_id=args.fill_id,
                        analyte=args.analyte,
                        **timings,
                    )
                except ValueError as exc:
                    print(f"[AUTO][ERR] {exc}")
                except KeyboardInterrupt:
                    print("\n[AUTO] Durch Benutzer abgebrochen.")
                except (OSError, RuntimeError) as exc:
                    print(f"[AUTO][ERR] {exc}")
                continue

            if line.lower() == "autocalib":
                try:
                    run_automatic_calibration(bridge)
                except KeyboardInterrupt:
                    print("\n[AUTOCALIB] Durch Benutzer abgebrochen.")
                except (TimeoutError, RuntimeError) as exc:
                    print(f"[AUTOCALIB][ERR] {exc}")
                continue

            if line.lower().startswith("savecal"):
                parts = line.split(maxsplit=1)
                if len(parts) != 2:
                    print("[SAVECAL][ERR] Verwendung: savecal <profilname>")
                    continue
                try:
                    save_calibration_profile(bridge, parts[1].strip())
                except KeyboardInterrupt:
                    print("\n[SAVECAL] Durch Benutzer abgebrochen; kein Profil gespeichert.")
                except (TimeoutError, RuntimeError) as exc:
                    print(f"[SAVECAL][ERR] {exc}")
                continue

            if line.lower().startswith("loadcal"):
                parts = line.split(maxsplit=1)
                if len(parts) != 2:
                    print("[LOADCAL][ERR] Verwendung: loadcal <profilname>")
                    continue
                try:
                    load_calibration_profile(bridge, parts[1].strip())
                except KeyboardInterrupt:
                    print("\n[LOADCAL] Durch Benutzer abgebrochen.")
                except (TimeoutError, RuntimeError) as exc:
                    print(f"[LOADCAL][ERR] {exc}")
                continue

            if line.lower() in ("adj", "adj2", "opp"):
                run_pattern(
                    bridge,
                    line.lower(),
                    logger=logger,
                    measurement_mode="normal",
                )
                continue

            if line.lower() == "save":
                if save_normal:
                    run_save(bridge, logger, measurement_mode="normal")
                else:
                    run_save(bridge, logger)
                continue

            if line.lower() == "savefreq":
                try:
                    run_frequency_list_measurement(
                        bridge,
                        logger,
                    )
                except KeyboardInterrupt:
                    print("\n[SAVEFREQ] Durch Benutzer abgebrochen.")
                except (TimeoutError, RuntimeError) as exc:
                    print(f"[SAVEFREQ][ERR] {exc}")
                continue

            if line.lower() == "autoadj":
                try:
                    run_auto_adjacent(
                        bridge,
                        logger,
                    )
                except KeyboardInterrupt:
                    print("\n[AUTOADJ] Durch Benutzer abgebrochen.")
                except (TimeoutError, RuntimeError) as exc:
                    print(f"[AUTOADJ][ERR] {exc}")
                continue

            if line.lower() == "autoadj2":
                try:
                    run_auto_adjacent2(
                        bridge,
                        logger,
                    )
                except KeyboardInterrupt:
                    print("\n[AUTOADJ2] Durch Benutzer abgebrochen.")
                except (TimeoutError, RuntimeError) as exc:
                    print(f"[AUTOADJ2][ERR] {exc}")
                continue

            lower_line = line.lower()

            # ESP32-eigene Kommandos: direkt senden, ohne auf ADMX2001> zu warten.
            if (
                lower_line.startswith("el ")
                or lower_line.startswith("set ")
                or lower_line in {
                    "elshow",
                    "show",
                    "mistshow",
                    "single",
                    "a",
                    "measure",
                    "b",
                    "c",
                    "calibrate commit",
                    "cal commit",
                }
                or lower_line.startswith("mist ")
            ):
                bridge.send(line)
                continue

            if lower_line == "env":
                try:
                    bridge.send_and_wait_for(
                        line,
                        markers=("ENV ", "ENV ERR"),
                        timeout=5.0,
                    )
                except (TimeoutError, RuntimeError) as exc:
                    print(f"[ERR] ESP32: {exc}")
                continue

            # Alles andere wird als ADMX-Befehl behandelt.
            try:
                bridge.send_admx(line, timeout=15.0)
            except (TimeoutError, RuntimeError) as exc:
                print(f"[ERR] ADMX: {exc}")

    finally:
        bridge.close()

    print("Beendet.")
    return 0

if __name__ == "__main__":
    raise SystemExit(main())
