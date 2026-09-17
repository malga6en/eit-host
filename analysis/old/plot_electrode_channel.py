from pathlib import Path
import json
import math
from collections import defaultdict
from statistics import mean

import matplotlib.pyplot as plt


# ============================================================
# EINSTELLUNGEN
# ============================================================

INPUT_FILE = Path(r"data\ethylacetat_test_260914.json")

# Gewünschter Messpfad
CUR_HI = 1
CUR_LO = 2
POT_HI = 3
POT_LO = 4

# Erste N Zyklen jedes Experiments als Baseline
BASELINE_CYCLES = 3

# Was soll geplottet werden?
# "relative" -> |Z-Z0| / |Z0| * 100
# "magnitude" -> |Z|
# "real"      -> Re(Z)
# "imag"      -> Im(Z)
PLOT_MODE = "relative"


# ============================================================
# DATEN LADEN
# ============================================================

with INPUT_FILE.open("r", encoding="utf-8") as f:
    data = json.load(f)


rows = []

for run in data.get("runs", []):

    pattern = run.get("pattern")

    if pattern not in ("autoadj", "autoadj2"):
        continue

    meta = run.get("metadata", {}).get("experiment", {})

    experiment_id = meta.get(
        "experiment_started_at",
        "unknown"
    )

    cycle = meta.get("cycle")

    elapsed_s = meta.get(
        "frame_start_elapsed_seconds"
    )

    if cycle is None or elapsed_s is None:
        continue

    for measurement in run.get("measurements", []):

        mux = measurement.get("mux", {})

        # Nur gewünschten Elektrodenpfad auswählen
        if not (
            mux.get("cur_hi") == CUR_HI
            and mux.get("cur_lo") == CUR_LO
            and mux.get("pot_hi") == POT_HI
            and mux.get("pot_lo") == POT_LO
        ):
            continue

        samples = measurement.get("samples") or []

        if not samples:
            continue

        values = samples[0].get("values") or []

        if len(values) < 2:
            continue

        re_z = float(values[0])
        im_z = float(values[1])

        freq_khz = measurement.get("frequency_khz")

        if freq_khz is None:
            freq_hz = measurement.get("frequency")
            freq_khz = float(freq_hz) / 1000.0

        rows.append({
            "experiment": experiment_id,
            "cycle": int(cycle),
            "time_min": float(elapsed_s) / 60.0,
            "frequency_khz": float(freq_khz),
            "re": re_z,
            "im": im_z,
            "magnitude": math.hypot(re_z, im_z),
        })


if not rows:
    raise RuntimeError(
        "Keine Messwerte für die gewählte "
        "Elektrodenkombination gefunden."
    )


# ============================================================
# EXPERIMENTE TRENNEN
# ============================================================

experiments = sorted(
    set(r["experiment"] for r in rows)
)


for exp_number, experiment in enumerate(
    experiments,
    start=1
):

    exp_rows = [
        r for r in rows
        if r["experiment"] == experiment
    ]

    frequencies = sorted(
        set(r["frequency_khz"] for r in exp_rows)
    )

    cycles = sorted(
        set(r["cycle"] for r in exp_rows)
    )

    baseline_cycles = cycles[:BASELINE_CYCLES]

    # --------------------------------------------------------
    # Baseline pro Frequenz
    # --------------------------------------------------------

    baseline = {}

    for freq in frequencies:

        values = [
            complex(r["re"], r["im"])
            for r in exp_rows
            if r["frequency_khz"] == freq
            and r["cycle"] in baseline_cycles
        ]

        if values:
            baseline[freq] = sum(values) / len(values)


    # --------------------------------------------------------
    # PLOT
    # --------------------------------------------------------

    plt.figure(figsize=(11, 7))

    for freq in frequencies:

        freq_rows = sorted(
            [
                r for r in exp_rows
                if r["frequency_khz"] == freq
            ],
            key=lambda x: x["time_min"]
        )

        if not freq_rows:
            continue

        time = []
        y = []

        for r in freq_rows:

            z = complex(r["re"], r["im"])

            if PLOT_MODE == "relative":

                z0 = baseline.get(freq)

                if z0 is None or abs(z0) == 0:
                    continue

                value = (
                    abs(z - z0)
                    / abs(z0)
                    * 100.0
                )

            elif PLOT_MODE == "magnitude":

                value = abs(z)

            elif PLOT_MODE == "real":

                value = z.real

            elif PLOT_MODE == "imag":

                value = z.imag

            else:

                raise ValueError(
                    f"Unbekannter PLOT_MODE: "
                    f"{PLOT_MODE}"
                )

            time.append(r["time_min"])
            y.append(value)


        plt.plot(
            time,
            y,
            marker="o",
            label=f"{freq:g} kHz"
        )


    # Baseline-Ende markieren
    baseline_times = [
        r["time_min"]
        for r in exp_rows
        if r["cycle"] in baseline_cycles
    ]

    if baseline_times:

        plt.axvline(
            max(baseline_times),
            linestyle="--",
            label="Ende Start-Baseline"
        )


    plt.xlabel("Zeit seit Experimentstart [min]")

    if PLOT_MODE == "relative":

        plt.ylabel(
            "|Z(t) - Z0| / |Z0| [%]"
        )

    elif PLOT_MODE == "magnitude":

        plt.ylabel("|Z| [Ohm]")

    elif PLOT_MODE == "real":

        plt.ylabel("Re(Z) [Ohm]")

    elif PLOT_MODE == "imag":

        plt.ylabel("Im(Z) [Ohm]")


    plt.title(
        f"Experiment {exp_number}\n"
        f"I: {CUR_HI}-{CUR_LO}   "
        f"V: {POT_HI}-{POT_LO}"
    )

    plt.grid(True, alpha=0.3)

    plt.legend(
        title="Frequenz",
        ncol=2
    )

    plt.tight_layout()

    # Nur anzeigen – NICHT speichern
    plt.show()