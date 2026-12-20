from __future__ import annotations

import csv

from .acquisition import ADJACENT_PAIRS, ELECTRODES_PER_RING, IMPEDANCE_DISPLAY_MODE, AdjacentFrame


DISPLAY_MODE = IMPEDANCE_DISPLAY_MODE
CHANNEL_MAP_ID = "adjacent8x2_host_v1"
EIT_FRAME_COLUMNS = {
    "experiment_id": "Versuchs-ID, auch für den zugehörigen LabControl-Export.",
    "fill_id": "Optionale Kennung der Befüllung.",
    "analyte": "Optionales Prüfgas oder Analyt des Versuchs.",
    "ring_id": "Ring 1 (S1–S8) oder Ring 2 (S9–S16).",
    "cycle_id": "Zyklus über alle Frequenzen und beide Ringe.",
    "eit_frame_id": "Laufende Nummer je Versuch in Aufnahme-Reihenfolge.",
    "pattern_id": "Anregungsmuster des Frames. auto verwendet Adjacent.",
    "channel_map_id": "Kennung der Reihenfolge der 40 Adjacent-Kanäle.",
    "n_electrodes": "Anzahl Elektroden im Ring.",
    "n_expected_channels": "Anzahl laut Messmuster erwarteter Kanäle.",
    "n_valid_channels": "Anzahl der Kanäle mit einem gültigen Messwertpaar.",
    "excitation_freq_hz": "Elektrische Anregungsfrequenz in Hz.",
    "frame_start_unix_s": "Beginn der Kanalaufnahme in Unix-Sekunden auf der Host-Uhr.",
    "frame_duration_s": "Dauer der Kanalaufnahme in Sekunden, gemessen mit der monotonen Uhr.",
    "admx_display_mode": "ADMX-Anzeigeart 6 für Real- und Imaginärteil in Ohm.",
    "fet_sensor_1_value": "Reserviert für FET-Sensor 1. Bis zur Anbindung leer lassen.",
    "fet_sensor_2_value": "Reserviert für FET-Sensor 2. Bis zur Anbindung leer lassen.",
}
IMPEDANCE_COLUMNS = {}
for index in range(1, len(ADJACENT_PAIRS) + 1):
    IMPEDANCE_COLUMNS[f"z_re_{index:02}_ohm"] = f"Realteil von Kanal {index:02} in Ω."
    IMPEDANCE_COLUMNS[f"z_im_{index:02}_ohm"] = f"Imaginärteil von Kanal {index:02} in Ω."
EIT_FRAME_COLUMNS.update(IMPEDANCE_COLUMNS)


def write_eit_frame(
    writer: csv.DictWriter,
    frame: AdjacentFrame,
    experiment: dict,
    ring: int,
    cycle: int,
    frame_id: int,
) -> dict:
    row = {
        **experiment,
        "ring_id": ring,
        "cycle_id": cycle,
        "eit_frame_id": frame_id,
        "pattern_id": "Adjacent",
        "channel_map_id": CHANNEL_MAP_ID,
        "n_electrodes": ELECTRODES_PER_RING,
        "n_expected_channels": len(ADJACENT_PAIRS),
        "n_valid_channels": len(frame.measurements),
        "excitation_freq_hz": frame.frequency_khz * 1000,
        "frame_start_unix_s": f"{frame.start_unix_s:.6f}",
        "frame_duration_s": f"{frame.duration_s:.6f}",
        "admx_display_mode": DISPLAY_MODE,
        **dict.fromkeys(IMPEDANCE_COLUMNS, ""),
    }
    for measurement in frame.measurements:
        index = measurement["adj_index"]
        row[f"z_re_{index:02}_ohm"], row[f"z_im_{index:02}_ohm"] = measurement["samples"][0]["values"]
    writer.writerow(row)
    return row
