from __future__ import annotations

import os
import re
import shutil
import sys
import tempfile
import tkinter as tk
from collections.abc import Callable
from contextlib import ExitStack
from datetime import datetime
from math import isfinite
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from tkinter import filedialog, ttk
from uuid import uuid4

from serial.tools import list_ports

from .acquisition import (
    ELECTRODES_PER_RING,
    SETTINGS,
    AcquisitionStopped,
    MeasurementSettings,
    measure_single_impedance,
    read_environment,
)
from .calibration import (
    AUTORANGE_GAINS,
    CALIBRATION_PROFILE_DIR,
    CalibrationProfile,
    GainState,
    apply_calibration_profile,
    common_profile_gains,
    enable_autorange,
    load_calibration_frequencies,
    read_calibration_file,
    read_gain_state,
    set_fixed_gains,
    validate_frequencies,
)
from .experiment import (
    AUTO_DURATION_SECONDS,
    AUTO_FRAME_OUTPUT_DIRECTORY,
    AUTO_FREQUENCY_FILE,
    AUTO_WAIT_SECONDS,
    run_automatic_measurements,
)
from .gui_live import LiveView, ViewFrame, read_frames
from .logging_utils import JsonLogger
from .merge_data import DEFAULT_LAB_COLUMNS, merge_csv
from .paths import BUNDLED_ROOT, PROJECT_ROOT
from .patterns import ADJACENT, OPPOSITE
from .protocol import SerialBridge, SerialConfig


DEVICE_GAIN = "Geräteeinstellung"
PROFILE_GAIN = "Profil-Automatik"
AUTORANGE_GAIN = "ADMX-Autorange"
DURATION_LIMIT = "Dauer [s]"
CYCLE_LIMIT = "Zyklen"
MANUAL_STOP_LIMIT = "Bis Stopp"


def profile_for_experiment(selected: CalibrationProfile | None, frequencies: list[float]) -> CalibrationProfile:
    if selected is None:
        files = sorted(CALIBRATION_PROFILE_DIR.glob("*.json"))
        if not files:
            raise RuntimeError("Kein Kalibrierprofil gefunden. Bitte unter Kalibrierung eine Datei wählen.")
        if len(files) == 1:
            selected = read_calibration_file(files[0])
        else:
            compatible = []
            for path in files:
                try:
                    profile = read_calibration_file(path)
                except RuntimeError:
                    continue
                if common_profile_gains(profile, frequencies):
                    compatible.append(profile)
            if len(compatible) != 1:
                raise RuntimeError("Kein eindeutiges passendes Kalibrierprofil gefunden. Bitte eine Datei wählen.")
            selected = compatible[0]
    missing = [frequency for frequency in frequencies if frequency not in selected.frequencies]
    if missing:
        values = ", ".join(f"{frequency:g}" for frequency in missing)
        raise RuntimeError(f"Profil {selected.path.name} enthält keine Kalibrierung für {values} kHz.")
    if not common_profile_gains(selected, frequencies):
        raise RuntimeError(f"Profil {selected.path.name} enthält keinen gemeinsamen Gain für alle Messfrequenzen.")
    return selected


class ExperimentWindow:
    def __init__(self, root: tk.Tk, bridge_factory=SerialBridge):
        self.root = root
        self.bridge_factory = bridge_factory
        self.bridge: SerialBridge | None = None
        self.selected_profile: CalibrationProfile | None = None
        self.loaded_profile: CalibrationProfile | None = None
        self.gain_state: GainState | None = None
        self.job: str | None = None
        self.stop_requested = Event()
        self.events = SimpleQueue()
        self.closing = False

        self.port = tk.StringVar()
        self.experiment_id = tk.StringVar()
        self.fill_id = tk.StringVar()
        self.analyte = tk.StringVar()
        self.duration = tk.StringVar(value=f"{AUTO_DURATION_SECONDS:g}")
        self.cycles = tk.StringVar(value="5")
        self.run_limit = tk.StringVar(value=DURATION_LIMIT)
        self.cycle_target: int | None = None
        self.pause = tk.StringVar(value=f"{AUTO_WAIT_SECONDS:g}")
        self.record_environment = tk.BooleanVar(value=False)
        self.include_opposite = tk.BooleanVar(value=False)
        self.environment_status = tk.StringVar()
        self.frequency_text = tk.StringVar()
        self.output = tk.StringVar(value=str(AUTO_FRAME_OUTPUT_DIRECTORY))
        self.voltage_gain = tk.StringVar()
        self.current_gain = tk.StringVar()
        self.gain_mode = tk.StringVar(value=DEVICE_GAIN)
        self.connection_text = tk.StringVar(value="Getrennt")
        self.profile_text = tk.StringVar(value="Keine Datei ausgewählt")
        self.calibration_text = tk.StringVar(value="Kalibrierstatus ungeprüft")
        self.status = tk.StringVar(value="COM-Port auswählen und ADMX2001 verbinden.")
        self.frame_status = tk.StringVar()
        self.single_frequency = tk.StringVar(value="1")
        self.single_electrodes = tuple(tk.StringVar(value=f"S{electrode}") for electrode in (1, 2, 3, 4))
        self.single_selection = tk.StringVar()
        self.single_result = tk.StringVar()
        self.magnitude = tk.StringVar()
        self.average = tk.StringVar(value=str(MeasurementSettings().average))
        self.admx_delay = tk.StringVar()
        self.mux_settle = tk.StringVar(value="0")

        root.title("EIT-Messplatz")
        screen_width, screen_height = root.winfo_screenwidth(), root.winfo_screenheight()
        width, height = min(1180, int(screen_width * .95)), min(800, int(screen_height * .87))
        root.minsize(min(790, width), min(430, height))
        root.geometry(f"{width}x{height}")
        root.configure(background="#ecf1f5")
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._style()
        self._build()
        self._new_id()
        self.refresh_ports()
        try:
            self.frequency_text.set(self._format_frequencies(load_calibration_frequencies(AUTO_FREQUENCY_FILE)))
            self.update_frequency_options()
        except RuntimeError as exc:
            self.status.set(str(exc))
        self.update_controls()
        root.after(100, self.poll)

    def _style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=("Segoe UI", 10), background="#ffffff", foreground="#24394d")
        style.configure("TButton", padding=(9, 5))
        style.configure("Start.TButton", background="#196d80", foreground="#ffffff")
        style.map("Start.TButton", background=[("disabled", "#dce6ea"), ("active", "#0f596e")],
                  foreground=[("disabled", "#627687")])
        style.configure("Header.TFrame", background="#20364d")
        style.configure("Header.TLabel", background="#20364d", foreground="#ffffff", font=("Segoe UI", 13, "bold"))
        style.configure("Connection.TLabel", background="#20364d", foreground="#dfebef")
        style.configure("Ring1.TLabel", foreground="#146a80")
        style.configure("Ring2.TLabel", foreground="#a05723")
        style.configure("Treeview", rowheight=23, fieldbackground="#ffffff", background="#ffffff")
        style.configure("Treeview.Heading", background="#e6edf2")

    def _build(self) -> None:
        header = ttk.Frame(self.root, style="Header.TFrame", padding=(16, 11))
        header.grid(row=0, column=0, columnspan=2, sticky="ew")
        ttk.Label(header, text="EIT-Messplatz", style="Header.TLabel").pack(side="left")
        ttk.Label(header, textvariable=self.connection_text, style="Connection.TLabel").pack(side="right")
        ttk.Label(header, textvariable=self.environment_status, style="Connection.TLabel").pack(side="right", padx=14)

        sidebar = ttk.Frame(self.root)
        sidebar.grid(row=1, column=0, sticky="nsew", padx=10, pady=10)
        sidebar.columnconfigure(0, weight=1)
        sidebar.rowconfigure(0, weight=1)
        canvas = tk.Canvas(sidebar, background="white", highlightthickness=0, height=1)
        canvas.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(sidebar, orient="vertical", command=canvas.yview)
        scrollbar.grid(row=0, column=1, sticky="ns")
        canvas.configure(yscrollcommand=scrollbar.set)
        form = ttk.Frame(canvas, padding=10)
        window = canvas.create_window(0, 0, window=form, anchor="nw")

        def resize_form(_event=None):
            canvas.configure(scrollregion=canvas.bbox(window))

        def scroll_form(event):
            widget = self.root.winfo_containing(event.x_root, event.y_root)
            while widget is not None and widget != canvas:
                widget = getattr(widget, "master", None)
            if widget == canvas and canvas.yview() != (0.0, 1.0):
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")
                return "break"

        form.bind("<Configure>", resize_form)
        canvas.bind("<Configure>", lambda event: canvas.itemconfigure(window, width=event.width))
        self.root.bind("<MouseWheel>", scroll_form, add=True)
        self.settings_canvas = canvas
        form.columnconfigure(1, weight=1)
        connection = ttk.LabelFrame(form, text="Verbindung", padding=8)
        connection.grid(row=0, column=0, columnspan=3, sticky="ew")
        self.port_box = ttk.Combobox(connection, textvariable=self.port, state="readonly", width=9)
        self.port_box.grid(row=0, column=0, sticky="ew")
        self.refresh_button = ttk.Button(connection, text="Ports suchen", command=self.refresh_ports)
        self.refresh_button.grid(row=0, column=1, padx=4)
        self.connect_button = ttk.Button(connection, text="Verbinden", command=self.connect)
        self.connect_button.grid(row=0, column=2)
        connection.columnconfigure(0, weight=1)

        calibration = ttk.LabelFrame(form, text="Kalibrierung", padding=8)
        calibration.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        ttk.Label(calibration, textvariable=self.profile_text, wraplength=275).grid(
            row=0, column=0, columnspan=3, sticky="w",
        )
        self.profile_button = ttk.Button(calibration, text="Datei wählen", command=self.choose_profile)
        self.profile_button.grid(row=1, column=0, sticky="w", pady=4)
        self.load_button = ttk.Button(calibration, text="Profil in ADMX laden", command=self.load_profile)
        self.load_button.grid(row=1, column=1, columnspan=2, sticky="e", pady=4)
        ttk.Label(calibration, textvariable=self.calibration_text, wraplength=275).grid(
            row=2, column=0, columnspan=3, sticky="w",
        )
        gain_controls = ttk.Frame(calibration)
        gain_controls.grid(row=3, column=0, columnspan=3, sticky="ew", pady=(4, 0))
        ttk.Label(gain_controls, text="Gain V / I").pack(side="left")
        self.gain_voltage_box = ttk.Combobox(
            gain_controls, textvariable=self.voltage_gain, values=("0", "1", "2", "3"), state="readonly", width=3,
        )
        self.gain_current_box = ttk.Combobox(
            gain_controls, textvariable=self.current_gain, values=("0", "1", "2", "3"), state="readonly", width=3,
        )
        self.gain_voltage_box.pack(side="left", padx=(5, 2))
        self.gain_current_box.pack(side="left", padx=2)
        self.gain_button = ttk.Button(gain_controls, text="Setzen", command=self.set_gains)
        self.gain_button.pack(side="right")
        mode_controls = ttk.Frame(calibration)
        mode_controls.grid(row=4, column=0, columnspan=3, sticky="ew", pady=(6, 0))
        ttk.Label(mode_controls, text="Gain im Versuch").pack(side="left", padx=(0, 6))
        self.gain_mode_box = ttk.Combobox(
            mode_controls, textvariable=self.gain_mode, values=(DEVICE_GAIN, PROFILE_GAIN, AUTORANGE_GAIN),
            state="readonly", width=19,
        )
        self.gain_mode_box.pack(side="right", fill="x", expand=True)

        fields = ttk.LabelFrame(form, text="Versuch", padding=8)
        fields.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(8, 0))
        fields.columnconfigure(1, weight=1)
        self.entries = []
        for row, label, var in (
            (0, "Versuchs-ID", self.experiment_id), (1, "Füllungs-ID", self.fill_id), (2, "Prüfgas", self.analyte),
            (4, "Zykluspause [s]", self.pause),
        ):
            ttk.Label(fields, text=label).grid(row=row, column=0, sticky="w", pady=2, padx=(0, 6))
            entry = ttk.Entry(fields, textvariable=var, width=19)
            entry.grid(row=row, column=1, sticky="ew", pady=2)
            self.entries.append(entry)
        self.run_limit_box = ttk.Combobox(
            fields, textvariable=self.run_limit, values=(DURATION_LIMIT, CYCLE_LIMIT, MANUAL_STOP_LIMIT),
            state="readonly", width=12,
        )
        self.run_limit_box.grid(row=3, column=0, sticky="w", padx=(0, 6), pady=2)
        self.run_limit_value = ttk.Entry(fields, textvariable=self.duration, width=19)
        self.run_limit_value.grid(row=3, column=1, sticky="ew", pady=2)
        self.entries.append(self.run_limit_value)
        self.run_limit_box.bind("<<ComboboxSelected>>", self.update_run_limit)
        self.new_id_button = ttk.Button(fields, text="Neu", command=self._new_id)
        self.new_id_button.grid(row=0, column=2, padx=(4, 0))
        ttk.Label(fields, text="Messfrequenzen [kHz]").grid(row=5, column=0, columnspan=3, sticky="w", pady=(5, 0))
        frequency_entry = ttk.Entry(fields, textvariable=self.frequency_text, width=29)
        frequency_entry.grid(row=6, column=0, columnspan=3, sticky="ew", pady=2)
        frequency_entry.bind("<FocusOut>", self.update_frequency_options)
        self.entries.append(frequency_entry)
        self.frequency_button = ttk.Button(fields, text="JSON-Liste öffnen", command=self.choose_frequency_file)
        self.frequency_button.grid(row=7, column=0, columnspan=2, sticky="w")
        self.output_button = ttk.Button(fields, text="CSV-Ordner", command=self.choose_output)
        self.output_button.grid(row=7, column=2, sticky="e")
        ttk.Label(fields, textvariable=self.output, wraplength=275).grid(
            row=8, column=0, columnspan=3, sticky="w", pady=(4, 0),
        )
        sensors = ttk.Frame(fields)
        sensors.grid(row=9, column=0, columnspan=3, sticky="ew", pady=(5, 0))
        self.environment_check = ttk.Checkbutton(
            sensors, text="Temp. und Feuchte speichern", variable=self.record_environment,
        )
        self.environment_check.pack(side="left")
        self.environment_button = ttk.Button(sensors, text="Sensoren prüfen", command=self.check_environment)
        self.environment_button.pack(side="right", padx=(4, 0))
        self.opposite_check = ttk.Checkbutton(
            fields, text="Adjacent + Opposite messen", variable=self.include_opposite,
        )
        self.opposite_check.grid(row=10, column=0, columnspan=3, sticky="w", pady=(5, 0))

        actions = ttk.Frame(sidebar, padding=(8, 6))
        actions.grid(row=1, column=0, columnspan=2, sticky="ew")
        actions.columnconfigure(0, weight=1)
        self.start_button = ttk.Button(actions, text="Versuch starten", style="Start.TButton", command=self.start_experiment)
        self.start_button.grid(row=0, column=0, sticky="ew", padx=(0, 4))
        self.stop_button = ttk.Button(actions, text="Stopp", command=self.stop)
        self.stop_button.grid(row=0, column=1, sticky="ew")
        self.replay_button = ttk.Button(actions, text="EIT-CSV ansehen", command=self.choose_csv)
        self.replay_button.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(4, 0))
        self.tabs = ttk.Notebook(self.root)
        self.tabs.grid(row=1, column=1, sticky="nsew", padx=(0, 10), pady=10)
        self.live = LiveView(self.tabs)
        self.tabs.add(self.live, text="Versuchsansicht", padding=(7, 2))
        self.build_single_measurement_tab()
        self.build_measurement_settings_tab()
        self.build_merge_tab()
        full_labels = ("Versuchsansicht", "Einzelmessung", "Messparameter", "Abgleich")
        short_labels = ("Versuch", "Einzel", "Parameter", "Abgleich")

        def resize_tabs(event):
            labels = short_labels if event.width < 500 else full_labels
            for tab, label in zip(self.tabs.tabs(), labels):
                if self.tabs.tab(tab, "text") != label:
                    self.tabs.tab(tab, text=label)

        self.tabs.bind("<Configure>", resize_tabs, add=True)

        footer = ttk.Frame(self.root, padding=(12, 6))
        footer.grid(row=2, column=0, columnspan=2, sticky="ew")
        status_label = ttk.Label(footer, textvariable=self.status)
        frame_label = ttk.Label(footer, textvariable=self.frame_status)
        for label in (status_label, frame_label):
            label.pack(anchor="w")

        def wrap_footer(event):
            for label in (status_label, frame_label):
                label.configure(wraplength=max(1, event.width - 24))

        footer.bind("<Configure>", wrap_footer)
        self.root.columnconfigure(1, weight=1)
        self.root.rowconfigure(1, weight=1)
        self.root.update_idletasks()
        canvas.configure(width=form.winfo_reqwidth())

    def build_merge_tab(self) -> None:
        panel = ttk.Frame(self.tabs, padding=12)
        self.tabs.add(panel, text="Abgleich")
        panel.columnconfigure(1, weight=1)
        self.merge_eit = tk.StringVar()
        self.merge_labcontrol = tk.StringVar()
        self.merge_env = tk.StringVar()
        self.merge_auto_env = ""
        self.merge_columns = tk.StringVar(value=", ".join(DEFAULT_LAB_COLUMNS))
        self.merge_offset = tk.StringVar(value="0")
        for row, (label, variable) in enumerate((
            ("EIT-CSV", self.merge_eit), ("LabControl-CSV", self.merge_labcontrol), ("ENV-CSV (optional)", self.merge_env),
        )):
            ttk.Label(panel, text=label).grid(row=row, column=0, sticky="w", padx=(0, 8), pady=4)
            ttk.Entry(panel, textvariable=variable).grid(row=row, column=1, sticky="ew", pady=4)
            ttk.Button(panel, text="Wählen", command=lambda var=variable: self.choose_merge_file(var)).grid(
                row=row, column=2, padx=(6, 0), pady=4,
            )
        ttk.Label(panel, text="LabControl-Spalten").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(panel, textvariable=self.merge_columns).grid(row=3, column=1, columnspan=2, sticky="ew", pady=4)
        ttk.Label(panel, text="Zeitversatz [s]").grid(row=4, column=0, sticky="w", pady=4)
        ttk.Entry(panel, textvariable=self.merge_offset, width=8).grid(row=4, column=1, sticky="w", pady=4)
        ttk.Label(panel, text="Der Zeitversatz wird zur LabControl-Zeit addiert.").grid(
            row=5, column=0, columnspan=3, sticky="w", pady=(0, 10),
        )
        self.merge_button = ttk.Button(panel, text="Zusammenführen und speichern", style="Start.TButton",
                                       command=self.start_merge)
        self.merge_button.grid(row=6, column=0, columnspan=3, sticky="w")

    def choose_merge_file(self, variable: tk.StringVar) -> None:
        name = filedialog.askopenfilename(parent=self.root, initialdir=PROJECT_ROOT / "data",
                                          filetypes=[("CSV/TSV", "*.csv *.tsv")])
        if name:
            variable.set(name)
            if variable is self.merge_env:
                self.merge_auto_env = ""
            if variable is self.merge_eit and self.merge_env.get().strip() in ("", self.merge_auto_env):
                path = Path(name)
                companion = path.with_name(f"env_{path.name.removeprefix('eit_')}")
                self.merge_auto_env = str(companion) if path.name.startswith("eit_") and companion.is_file() else ""
                self.merge_env.set(self.merge_auto_env)

    def start_merge(self) -> None:
        if self.job is not None:
            return
        eit, lab, env = (value.get().strip() for value in (self.merge_eit, self.merge_labcontrol, self.merge_env))
        if not eit or not lab:
            self.status.set("Bitte EIT- und LabControl-Datei auswählen.")
            return
        try:
            offset = float(self.merge_offset.get().strip().replace(",", "."))
        except ValueError:
            self.status.set("Bitte den Zeitversatz als Zahl eingeben, z. B. 0 oder -1,5.")
            return
        columns = tuple(column.strip() for column in self.merge_columns.get().split(",") if column.strip())
        path = Path(eit)
        output = filedialog.asksaveasfilename(
            parent=self.root, initialdir=path.parent, initialfile=f"{path.stem}_abgleich.csv",
            defaultextension=".csv", filetypes=[("CSV", "*.csv")], confirmoverwrite=False,
        )
        if output:
            self.run_job("merge", "Zeitstempel werden abgeglichen …", lambda: merge_csv(
                path, Path(lab), Path(output), env_path=Path(env) if env else None,
                lab_columns=columns, labcontrol_offset_s=offset,
            ))

    def build_single_measurement_tab(self) -> None:
        panel = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(panel, text="Einzelmessung")
        settings = ttk.LabelFrame(panel, text="Messpunkt", padding=(12, 8))
        settings.pack(anchor="nw", fill="x")
        ttk.Label(settings, text="Frequenz [kHz]").grid(row=0, column=0, sticky="w", padx=(0, 12))
        self.single_frequency_box = ttk.Combobox(settings, textvariable=self.single_frequency, width=12)
        self.single_frequency_box.grid(row=0, column=1, columnspan=2, sticky="w")
        ttk.Label(settings, text="+ (High)").grid(row=1, column=1, pady=(8, 0), sticky="w")
        ttk.Label(settings, text="− (Low)").grid(row=1, column=2, pady=(8, 0), sticky="w")
        ttk.Label(settings, text="Strompaar").grid(row=2, column=0, sticky="w")
        ttk.Label(settings, text="Spannungspaar").grid(row=3, column=0, sticky="w")
        electrodes = tuple(f"S{number}" for number in range(1, 2 * ELECTRODES_PER_RING + 1))
        self.single_electrode_boxes = []
        for index, variable in enumerate(self.single_electrodes):
            box = ttk.Combobox(settings, values=electrodes, textvariable=variable, width=7, state="readonly")
            box.grid(row=2 + index // 2, column=1 + index % 2, sticky="w", padx=(0, 8), pady=3)
            self.single_electrode_boxes.append(box)
        ttk.Label(settings, text="Ring 1 oben · S1–S8     Ring 2 unten · S9–S16").grid(
            row=4, column=0, columnspan=3, pady=(4, 8), sticky="w",
        )
        self.single_button = ttk.Button(
            settings, text="Einzelmessung starten", style="Start.TButton", command=self.start_single_measurement,
        )
        self.single_button.grid(row=5, column=0, columnspan=3, sticky="w")

        ttk.Label(panel, textvariable=self.single_selection).pack(anchor="w", pady=(16, 4))
        ttk.Label(panel, textvariable=self.single_result).pack(anchor="w")

    def build_measurement_settings_tab(self) -> None:
        panel = ttk.Frame(self.tabs, padding=16)
        self.tabs.add(panel, text="Messparameter")
        form = ttk.LabelFrame(panel, text="Einstellungen für Versuch und Einzelmessung", padding=12)
        form.pack(fill="x")
        form.columnconfigure(2, weight=1)
        fields = (
            ("Amplitude [V Spitze]", self.magnitude, "0,15–2,25 V Spitze. Leer verwendet den Gerätewert."),
            ("Mittelung [Samples]", self.average, "Anzahl der Einzelaufnahmen pro Messwert."),
            ("ADMX-Einschwingzeit [ms]", self.admx_delay, "Wartezeit bei aktiver Anregung vor der Aufnahme. Leer verwendet den Gerätewert."),
            ("MUX-Wartezeit [ms]", self.mux_settle, "Wartezeit nach Elektrodenwechsel vor dem Messbefehl."),
        )
        for row, (label, value, hint) in enumerate(fields):
            ttk.Label(form, text=label).grid(row=row, column=0, sticky="nw", pady=6)
            entry = ttk.Entry(form, textvariable=value, width=9)
            entry.grid(row=row, column=1, sticky="nw", padx=10, pady=6)
            self.entries.append(entry)
            ttk.Label(form, text=hint, wraplength=265, foreground="#536677").grid(row=row, column=2, sticky="nw", pady=6)
        ttk.Label(panel, text="Die GUI übernimmt diese Werte beim Messstart.").pack(anchor="w", pady=(10, 0))

    def measurement_settings(self) -> MeasurementSettings:
        try:
            average = int(self.average.get())
        except ValueError as exc:
            raise ValueError("Bitte für die Mittelung eine ganze Anzahl an Samples eingeben.") from exc
        try:
            magnitude = self.magnitude.get().strip().replace(",", ".")
            admx_delay = self.admx_delay.get().strip().replace(",", ".")
            mux_settle_ms = float(self.mux_settle.get().replace(",", "."))
            magnitude_vpk = float(magnitude) if magnitude else None
            admx_delay_ms = float(admx_delay) if admx_delay else None
        except ValueError as exc:
            raise ValueError("Bitte Amplitude und Wartezeiten als Zahlen eingeben.") from exc
        return MeasurementSettings(magnitude_vpk, average, admx_delay_ms, mux_settle_ms)

    def refresh_ports(self) -> None:
        ports = [item.device for item in list_ports.comports()]
        self.port_box.configure(values=ports)
        selected = self.port.get()
        if selected not in ports:
            self.port.set(ports[0] if ports else "")
        if not ports:
            self.status.set("Keine COM-Ports gefunden. Gerät anschließen und erneut suchen.")

    def _new_id(self) -> None:
        self.experiment_id.set(f"SAFE_{datetime.now():%Y%m%d_%H%M%S}_{uuid4().hex[:4]}")

    def update_run_limit(self, _event=None) -> None:
        limit = self.run_limit.get()
        if limit == MANUAL_STOP_LIMIT:
            self.run_limit_value.grid_remove()
        else:
            self.run_limit_value.configure(textvariable=self.cycles if limit == CYCLE_LIMIT else self.duration)
            self.run_limit_value.grid()

    @staticmethod
    def _format_frequencies(frequencies: list[float]) -> str:
        return " ".join(f"{value:g}" for value in frequencies)

    def frequencies(self) -> list[float]:
        values = [float(part.replace(",", ".")) for part in re.split(r"[;\s]+", self.frequency_text.get().strip()) if part]
        frequencies = validate_frequencies(values)
        if len(set(frequencies)) != len(frequencies):
            raise ValueError("Die Messfrequenzliste enthält doppelte Werte.")
        return frequencies

    def update_frequency_options(self, _event=None) -> None:
        try:
            frequencies = self.frequencies()
        except (ValueError, RuntimeError):
            frequencies = []
        self.single_frequency_box.configure(values=self._format_frequencies(frequencies).split())
        self.show_calibration()

    def choose_frequency_file(self) -> None:
        name = filedialog.askopenfilename(parent=self.root, initialdir=AUTO_FREQUENCY_FILE.parent,
                                          filetypes=[("JSON-Frequenzliste", "*.json")])
        if name:
            try:
                self.frequency_text.set(self._format_frequencies(load_calibration_frequencies(Path(name))))
                self.update_frequency_options()
            except RuntimeError as exc:
                self.status.set(str(exc))

    def choose_output(self) -> None:
        current = Path(self.output.get())
        name = filedialog.askdirectory(parent=self.root, initialdir=current if current.is_dir() else current.parent)
        if name:
            self.output.set(name)

    def choose_profile(self) -> None:
        name = filedialog.askopenfilename(parent=self.root, initialdir=CALIBRATION_PROFILE_DIR,
                                          filetypes=[("Kalibrierprofil", "*.json")])
        if not name:
            return
        try:
            profile = read_calibration_file(Path(name))
        except RuntimeError as exc:
            self.status.set(str(exc))
            return
        self.selected_profile = profile
        gains = sorted({gain for item in profile.frequencies.values() for gain in item})
        gain_text = ", ".join(f"{voltage}/{current}" for voltage, current in gains)
        self.profile_text.set(f"{profile.path.name} · {profile.name}\n{len(profile.frequencies)} Frequenzen · Gain {gain_text}")
        self.show_calibration()
        self.update_controls()

    def show_calibration(self) -> None:
        profile = self.loaded_profile
        if profile is None:
            detail = "Kalibrierstatus ungeprüft"
            profile = self.selected_profile
        else:
            detail = f"Geladen · {profile.path.name}"
        state = self.gain_state
        if state is not None and state.autorange is True:
            detail += "\nADMX-Autorange aktiv"
        elif state is not None and state.autorange is False:
            detail += f"\nFester Gain {state.gains[0]}/{state.gains[1]}"
        elif self.bridge is not None:
            detail += "\nGain-Modus ungeprüft"
        if profile is not None and state is not None:
            try:
                requested = self.frequencies()
            except (ValueError, RuntimeError):
                requested = []
            required = AUTORANGE_GAINS if state.autorange is True else {state.gains}
            missing = [frequency for frequency in requested
                       if not required.issubset(profile.frequencies.get(frequency, {}))]
            if missing:
                detail += "\nProfilabdeckung fehlt bei " + ", ".join(f"{f:g}" for f in missing) + " kHz."
        self.calibration_text.set(detail)

    def connect(self) -> None:
        if self.bridge is not None:
            self.disconnect()
            return
        port = self.port.get()
        if not port:
            self.status.set("Bitte einen COM-Port auswählen.")
            return

        def action():
            bridge = self.bridge_factory(
                SerialConfig(port, baud=int(SETTINGS["serial"]["baud"]), timeout=float(SETTINGS["serial"]["timeout"])),
                quiet=True,
            )
            try:
                bridge.start()
                reply = bridge.send_admx("*idn?", timeout=5)
                if b"ERR" in reply.upper():
                    raise RuntimeError("Das ADMX2001 hat die Identifikationsabfrage abgelehnt.")
                try:
                    state = read_gain_state(bridge)
                except RuntimeError:
                    state = None
                return bridge, state
            except Exception:
                bridge.close()
                raise

        self.run_job("connect", f"Verbinde {port} …", action)

    def disconnect(self) -> None:
        if self.bridge is not None:
            self.bridge.close()
        self.bridge = None
        self.loaded_profile = None
        self.show_gain_state(None)
        self.connection_text.set("Getrennt")
        self.environment_status.set("")
        self.status.set("Verbindung getrennt.")
        self.update_controls()

    def show_gain_state(self, state: GainState | None) -> None:
        self.gain_state = state
        self.voltage_gain.set("" if state is None else str(state.gains[0]))
        self.current_gain.set("" if state is None else str(state.gains[1]))
        self.show_calibration()

    def set_gains(self) -> None:
        bridge = self.bridge
        if bridge is None or not self.voltage_gain.get() or not self.current_gain.get():
            self.status.set("Beide Gain-Stufen auswählen.")
            return
        gains = (int(self.voltage_gain.get()), int(self.current_gain.get()))
        self.gain_state = None
        self.show_calibration()
        self.run_job("gain", "Übertrage Gain-Stufen …", lambda: set_fixed_gains(bridge, gains))

    def load_profile(self) -> None:
        bridge, profile = self.bridge, self.selected_profile
        if bridge is None or profile is None:
            return
        self.loaded_profile = None
        self.show_calibration()

        def action():
            self.transfer_profile(bridge, profile)
            return profile

        self.run_job("calibration", "Übertrage das gewählte Profil …", action)

    def transfer_profile(self, bridge: SerialBridge, profile: CalibrationProfile, *, stoppable: bool = False) -> None:
        def progress(index: int, total: int, frequency: float) -> None:
            if stoppable and self.stop_requested.is_set():
                raise AcquisitionStopped()
            self.events.put(("status", f"Lade {profile.path.name} · {index}/{total} · {frequency:g} kHz"))

        apply_calibration_profile(bridge, profile, on_progress=progress)

    def prepare_experiment_gain(
        self, bridge: SerialBridge, mode: str, frequencies: list[float],
        profile: CalibrationProfile | None, loaded: CalibrationProfile | None,
    ) -> dict:
        if self.stop_requested.is_set():
            raise AcquisitionStopped()
        if mode == PROFILE_GAIN:
            assert profile is not None
            gain = min(common_profile_gains(profile, frequencies), key=lambda pair: (pair[1], pair[0]))
            self.events.put(("gain_state", None))
            state = set_fixed_gains(bridge, gain)
            self.events.put(("gain_state", state))
            if loaded != profile:
                self.events.put(("loaded_profile", None))
                self.transfer_profile(bridge, profile, stoppable=True)
                self.events.put(("loaded_profile", profile))
            loaded = profile
        elif mode == AUTORANGE_GAIN:
            self.events.put(("gain_state", None))
            state = enable_autorange(bridge)
            self.events.put(("gain_state", state))
        else:
            try:
                state = read_gain_state(bridge)
            except RuntimeError:
                state = None
            self.events.put(("gain_state", state))

        coverage_verified = False
        if loaded is not None and state is not None and state.autorange is not None:
            required = AUTORANGE_GAINS if state.autorange else {state.gains}
            coverage_verified = required.issubset(common_profile_gains(loaded, frequencies))
        return {
            "mode": {DEVICE_GAIN: "device", PROFILE_GAIN: "profile", AUTORANGE_GAIN: "autorange"}[mode],
            "voltage_gain_at_start": state.gains[0] if state else None,
            "current_gain_at_start": state.gains[1] if state else None,
            "autorange": state.autorange if state else None,
            "profile_file": loaded.path.name if loaded else None,
            "calibration_coverage_verified": coverage_verified,
        }

    def check_environment(self) -> None:
        bridge = self.bridge
        if bridge is not None and self.job is None:
            self.environment_status.set("")
            self.run_job("environment", "Lese Temperatur und Feuchte …", lambda: read_environment(bridge))

    def show_environment(self, temperature: float | None, humidity: float | None) -> None:
        if temperature is None or humidity is None:
            self.environment_status.set("Sensorwerte fehlen")
        else:
            self.environment_status.set(f"{temperature:.2f} °C · {humidity:.2f} % rF")

    def start_experiment(self) -> None:
        bridge = self.bridge
        if bridge is None or self.job is not None:
            return
        try:
            settings = self.measurement_settings()
            frequencies = self.frequencies()
            gain_mode = self.gain_mode.get()
            auto_profile = None
            if gain_mode == PROFILE_GAIN:
                auto_profile = profile_for_experiment(self.selected_profile, frequencies)
            duration = None
            cycles = None
            limit = self.run_limit.get()
            if limit == CYCLE_LIMIT:
                try:
                    cycles = int(self.cycles.get())
                except ValueError as exc:
                    raise ValueError("Anzahl der Zyklen muss eine ganze Zahl ab 1 sein.") from exc
                if cycles < 1:
                    raise ValueError("Anzahl der Zyklen muss eine ganze Zahl ab 1 sein.")
            elif limit == DURATION_LIMIT:
                duration = float(self.duration.get().replace(",", "."))
                if not isfinite(duration) or duration <= 0:
                    raise ValueError("Dauer muss endlich und größer als 0 sein.")
            pause = float(self.pause.get().replace(",", "."))
            if not isfinite(pause) or pause < 0:
                raise ValueError("Zykluspause muss endlich und mindestens 0 sein.")
            experiment_id = self.experiment_id.get().strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]+", experiment_id):
                raise ValueError("Versuchs-ID bitte mit Buchstaben, Ziffern, Bindestrichen oder Unterstrichen eingeben.")
        except (ValueError, RuntimeError) as exc:
            self.status.set(str(exc))
            return
        fill_id = self.fill_id.get().strip() or None
        analyte = self.analyte.get().strip() or None
        directory = Path(self.output.get())
        loaded_profile = self.loaded_profile
        record_environment = self.record_environment.get()
        include_opposite = self.include_opposite.get()
        if (directory / f"eit_{experiment_id}.csv").exists() or (
            record_environment and (directory / f"env_{experiment_id}.csv").exists()
        ):
            self.status.set("Die Versuchs-ID ist für diesen CSV-Ordner bereits vergeben. Wähle eine neue ID.")
            return

        patterns = (ADJACENT, OPPOSITE) if include_opposite else (ADJACENT,)
        self.live.reset((f * 1000 for f in frequencies), patterns=patterns)
        self.tabs.select(self.live)
        self.frame_status.set("")
        self.environment_status.set("")
        self.cycle_target = cycles
        self.stop_requested.clear()
        self.show_calibration()

        def action():
            try:
                gain_settings = self.prepare_experiment_gain(bridge, gain_mode, frequencies, auto_profile, loaded_profile)
            except AcquisitionStopped:
                return None
            if self.stop_requested.is_set():
                return None
            running = "Messung läuft bis Stopp" if limit == MANUAL_STOP_LIMIT else "Messung läuft"
            self.events.put(("status", f"{running} · {experiment_id}"))
            return run_automatic_measurements(
                bridge, JsonLogger(PROJECT_ROOT / SETTINGS["measurement"]["output_file"]),
                duration, pause, None,
                experiment_id=experiment_id, fill_id=fill_id, analyte=analyte,
                frequencies_khz=frequencies, frame_output_directory=directory,
                stop=self.stop_requested, on_frame=lambda row: self.events.put(("frame", ViewFrame.from_row(row))),
                settings=settings, cycle_count=cycles, record_environment=record_environment,
                on_environment=(lambda row: self.events.put(("environment", row))) if record_environment else None,
                gain_settings=gain_settings, include_opposite=include_opposite,
                until_stopped=limit == MANUAL_STOP_LIMIT,
            )

        self.run_job("experiment", f"Bereite Messung vor · {experiment_id}", action)

    def start_single_measurement(self) -> None:
        bridge = self.bridge
        if bridge is None or self.job is not None:
            return
        try:
            frequency_khz = float(self.single_frequency.get().replace(",", "."))
        except ValueError:
            self.status.set("Bitte eine positive Messfrequenz in kHz eingeben.")
            return
        if not isfinite(frequency_khz) or frequency_khz <= 0:
            self.status.set("Bitte eine positive Messfrequenz in kHz eingeben.")
            return
        try:
            settings = self.measurement_settings()
        except ValueError as exc:
            self.status.set(str(exc))
            return
        electrodes = tuple(int(variable.get()[1:]) for variable in self.single_electrodes)
        h_cur, l_cur, h_pot, l_pot = electrodes
        selection = f"{frequency_khz:g} kHz · Strom S{h_cur}–S{l_cur} · Spannung S{h_pot}–S{l_pot}"
        self.single_selection.set(selection)
        self.single_result.set("")
        self.stop_requested.clear()

        def action():
            try:
                return measure_single_impedance(
                    bridge, frequency_khz, electrodes, settings=settings, stop=self.stop_requested,
                )
            except AcquisitionStopped:
                return None

        self.run_job("single", "Einzelmessung läuft …", action)

    def stop(self) -> None:
        if self.job in {"experiment", "single"}:
            self.stop_requested.set()
            self.status.set("Stopp angefordert …")
            self.update_controls()

    def choose_csv(self) -> None:
        name = filedialog.askopenfilename(parent=self.root, initialdir=AUTO_FRAME_OUTPUT_DIRECTORY.parent,
                                          filetypes=[("EIT-CSV", "eit_*.csv"), ("CSV-Dateien", "*.csv")])
        if name:
            self.run_job("replay", f"Lese {Path(name).name} …", lambda: (Path(name), read_frames(Path(name))))

    def run_job(self, name: str, message: str, action: Callable) -> None:
        if self.job is not None:
            return
        self.job = name
        self.status.set(message)
        self.update_controls()

        def work():
            try:
                self.events.put(("done", name, action()))
            except Exception as exc:
                self.events.put(("error", name, exc))

        Thread(target=work, name=f"eit-{name}").start()

    def poll(self) -> None:
        while True:
            try:
                event, *args = self.events.get_nowait()
            except Empty:
                break
            if event == "frame":
                frame = args[0]
                self.live.append(frame)
                valid = sum(value is not None for value in frame.channels)
                cycle = str(frame.cycle) if self.cycle_target is None else f"{frame.cycle}/{self.cycle_target}"
                self.frame_status.set(
                    f"Letzter Frame · Zyklus {cycle} · {frame.frequency_hz / 1000:g} kHz "
                    f"· Ring {frame.ring} · {frame.pattern} · {valid}/{len(frame.channels)} gültig"
                )
            elif event == "environment":
                row = args[0]
                self.show_environment(row["temperature_c"], row["humidity_rh"])
            elif event == "status":
                if self.job != "experiment" or not self.stop_requested.is_set():
                    self.status.set(args[0])
            elif event == "gain_state":
                self.show_gain_state(args[0])
            elif event == "loaded_profile":
                self.loaded_profile = args[0]
                self.show_calibration()
            else:
                self.job = None
                name, result = args
                if event == "error":
                    if self.bridge is not None and (isinstance(result, TimeoutError) or not self.bridge.connected):
                        self.disconnect()
                    self.status.set(str(result))
                else:
                    self.finished(name, result)
                self.update_controls()
        if self.closing and self.job is None:
            self.close()
            return
        if self.job is None and self.bridge is not None and not self.bridge.connected:
            self.disconnect()
            self.status.set("Serielle Verbindung verloren.")
        self.root.after(100, self.poll)

    def finished(self, name: str, result) -> None:
        if name == "connect":
            self.bridge, state = result
            self.connection_text.set(f"Verbunden · {self.bridge.config.port}")
            self.show_gain_state(state)
            self.status.set("ADMX2001 verbunden.")
        elif name == "gain":
            self.show_gain_state(result)
            self.status.set(f"ADMX2001 bestätigt Gain {result.gains[0]}/{result.gains[1]}.")
        elif name == "calibration":
            self.loaded_profile = result
            self.show_calibration()
            self.status.set(f"Kalibrierprofil übertragen · {result.path.name}")
        elif name == "environment":
            self.show_environment(*(result if result is not None else (None, None)))
            self.status.set("Sensorwerte gelesen." if result is not None else "Temperatur und Feuchte konnten nicht gelesen werden.")
        elif name == "experiment":
            if result is None:
                self.status.set("Versuch vor der ersten Messung gestoppt.")
            else:
                state = "Gestoppt" if self.stop_requested.is_set() else "Beendet"
                self.status.set(f"{state} · {result}")
        elif name == "single":
            if result is None:
                self.status.set("Einzelmessung gestoppt.")
            else:
                self.single_result.set(
                    f"|Z| = {abs(result):.7g} Ω   ·   Re(Z) = {result.real:.7g} Ω   ·   Im(Z) = {result.imag:.7g} Ω"
                )
                self.status.set("Einzelmessung abgeschlossen.")
        elif name == "replay":
            path, frames = result
            self.live.reset(
                dict.fromkeys(frame.frequency_hz for frame in frames),
                patterns=tuple(dict.fromkeys(frame.pattern for frame in frames)),
            )
            for frame in frames:
                self.live.append(frame, redraw=False)
            self.live.redraw()
            self.tabs.select(self.live)
            self.frame_status.set(f"{path.name} · {len(frames)} Frames")
            self.status.set("Gespeicherte Messung geöffnet.")
        elif name == "merge":
            self.status.set(f"Gespeichert · {result.path}")
            self.frame_status.set(f"LabControl: {result.matched_frames}/{result.frames} Frames · "
                                  f"ENV: {result.environment_frames}/{result.frames} Frames")

    def update_controls(self) -> None:
        idle = self.job is None and not self.closing
        connected = self.bridge is not None
        widgets = {
            self.port_box: idle and not connected,
            self.refresh_button: idle and not connected,
            self.connect_button: idle,
            self.profile_button: idle,
            self.load_button: idle and connected and self.selected_profile is not None,
            self.gain_voltage_box: idle and connected,
            self.gain_current_box: idle and connected,
            self.gain_button: idle and connected,
            self.gain_mode_box: idle,
            self.new_id_button: idle,
            self.frequency_button: idle,
            self.output_button: idle,
            self.run_limit_box: idle,
            self.environment_check: idle,
            self.opposite_check: idle,
            self.environment_button: idle and connected,
            self.start_button: idle and connected,
            self.stop_button: self.job in {"experiment", "single"} and not self.stop_requested.is_set(),
            self.replay_button: idle,
            self.single_button: idle and connected,
            self.single_frequency_box: idle,
            self.merge_button: idle,
        }
        for widget, enabled in widgets.items():
            widget.state(("!disabled",) if enabled else ("disabled",))
        for entry in (*self.entries, *self.single_electrode_boxes):
            entry.state(("!disabled",) if idle else ("disabled",))
        self.connect_button.configure(text="Trennen" if connected else "Verbinden")

    def close(self) -> None:
        if self.job is not None:
            self.closing = True
            if self.job in {"experiment", "single"}:
                self.stop()
            else:
                self.status.set("Fenster schließt nach Abschluss der laufenden Operation.")
            self.update_controls()
            return
        if self.bridge is not None:
            self.bridge.close()
        self.root.destroy()


def create_root(resources: ExitStack) -> tk.Tk:
    try:
        return tk.Tk()
    except tk.TclError as exc:
        if sys.platform != "win32" or ("init.tcl" not in str(exc) and "tk.tcl" not in str(exc)):
            raise

    # Some Windows environments can initialize Tcl/Tk only from a local path.
    # Stage the scripts from the installed Python for this process if needed.
    if BUNDLED_ROOT is None:
        source = Path(sys.base_prefix) / "tcl"
        libraries = (source / f"tcl{tk.TclVersion}", source / f"tk{tk.TkVersion}")
    else:
        libraries = (BUNDLED_ROOT / "_tcl_data", BUNDLED_ROOT / "_tk_data")
    local = PROJECT_ROOT / "data"
    local.mkdir(exist_ok=True)
    target = Path(resources.enter_context(tempfile.TemporaryDirectory(prefix=".eit-tk-", dir=local)))
    for variable, library in zip(("TCL_LIBRARY", "TK_LIBRARY"), libraries):
        destination = target / library.name
        shutil.copytree(library, destination)
        previous = os.environ.get(variable)
        if previous is None:
            resources.callback(os.environ.pop, variable, None)
        else:
            resources.callback(os.environ.__setitem__, variable, previous)
        os.environ[variable] = str(destination)
    return tk.Tk()


def main() -> None:
    with ExitStack() as resources:
        root = create_root(resources)
        ExperimentWindow(root)
        root.mainloop()


if __name__ == "__main__":
    main()
