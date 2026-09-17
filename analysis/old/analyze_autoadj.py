#!/usr/bin/env python3
"""Analyze eit-host autoadj JSON files.

Typical use on measurement day:

  # 1) Dry baseline (e.g. 5 autoadj runs in one JSON)
  python analyze_autoadj.py baseline.json --summary

  # 2) Compare humid measurement against dry baseline
  python analyze_autoadj.py humid.json --baseline baseline.json --out analysis_humid

  # 3) Export one EIT vector (40 adjacent channels) at 100 kHz
  python analyze_autoadj.py humid.json --baseline baseline.json --frequency 100 --out analysis_100k

Frequencies supplied to --frequency are in kHz.
"""
from __future__ import annotations

import argparse
import csv
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import mean, stdev

try:
    import matplotlib.pyplot as plt
except ImportError:
    plt = None


def load_runs(path: Path):
    with path.open("r", encoding="utf-8") as f:
        data = json.load(f)
    runs = data.get("runs", [])
    runs = [r for r in runs if r.get("pattern") == "autoadj"]
    if not runs:
        raise RuntimeError(f"Keine autoadj-Runs in {path} gefunden.")
    return runs


def channel_key(m):
    mux = m["mux"]
    return (int(mux["cur_hi"]), int(mux["cur_lo"]), int(mux["pot_hi"]), int(mux["pot_lo"]))


def channel_name(key):
    a, b, c, d = key
    return f"I{a}{b}_V{c}{d}"


def collect(path: Path):
    """Return rows indexed by (frequency_khz, channel). One entry per run."""
    runs = load_runs(path)
    grouped = defaultdict(list)
    run_ids = []

    for run in runs:
        run_id = run.get("run_id", "unknown")
        run_ids.append(run_id)
        for m in run.get("measurements", []):
            if "frequency_khz" not in m or "mux" not in m:
                continue
            samples = m.get("samples") or []
            if not samples:
                continue
            values = samples[0].get("values") or []
            if len(values) < 2:
                continue
            re_z, im_z = float(values[0]), float(values[1])
            f = float(m["frequency_khz"])
            key = channel_key(m)
            grouped[(f, key)].append({
                "run_id": run_id,
                "re": re_z,
                "im": im_z,
                "mag": math.hypot(re_z, im_z),
                "phase_deg": math.degrees(math.atan2(im_z, re_z)),
            })

    return runs, grouped


def stats(values):
    if not values:
        return (float("nan"), float("nan"))
    mu = mean(values)
    sd = stdev(values) if len(values) >= 2 else 0.0
    return mu, sd


def aggregate(grouped):
    out = {}
    for key, rows in grouped.items():
        re_mu, re_sd = stats([r["re"] for r in rows])
        im_mu, im_sd = stats([r["im"] for r in rows])
        mag_mu, mag_sd = stats([r["mag"] for r in rows])
        ph_mu, ph_sd = stats([r["phase_deg"] for r in rows])
        out[key] = {
            "n": len(rows),
            "re_mean": re_mu, "re_sd": re_sd,
            "im_mean": im_mu, "im_sd": im_sd,
            "mag_mean": mag_mu, "mag_sd": mag_sd,
            "phase_mean_deg": ph_mu, "phase_sd_deg": ph_sd,
        }
    return out


def compare(meas_agg, base_agg):
    rows = []
    for (f, ch), m in sorted(meas_agg.items()):
        b = base_agg.get((f, ch))
        if not b:
            continue
        dz_re = m["re_mean"] - b["re_mean"]
        dz_im = m["im_mean"] - b["im_mean"]
        dz_mag = math.hypot(dz_re, dz_im)
        base_mag = math.hypot(b["re_mean"], b["im_mean"])
        rel_complex_pct = 100.0 * dz_mag / base_mag if base_mag else float("nan")
        mag_change_pct = 100.0 * (m["mag_mean"] - b["mag_mean"]) / b["mag_mean"] if b["mag_mean"] else float("nan")
        phase_change = m["phase_mean_deg"] - b["phase_mean_deg"]
        # Complex-plane baseline noise. This avoids instability when Re or Im is near zero.
        noise = math.hypot(b["re_sd"], b["im_sd"])
        snr = dz_mag / noise if noise > 0 else float("inf")
        rows.append({
            "frequency_khz": f,
            "channel": channel_name(ch),
            "cur_hi": ch[0], "cur_lo": ch[1], "pot_hi": ch[2], "pot_lo": ch[3],
            "baseline_re": b["re_mean"], "baseline_im": b["im_mean"],
            "measurement_re": m["re_mean"], "measurement_im": m["im_mean"],
            "delta_re": dz_re, "delta_im": dz_im, "delta_complex_abs": dz_mag,
            "relative_complex_change_pct": rel_complex_pct,
            "magnitude_change_pct": mag_change_pct,
            "phase_change_deg": phase_change,
            "baseline_noise_complex": noise,
            "snr_vs_baseline": snr,
        })
    return rows


def write_csv(path, rows):
    if not rows:
        return
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader()
        w.writerows(rows)


def frequency_ranking(rows):
    by_f = defaultdict(list)
    for r in rows:
        by_f[r["frequency_khz"]].append(r)
    ranking = []
    for f, rr in sorted(by_f.items()):
        finite_snr = [r["snr_vs_baseline"] for r in rr if math.isfinite(r["snr_vs_baseline"])]
        changes = [r["relative_complex_change_pct"] for r in rr if math.isfinite(r["relative_complex_change_pct"])]
        ranking.append({
            "frequency_khz": f,
            "channels": len(rr),
            "mean_relative_complex_change_pct": mean(changes) if changes else float("nan"),
            "median_relative_complex_change_pct": sorted(changes)[len(changes)//2] if changes else float("nan"),
            "mean_snr_vs_baseline": mean(finite_snr) if finite_snr else float("nan"),
            "median_snr_vs_baseline": sorted(finite_snr)[len(finite_snr)//2] if finite_snr else float("nan"),
        })
    ranking.sort(key=lambda x: x["median_snr_vs_baseline"] if math.isfinite(x["median_snr_vs_baseline"]) else -1, reverse=True)
    return ranking


def plot_frequency_ranking(ranking, out):
    if plt is None or not ranking:
        return
    rr = sorted(ranking, key=lambda x: x["frequency_khz"])
    x = [r["frequency_khz"] for r in rr]
    y = [r["median_snr_vs_baseline"] for r in rr]
    fig, ax = plt.subplots(figsize=(9, 5))
    ax.plot(x, y, marker="o")
    ax.set_xscale("log")
    ax.set_xlabel("Frequency [kHz]")
    ax.set_ylabel("Median change / baseline noise")
    ax.set_title("Frequency sensitivity ranking")
    ax.grid(True, which="both", alpha=0.25)
    fig.tight_layout()
    fig.savefig(out, dpi=160)
    plt.close(fig)


def plot_channel_changes(rows, frequency, out):
    if plt is None:
        return
    rr = [r for r in rows if r["frequency_khz"] == frequency]
    if not rr:
        return
    rr.sort(key=lambda r: (r["cur_hi"], r["pot_hi"]))
    labels = [r["channel"] for r in rr]
    vals = [r["relative_complex_change_pct"] for r in rr]
    fig, ax = plt.subplots(figsize=(13, 5))
    ax.bar(range(len(vals)), vals)
    ax.set_xticks(range(len(vals)))
    ax.set_xticklabels(labels, rotation=90, fontsize=7)
    ax.set_ylabel("|Delta Z| / |Z0| [%]")
    ax.set_title(f"Adjacent channel change at {frequency:g} kHz")
    fig.tight_layout()
    fig.savefig(out, dpi=160)
    plt.close(fig)


def export_eit_vector(rows, frequency, out):
    rr = [r for r in rows if r["frequency_khz"] == frequency]
    rr.sort(key=lambda r: (r["cur_hi"], r["pot_hi"]))
    if not rr:
        raise RuntimeError(f"Frequenz {frequency:g} kHz nicht gefunden.")
    # Difference-EIT vectors. Keep Re/Im separately; reconstruction can choose either.
    with out.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["index", "cur_hi", "cur_lo", "pot_hi", "pot_lo", "delta_re", "delta_im", "delta_abs"])
        for i, r in enumerate(rr, 1):
            w.writerow([i, r["cur_hi"], r["cur_lo"], r["pot_hi"], r["pot_lo"], r["delta_re"], r["delta_im"], r["delta_complex_abs"]])


def baseline_summary(agg):
    by_f = defaultdict(list)
    for (f, _), a in agg.items():
        by_f[f].append(a)
    result = []
    for f, aa in sorted(by_f.items()):
        cvs = []
        for a in aa:
            if a["mag_mean"]:
                cvs.append(100.0 * a["mag_sd"] / abs(a["mag_mean"]))
        result.append((f, len(aa), mean(cvs) if cvs else float("nan"), max(cvs) if cvs else float("nan")))
    return result


def main():
    ap = argparse.ArgumentParser(description="Analyze eit-host autoadj measurements")
    ap.add_argument("measurement", type=Path, help="JSON containing one or more autoadj runs")
    ap.add_argument("--baseline", type=Path, help="Dry/reference JSON containing autoadj runs")
    ap.add_argument("--frequency", type=float, help="Export/plot one frequency in kHz")
    ap.add_argument("--out", type=Path, default=Path("autoadj_analysis"), help="Output directory")
    ap.add_argument("--summary", action="store_true", help="Print baseline/repeatability summary")
    args = ap.parse_args()

    args.out.mkdir(parents=True, exist_ok=True)
    runs, grouped = collect(args.measurement)
    agg = aggregate(grouped)
    frequencies = sorted({f for f, _ in agg})
    channels = sorted({ch for _, ch in agg})

    print(f"File: {args.measurement}")
    print(f"autoadj runs: {len(runs)}")
    print(f"frequencies: {len(frequencies)} -> {', '.join(f'{f:g}' for f in frequencies)} kHz")
    print(f"adjacent channels: {len(channels)}")

    if args.summary or not args.baseline:
        print("\nRepeatability (mean/max CV of |Z| across channels):")
        for f, n, cv_mean, cv_max in baseline_summary(agg):
            print(f"  {f:8g} kHz : {n:2d} channels, mean CV={cv_mean:8.4f} %, max CV={cv_max:8.4f} %")
        if len(runs) < 2:
            print("\nNOTE: only one autoadj run is present, so repeatability/noise cannot yet be estimated.")

    if not args.baseline:
        return 0

    _, base_grouped = collect(args.baseline)
    base_agg = aggregate(base_grouped)
    base_runs = load_runs(args.baseline)
    if len(base_runs) < 2:
        print("WARNING: baseline contains fewer than 2 autoadj runs; SNR/noise ranking is not meaningful.")

    rows = compare(agg, base_agg)
    write_csv(args.out / "channel_changes.csv", rows)
    ranking = frequency_ranking(rows)
    write_csv(args.out / "frequency_ranking.csv", ranking)
    plot_frequency_ranking(ranking, args.out / "frequency_ranking.png")

    print("\nBest frequencies by median change / baseline noise:")
    for r in ranking[:8]:
        print(f"  {r['frequency_khz']:8g} kHz : median SNR={r['median_snr_vs_baseline']:.3g}, "
              f"mean relative change={r['mean_relative_complex_change_pct']:.3g} %")

    if args.frequency is not None:
        plot_channel_changes(rows, args.frequency, args.out / f"channel_change_{args.frequency:g}kHz.png")
        export_eit_vector(rows, args.frequency, args.out / f"eit_vector_{args.frequency:g}kHz.csv")
        print(f"\nEIT difference vector exported for {args.frequency:g} kHz.")

    print(f"\nResults written to: {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
