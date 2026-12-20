from __future__ import annotations

import csv
import tkinter as tk
from dataclasses import dataclass
from datetime import datetime
from math import atan2, cos, degrees, fsum, hypot, isfinite, nan, pi, sin
from pathlib import Path
from tkinter import ttk

from matplotlib.backends.backend_tkagg import FigureCanvasTkAgg
from matplotlib.figure import Figure

from .acquisition import ADJACENT_PAIRS, ELECTRODES_PER_RING

RING_COLORS = {1: "#146a80", 2: "#a05723"}


@dataclass(frozen=True)
class ViewFrame:
    ring: int
    cycle: int
    frequency_hz: float
    time_unix_s: float
    channels: tuple[complex | None, ...]

    @classmethod
    def from_row(cls, row: dict) -> ViewFrame:
        ring = int(row["ring_id"])
        frequency = float(row["excitation_freq_hz"])
        start = float(row["frame_start_unix_s"])
        duration = float(row["frame_duration_s"])
        if ring not in RING_COLORS or frequency <= 0 or duration < 0:
            raise ValueError("Ungültiger Ring, Frequenzwert oder Messdauer.")
        if not all(map(isfinite, (frequency, start, duration))):
            raise ValueError("Ungültige Frequenz oder Frame-Zeit.")
        channels = []
        for index in range(1, len(ADJACENT_PAIRS) + 1):
            re = row[f"z_re_{index:02}_ohm"]
            im = row[f"z_im_{index:02}_ohm"]
            value = complex(float(re), float(im)) if re not in ("", None) and im not in ("", None) else None
            channels.append(value if value is not None and isfinite(value.real) and isfinite(value.imag) else None)
        return cls(ring, int(row["cycle_id"]), frequency, start + duration / 2, tuple(channels))

    @property
    def mean_magnitude(self) -> float:
        if any(value is None for value in self.channels):
            return nan
        return fsum(hypot(value.real, value.imag) for value in self.channels) / len(self.channels)


def read_frames(path: Path) -> list[ViewFrame]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        frames = []
        for row in reader:
            try:
                frames.append(ViewFrame.from_row(row))
            except (KeyError, ValueError, TypeError) as exc:
                raise ValueError(f"{path.name}, Zeile {reader.line_num} enthält keinen gültigen EIT-Frame.") from exc
    if not frames:
        raise ValueError("Die Datei enthält keine EIT-Frames.")
    return frames


class RingView(ttk.LabelFrame):
    def __init__(self, parent: ttk.Frame, ring: int):
        super().__init__(parent, text=f"Ring {ring}", padding=(8, 6, 8, 8))
        self.ring = ring
        header = ttk.Frame(self)
        header.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 3))
        self.diagram = tk.Canvas(header, width=108, height=105, background="#ffffff", highlightthickness=0)
        self.diagram.pack(side="left", padx=(0, 6))
        details = ttk.Frame(header)
        details.pack(side="left")
        self.summary = ttk.Label(details, text="Warte auf Messwerte", style=f"Ring{ring}.TLabel")
        self.summary.pack(anchor="w", pady=(0, 6))
        ttk.Label(details, text="Strom", style="Ring1.TLabel").pack(anchor="w")
        ttk.Label(details, text="Potential", style="Ring2.TLabel").pack(anchor="w")
        self.table = ttk.Treeview(
            self, columns=("channel", "current", "potential", "value"), show="headings", height=7,
        )
        for key, title, width in (
            ("channel", "Kanal", 50), ("current", "Strom", 68),
            ("potential", "Potential", 75), ("value", "|Z| [Ω]", 90),
        ):
            self.table.heading(key, text=title)
            self.table.column(key, width=width, minwidth=44, anchor="e" if key == "value" else "center")
        self.table.tag_configure("missing", foreground="#778797")
        self.table.grid(row=1, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(self, orient="vertical", command=self.table.yview)
        scrollbar.grid(row=1, column=1, sticky="ns")
        self.table.configure(yscrollcommand=scrollbar.set)
        offset = (ring - 1) * ELECTRODES_PER_RING
        for index, electrodes in enumerate(ADJACENT_PAIRS, start=1):
            a, b, c, d = (item + offset for item in electrodes)
            self.table.insert("", "end", iid=str(index), values=(index, f"S{a}–S{b}", f"S{c}–S{d}", "—"))
        self.table.bind("<<TreeviewSelect>>", self.show_electrodes)
        self.show_electrodes()
        self.columnconfigure(0, weight=1)
        self.rowconfigure(1, weight=1)

    def show_electrodes(self, _event=None) -> None:
        selected = self.table.selection()
        current_a, current_b, potential_a, potential_b = ADJACENT_PAIRS[int(selected[0]) - 1 if selected else 0]
        current_color, potential_color = "#146a80", "#a05723"
        self.diagram.delete("all")
        self.diagram.create_oval(23, 23, 85, 85, outline="#adbdc9")
        for index in range(ELECTRODES_PER_RING):
            number = index + 1
            angle = index * 2 * pi / ELECTRODES_PER_RING - pi / 2
            dx, dy = cos(angle), sin(angle)
            x, y = 54 + 31 * dx, 54 + 31 * dy
            color = "#adbdc9"
            if number in (current_a, current_b):
                color = current_color
            elif number in (potential_a, potential_b):
                color = potential_color
            self.diagram.create_oval(x-4, y-4, x+4, y+4, fill=color, outline="")
            label = number + (self.ring - 1) * ELECTRODES_PER_RING
            self.diagram.create_text(54 + 43 * dx, 54 + 43 * dy, text=f"S{label}", fill="#24394d")

    def show(self, frame: ViewFrame | None, metric: str) -> None:
        self.table.heading("value", text=metric)
        if frame is None:
            self.summary.configure(text="Warte auf Messwerte")
            channels = (None,) * len(ADJACENT_PAIRS)
        else:
            channels = frame.channels
            count = sum(value is not None for value in channels)
            time_label = datetime.fromtimestamp(frame.time_unix_s).strftime("%H:%M:%S")
            self.summary.configure(text=f"{count}/{len(channels)} gültig · Zyklus {frame.cycle}\n{time_label}")
        convert = {
            "|Z| [Ω]": abs,
            "Re(Z) [Ω]": lambda z: z.real,
            "Im(Z) [Ω]": lambda z: z.imag,
            "Phase [°]": lambda z: degrees(atan2(z.imag, z.real)),
        }[metric]
        for index, value in enumerate(channels, start=1):
            self.table.set(str(index), "value", "—" if value is None else f"{convert(value):.5g}")
            self.table.item(str(index), tags=("missing",) if value is None else ())


class LiveView(ttk.Frame):
    def __init__(self, parent: ttk.Frame):
        super().__init__(parent)
        self.origin: float | None = None
        self.frames: dict[float, dict[int, ViewFrame]] = {}
        self.series: dict[float, dict[int, list[tuple[float, float]]]] = {}
        self.frequency_by_label: dict[str, float] = {}
        self.frequency = tk.StringVar()
        self.metric = tk.StringVar(value="|Z| [Ω]")

        selectors = ttk.Frame(self)
        selectors.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 8))
        ttk.Label(selectors, text="Anzeigefrequenz [kHz]").pack(side="left")
        self.frequency_box = ttk.Combobox(selectors, textvariable=self.frequency, width=11, state="readonly")
        self.frequency_box.pack(side="left", padx=(5, 14))
        self.frequency_box.bind("<<ComboboxSelected>>", self.redraw)
        metric_box = ttk.Combobox(
            selectors, textvariable=self.metric, values=("|Z| [Ω]", "Re(Z) [Ω]", "Im(Z) [Ω]", "Phase [°]"),
            width=11, state="readonly",
        )
        metric_box.pack(side="left")
        metric_box.bind("<<ComboboxSelected>>", self.redraw)

        self.rings = {ring: RingView(self, ring) for ring in RING_COLORS}
        for ring, table in self.rings.items():
            table.grid(row=1, column=ring - 1, sticky="nsew", padx=(0, 7) if ring == 1 else (0, 0))

        figure = Figure(figsize=(5, 3), dpi=100, layout="constrained", facecolor="#ffffff")
        self.axes = figure.add_subplot()
        self.axes.set_xlabel("Zeit seit erstem Frame [s]")
        self.axes.set_ylabel("Mittlerer |Z| [Ω]")
        self.axes.grid(color="#e1e9ef", linewidth=0.7)
        self.lines = {}
        for ring, color in RING_COLORS.items():
            self.lines[ring], = self.axes.plot([], [], "o-", color=color, markersize=3, label=f"Ring {ring}")
        self.axes.legend(loc="best")
        self.canvas = FigureCanvasTkAgg(figure, master=self)
        self.canvas.get_tk_widget().grid(row=2, column=0, columnspan=2, sticky="nsew", pady=(8, 0))
        self.columnconfigure((0, 1), weight=1, uniform="rings")
        self.rowconfigure(1, weight=2)
        self.rowconfigure(2, weight=1)
        self.redraw()

    def reset(self, frequencies_hz=()) -> None:
        self.origin = None
        self.frames.clear()
        self.series.clear()
        self.frequency_by_label.clear()
        self._set_frequencies(frequencies_hz)
        self.frequency.set(next(iter(self.frequency_by_label), ""))
        self.redraw()

    def _set_frequencies(self, frequencies_hz) -> None:
        for frequency in frequencies_hz:
            self.frequency_by_label[f"{frequency / 1000:.12g}"] = frequency
        self.frequency_box.configure(values=list(self.frequency_by_label))

    def append(self, frame: ViewFrame, *, redraw: bool = True) -> None:
        if frame.frequency_hz not in self.frequency_by_label.values():
            self._set_frequencies((frame.frequency_hz,))
        if self.origin is None:
            self.origin = frame.time_unix_s
        self.frames.setdefault(frame.frequency_hz, {})[frame.ring] = frame
        self.series.setdefault(frame.frequency_hz, {}).setdefault(frame.ring, []).append(
            (frame.time_unix_s - self.origin, frame.mean_magnitude)
        )
        if not self.frequency.get():
            self.frequency.set(next(iter(self.frequency_by_label)))
        if redraw and self.frequency_by_label.get(self.frequency.get()) == frame.frequency_hz:
            self.redraw()

    def redraw(self, _event=None) -> None:
        frequency = self.frequency_by_label.get(self.frequency.get())
        frames = self.frames.get(frequency, {})
        values = self.series.get(frequency, {})
        for ring, view in self.rings.items():
            view.show(frames.get(ring), self.metric.get())
            points = values.get(ring, ())
            x, y = zip(*points) if points else ([], [])
            self.lines[ring].set_data(x, y)
        self.axes.set_autoscale_on(True)
        self.axes.relim()
        self.axes.autoscale_view()
        if not values:
            self.axes.set(xlim=(0, 1), ylim=(0, 1))
        self.canvas.draw_idle()
