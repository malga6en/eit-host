# EIT Host

Host-side Python software for an Electrical Impedance Tomography (EIT) measurement system based on an **ADMX2001 Precision Impedance Analyzer** and an **ESP32-controlled electrode multiplexer**.

The software provides serial communication with the measurement hardware, electrode switching, impedance measurements, frequency sweeps, automated measurement sequences, calibration handling, JSON logging, and analysis tools.

## System Overview

The current setup consists of:

- ADMX2001 Precision Impedance Analyzer
- ESP32-S3 running the EIT firmware
- ESP32-controlled electrode multiplexer
- 16 electrodes arranged as two rings
  - Ring 1: electrodes 1–8
  - Ring 2: electrodes 9–16
- Python host software for measurement control and data acquisition

Basic communication architecture:

```text
                  PC / Python
                       |
                       | USB Serial
                       v
                     ESP32
                +------+------+
                |             |
                v             v
        Electrode MUX      ADMX2001
                |             |
                +------+------+
                       |
                       v
                Measurement Object
                       |
                       v
                Measurement Data
```

## Features

- Serial communication with ESP32 and ADMX2001
- Automatic serial-port selection
- Direct ADMX2001 command interface
- Electrode multiplexer control
- Adjacent measurement pattern
- Opposite measurement pattern
- Dual-ring electrode support
- Complex impedance measurements
- Frequency sweeps
- Configurable frequency-list measurements
- Automated long-term measurement sequences
- Environmental data acquisition
- JSON measurement logging
- Automatic ADMX2001 calibration
- Calibration profile save/load support
- EIT and impedance analysis tools

## Project Structure

```text
eit-host/
|
├── analysis/
│   ├── adjacent_analysis.py
│   ├── eit_reconstruction.py
│   ├── measurement_viewer.py
│   └── sweep_analysis.py
|
├── calibration_profiles/
|
├── config/
│   ├── settings.json
│   ├── calibration_frequencies_full.json
│   └── calibration_frequencies_1mhz_10mhz.json
|
├── data/
|
├── docs/
|
├── legacy/
|
├── src/
│   └── admx_eit/
│       ├── __init__.py
│       ├── acquisition.py
│       ├── calibration.py
│       ├── experiment.py
│       ├── logging_utils.py
│       ├── patterns.py
│       ├── protocol.py
│       └── terminal.py
|
├── .gitignore
├── pyproject.toml
├── requirements.txt
└── README.md
```

## Installation

The host requires Python 3.10 or later. For the Windows laboratory GUI, use Python 3.12 with Tcl/Tk installed.

### 1. Clone the repository

```text
git clone https://github.com/malga6en/eit-host.git
cd eit-host
```

### 2. Create the environment and install the project

On Windows, run from the project directory. Make sure the intended Python installation is on `PATH`.

```powershell
python --version
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m pip check
```

On Linux or macOS, use the Python executable inside the environment.

```bash
python3 -m venv .venv
./.venv/bin/python -m pip install -e .
./.venv/bin/python -m pip check
```

`pyproject.toml` declares the dependencies installed by `pip install -e .`. If you want to run the EIT reconstruction in `analysis/eit.py`, use `pip install -e ".[reconstruction]"` with the same Python executable. The laboratory GUI and CSV merge work with the base installation.

## Configuration

The main configuration is stored in:

```text
config/settings.json
```

Example:

```json
{
  "measurement": {
    "mode": "normal",
    "output_file": "data/messungen.json"
  },
  "calibration": {
    "frequency_file": "config/calibration_frequencies_calib_260911.json",
    "profile_directory": "calibration_profiles"
  },
  "auto": {
    "duration_seconds": 3600,
    "wait_seconds": 20,
    "mist_on_after_seconds": null,
    "frequency_file": "config/eit_frequencies.json",
    "frame_output_directory": "data/eit_frames"
  },
  "serial": {
    "baud": 115200,
    "timeout": 0.05
  }
}
```

### Measurement settings

`mode`

Default measurement mode used for single measurements.

Typical value:

```json
"mode": "normal"
```

`output_file`

Location of the generated measurement database:

```json
"output_file": "data/messungen.json"
```

### Calibration settings

`frequency_file`

Defines the frequency list used for frequency measurements and calibration.

Example:

```json
"frequency_file": "config/calibration_frequencies_calib_260911.json"
```

`profile_directory`

Directory used for saved calibration profiles.

### Automatic measurement settings

`duration_seconds`

Total duration of an automatic measurement experiment.

For example:

```json
"duration_seconds": 3600
```

corresponds to one hour.

`wait_seconds`

Waiting time between complete automatic measurement cycles.

`frequency_file` points to a JSON list of the frequencies for `auto`, in kHz and in measurement order. If omitted, `auto` uses the calibration frequency file. `frame_output_directory` controls where the EIT CSV files are saved. Set `mist_on_after_seconds` to a number to control the ESP32 nebulizer or to `null` to use EIT independently of the nebulizer.

### Serial settings

Default serial communication settings:

```json
"baud": 115200,
"timeout": 0.05
```

## Laboratory GUI

On 64-bit Windows, download `EIT-Messplatz-Windows-x64.exe` from [GitHub Releases](https://github.com/malga6en/eit-host/releases) and launch it. No Python installation is required. The executable creates a workspace at `%LOCALAPPDATA%\EIT-Messplatz`. The built-in configuration and calibration profiles are copied there on first launch. By default, CSV files go to `data\eit_frames` inside that workspace. You can select a different CSV folder in the GUI.

To build the executable on 64-bit Windows, run these commands from the repository directory. The executable is written to `dist/`.

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[windows-build]"
.\.venv\Scripts\python.exe -m PyInstaller --clean --noconfirm windows/EIT-Messplatz.spec
```

To run from source, start the laboratory interface from the project directory with the existing Python environment.

```powershell
.\.venv\Scripts\python.exe -m admx_eit.gui
```

To check Tcl/Tk on Windows, run `.\.venv\Scripts\python.exe -m tkinter`. For profile-based gain, use the calibration JSON for your instrument. The repository includes `calibration_profiles/260911.json` for the lab setup. The earlier profiles in `calibration_profiles/old/` are available through **Datei wählen**. Automatic profile selection searches the top-level `calibration_profiles/` directory.

1. Select the COM port and connect.
2. Select **Gain im Versuch** in **Kalibrierung**. When loading a profile manually, select its JSON file and click **Profil in ADMX laden**. Check the displayed gain and frequency coverage.
3. Enter the experiment ID, fill ID and analyte. Choose **Dauer [s]**, **Zyklen** or **Bis Stopp**, set the cycle pause, and enter the frequencies in kHz or open a frequency JSON list. In **Zyklen** mode, entering 10 measures the full frequency list with both rings exactly ten times unless you stop the run. **Bis Stopp** repeats the frequency list until you click **Stopp** and requires no duration or cycle count.
4. Click **Versuch starten**. Select the display frequency to see the two ring tables and the mean impedance magnitude over time. **Stopp** ends acquisition between measurement points. Completed frames remain saved.

The GUI uses the same EIT CSV and JSON as the terminal. **EIT-CSV ansehen** opens earlier data without a connected instrument. Tkinter is included in typical Windows Python installations, and Matplotlib is already a project dependency.

The default experiment mode uses Adjacent. Enable **Adjacent + Opposite messen** in **Versuch** to measure Ring 1 Adjacent, Ring 1 Opposite, Ring 2 Adjacent and Ring 2 Opposite at each frequency. Use **Muster** in the measurement view to select the pattern during acquisition or CSV replay. The CSV stores a separate row for each frame with its own start time and channel map. Adjacent uses 40 channels per ring. Opposite uses 16 and leaves impedance columns 17–40 empty.

- **Geräteeinstellung** uses the gain state already active on the ADMX. Use **Gain V / I → Setzen** to select a fixed gain manually.
- **Profil-Automatik** uses the selected profile or the only compatible JSON in `calibration_profiles/`. It checks coverage for each requested frequency, sets a shared fixed gain and transfers the coefficients if that profile has yet to be loaded during this connection. If several gains cover the list, it uses the lowest current gain and then the lowest voltage gain.
- **ADMX-Autorange** enables the instrument's automatic range selection at experiment start. It uses the coefficients already on the ADMX. The gain reported at the start can change during the run, and calibrated autorange requires all seven supported gain combinations at the selected frequencies. A new calibration requires the reference standards described in the [ADMX2001B calibration guide](https://developer.analog.com/docs/system-level/solutions/reference-designs/admx2001_ebz/eval-admx2001_demo/#calibration-procedure).

GUI experiment JSON logs record the selected mode, the starting gain, the loaded profile and its verified coverage under `metadata.experiment.gain_settings`. The active gain setting stays on the device and also applies to subsequent single measurements.

**Sensoren prüfen** reads the connected ESP32 temperature and relative-humidity sensors and shows the values in the header. Enable **Temp. und Feuchte speichern** for standalone experiments. The GUI logs a reading at the start and end of each cycle in `env_<experiment_id>.csv`, next to the EIT CSV. The file includes the experiment and fill IDs, cycle, phase, host timestamps, temperature in °C, relative humidity in percent and reading status. Missing sensor values have empty cells and the status `unavailable`.

**Abgleich** combines a saved EIT CSV with a LabControl CSV or TSV and an optional environment CSV. Select the input files, adjust the LabControl columns if needed, and choose **Zusammenführen und speichern**. Each output row retains one EIT frame. LabControl values are the medians of the samples in that frame's time window. A positive offset shifts the LabControl timestamps later. The same workflow is available through `python -m admx_eit.merge_data --help`.

Open **Einzelmessung** to measure a single electrode configuration. Choose a frequency in kHz and the high and low electrodes for the current and voltage pairs. Select **Einzelmessung starten** to apply those settings and display the magnitude, real part and imaginary part in ohms. The result appears in the tab for immediate inspection.

**Messparameter** applies to both experiments and single measurements. Enter optional ADMX amplitude in peak volts (`magnitude`) and ADMX settling delay in milliseconds (`mdelay`). Blank fields use the values already on the instrument. Set samples per reading (`average`) and an optional host delay after each confirmed electrode switch. The **Zykluspause** in **Versuch** is the pause after a complete pass through both rings and the selected frequencies. The current ESP32 firmware allows 10 seconds for an ADMX command to finish, including measurement time.

At measurement start the GUI checks the replies to the selected ADMX settings. Experiment JSON logs record the confirmed values under `metadata.experiment.measurement_settings`, with `null` for amplitude or ADMX delay when left to the instrument. See the [Analog Devices ADMX2001B user guide](https://developer.analog.com/docs/system-level/solutions/reference-designs/admx2001_ebz/eval-admx2001_demo/) for the commands and timing sequence.

## Starting the Host

Start the interactive terminal with:

```bash
python -m admx_eit.terminal
```

Available serial ports are detected automatically:

```text
Gefundene Ports:
  1: COM9 (Silicon Labs CP210x USB to UART Bridge)

Port-Nummer wählen:
```

The port can also be specified directly:

```bash
python -m admx_eit.terminal --port COM9
```

Serial parameters can optionally be overridden:

```bash
python -m admx_eit.terminal --port COM9 --baud 115200 --timeout 0.05
```

## Terminal Commands

### ADMX2001 identification

```text
*idn?
```

Queries information about the connected ADMX2001.

### Single impedance measurement

```text
z
```

Executes an ADMX2001 impedance measurement.

A typical response has the form:

```text
0,8.914156e+03,-4.521209e+02
```

The host software stores the two measurement components together for further complex-value analysis.

### Environmental measurement

```text
env
```

Requests environmental sensor data from the ESP32.

Example response:

```text
ENV T=23.50 RH=45.20
```

### Display current electrode configuration

```text
elshow
```

Example:

```text
EL HCUR=S1 LCUR=S2 HPOT=S1 LPOT=S2
```

### Set electrodes

Syntax:

```text
el HCUR LCUR HPOT LPOT
```

Example:

```text
el 1 4 1 4
```

This configures:

```text
HCUR = electrode 1
LCUR = electrode 4
HPOT = electrode 1
LPOT = electrode 4
```

### Save a single measurement

```text
save
```

Performs a measurement and stores the result in the configured JSON measurement file.

### Adjacent measurement – Ring 1

```text
adj
```

Runs the adjacent measurement pattern using electrodes 1–8.

For every measurement point, the host:

1. switches the electrode multiplexer,
2. verifies the MUX response,
3. performs the ADMX2001 measurement,
4. parses the measurement result,
5. stores the MUX configuration and measurement data.

### Adjacent measurement – Ring 2

```text
adj2
```

Runs the corresponding adjacent pattern using electrodes 9–16.

### Opposite measurement pattern

```text
opp
```

Runs the opposite electrode measurement pattern.

### Frequency-list measurement

```text
savefreq
```

Performs one measurement for every configured frequency in the calibration frequency file.

The resulting measurements are stored as a single frequency-dependent run.

## Automatic Measurement

Launch the terminal with a shared experiment ID if you want to pair the export with LabControl. You can also record a fill ID and an analyte.

```powershell
python -m admx_eit.terminal --experiment-id SAFE_001 --fill-id F001 --analyte Ethylacetat
```

Enter `auto` to use the duration, pause and nebulizer settings from `config/settings.json`. Use `auto 2100 0` for a 35-minute EIT run without nebulizer commands, or `auto 2100 0 300` to enable the nebulizer after the first complete cycle at or after 300 seconds. The terminal prints the generated experiment ID when you omit `--experiment-id`. Use a new ID for each acquisition.

For each frequency in `config/eit_frequencies.json`, the host selects the frequency once, measures Ring 1 (S1–S8) and then Ring 2 (S9–S16). Each ring uses 40 Adjacent channels. The host repeats the list after the configured pause. A full cycle can extend past the requested duration, and `Ctrl+C` can stop acquisition at any time.

Each completed ring-frequency frame is written to `data/eit_frames/eit_<experiment_id>.csv`. The CSV uses commas as delimiters, a decimal point and one header row. The impedance columns contain the signed real and imaginary values in ohms. Failed channels have blank cells and are excluded from `n_valid_channels`. The existing JSON log still groups the measurements by ring and cycle, with per-frequency frame times and request/response timestamps for individual points.

The CSV reserves `fet_sensor_1_value` and `fet_sensor_2_value` before the impedance columns. The host leaves both fields blank until FET capture is available.

Use the shared `experiment_id` and compare the interval `frame_start_unix_s` through `frame_start_unix_s + frame_duration_s` against LabControl's `LABCONTROL.local_time`. Check the time offset between the recording systems with a shared event before merging the logs.

## Calibration

### Automatic calibration

```text
autocalib
```

Runs the automatic ADMX2001 calibration procedure over the configured calibration frequencies.

The procedure includes:

```text
Open calibration
Short calibration
47 Ohm reference calibration
Calibration commit
```

### Save calibration profile

```text
savecal <name>
```

Example:

```text
savecal default
```

Reads the calibration coefficients from the ADMX2001 and stores them as a calibration profile.

### Load calibration profile

```text
loadcal <name>
```

Example:

```text
loadcal default
```

Loads the stored calibration coefficients back into the ADMX2001.

> **Note:** Calibration commands should only be used when the required calibration setup and reference impedances are correctly connected.

## Measurement Data

Measurement runs are stored in JSON format.

A run contains information such as:

```text
run_id
pattern
measurement_mode
start_timestamp
end_timestamp
measurements
```

The host displays the ESP32 temperature and humidity readings during measurement. For standalone tests the GUI can record them in a companion environment CSV. For tests on the LabControl rig, use the LabControl measurements for the merged process data.

Each EIT measurement point can additionally contain its MUX configuration:

```json
{
  "point": 1,
  "mux": {
    "cur_hi": 1,
    "cur_lo": 2,
    "pot_hi": 3,
    "pot_lo": 4
  },
  "samples": []
}
```

This ensures that measurement values remain associated with the physical electrode configuration used during acquisition.

## Analysis

Analysis tools are located in:

```text
analysis/
```

The current tools include:

### Measurement Viewer

```bash
python analysis/measurement_viewer.py
```

Provides graphical inspection of measurement runs including:

- real and imaginary components,
- magnitude and phase,
- Nyquist representation,
- Smith representation,
- measurement-point comparison.

### Adjacent Analysis

```text
analysis/adjacent_analysis.py
```

Used to compare adjacent-pattern measurements between selected experiment cycles.

### Sweep Analysis

```text
analysis/sweep_analysis.py
```

Used to compare frequency sweeps between experiment cycles.

### EIT Reconstruction

```text
analysis/eit_reconstruction.py
```

Provides a qualitative time-difference EIT reconstruction based on the adjacent measurements.

The reconstruction currently uses a simplified circular 2D resistive forward model and regularized inversion.

> The resulting EIT images represent qualitative relative changes. They must not be interpreted as absolutely calibrated conductivity distributions.

## Current Hardware Configuration

The current experimental system uses two electrode rings:

```text
Ring 1
Electrodes 1–8

Ring 2
Electrodes 9–16
```

The two rings are currently evaluated independently for the 2D EIT reconstruction.

A combined 3D reconstruction using both electrode planes is not yet implemented.

## Tested Functionality

The following functionality has been tested with the physical ESP32/ADMX2001 measurement setup after restructuring the host software:

- Python package installation
- Interactive terminal
- Serial communication
- ESP32 communication
- ADMX2001 communication
- ADMX2001 identification
- Electrode multiplexer control
- Single impedance measurements
- JSON measurement logging
- Adjacent measurement Ring 1
- Adjacent measurement Ring 2
- Frequency-list measurements
- Automatic measurement sequence
- Measurement viewer

## Known Issues / Work in Progress

- Environmental sensor values still require verification.
- Calibration functionality has not yet been fully revalidated after the host-software restructuring.
- EIT reconstruction currently uses a simplified qualitative 2D forward model.
- The two electrode rings are reconstructed independently.
- Further validation of the physical interpretation and calibration of the complex ADMX2001 measurement values is planned.

## Development

After modifying the source code:

```bash
git status
git add .
git commit -m "Describe the change"
git push
```

Because the package is installed in editable mode, changes inside:

```text
src/admx_eit/
```

are immediately available during development.

## Status

This repository currently represents a research prototype for automated impedance and EIT measurements using the ADMX2001 and an ESP32-controlled electrode multiplexer.

The software and reconstruction methods are under active development and should currently be considered experimental.
