"""Merge LabControl process samples with EIT frames using their Unix timestamps."""

from __future__ import annotations

import argparse
import csv
import math
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean, median


DEFAULT_LAB_COLUMNS = (
    "m.humidity", "m.flow_rate", "m.chemo1", "m.differential_pressure",
    "m.air_temperature", "m.temperature8", "m.temperature10",
)
LAB_TIME = "LABCONTROL.local_time"
MERGE_FIELDS = (
    "eit_frame_mid_utc", "eit_mean_abs_z_ohm", "eit_mean_real_z_ohm", "eit_mean_imag_z_ohm",
    "labcontrol_sample_count", "labcontrol_first_unix_s", "labcontrol_last_unix_s", "labcontrol_offset_s",
    "eit_env_temperature_c_interp", "eit_env_humidity_rh_interp",
    "eit_env_start_time_unix_s", "eit_env_end_time_unix_s",
)


@dataclass(frozen=True)
class MergeResult:
    path: Path
    frames: int
    matched_frames: int
    environment_frames: int
    labcontrol_duplicate_times: int


def optional_number(value: str | None) -> float | None:
    if value is None or value.strip().casefold() in {"", "none", "nan", "null", "n/a"}:
        return None
    number = float(value.strip().replace(",", "."))
    return number if math.isfinite(number) else None


def required_number(value: str | None, field: str) -> float:
    number = optional_number(value)
    if number is None:
        raise ValueError(f"{field} fehlt oder ist keine endliche Zahl.")
    return number


def require_columns(reader: csv.DictReader, columns, path: Path) -> None:
    missing = set(columns) - set(reader.fieldnames or ())
    if missing:
        raise ValueError(f"{path.name}: Spalten fehlen: {', '.join(sorted(missing))}.")


def median_or_none(values) -> float | None:
    present = [value for value in values if value is not None]
    return median(present) if present else None


def read_labcontrol(path: Path, columns: tuple[str, ...], offset: float):
    groups = defaultdict(list)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        try:
            dialect = csv.Sniffer().sniff(stream.readline(), delimiters="\t;,")
        except csv.Error as exc:
            raise ValueError(f"{path.name}: Kein LabControl-CSV-Kopf erkannt.") from exc
        stream.seek(0)
        reader = csv.DictReader(stream, dialect=dialect)
        require_columns(reader, (LAB_TIME, *columns), path)
        for row in reader:
            try:
                time = required_number(row[LAB_TIME], LAB_TIME)
                groups[time].append(tuple(optional_number(row[name]) for name in columns))
            except ValueError as exc:
                raise ValueError(f"{path.name}, Zeile {reader.line_num}: {exc}") from exc
    if not groups:
        raise ValueError(f"{path.name}: Keine LabControl-Messzeilen.")
    times = sorted(groups)
    samples = [tuple(median_or_none(values) for values in zip(*groups[time])) for time in times]
    duplicates = sum(len(rows) - 1 for rows in groups.values())
    return times, [time + offset for time in times], samples, duplicates


def read_environment(path: Path) -> dict:
    fields = ("experiment_id", "cycle_id", "phase", "env_time_unix_s", "temperature_c", "humidity_rh", "status")
    by_cycle = defaultdict(dict)
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        require_columns(reader, fields, path)
        for row in reader:
            if row["status"] != "ok" or row["phase"] not in {"start", "end"}:
                continue
            key = row["experiment_id"], row["cycle_id"]
            phase = row["phase"]
            if phase in by_cycle[key]:
                raise ValueError(f"{path.name}, Zeile {reader.line_num}: Doppelter ENV-Zeitpunkt {key}, {phase}.")
            try:
                by_cycle[key][phase] = (
                    required_number(row["env_time_unix_s"], "env_time_unix_s"),
                    optional_number(row["temperature_c"]), optional_number(row["humidity_rh"]),
                )
            except ValueError as exc:
                raise ValueError(f"{path.name}, Zeile {reader.line_num}: {exc}") from exc
    return by_cycle


def interpolate_environment(cycle: dict, midpoint: float) -> tuple:
    before, after = cycle.get("start"), cycle.get("end")
    left = before[0] if before else None
    right = after[0] if after else None
    if left is None or right is None or not left <= midpoint <= right or left >= right:
        return None, None, left, right
    fraction = (midpoint - left) / (right - left)
    measurements = tuple(
        a + fraction * (b - a) if a is not None and b is not None else None
        for a, b in zip(before[1:], after[1:])
    )
    return (*measurements, left, right)


def merge_csv(
    eit_path: Path, labcontrol_path: Path, output_path: Path, *, env_path: Path | None = None,
    lab_columns: tuple[str, ...] = DEFAULT_LAB_COLUMNS, labcontrol_offset_s: float = 0,
) -> MergeResult:
    """Keep one row per EIT frame and use per-channel LabControl medians within each frame."""
    if not lab_columns or len(set(lab_columns)) != len(lab_columns) or LAB_TIME in lab_columns:
        raise ValueError("Bitte eindeutige LabControl-Messspalten ohne die Zeitspalte eingeben.")
    if not math.isfinite(labcontrol_offset_s):
        raise ValueError("Der Zeitversatz muss eine endliche Zahl sein.")
    if output_path.exists():
        raise FileExistsError(f"Ausgabedatei existiert bereits: {output_path}")
    raw_times, adjusted_times, samples, duplicates = read_labcontrol(
        labcontrol_path, lab_columns, labcontrol_offset_s,
    )
    environment = read_environment(env_path) if env_path is not None else {}
    merged = []
    matched = env_count = 0
    with eit_path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        require_columns(reader, (
            "experiment_id", "cycle_id", "ring_id", "excitation_freq_hz", "frame_start_unix_s",
            "frame_duration_s", "n_expected_channels", "n_valid_channels",
        ), eit_path)
        source_fields = reader.fieldnames or []
        names = [*source_fields, *MERGE_FIELDS, *lab_columns]
        if len(set(names)) != len(names):
            raise ValueError("Die Quell- und Ergebnisspalten müssen eindeutige Namen haben.")
        for row in reader:
            try:
                start = required_number(row["frame_start_unix_s"], "frame_start_unix_s")
                duration = required_number(row["frame_duration_s"], "frame_duration_s")
                if duration <= 0:
                    raise ValueError("Die Framedauer muss positiv sein.")
                midpoint = start + duration / 2
                left = bisect_left(adjusted_times, start)
                right = bisect_left(adjusted_times, start + duration)
                matched += left < right
                temperature, humidity, env_start, env_end = interpolate_environment(
                    environment.get((row["experiment_id"], row["cycle_id"]), {}), midpoint,
                )
                env_count += temperature is not None or humidity is not None
                values = []
                for channel in range(1, int(row["n_expected_channels"]) + 1):
                    real = optional_number(row[f"z_re_{channel:02d}_ohm"])
                    imag = optional_number(row[f"z_im_{channel:02d}_ohm"])
                    if real is not None and imag is not None:
                        values.append(complex(real, imag))
                if len(values) != int(row["n_valid_channels"]):
                    raise ValueError("Anzahl gültiger EIT-Kanäle widerspricht der CSV-Angabe.")
                row.update(
                    eit_frame_mid_utc=datetime.fromtimestamp(midpoint, timezone.utc).isoformat(timespec="milliseconds"),
                    eit_mean_abs_z_ohm=mean(map(abs, values)) if values else None,
                    eit_mean_real_z_ohm=mean(z.real for z in values) if values else None,
                    eit_mean_imag_z_ohm=mean(z.imag for z in values) if values else None,
                    labcontrol_sample_count=right - left,
                    labcontrol_first_unix_s=raw_times[left] if left < right else None,
                    labcontrol_last_unix_s=raw_times[right - 1] if left < right else None,
                    labcontrol_offset_s=labcontrol_offset_s,
                    eit_env_temperature_c_interp=temperature,
                    eit_env_humidity_rh_interp=humidity,
                    eit_env_start_time_unix_s=env_start,
                    eit_env_end_time_unix_s=env_end,
                )
                window = samples[left:right]
                row.update(zip(lab_columns, (median_or_none(v) for v in zip(*window))))
                merged.append(row)
            except (KeyError, TypeError, ValueError, OverflowError) as exc:
                raise ValueError(f"{eit_path.name}, Zeile {reader.line_num}: {exc}") from exc
    if not merged:
        raise ValueError(f"{eit_path.name}: Keine EIT-Frames.")
    if not matched:
        raise ValueError("Die EIT- und LabControl-Zeitfenster überlappen sich nicht. Prüfe Dateien und Zeitversatz.")
    if env_path is not None and not env_count:
        raise ValueError("Die gewählte ENV-Datei enthält keine passenden Temperatur- oder Feuchtedaten für diese EIT-Frames.")

    output_path.parent.mkdir(parents=True, exist_ok=True)
    stream = output_path.open("x", encoding="utf-8-sig", newline="")
    try:
        with stream:
            writer = csv.DictWriter(stream, fieldnames=names)
            writer.writeheader()
            writer.writerows(merged)
    except Exception:
        output_path.unlink(missing_ok=True)
        raise
    return MergeResult(output_path, len(merged), matched, env_count, duplicates)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("eit", type=Path)
    parser.add_argument("labcontrol", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--env", type=Path)
    parser.add_argument("--offset", type=float, default=0, help="Sekunden, die zur LabControl-Zeit addiert werden.")
    parser.add_argument("--columns", nargs="+", default=DEFAULT_LAB_COLUMNS)
    args = parser.parse_args()
    try:
        result = merge_csv(args.eit, args.labcontrol, args.output, env_path=args.env,
                           lab_columns=tuple(args.columns), labcontrol_offset_s=args.offset)
    except (OSError, ValueError, csv.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"{result.path} · {result.matched_frames}/{result.frames} EIT-Frames mit LabControl")


if __name__ == "__main__":
    main()
