# Security notes - IQ Spectrogram Converter

Why Windows warns when the EXE is opened, what was checked, what was changed,
and what is still needed. Written for release 1.4.0; hash and version updated for 1.10.4 (14 December 2026; still unsigned - no certificate on the build PC).

## Why Windows shows a warning

`IQ_Spectrogram_Converter.exe` is a PyInstaller one-file build. It is not
Authenticode-signed, so Windows SmartScreen reports "Unknown publisher" and,
for a file downloaded from the internet or copied from a share, shows the
"Windows protected your PC" screen until the user clicks "More info" and "Run
anyway". This is SmartScreen reputation, not a malware detection: a new
unsigned file has no download history, so it is treated as unknown.

A one-file PyInstaller EXE also unpacks itself into %TEMP% on every launch,
which is a pattern some antivirus heuristics inspect. Nothing was flagged on
the build PC (see below), but a different corporate AV may still quarantine
an unknown unsigned executable. If that happens, send the file hash below to
the IT team so they can allow-list it, instead of disabling protection.

Three different Windows protections produce three different messages. They
need different actions, so identify which one is talking before changing
anything:

| Message | Protection | Meaning | What helps |
| --- | --- | --- | --- |
| "Windows protected your PC" with a "More info" link and a "Run anyway" button | SmartScreen (reputation) | Unsigned or new file with no download history. Not a malware verdict. | "Run anyway" once; the app then opens normally. Signing with a trusted certificate removes it. |
| "Part of this app has been blocked" or "This app has been blocked by Smart App Control", no "Run anyway" | Smart App Control (Windows 11, enforced on new PCs) | The policy refuses to run unsigned apps whose reputation Microsoft's cloud does not already know. There is no per-file override. | Only a signed release or an app that Microsoft's cloud already classifies as safe runs. Turning Smart App Control off is a one-way system setting the user would have to choose; do not ask for it in the field. |
| Defender notification "Threat found" / the file disappears into quarantine; `Get-MpThreatDetection` lists it | Antivirus detection | A signature or heuristic matched. | Submit the file to Microsoft for analysis, give the SHA-256 to IT for an allow-list entry. Do not disable protection. |

The Recorder's `crfs_iq_recorder/docs/DISTRIBUTION.md` has the full procedure
(including Controlled folder access, which blocks writes into Documents,
Desktop and Pictures) and the diagnosis script
`crfs_iq_recorder/packaging/diagnose_block.ps1`; both apply to this EXE too.

## What was checked on the build PC (10 October 2026)

| Check | Command | Result |
| --- | --- | --- |
| Defender state | `Get-MpComputerStatus` | Antivirus and real-time protection on, signatures 1.459.647.0 (updated 9 Oct 2026) |
| Scan of the EXE | `Start-MpScan -ScanPath <exe> -ScanType CustomScan` | Completed, nothing flagged |
| Detection history | `Get-MpThreatDetection` | No detections for this EXE, none at all in the last 30 days |
| Exclusions | `Get-MpPreference` | No exclusion was added for this app or folder |
| Signature | `Get-AuthenticodeSignature` | NotSigned |
| Code-signing certificates | `Get-ChildItem Cert:\CurrentUser\My -CodeSigningCert`, same for `Cert:\LocalMachine\My` | None installed |
| signtool.exe | PATH and `Windows Kits\10\bin\*\x64` | Not installed |

No Defender exclusion was added and no protection was disabled. A self-signed
certificate was not created: SmartScreen treats a self-signed signature the
same as no signature, so it would only mislead users.

## What changed in this release

1.9.0 renames the app to "IQ Spectrogram Converter" (version resource, window, data
folder `%LOCALAPPDATA%\IQ Spectrogram Converter`; the old folder is still read for the
update in progress and the automatic-updates choice), moves Display and Updates into a
Settings window and accepts a folder as input. No new package, network access or build
change.

1.8.0 adds automatic updates (see `UPDATES.md`). New network access: when the user
turns on Automatic updates or presses Check for updates, the app reads the public
release list of this repository from `api.github.com` (anonymous, about once a day)
and downloads release files from `github.com`; nothing is sent besides the request
itself, and no token or credential is stored or used. Every download is checked
against an Ed25519-signed manifest (public key built in; the private key never leaves
the release PC) before it is installed. New package: `cryptography` (signature check).
New file: `SensorzUpdateHelper.exe`, bundled inside the EXE and copied to
`%LOCALAPPDATA%\IQ Spectrogram Converter\updates` (1.8.0: `CRFS IQ Spectrogram Converter`) when an update is installed; it
replaces the EXE after the app has closed and puts the previous one back if the new
one does not start. A Windows permission prompt appears only when the EXE sits in a
folder the user cannot change and the user presses Restart and update.

1.7.1 also reads HDF5 recordings whose I/Q channel is stored as flat members
(Narda SignalShark), and its tooltips are owned by the app window instead of
being always-on-top; no package or build change.

1.7.0 (XDAT, NCP and HDF5 recordings) adds one package, h5py (and the HDF5
library it ships), to read HDF5 recordings; no network access and no other
change to the build settings. Besides a WAV, the app now reads, read-only, an
`.xdat` with the `.xhdr` beside it, an `.ncp` and an `.h5` / `.hdf5` file.
HDF5 file locking is turned off for the app's own process
(`HDF5_USE_FILE_LOCKING=FALSE`) because it only reads.

1.6.0 (requested-range markers) added no package, no network access and no
change to the build settings. To label the plots, the app now reads, read-only,
the `meta` chunk at the end of the WAV, a `<recording>.cellular.json`
manifest beside it, and the IQ Recorder's recording history (by default
under %LOCALAPPDATA%\CRFS IQ Recorder, or the file named in the settings or the
`IQ_RECORDER_HISTORY` variable). These files are opened with full sharing so
the Recorder can keep replacing them, and nothing is written to them.

The items below were introduced in 1.4.0 and still apply:

- Version resource embedded in the EXE (`IQ_Spectrogram_Converter.spec`):
  CompanyName "Sensorz", ProductName and FileDescription "IQ Spectrogram
  Converter" (since 1.9.0; earlier "CRFS IQ Spectrogram Converter"), FileVersion and ProductVersion 1.4.0, LegalCopyright,
  OriginalFilename. Explorer, Task Manager, and the SmartScreen dialog now show
  a real name instead of blanks.
- Sensorz icon embedded (`--icon`), UPX compression turned off (UPX-packed
  executables are a common heuristic trigger and also slowed startup).
- Unused packages left out of the bundle (seaborn, Qt bindings, test suites).
- `sign_exe.ps1` added: signs with a certificate from the Windows store or a
  PFX kept outside the repo, timestamps with SHA-256, refuses self-signed
  certificates, verifies the result. `build_exe.bat` calls it when
  `CRFS_SIGN_THUMBPRINT` or `CRFS_SIGN_PFX` is set (same variables as the
  Recorder build).

## What is still needed to remove the warning

1. A code-signing certificate from a trusted CA, issued to Sensorz. Options:
   - EV code-signing certificate (hardware token). Signed files start with
     SmartScreen reputation, so the warning normally disappears immediately.
   - OV code-signing certificate. Cheaper, but a newly signed file still has to
     build download reputation before the warning stops; this can take weeks.
   - Azure Trusted Signing (subscription, identity validation of the
     company). Behaves like EV for SmartScreen and does not need a token.
2. Install the Windows SDK "Signing Tools for Desktop Apps" (signtool.exe) on
   the build PC.
3. Sign after every build:
   `powershell -ExecutionPolicy Bypass -File sign_exe.ps1`
   (set `CRFS_SIGN_THUMBPRINT` or `CRFS_SIGN_PFX` + `CRFS_SIGN_PFX_PASSWORD`
   first). Signing uses `/fd SHA256 /td SHA256 /tr http://timestamp.digicert.com`.

Signing does not guarantee that every warning vanishes. SmartScreen reputation
still depends on the certificate type and download history, and third-party
antivirus products apply their own rules.

## Microsoft submission note (for a false positive or to build reputation)

If Defender or SmartScreen flags the file, submit it at
https://www.microsoft.com/wdsi/filesubmission (choose "Software developer").
Use these details for the current build:

| Field | Value |
| --- | --- |
| Product name | IQ Spectrogram Converter |
| Publisher / company | Sensorz |
| Version | 1.10.4 |
| File name | IQ_Spectrogram_Converter.exe |
| Size | 83,217,751 bytes (79 MB) |
| SHA-256 | B4F74E6B53DA956363E9866CF6DD23624866D86C5229285BACB169ABD2D3F63A |
| Build tool | PyInstaller 6.22.0, Python 3.13.14, one-file, windowed, no UPX |
| What it does | Reads an IQ recording (WAVE, XDAT, NCP, HDF5, SigMF or raw IQ), computes an STFT, writes a PNG spectrogram. Reads (never writes) the IQ Recorder's manifest and history files to label the requested frequency range. With automatic updates on (off by default), it reads this repository's public release list from api.github.com once a day and downloads signed releases from github.com; otherwise no network access. No installer, no registry changes. Settings are stored in a JSON file next to the EXE; a matplotlib cache and the update files under %LOCALAPPDATA%\IQ Spectrogram Converter. |

Recompute the hash after every rebuild (`Get-FileHash dist\IQ_Spectrogram_Converter.exe -Algorithm SHA256`);
a new build is a new file to SmartScreen.

CRFS IQ Recorder 1.23.4 (same release process, also unsigned): `CRFS_IQ_Recorder.exe` SHA-256
13ABBDC13134CB1FDD8F21E43B9A0B065F4DEF59A28EC8633AB5E84D4322DA7B, `CRFS_IQ_Recorder_Setup.exe` SHA-256
4D78850B5F27E6551DAD4D93FB319F0F7924905080505A936E71C3C5BE013FAB.

## What stays out of Git

Certificates, PFX files, passwords, and thumbprints are read from environment
variables only. The EXE itself, recordings (`*.wav`), and local settings are
ignored by `.gitignore`.
