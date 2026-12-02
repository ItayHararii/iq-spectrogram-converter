IQ Spectrogram Converter
========================

Turns an IQ recording into a PNG: spectrum on top (dBFS/bin, average +
peak-hold) and spectrogram underneath. Works with recordings from any
sensor that writes WAVE (stereo, I left and Q right), XDAT, NCP, HDF5
(ITU-R SM.2117), SigMF or raw IQ (.cfile, .cf32, .cs16, .cs8, .cu8).
Raw IQ has no header: set its sample rate (and sample type) in
Settings > Raw IQ files. Settings > Folders: include subfolders, skip
recordings already converted. (1.10.0)


RUN THE GUI
-----------
Double-click:  Start IQ Converter.bat

Needs Python 3 on PATH. First run creates a venv and installs
requirements.txt. Later runs just open the app.

After that, Run_IQ_GUI.bat starts the GUI without checking packages.

Optional EXE (no Python on the target PC):
  Double-click build_exe.bat
  Then run dist\IQ_Spectrogram_Converter.exe

The EXE is not stored in Git. It is attached to the GitHub Release.


USE
---
- Drop or browse an IQ recording, or a folder of recordings (a folder
  converts every recording in it, one PNG each)
- Confirm the output folder (default: IQ Results)
- Set RBW in Hz, or use 5 / 15 / 30 / 50 kHz
- Click Convert

Settings (top right, next to the theme toggle): colormap, frequency
smooth, dB scale, range markers, open when done, and automatic updates.
Also: Cancel, dark/light theme, Open image / Open output folder.


COMMAND LINE
------------
venv\Scripts\python.exe iq_data.py --input file.wav --output "IQ Results" --rbw 15000
venv\Scripts\python.exe iq_data.py --folder recordings --output "IQ Results" --rbw 15000

Optional: --cmap, --freq-smooth, --db-min, --db-max

The EXE converts without a window when --input is given:
dist\IQ_Spectrogram_Converter.exe --input file.wav --output "IQ Results" --rbw 15000 --log run.txt


REQUIREMENTS
------------
Python 3, plus: numpy, matplotlib, scipy, soundfile, h5py, cryptography,
Pillow, tkinterdnd2 (see requirements.txt).
