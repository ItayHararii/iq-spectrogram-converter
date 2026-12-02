# Automatic updates (CRFS IQ Recorder and IQ Spectrogram Converter)

Both apps update themselves from the GitHub releases of this repository, each from its own releases:

| App | Tag | Files on the release |
| --- | --- | --- |
| CRFS IQ Recorder | `v1.20.0` | `CRFS_IQ_Recorder.exe` (portable), `CRFS_IQ_Recorder_Setup.exe` (installer), `crfs-iq-recorder-update.json` + `.sig` |
| IQ Spectrogram Converter | `converter-v1.8.0` | `IQ_Spectrogram_Converter.exe` (portable), `iq-spectrogram-converter-update.json` + `.sig` |

The repository is public, so customers download without a GitHub account or token. Nothing in the apps holds a credential.

## For customers

**Settings → Updates** (Recorder: Settings dialog; Converter: the ⚙ Settings button top right) shows the installed version, an **Automatic updates** switch (off until the customer turns it on; the choice is remembered), **Check for updates**, and **Restart and update** when a new version has been downloaded.

With automatic updates on, the app checks about 45 seconds after it starts and then once a day while it runs, downloads a new version in the background, and installs it when the app is closed. **Restart and update** installs it at once. Nothing is installed while work is in progress: a recording, an Excel Collection (running, paused or waiting for its next scheduled pass), a download, a spectrogram, a merge, an Excel update or a sensor clock change in the Recorder; a conversion in the Converter. The button stays greyed out and says what it waits for. A schedule is never cut short and the app never starts a recording because it was updated; after a restart the existing missed-pass handling applies as before.

Offline, slow connections, GitHub's limit for anonymous checks and interrupted downloads never block the app or show a popup: the status line in Updates says what happened, and the app tries again about an hour later (an interrupted download continues where it stopped).

After an update, the app shows once "CRFS IQ Recorder was updated to 1.20.1." (Activity panel and status bar). If the new version does not start, the previous version is put back and the app says so once ("The update to 1.20.1 could not be installed (...). 1.20.0 is still in use."); that version is not tried again, only a newer one.

Installed copies (Setup): the update runs the new installer silently in the same scope as before (this user or all users), so the folder, Start-menu and desktop shortcuts and the uninstall entry stay as they were. An installation for all users (Program Files) needs administrator permission for every update: Windows shows its normal permission prompt when **Restart and update** is pressed, never on its own when the app closes. The same applies to a portable EXE kept in a folder the user cannot change.

Settings, passwords, sensor profiles, schedules, queues, the recording history, Excel workbooks, IQ files and spectrograms are not touched by an update. The settings files are copied before installing and copied back if the update is undone.

### One-time step for current customers

Versions before **Recorder 1.20.0** and **Converter 1.8.0** have no updater. Install the new version once by hand; from then on updates are automatic once the switch is on:

- **Portable EXE:** download the EXE from the [releases page](https://github.com/ItayHararii/iq-spectrogram-converter/releases), close the app, and replace the old EXE with it (same name, same folder).
- **Recorder installed with Setup:** download `CRFS_IQ_Recorder_Setup.exe` from the release and run it; choose the same option as last time (for all users or only for me). It upgrades in place.

Then open the app, go to **Settings → Updates** and turn on **Automatic updates**.

Details of each update are written to `%LOCALAPPDATA%\CRFS IQ Recorder\updates\update.log` (Converter: `%LOCALAPPDATA%\IQ Spectrogram Converter\updates\update.log`; 1.8.0 used `CRFS IQ Spectrogram Converter`, and 1.9.0 picks up its settings and any update it started from there).

## How a release is chosen and checked

1. The app lists the repository's releases through the GitHub API (anonymous, about once a day; the repository-wide "Latest" is ignored).
2. It keeps published releases (no drafts, no prereleases) whose tag matches its own pattern exactly (`v1.2.3` for the Recorder, `converter-v1.2.3` for the Converter), whose version is numerically higher than the installed one (1.10 is newer than 1.9; nothing older is ever installed) and that has not failed here before.
3. From the newest down, it reads the release's update manifest and its signature. The manifest names the product, version, tag, platform (`windows-x64`) and the exact size and SHA-256 of every file. It is signed with an Ed25519 key that exists only on the release PC; the apps carry the public key (`PUBLIC_KEYS` in `app_update.py`). A release without a valid signature, for another product, or whose files are missing or a different size is skipped.
4. The file this installation needs (portable EXE or installer) is downloaded into `%LOCALAPPDATA%\<app>\updates\staging\<version>\` and checked against the signed size and SHA-256. A file that does not match is deleted, that version is set aside, and the next newest one is tried. An installed Recorder also keeps the current version's own signed installer, to undo the update if needed.
5. When it is time to install, the app checks the file once more, copies the settings files aside, writes a plan and starts `SensorzUpdateHelper.exe` (bundled in the app, copied to the update folder so it never runs from the folder it changes), then closes.
6. The helper waits until every copy of the app has closed, checks the file again and keeps it open so nothing can swap it, then:
   - portable: copies the new EXE beside the old one, keeps the old one as `<name>.exe.previous` and swaps the new one in with one atomic rename, so the EXE is never missing even if the helper is stopped;
   - installed: runs the new installer with `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART /NOCLOSEAPPLICATIONS /SP- /CURRENTUSER` (or `/ALLUSERS`).
7. It starts the new version once with `--update-selftest` (loads everything, no window, touches no user file); after **Restart and update** it also starts it normally and waits for its window. If either fails, it puts the previous version back (the `.previous` EXE, or the previous installer silently), restores the settings copies, records the outcome and starts the previous version again. It never retries by itself.
8. The next start reads the outcome once, removes `.previous` and the staging files, and shows the result.

Only one copy of each app runs at a time per user (a second start says the app is already open), and only one helper per app runs at a time.

## Publishing a release (the steps to follow)

Needs: Python with `cryptography` (the Converter's `venv` or the Recorder's `.venv`), the GitHub CLI signed in (`gh auth login`), and the signing key (see below).

### Recorder

1. Set `__version__` in `crfs_iq_recorder/crfs_iq_recorder/__init__.py` (and the Quick Start **Version**).
2. Build: in `crfs_iq_recorder`, `set CRFS_BUILD_INSTALLER=1` then `build_exe.bat` (builds the update helper first, then the EXE and the Setup). Copy both to `crfs_iq_recorder\dist\release-X.Y.Z\`.
3. Test the build (packaged smoke test; for updater changes also the staging-feed test below).
4. Commit, create the annotated tag `vX.Y.Z`, push the branch and the tag.
5. Publish (from the repository folder):

   ```text
   venv\Scripts\python.exe release\publish_update.py publish --product crfs-iq-recorder --version X.Y.Z ^
       --asset portable=crfs_iq_recorder\dist\release-X.Y.Z\CRFS_IQ_Recorder.exe ^
       --asset installer=crfs_iq_recorder\dist\release-X.Y.Z\CRFS_IQ_Recorder_Setup.exe ^
       --notes release_notes.md
   ```

### Converter

1. Set `__version__` in `iq_gui.py` (and README "Current version").
2. Build: `build_exe.bat` (helper first, then the EXE).
3. Test, commit, create the tag `converter-vX.Y.Z`, push branch and tag.
4. Publish:

   ```text
   venv\Scripts\python.exe release\publish_update.py publish --product iq-spectrogram-converter --version X.Y.Z ^
       --asset portable=dist\IQ_Spectrogram_Converter.exe --notes release_notes.md
   ```

`publish` refuses to run when the version in the source differs, the tag is not on the remote, or a release with that tag already exists (assets are never replaced). It signs the manifest, creates the release **as a draft** with every file, reads the files back from GitHub and checks their SHA-256 and the signature, and only then publishes. Customers' apps ignore drafts, so a half-uploaded release is never offered. Finally it confirms that an anonymous check offers the new version.

### Withdrawing a defective update

```text
venv\Scripts\python.exe release\publish_update.py withdraw --tag v1.20.1 --reason "crashes when ..."
```

The release becomes a prerelease (apps skip prereleases) and its notes say why; nothing is deleted, and the previous release becomes the newest offered again. Apps that already installed it stay on it until a newer version is published: publish a fixed version (for example 1.20.2). `restore --tag v1.20.1` offers it again.

### Testing a release before publishing (staging feed)

```text
venv\Scripts\python.exe release\publish_update.py sign --product iq-spectrogram-converter --version X.Y.Z ^
    --asset portable=dist\IQ_Spectrogram_Converter.exe --out feed\converter-vX.Y.Z
copy dist\IQ_Spectrogram_Converter.exe feed\converter-vX.Y.Z\
venv\Scripts\python.exe release\staging_feed.py --root feed --port 8765
```

Start an older updater-enabled build with `SENSORZ_UPDATE_FEED=http://127.0.0.1:8765` and a separate `LOCALAPPDATA` folder; it sees only the staging feed. Signatures are still required.

Test-only switches (never needed by customers): `SENSORZ_UPDATE_FIRST_CHECK_S`, `SENSORZ_UPDATE_TICK_S`, `SENSORZ_UPDATE_RETRY_S` (shorter timings), `SENSORZ_UPDATE_TEST_ACTION=exit|restart` (the app closes itself, or presses Restart and update, once an update is ready and nothing is in progress), `SENSORZ_TEST_OFFSCREEN=1` (Converter without a window; the Recorder uses `QT_QPA_PLATFORM=offscreen`).

## The signing key

- Private key: `%USERPROFILE%\.sensorz-update-signing\update_signing_key.pem` on the release PC (readable only by that account), or the file named in `SENSORZ_UPDATE_SIGNING_KEY`. It is not in the repository, not in any build and not on GitHub.
- **Back it up** (encrypted USB stick or password manager). Without it no further update can be published to existing installations; they would need another manual install.
- If it is lost or leaked: generate a new key, add its public half to `PUBLIC_KEYS` in `app_update.py` next to the old one, publish a release signed with the old key (if still available) so installations learn the new key, then remove the old key in a later release. A leaked key is otherwise only stopped by a manual reinstall.
- Public key in the apps: `miogElgwF518Yo1hjQ7/wHzDEroOvPACX7bdXZTbzuk=`.

## Windows code signing

The EXEs, installer and helper are not Authenticode-signed yet (no certificate on the build PC); SmartScreen may show "Unknown publisher" for a manual download. Updates are authenticated by the signed manifest above, which proves the files come from the release key holder; it does not replace Authenticode for Windows' own checks. When a code-signing certificate is available, `build_exe.bat` signs the EXE, the installer and the update helper automatically (see `SECURITY_NOTES.md` and `crfs_iq_recorder/docs/DISTRIBUTION.md`).
