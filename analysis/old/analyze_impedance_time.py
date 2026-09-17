from __future__ import annotations
from pathlib import Path
# =============================================================================
# USER CONFIG - NUR HIER ANPASSEN
# =============================================================================
INPUT_FILE = Path(r"data\humidity_test_260914.json")
OUTPUT_DIR = Path(r"analysis\impedance_time2")

BASELINE_CYCLES = 3
SELECTED_FREQUENCY_KHZ = 100.0  # None = kein zusaetzlicher EIT-Export
# =============================================================================

import csv
import json
import math
from collections import defaultdict
from statistics import mean, median, stdev

import matplotlib.pyplot as plt


def finite(values):
    return [v for v in values if isinstance(v, (int, float)) and math.isfinite(v)]


def avg(values):
    v = finite(values)
    return mean(v) if v else math.nan


def med(values):
    v = finite(values)
    return median(v) if v else math.nan


def sd(values):
    v = finite(values)
    return stdev(v) if len(v) > 1 else 0.0


def cv(values):
    v = finite(values)
    if len(v) < 2:
        return 0.0
    m = mean(v)
    return 100.0 * stdev(v) / abs(m) if abs(m) > 1e-15 else math.nan


def save_csv(path: Path, rows):
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    fields, seen = [], set()
    for row in rows:
        for k in row:
            if k not in seen:
                fields.append(k)
                seen.add(k)
    with path.open("w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)


def load_data():
    if not INPUT_FILE.exists():
        raise FileNotFoundError(
            f"Datei nicht gefunden: {INPUT_FILE}\n"
            "Bitte INPUT_FILE ganz oben im Script anpassen."
        )
    with INPUT_FILE.open("r", encoding="utf-8") as f:
        return json.load(f)


def extract_rows(data):
    rows, errors = [], []

    for run in data.get("runs", []):
        pattern = run.get("pattern")
        if pattern not in ("autoadj", "autoadj2"):
            continue

        meta = run.get("metadata", {}).get("experiment", {})
        exp_id = meta.get("experiment_started_at") or "unknown"
        ring = int(meta.get("ring", 1 if pattern == "autoadj" else 2))
        cycle = meta.get("cycle")
        elapsed = meta.get("frame_start_elapsed_seconds")

        for m in run.get("measurements", []):
            for err in m.get("errors", []):
                errors.append({
                    "experiment_id": exp_id,
                    "run_id": run.get("run_id"),
                    "ring": ring,
                    "cycle": cycle,
                    **err,
                })

            samples = m.get("samples") or []
            if not samples or len(samples[0].get("values", [])) < 2:
                continue

            re_z, im_z = map(float, samples[0]["values"][:2])
            fk = m.get("frequency_khz")
            if fk is None:
                hz = m.get("frequency", samples[0].get("frequency"))
                fk = float(hz) / 1000.0

            mux = m.get("mux", {})
            rows.append({
                "experiment_id": exp_id,
                "run_id": run.get("run_id"),
                "ring": ring,
                "cycle": int(cycle) if cycle is not None else None,
                "elapsed_s": float(elapsed) if elapsed is not None else None,
                "elapsed_min": float(elapsed) / 60.0 if elapsed is not None else None,
                "start_timestamp": run.get("start_timestamp"),
                "end_timestamp": run.get("end_timestamp"),
                "frequency_khz": float(fk),
                "adj_index": int(m.get("adj_index", -1)),
                "cur_hi": mux.get("cur_hi"),
                "cur_lo": mux.get("cur_lo"),
                "pot_hi": mux.get("pot_hi"),
                "pot_lo": mux.get("pot_lo"),
                "re": re_z,
                "im": im_z,
                "magnitude": math.hypot(re_z, im_z),
                "phase_deg": math.degrees(math.atan2(im_z, re_z)),
            })
    return rows, errors


def baseline_stats(rows):
    experiments = sorted({r["experiment_id"] for r in rows})
    chosen = {}
    base_rows = []

    for exp in experiments:
        cycles = sorted({
            r["cycle"] for r in rows
            if r["experiment_id"] == exp and r["cycle"] is not None
        })
        chosen[exp] = cycles[:BASELINE_CYCLES]
        base_rows += [
            r for r in rows
            if r["experiment_id"] == exp and r["cycle"] in chosen[exp]
        ]

    groups = defaultdict(list)
    for r in base_rows:
        groups[(r["experiment_id"], r["ring"],
                r["frequency_khz"], r["adj_index"])].append(r)

    stats, quality = {}, []

    for k, vals in groups.items():
        exp, ring, freq, adj = k
        rv = [x["re"] for x in vals]
        iv = [x["im"] for x in vals]
        mv = [x["magnitude"] for x in vals]
        pv = [x["phase_deg"] for x in vals]

        s = {
            "n": len(vals),
            "re0": avg(rv), "im0": avg(iv),
            "mag0": avg(mv), "phase0": avg(pv),
            "sd_re": sd(rv), "sd_im": sd(iv),
            "sd_mag": sd(mv), "sd_phase": sd(pv),
        }
        s["complex_noise"] = math.hypot(s["sd_re"], s["sd_im"])
        stats[k] = s

        first = vals[0]
        quality.append({
            "experiment_id": exp, "ring": ring,
            "frequency_khz": freq, "adj_index": adj,
            "cur_hi": first["cur_hi"], "cur_lo": first["cur_lo"],
            "pot_hi": first["pot_hi"], "pot_lo": first["pot_lo"],
            "baseline_n": len(vals),
            "mean_re": s["re0"], "mean_im": s["im0"],
            "mean_magnitude": s["mag0"], "mean_phase_deg": s["phase0"],
            "sd_re": s["sd_re"], "sd_im": s["sd_im"],
            "sd_magnitude": s["sd_mag"], "sd_phase_deg": s["sd_phase"],
            "cv_re_pct": cv(rv), "cv_im_pct": cv(iv),
            "cv_magnitude_pct": cv(mv),
            "complex_noise": s["complex_noise"],
            "drift_re": rv[-1] - rv[0] if len(rv) > 1 else 0.0,
            "drift_im": iv[-1] - iv[0] if len(iv) > 1 else 0.0,
            "drift_magnitude": mv[-1] - mv[0] if len(mv) > 1 else 0.0,
        })

    return stats, quality, chosen


def calculate_metrics(rows, base):
    out = []
    for r in rows:
        k = (r["experiment_id"], r["ring"],
             r["frequency_khz"], r["adj_index"])
        b = base.get(k)
        if not b:
            continue

        dr = r["re"] - b["re0"]
        di = r["im"] - b["im0"]
        dm = r["magnitude"] - b["mag0"]
        dp = r["phase_deg"] - b["phase0"]
        dz = math.hypot(dr, di)

        x = dict(r)
        x.update({
            "baseline_n": b["n"],
            "baseline_re": b["re0"],
            "baseline_im": b["im0"],
            "baseline_magnitude": b["mag0"],
            "baseline_phase_deg": b["phase0"],
            "baseline_sd_re": b["sd_re"],
            "baseline_sd_im": b["sd_im"],
            "baseline_sd_magnitude": b["sd_mag"],
            "baseline_complex_noise": b["complex_noise"],
            "delta_re": dr,
            "delta_im": di,
            "delta_magnitude": dm,
            "delta_phase_deg": dp,
            "abs_delta_complex": dz,
            "relative_delta_magnitude_pct":
                100 * dm / b["mag0"] if abs(b["mag0"]) > 1e-15 else math.nan,
            "relative_abs_delta_complex_pct":
                100 * dz / b["mag0"] if abs(b["mag0"]) > 1e-15 else math.nan,
            "snr_complex":
                dz / b["complex_noise"] if b["complex_noise"] > 0 else math.nan,
        })
        out.append(x)
    return out


def baseline_frequency_quality(channel_quality):
    g = defaultdict(list)
    for r in channel_quality:
        g[(r["experiment_id"], r["ring"], r["frequency_khz"])].append(r)

    out = []
    for (exp, ring, freq), vals in sorted(g.items()):
        cvs = [v["cv_magnitude_pct"] for v in vals]
        out.append({
            "experiment_id": exp,
            "ring": ring,
            "frequency_khz": freq,
            "channels": len(vals),
            "mean_cv_magnitude_pct": avg(cvs),
            "median_cv_magnitude_pct": med(cvs),
            "max_cv_magnitude_pct": max(finite(cvs)) if finite(cvs) else math.nan,
            "mean_complex_noise": avg([v["complex_noise"] for v in vals]),
        })
    return out


def cycle_frequency_metrics(metrics, chosen):
    g = defaultdict(list)
    for r in metrics:
        g[(r["experiment_id"], r["ring"], r["cycle"],
           r["elapsed_min"], r["frequency_khz"])].append(r)

    out = []
    for (exp, ring, cyc, t, freq), vals in sorted(g.items()):
        rel = [v["relative_abs_delta_complex_pct"] for v in vals]
        snr = [v["snr_complex"] for v in vals]
        out.append({
            "experiment_id": exp,
            "ring": ring, "cycle": cyc, "elapsed_min": t,
            "frequency_khz": freq,
            "is_baseline_cycle": cyc in chosen.get(exp, []),
            "channels_present": len(vals),
            "mean_abs_delta_complex": avg([v["abs_delta_complex"] for v in vals]),
            "median_abs_delta_complex": med([v["abs_delta_complex"] for v in vals]),
            "mean_relative_abs_delta_complex_pct": avg(rel),
            "median_relative_abs_delta_complex_pct": med(rel),
            "max_relative_abs_delta_complex_pct":
                max(finite(rel)) if finite(rel) else math.nan,
            "mean_snr_complex": avg(snr),
            "median_snr_complex": med(snr),
        })
    return out


def frequency_ranking(metrics, chosen):
    # Nur Zyklen NACH der Start-Baseline.
    g = defaultdict(list)
    for r in metrics:
        if r["cycle"] in chosen.get(r["experiment_id"], []):
            continue
        g[(r["experiment_id"], r["ring"], r["frequency_khz"])].append(r)

    out = []
    for (exp, ring, freq), vals in sorted(g.items()):
        rel = [v["relative_abs_delta_complex_pct"] for v in vals]
        snr = [v["snr_complex"] for v in vals]
        out.append({
            "experiment_id": exp, "ring": ring, "frequency_khz": freq,
            "n_values": len(vals),
            "mean_relative_abs_delta_complex_pct": avg(rel),
            "median_relative_abs_delta_complex_pct": med(rel),
            "max_relative_abs_delta_complex_pct":
                max(finite(rel)) if finite(rel) else math.nan,
            "mean_abs_delta_complex": avg([v["abs_delta_complex"] for v in vals]),
            "median_abs_delta_complex": med([v["abs_delta_complex"] for v in vals]),
            "mean_snr_complex": avg(snr),
            "median_snr_complex": med(snr),
        })
    return out


def end_comparison(metrics):
    last = {}
    for r in metrics:
        if r["cycle"] is not None:
            last[r["experiment_id"]] = max(last.get(r["experiment_id"], -1), r["cycle"])

    g = defaultdict(list)
    for r in metrics:
        if r["cycle"] == last.get(r["experiment_id"]):
            g[(r["experiment_id"], r["ring"], r["frequency_khz"])].append(r)

    out = []
    for (exp, ring, freq), vals in sorted(g.items()):
        out.append({
            "experiment_id": exp, "ring": ring,
            "last_cycle": last[exp], "frequency_khz": freq,
            "channels_present": len(vals),
            "end_mean_relative_abs_delta_complex_pct":
                avg([v["relative_abs_delta_complex_pct"] for v in vals]),
            "end_median_relative_abs_delta_complex_pct":
                med([v["relative_abs_delta_complex_pct"] for v in vals]),
            "end_mean_delta_re": avg([v["delta_re"] for v in vals]),
            "end_mean_delta_im": avg([v["delta_im"] for v in vals]),
            "end_mean_delta_magnitude": avg([v["delta_magnitude"] for v in vals]),
        })
    return out


def plot_times(cycle_rows):
    experiments = sorted({r["experiment_id"] for r in cycle_rows})
    for exp_no, exp in enumerate(experiments, 1):
        rings = sorted({r["ring"] for r in cycle_rows if r["experiment_id"] == exp})
        for ring in rings:
            plt.figure(figsize=(10, 6))
            freqs = sorted({
                r["frequency_khz"] for r in cycle_rows
                if r["experiment_id"] == exp and r["ring"] == ring
            })
            for f in freqs:
                vals = sorted([
                    r for r in cycle_rows
                    if r["experiment_id"] == exp and r["ring"] == ring
                    and r["frequency_khz"] == f and r["elapsed_min"] is not None
                ], key=lambda x: x["elapsed_min"])
                if vals:
                    plt.plot(
                        [v["elapsed_min"] for v in vals],
                        [v["median_relative_abs_delta_complex_pct"] for v in vals],
                        marker="o", label=f"{f:g} kHz"
                    )
            plt.xlabel("Zeit seit Experimentstart [min]")
            plt.ylabel("Median |Delta Z| / |Z0| [%] ueber ADJ-Kanaele")
            plt.title(f"Experiment {exp_no} - Ring {ring}")
            plt.grid(alpha=0.3)
            plt.legend(fontsize=8, ncol=2)
            plt.tight_layout()
            plt.savefig(
                OUTPUT_DIR / f"experiment_{exp_no}_ring_{ring}_time.png",
                dpi=170
            )
            plt.close()


def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    data = load_data()
    rows, errors = extract_rows(data)
    if not rows:
        raise RuntimeError("Keine autoadj/autoadj2 Messwerte gefunden.")

    base, channel_quality, chosen = baseline_stats(rows)
    metrics = calculate_metrics(rows, base)

    base_freq = baseline_frequency_quality(channel_quality)
    cycle_rows = cycle_frequency_metrics(metrics, chosen)
    ranking = frequency_ranking(metrics, chosen)
    ending = end_comparison(metrics)

    save_csv(OUTPUT_DIR / "01_all_impedance_metrics.csv", metrics)
    save_csv(OUTPUT_DIR / "02_baseline_channel_metrics.csv", channel_quality)
    save_csv(OUTPUT_DIR / "03_baseline_frequency_quality.csv", base_freq)
    save_csv(OUTPUT_DIR / "04_cycle_frequency_metrics.csv", cycle_rows)
    save_csv(OUTPUT_DIR / "05_frequency_ranking.csv", ranking)
    save_csv(OUTPUT_DIR / "06_experiment_end_comparison.csv", ending)

    if errors:
        save_csv(OUTPUT_DIR / "07_measurement_errors.csv", errors)

    if SELECTED_FREQUENCY_KHZ is not None:
        experiments = sorted({r["experiment_id"] for r in metrics})
        for exp_no, exp in enumerate(experiments, 1):
            rings = sorted({r["ring"] for r in metrics if r["experiment_id"] == exp})
            for ring in rings:
                selected = [
                    r for r in metrics
                    if r["experiment_id"] == exp and r["ring"] == ring
                    and abs(r["frequency_khz"] - SELECTED_FREQUENCY_KHZ) < 1e-9
                ]
                save_csv(
                    OUTPUT_DIR /
                    f"eit_experiment_{exp_no}_ring_{ring}_{SELECTED_FREQUENCY_KHZ:g}kHz.csv",
                    selected
                )

    plot_times(cycle_rows)

    experiments = sorted(chosen)
    print(f"Input: {INPUT_FILE}")
    print(f"Output: {OUTPUT_DIR}")
    print(f"Experimente erkannt: {len(experiments)}")
    print(f"Messwerte: {len(rows)}")
    print(f"Messfehler: {len(errors)}")
    print(f"Baseline: erste {BASELINE_CYCLES} Zyklen JE Experiment")

    for i, exp in enumerate(experiments, 1):
        print(f"  Experiment {i}: {exp}")
        print(f"    Baseline-Zyklen: {chosen[exp]}")

    print("\nErzeugt:")
    print("  01_all_impedance_metrics.csv")
    print("  02_baseline_channel_metrics.csv")
    print("  03_baseline_frequency_quality.csv")
    print("  04_cycle_frequency_metrics.csv")
    print("  05_frequency_ranking.csv")
    print("  06_experiment_end_comparison.csv")
    if errors:
        print("  07_measurement_errors.csv")
    print("  experiment_X_ring_Y_time.png")
    if SELECTED_FREQUENCY_KHZ is not None:
        print(f"  eit_experiment_X_ring_Y_{SELECTED_FREQUENCY_KHZ:g}kHz.csv")


if __name__ == "__main__":
    main()
