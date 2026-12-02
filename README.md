# IQ Spectrogram Converter

Turns IQ recordings from any sensor into spectrum and spectrogram PNGs. Same Sensorz look as the IQ Recorder (light and dark theme, status bar). Current version: 1.10.0.

**New in 1.10.0:** SigMF (`.sigmf-meta` / `.sigmf-data`) and raw IQ files (`.cfile`, `.cf32`, `.cs16`, `.cs8`, `.cu8`, ...). Raw files have no header: enter the sample rate, sample type and optional centre in **Settings → Raw IQ files**. **Settings → Folders**: *Include subfolders* (the output mirrors the subfolders) and *Skip recordings already converted*. Refreshed look: theme switch, settings gear, drop zone and RBW presets as one segmented control. CLI: `--recursive --skip-existing --raw-rate --raw-type --raw-centre-mhz`.

**Using it (since 1.9.0):** drop an IQ recording or a folder of recordings onto the window, or use **Browse** to choose a recording or a folder. A folder converts every recording in it, one PNG each (the button says *Convert 12 recordings*). **⚙ Settings**, top right next to the theme toggle, holds the display options (colormap, frequency smoothing, dB scale, range markers, open when done, recorder history) and **Updates**.

**Automatic updates (since 1.8.0):** Settings → Updates shows the installed version, an **Automatic updates** switch (off until turned on, remembered) and **Check for updates**; **Restart and update** appears in the header when a new version is ready. With the switch on, the app checks its signed GitHub releases shortly after start and once a day, downloads a new version in the background and installs it when the app is closed (never during a conversion); if the new version does not start, the previous EXE is put back. Details, the release steps and the signing key: [UPDATES.md](UPDATES.md). Only one copy of the app runs at a time per user.

Formats read:

| Format | File | How the samples are read |
| --- | --- | --- |
| WAVE | `.wav` | Stereo, I on the left channel and Q on the right. Centre, bandwidth and receiver from the sensor's `meta` chunk when the file has one. Mono files and ordinary audio are not supported. |
| XDAT | `.xdat` with its `.xhdr` | The `.xhdr` the sensor writes beside the samples says how they are stored (int16 interleaved I/Q, little-endian, one channel) and gives the sample rate, centre, bandwidth, start time and sensor serial. Without the `.xhdr` the file is refused. Choosing or dropping the `.xhdr` or `.xmrk` converts its `.xdat`. |
| NCP | `.ncp` | Node Communication Protocol packets. Each packet holds one block of int16 I/Q with its centre frequency, sample rate and start time; the blocks are joined in order. A gap between blocks, or a cut-short last packet, is reported in the log and under the file name; a file whose centre frequency or sample rate changes between blocks is refused. Checked on 16 real sensor recordings. |
| HDF5 | `.h5`, `.hdf5` | An I/Q data set in the ITU-R SM.2117 layout (attribute `ITU-R data set class` = `I/Q`, with sampling and carrier frequency), including multi-sector recordings and the flat `Channel_one.Real` / `Channel_one.Imag` members a Narda SignalShark writes (1.7.1; checked on a real 8 s SignalShark 3330 recording). Other data sets in the file (for example a spectrum) are ignored. Any other HDF5 layout is refused with a list of what the file holds. |

A value the file does not state stays unknown (for example the absolute frequency axis); nothing is taken from the file name.

The PNG has two plots that share a frequency axis:

- Spectrum (top): frequency vs bin power in dBFS/bin. Blue is the average. Orange is peak-hold.
- Spectrogram (bottom): frequency vs time. Color is dBFS/bin.

Large files are read in chunks, so the whole capture does not have to sit in RAM.

### Frequency axis and requested range

When the file gives its centre frequency (a WAVE's `meta` chunk, the `.xhdr` of an XDAT, the packets of an NCP, the attributes of an HDF5 data set), the axis shows absolute RF frequency around it, at full precision (a capture centred at 1842.5 MHz shows 1842.5 MHz in the middle). Without a centre frequency the axis stays as the offset from the centre and says that the absolute frequency is unknown.

Every PNG marks the recording's frequency range on both plots (on by default; "Mark frequency ranges" in Display, or `--no-range-markers`):

- **Requested range**: magenta dashed lines at the requested start and end, with tags such as `Requested start 1805 MHz`. The request comes from the IQ Recorder: first the `<recording>.cellular.json` manifest beside the WAV, otherwise the Recorder's recording history. It is used only when the match is unambiguous (same recording name, same receiver, and the same centre frequency as the file). Duplicate or conflicting records, or a file without a centre frequency, leave the request unmarked and the legend says why.
- **Sensor-reported range**: white dotted lines from the centre frequency and the bandwidth in the file's metadata. Drawn when no request was matched, or when it differs from the request; labelled "Sensor-reported", never "Requested".
- A boundary outside the displayed span gets no line. An edge tag shows its value instead, for example `◀ Requested start 3300 MHz (outside view)`.

The legend under the plots lists the requested range, the sensor-reported bandwidth, the centre, the sample rate in MS/s and the displayed span in MHz. The displayed span equals the sample rate for complex IQ; it is not a measured bandwidth. The markers show the requested boundaries; they do not prove uniform sensitivity, exact filter edges or complete capture. Only the axis labels, lines and text change: the spectrum and spectrogram values are the same as without markers.

The Recorder history is found automatically on a PC where the IQ Recorder is installed (in the user's local app data). On other PCs set "Recorder history" in Settings, or the `IQ_RECORDER_HISTORY` environment variable, to a copy of that file; with neither, manifests beside the WAVs are still used. The history and manifests are only read.

Split recordings (`name_0001.wav`, `name_0002.wav`, ..., in any of the formats) are converted one part per PNG. When the earlier parts sit in the same folder, a later part's time axis continues from where they ended and the title says so (for example `part 2 from 8.38 s`); otherwise the time axis starts at 0 and the title notes that the earlier parts were not found.

The IQ Recorder lives in [`crfs_iq_recorder/`](crfs_iq_recorder/). Use that app to start a recording on a sensor and download its files. System layout, recording flow, and how the two apps hand off files are in [the Recorder's architecture](crfs_iq_recorder/docs/ARCHITECTURE.md).

![Example spectrum and spectrogram](assets/examples/example_spectrum_spectrogram_081608.png)

## What you can do

- Convert one recording, or every `.wav`, `.xdat`, `.ncp`, `.h5` and `.hdf5` in a folder
- Drop a recording or a folder onto the window, or browse for either
- Set RBW in Hz, or use 5 / 15 / 30 / 50 kHz
- Switch dark / light theme (remembered)
- Pick a colormap, optional frequency smoothing, and auto or manual dB range
- See the requested recording range and the sensor-reported range on an absolute frequency axis
- Watch progress, elapsed time, and ETA in the status bar
- Cancel a running conversion (no half-written PNG is left behind)
- Preview the last PNG
- Run the same conversion from the command line, with the source or with the EXE

## Run it on this PC

You need Python 3 on PATH.

1. Double-click `Start IQ Converter.bat`.
2. The first run creates `venv` and installs `requirements.txt`. Later runs just open the GUI.

`Run_IQ_GUI.bat` starts the app without checking packages.

The launcher uses `IQ Collection` (WAVs) and `IQ Results` (PNGs) next to the app. Folders, RBW, theme, and display options are saved in `.iq_gui_settings.json` next to the app. That file is not committed.

### Command line

After the first launcher run:

```text
venv\Scripts\python.exe iq_data.py --input path\to\file.ncp --output "IQ Results" --rbw 15000
venv\Scripts\python.exe iq_data.py --folder path\to\recordings --output "IQ Results" --rbw 15000
```

Use either `--input` or `--folder`, not both. Default RBW is 15000 Hz. Optional flags: `--cmap jet|turbo|viridis|gray`, `--freq-smooth`, `--db-min`, `--db-max`, `--recorder-history path\to\history.json`, `--no-range-markers`, `--thumbnail` (also writes `<stem>.thumb.png`: the spectrogram alone at 320x160 px, for previews), `--title-centre` (adds the centre frequency to the PNG title, or "centre unknown").

The EXE converts without opening a window when `--input` is given (same `--recorder-history` and `--no-range-markers` flags):

```text
dist\IQ_Spectrogram_Converter.exe --input path\to\file.wav --output "IQ Results" --rbw 15000 --log run.txt
```

The window opens right away and shows "Loading engine..." until scipy and matplotlib have loaded in the background (about a second), then "Ready".

## Build the Windows EXE

On a PC with Python:

1. Double-click `build_exe.bat` (set `IQ_BUILD_NOPAUSE=1` for a scripted build). The first build can take several minutes. The build reads the version from `__version__` in `iq_gui.py` and embeds it, the Sensorz icon, and the company name into the EXE.
2. Run `dist\IQ_Spectrogram_Converter.exe`. You can copy that one file to another Windows PC.

The EXE is not stored in Git. Attach it to a GitHub Release when you share it.

Windows shows "Unknown publisher" on first open because the EXE is not code-signed. `sign_exe.ps1` signs it when a trusted certificate is available; what is needed and what was checked is in [SECURITY_NOTES.md](SECURITY_NOTES.md). Test results for this release are in [QA_REPORT.md](QA_REPORT.md); `qa_run.py` reruns them.

## Files

| Path | What it is |
| --- | --- |
| `iq_gui.py` | Desktop GUI |
| `iq_data.py` | STFT and PNG conversion |
| `iq_formats.py` | Readers for WAVE, XDAT, NCP and HDF5 recordings |
| `app_update.py` | Automatic updates for both apps: release feed, signed manifest, download, staging |
| `update_helper.py`, `update_helper.spec` | `SensorzUpdateHelper.exe`: installs an update after the app closes, undoes it if needed |
| `release/` | `publish_update.py` (sign, publish, withdraw releases), `staging_feed.py` (local test feed) |
| `UPDATES.md` | How updates work and how to publish them |
| `iq_metadata.py` | The file's own frequency metadata and the requested-range lookup (Recorder manifest / history) |
| `iq_theme.py` | Light and dark theme |
| `requirements.txt` | Python packages |
| `IQ_Spectrogram_Converter.spec` | PyInstaller config (version resource, icon, excludes) |
| `pyi_rth_iq.py` | Runtime hook for the EXE (matplotlib cache location) |
| `build_exe.bat` | EXE build |
| `sign_exe.ps1` | Authenticode signing with a trusted certificate |
| `qa_run.py` | Reusable QA suite (engine, GUI, EXE) |
| `Start IQ Converter.bat` | Create venv and launch GUI |
| `assets/` | Icons, logo, example PNG |
| `crfs_iq_recorder/` | The IQ Recorder (a separate app) |

Packages: numpy, matplotlib, scipy, soundfile, h5py (HDF5 recordings), cryptography (update signatures), Pillow, and tkinterdnd2 (drag-and-drop; the GUI still opens if that import fails). seaborn is no longer needed. Tkinter comes with a typical Windows Python install. `build_exe.bat` also installs PyInstaller.
