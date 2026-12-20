from __future__ import annotations

import json
import os
import re
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator, Optional, Sequence, Tuple

if os.name == "nt":
    import msvcrt
else:
    import fcntl

ENV_RE = re.compile(
    r"^ENV\s+T=([-+]?\d+(?:\.\d+)?)\s+RH=([-+]?\d+(?:\.\d+)?)$"
)

# ADMX sample format seen in the real terminal output:
# 0,5.532045e+03,1.714710e+03
MEASUREMENT_RE = re.compile(
    r"^"
    r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)"
    r","
    r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)"
    r","
    r"([-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?)"
    r"$"
)


def extract_measurements(
    text: str,
    mode: str,
) -> list[dict[str, Any]]:
    """
    Parse ADMX measurement lines.

    normal:
        index,value1,value2

    sweep:
        frequency,value1,value2
    """

    if mode not in {"normal", "sweep"}:
        raise ValueError(
            f"Unbekannter Messmodus: {mode}"
        )

    measurements: list[dict[str, Any]] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()

        if not line:
            continue

        match = MEASUREMENT_RE.match(line)

        if not match:
            continue

        first = float(match.group(1))
        value1 = float(match.group(2))
        value2 = float(match.group(3))

        if mode == "normal":
            measurements.append(
                {
                    "index": int(first),
                    "values": [
                        value1,
                        value2,
                    ],
                }
            )

        else:  # sweep
            measurements.append(
                {
                    "frequency": first,
                    "values": [
                        value1,
                        value2,
                    ],
                }
            )

    return measurements

def extract_environment_values(text: str) -> Optional[Tuple[float, float]]:
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = ENV_RE.match(line)
        if match:
            return float(match.group(1)), float(match.group(2))
    return None


@dataclass
class JsonLogger:
    path: Path
    _active_runs: list[dict[str, Any]] | None = field(default=None, init=False, repr=False, compare=False)

    @property
    def _pending_path(self) -> Path:
        return self.path.with_suffix(self.path.suffix + ".pending.jsonl")

    @contextmanager
    def _lock_archive(self) -> Iterator[None]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        with lock_path.open("a+b") as lock:
            try:
                if os.name == "nt":
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise RuntimeError(f"Das Rohlog ist bereits in Benutzung: {self.path}") from exc
            yield

    @contextmanager
    def batch(self) -> Iterator[JsonLogger]:
        """Keep runs on disk during acquisition and update the JSON archive once."""
        with self._lock_archive():
            data = self._load()
            self._recover_pending(data["runs"])
            logger = JsonLogger(self.path)
            logger._active_runs = data["runs"]
            try:
                yield logger
            finally:
                logger._active_runs = None
                if self._pending_path.exists():
                    self._recover_pending(data["runs"])
                    self._save(data)
                    self._pending_path.unlink()

    def _recover_pending(self, runs: list[dict[str, Any]]) -> None:
        if not self._pending_path.exists():
            return
        archived_ids = {
            run_id for run in runs if isinstance(run, dict) and isinstance(run_id := run.get("run_id"), str)
        }
        with self._pending_path.open("r+b") as pending:
            while line := pending.readline():
                if not line.endswith(b"\n"):
                    # Preserve complete records after an interrupted final write.
                    pending.truncate(pending.tell() - len(line))
                    break
                run = json.loads(line)
                run_id = run["run_id"]
                if run_id not in archived_ids:
                    runs.append(run)
                    archived_ids.add(run_id)

    def _append_pending(self, run: dict[str, Any]) -> str:
        runs = self._active_runs
        assert runs is not None
        run_id = self._next_run_id(run["pattern"], runs)
        run["run_id"] = run_id
        line = (json.dumps(run, ensure_ascii=False) + "\n").encode("utf-8")
        with self._pending_path.open("ab") as pending:
            pending.write(line)
            pending.flush()
            os.fsync(pending.fileno())
        runs.append(run)
        return run_id

    def _load(self) -> dict[str, Any]:
        if not self.path.exists() or self.path.stat().st_size == 0:
            return {"runs": []}

        try:
            with self.path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as exc:
            raise RuntimeError(f"JSON-Datei kann nicht gelesen werden: {self.path}") from exc

        if not isinstance(data, dict):
            raise RuntimeError("Ungültiges JSON-Format: Root muss ein Objekt sein.")

        runs = data.get("runs")
        if runs is None:
            data["runs"] = []
        elif not isinstance(runs, list):
            raise RuntimeError("Ungültiges JSON-Format: 'runs' muss eine Liste sein.")

        return data

    def _next_run_id(self, pattern: str, runs: Sequence[dict[str, Any]]) -> str:
        prefix = f"{pattern}_"
        max_id = -1

        for run in runs:
            run_id = run.get("run_id") if isinstance(run, dict) else None
            if not isinstance(run_id, str) or not run_id.startswith(prefix):
                continue

            suffix = run_id[len(prefix):]
            if suffix.isdigit():
                max_id = max(max_id, int(suffix))

        return f"{pattern}_{max_id + 1}"

    def write_run(
        self,
        *,
        pattern: str,
        measurement_mode: str,
        start_timestamp: str,
        end_timestamp: str,
        measurements: Sequence[dict[str, Any]],
        metadata: Optional[dict[str, Any]] = None,
    ) -> str:
        run: dict[str, Any] = {
            "pattern": pattern,
            "measurement_mode": measurement_mode,
            "start_timestamp": start_timestamp,
            "end_timestamp": end_timestamp,
            "measurements": list(measurements),
        }

        if metadata is not None:
            run["metadata"] = metadata

        if self._active_runs is not None:
            return self._append_pending(run)
        with self.batch() as logger:
            return logger._append_pending(run)

    def _save(self, data: dict[str, Any]) -> None:
        tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
        with tmp_path.open("w", encoding="utf-8") as f:
            json.dump(data, f, indent=2, ensure_ascii=False)
            f.write("\n")
            f.flush()
            os.fsync(f.fileno())

        tmp_path.replace(self.path)
