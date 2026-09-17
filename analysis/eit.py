# =============================================================================
# Ergänze Input File
# =============================================================================

from pathlib import Path
import json
import math

import numpy as np
import matplotlib.pyplot as plt

import pyeit.mesh as mesh
from pyeit.eit.jac import JAC
from pyeit.eit.protocol import PyEITProtocol


# =============================================================================
# EINSTELLUNGEN
# =============================================================================

INPUT_FILE = Path(r"data\ethylacetat_test_260914.json")

# Frequenz für EIT
FREQUENCY_KHZ = 100.0

# Erste N Zyklen als Baseline
BASELINE_CYCLES = 3

# None -> automatisch 6 Zeitpunkte auswählen
# Oder z.B.:
# DISPLAY_CYCLES = [4, 9, 14, 19, 24, 29]
DISPLAY_CYCLES = None

# JAC-Rekonstruktion
P = 0.5
LAMBDA = 0.01


# =============================================================================
# DATEN LADEN
# =============================================================================

with INPUT_FILE.open("r", encoding="utf-8") as f:
    data = json.load(f)


# =============================================================================
# HILFSFUNKTION
# =============================================================================

def wrap8(x):
    return x % 8


# =============================================================================
# CUSTOM EIT PROTOCOL
# =============================================================================

# 8 Strompaare
ex_mat = []

# Fuer jedes der 8 Strompaare:
# 5 Potentialpaare mit jeweils 2 Elektroden
meas_mat = []


for excitation in range(8):

    cur_hi = excitation
    cur_lo = (excitation + 1) % 8

    ex_mat.append([
        cur_hi,
        cur_lo
    ])

    voltage_pairs = []

    # Genau dein ADJ-Pattern:
    #
    # I = 1-2:
    # V = 3-4
    #     4-5
    #     5-6
    #     6-7
    #     7-8

    for offset in range(2, 7):

        pot_hi = (
            cur_hi + offset
        ) % 8

        pot_lo = (
            pot_hi + 1
        ) % 8

        voltage_pairs.append([
            pot_hi,
            pot_lo
        ])

    meas_mat.append(
        voltage_pairs
    )


ex_mat = np.asarray(
    ex_mat,
    dtype=int
)

meas_mat = np.asarray(
    meas_mat,
    dtype=int
)


# pyEIT erwartet keep_ba passend zu den
# 40 einzelnen Messungen.
keep_ba = np.ones(
    40,
    dtype=bool
)


print("Protocol:")
print(
    "  ex_mat:   ",
    ex_mat.shape
)

print(
    "  meas_mat: ",
    meas_mat.shape
)

print(
    "  keep_ba:  ",
    keep_ba.shape
)


protocol = PyEITProtocol(
    ex_mat=ex_mat,
    meas_mat=meas_mat,
    keep_ba=keep_ba
)


# =============================================================================
# DATEN EINES RINGS EXTRAHIEREN
# =============================================================================

def extract_ring(ring):

    pattern = (
        "autoadj"
        if ring == 1
        else "autoadj2"
    )

    result = {}

    for run in data.get("runs", []):

        if run.get("pattern") != pattern:
            continue

        meta = (
            run
            .get("metadata", {})
            .get("experiment", {})
        )

        cycle = meta.get("cycle")

        if cycle is None:
            continue

        measurements = []

        for m in run.get(
            "measurements",
            []
        ):

            freq = m.get(
                "frequency_khz"
            )

            if freq is None:
                continue

            if abs(
                float(freq)
                - FREQUENCY_KHZ
            ) > 1e-9:
                continue

            measurements.append(m)


        # Nach adj_index sortieren
        measurements.sort(
            key=lambda m:
            m.get("adj_index", 999)
        )


        values = []

        for m in measurements:

            samples = (
                m.get("samples")
                or []
            )

            if not samples:

                values.append(
                    np.nan
                )

                continue


            measurement_values = (
                samples[0]
                .get("values")
                or []
            )


            if len(
                measurement_values
            ) < 2:

                values.append(
                    np.nan
                )

                continue


            real = float(
                measurement_values[0]
            )

            imag = float(
                measurement_values[1]
            )


            # =================================================
            # EIT-SIGNAL
            #
            # Z = Re + j Im
            #
            # Für die erste Rekonstruktion verwenden wir
            # Re(Z).
            #
            # Später können wir Im(Z) separat rekonstruieren.
            # =================================================

            values.append(real)


        # Nur vollständige Frames
        if len(values) == 40:

            result[
                int(cycle)
            ] = np.asarray(
                values,
                dtype=float
            )


    return result


# =============================================================================
# RING 1 + RING 2
# =============================================================================

ring1 = extract_ring(1)
ring2 = extract_ring(2)


print()
print(
    "Ring 1 cycles:",
    sorted(ring1.keys())
)

print(
    "Ring 2 cycles:",
    sorted(ring2.keys())
)


# =============================================================================
# GEMEINSAME ZYKLEN
# =============================================================================

cycles = sorted(
    set(ring1.keys())
    &
    set(ring2.keys())
)


if len(cycles) <= BASELINE_CYCLES:

    raise RuntimeError(
        "Zu wenige gemeinsame "
        "vollständige Zyklen vorhanden."
    )


# =============================================================================
# BASELINE
# =============================================================================

baseline_cycles = cycles[
    :BASELINE_CYCLES
]


def calculate_baseline(
    dataset
):

    values = np.asarray([
        dataset[c]
        for c
        in baseline_cycles
    ])

    return np.nanmean(
        values,
        axis=0
    )


v0_ring1 = calculate_baseline(
    ring1
)

v0_ring2 = calculate_baseline(
    ring2
)


print()
print(
    "Baseline cycles:",
    baseline_cycles
)


# =============================================================================
# 6 ZEITPUNKTE
# =============================================================================

available_cycles = cycles[
    BASELINE_CYCLES:
]


if DISPLAY_CYCLES is None:

    indices = np.linspace(
        0,
        len(available_cycles) - 1,
        6
    )

    indices = np.round(
        indices
    ).astype(int)

    display_cycles = [
        available_cycles[i]
        for i in indices
    ]

else:

    display_cycles = list(
        DISPLAY_CYCLES
    )


print(
    "Display cycles:",
    display_cycles
)


# =============================================================================
# MESH
# =============================================================================

mesh_obj = mesh.create(
    n_el=8,
    h0=0.08
)


print()
print(
    "Mesh nodes:",
    mesh_obj.node.shape
)

print(
    "Mesh elements:",
    mesh_obj.element.shape
)


# =============================================================================
# JAC SOLVER
# =============================================================================

eit = JAC(
    mesh_obj,
    protocol
)


eit.setup(
    p=P,
    lamb=LAMBDA,
    method="kotre"
)


# =============================================================================
# REKONSTRUKTION
# =============================================================================

images_ring1 = []
images_ring2 = []


for cycle in display_cycles:

    if cycle not in ring1:

        raise RuntimeError(
            f"Cycle {cycle} "
            "fehlt in Ring 1."
        )

    if cycle not in ring2:

        raise RuntimeError(
            f"Cycle {cycle} "
            "fehlt in Ring 2."
        )


    v1 = ring1[cycle].copy()
    v2 = ring2[cycle].copy()


    if np.isnan(v1).any():

        raise RuntimeError(
            f"Ring 1 Cycle {cycle}: "
            "fehlende Messwerte."
        )


    if np.isnan(v2).any():

        raise RuntimeError(
            f"Ring 2 Cycle {cycle}: "
            "fehlende Messwerte."
        )


    # ---------------------------------------------------------
    # Difference EIT
    # ---------------------------------------------------------

    ds1 = eit.solve(
        v1,
        v0_ring1,
        normalize=True
    )

    ds2 = eit.solve(
        v2,
        v0_ring2,
        normalize=True
    )


    ds1 = np.real(
        np.asarray(ds1)
    )

    ds2 = np.real(
        np.asarray(ds2)
    )


    images_ring1.append(
        ds1
    )

    images_ring2.append(
        ds2
    )


# =============================================================================
# FIXE GEMEINSAME FARBSKALA
#
# Wichtig:
# Alle 12 Bilder verwenden exakt dieselbe Skala.
# =============================================================================

all_values = np.concatenate(
    images_ring1
    +
    images_ring2
)


limit = np.nanmax(
    np.abs(all_values)
)


if limit == 0:

    limit = 1.0


vmin = -limit
vmax = +limit


print()
print(
    f"Fixed color scale: "
    f"{vmin:.6g} ... "
    f"{vmax:.6g}"
)


# =============================================================================
# PLOT
#
# Zeile 1 = Ring 1
# Zeile 2 = Ring 2
#
# Spalten = 6 Zeitpunkte
# =============================================================================

fig, axes = plt.subplots(
    2,
    6,
    figsize=(18, 7)
)


nodes = mesh_obj.node
elements = mesh_obj.element


last_plot = None


for column, cycle in enumerate(
    display_cycles
):

    # =====================================================================
    # RING 1
    # =====================================================================

    ax = axes[
        0,
        column
    ]


    last_plot = ax.tripcolor(
        nodes[:, 0],
        nodes[:, 1],
        elements,
        images_ring1[column],
        shading="flat",
        cmap="RdBu_r",
        vmin=vmin,
        vmax=vmax
    )


    ax.set_aspect(
        "equal"
    )

    ax.set_xticks([])
    ax.set_yticks([])


    ax.set_title(
        f"Cycle {cycle}"
    )


    if column == 0:

        ax.set_ylabel(
            "Ring 1",
            fontsize=12
        )


    # Elektrodenpositionen markieren
    for electrode in range(8):

        angle = (
            2
            * np.pi
            * electrode
            / 8
        )

        x = 1.08 * np.cos(
            angle
        )

        y = 1.08 * np.sin(
            angle
        )

        ax.text(
            x,
            y,
            str(
                electrode + 1
            ),
            ha="center",
            va="center",
            fontsize=8
        )


    # =====================================================================
    # RING 2
    # =====================================================================

    ax = axes[
        1,
        column
    ]


    last_plot = ax.tripcolor(
        nodes[:, 0],
        nodes[:, 1],
        elements,
        images_ring2[column],
        shading="flat",
        cmap="RdBu_r",
        vmin=vmin,
        vmax=vmax
    )


    ax.set_aspect(
        "equal"
    )

    ax.set_xticks([])
    ax.set_yticks([])


    if column == 0:

        ax.set_ylabel(
            "Ring 2",
            fontsize=12
        )


    # Ring 2:
    # reale Elektrodennummern 9 ... 16
    for electrode in range(8):

        angle = (
            2
            * np.pi
            * electrode
            / 8
        )

        x = 1.08 * np.cos(
            angle
        )

        y = 1.08 * np.sin(
            angle
        )

        ax.text(
            x,
            y,
            str(
                electrode + 9
            ),
            ha="center",
            va="center",
            fontsize=8
        )


# =============================================================================
# GEMEINSAME COLORBAR
# =============================================================================

fig.colorbar(
    last_plot,
    ax=axes.ravel().tolist(),
    shrink=0.80,
    pad=0.02,
    label="Reconstructed conductivity change"
)


fig.suptitle(
    f"Difference EIT – "
    f"{FREQUENCY_KHZ:g} kHz\n"
    f"Baseline cycles: "
    f"{baseline_cycles}",
    fontsize=14
)


plt.show()