"""Automatic updates for the CRFS IQ Recorder and the IQ Spectrogram Converter.

Both apps share one public GitHub repository but are released separately:

- CRFS IQ Recorder:          tags ``v1.20.0``,           portable EXE + Inno Setup installer
- IQ Spectrogram Converter:  tags ``converter-v1.8.0``,  portable EXE

A release is offered as an update only when all of this holds:

- it is published (not a draft, not a prerelease) and its tag matches this
  product's own tag pattern exactly (the repository-wide "Latest" is ignored);
- it carries this product's update manifest and its Ed25519 signature, made
  with the release signing key (the public half is ``PUBLIC_KEYS``); the
  manifest names the product, version, tag, platform and every asset's size
  and SHA-256;
- its version is numerically higher than the installed one (1.10 > 1.9), and
  it has not already failed to install here;
- the asset this installation needs (portable EXE or installer) is listed in
  the manifest and attached to the release with the same size.

The download goes to a staging folder under %LOCALAPPDATA% and is checked
against the signed size and SHA-256 before anything is installed. Installing is
done after the app has exited, by a separate helper (``update_helper.py``) that
keeps the previous version until the new one has started, and puts it back if
not. Nothing here needs a token: the repository is public.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable

SCHEMA = 1
# Ed25519 public keys whose signatures are trusted (base64, raw 32 bytes). The private key
# never leaves the release PC (see docs/UPDATES.md); a new key is added here before the old
# one is retired.
PUBLIC_KEYS = ("miogElgwF518Yo1hjQ7/wHzDEroOvPACX7bdXZTbzuk=",)
REPO_OWNER = "ItayHararii"
REPO_NAME = "iq-spectrogram-converter"
API_BASE = "https://api.github.com"
# A staging feed for tests: another API base serving the same JSON. Signatures are still required.
FEED_ENV = "SENSORZ_UPDATE_FEED"
PLATFORM = "windows-x64"
USER_AGENT = "Sensorz-Updater/1"
HTTP_TIMEOUT_S = 20
MAX_RELEASE_PAGES = 3
CHECK_INTERVAL_S = 24 * 3600
FIRST_CHECK_DELAY_S = 45
# After a failed check (offline, timeout, interrupted download) the next try waits this long.
RETRY_AFTER_S = 3600
# Free space kept on the staging drive besides the download itself.
DISK_MARGIN_BYTES = 200 * 1024 * 1024
HELPER_NAME = "SensorzUpdateHelper.exe"

KIND_PORTABLE = "portable"
KIND_INSTALLER = "installer"
KIND_SOURCE = "source"
SCOPE_CURRENT_USER = "currentuser"
SCOPE_ALL_USERS = "allusers"


@dataclass(frozen=True)
class Product:
    id: str
    display: str
    tag_pattern: str
    manifest_name: str
    portable_asset: str
    installer_asset: str | None
    exe_name: str
    inno_app_id: str | None
    data_folder: str
    # Earlier names of data_folder: an update started by an older version reports there.
    legacy_folders: tuple[str, ...] = ()

    def tag_version(self, tag: str) -> tuple[int, ...] | None:
        match = re.fullmatch(self.tag_pattern, str(tag or ""))
        return tuple(int(part) for part in match.groups()) if match else None

    def tag_for(self, version: str) -> str:
        prefix = self.tag_pattern.split("(", 1)[0].replace("\\", "")
        return f"{prefix}{version}"

    @property
    def signature_name(self) -> str:
        return self.manifest_name + ".sig"


RECORDER = Product(
    id="crfs-iq-recorder",
    display="CRFS IQ Recorder",
    tag_pattern=r"v(\d+)\.(\d+)\.(\d+)",
    manifest_name="crfs-iq-recorder-update.json",
    portable_asset="CRFS_IQ_Recorder.exe",
    installer_asset="CRFS_IQ_Recorder_Setup.exe",
    exe_name="CRFS_IQ_Recorder.exe",
    inno_app_id="{412D456B-4D20-4833-9B9D-1CA45E84B2DB}",
    data_folder="CRFS IQ Recorder",
)
CONVERTER = Product(
    id="iq-spectrogram-converter",
    display="IQ Spectrogram Converter",
    tag_pattern=r"converter-v(\d+)\.(\d+)\.(\d+)",
    manifest_name="iq-spectrogram-converter-update.json",
    portable_asset="IQ_Spectrogram_Converter.exe",
    installer_asset=None,
    exe_name="IQ_Spectrogram_Converter.exe",
    inno_app_id=None,
    data_folder="IQ Spectrogram Converter",
    legacy_folders=("CRFS IQ Spectrogram Converter",),
)
PRODUCTS = {RECORDER.id: RECORDER, CONVERTER.id: CONVERTER}


class UpdateError(Exception):
    """Why a check, download or install did not happen. ``kind`` lets callers stay quiet about routine causes."""

    def __init__(self, kind: str, message: str, *, retry_at: float | None = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.retry_at = retry_at


def parse_version(text) -> tuple[int, ...] | None:
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", str(text or "").strip())
    return tuple(int(part) for part in match.groups()) if match else None


def version_text(version: tuple[int, ...]) -> str:
    return ".".join(str(part) for part in version)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime | None) -> str | None:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds") if moment else None


def _parse_iso(text) -> datetime | None:
    try:
        moment = datetime.fromisoformat(str(text))
    except (TypeError, ValueError):
        return None
    return moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


# ---------------------------------------------------------------------------
# Signed manifest
# ---------------------------------------------------------------------------
def verify_signature(data: bytes, signature_text: str, keys=None) -> bool:
    """True when `signature_text` (base64 Ed25519) signs `data` with one of the trusted keys."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    keys = PUBLIC_KEYS if keys is None else keys
    try:
        signature = base64.b64decode(str(signature_text).strip(), validate=True)
    except (ValueError, TypeError):
        return False
    for key in keys:
        try:
            Ed25519PublicKey.from_public_bytes(base64.b64decode(key)).verify(signature, data)
            return True
        except (InvalidSignature, ValueError):
            continue
    return False


@dataclass(frozen=True)
class ManifestAsset:
    kind: str
    platform: str
    name: str
    size: int
    sha256: str


@dataclass(frozen=True)
class Manifest:
    product: str
    version: tuple[int, ...]
    tag: str
    assets: tuple[ManifestAsset, ...]
    published: str = ""

    def asset(self, kind: str, platform: str = PLATFORM) -> ManifestAsset | None:
        return next((a for a in self.assets if a.kind == kind and a.platform == platform), None)


def parse_manifest(product: Product, data: bytes, *, tag: str) -> Manifest:
    """The manifest of `tag`, or UpdateError('invalid') when it does not describe exactly that release."""
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise UpdateError("invalid", f"the update manifest of {tag} is not valid JSON") from exc
    if not isinstance(raw, dict) or raw.get("schema") != SCHEMA:
        raise UpdateError("invalid", f"the update manifest of {tag} has an unknown format")
    if raw.get("product") != product.id:
        raise UpdateError("invalid", f"the update manifest of {tag} is for {raw.get('product')!r}, not {product.id}")
    version = parse_version(raw.get("version"))
    if version is None or raw.get("tag") != tag or product.tag_version(tag) != version:
        raise UpdateError("invalid", f"the update manifest of {tag} names another version or tag")
    assets = []
    for item in raw.get("assets") or []:
        try:
            asset = ManifestAsset(
                kind=str(item["kind"]),
                platform=str(item["platform"]),
                name=str(item["name"]),
                size=int(item["size"]),
                sha256=str(item["sha256"]).lower(),
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise UpdateError("invalid", f"the update manifest of {tag} lists an incomplete asset") from exc
        if asset.size <= 0 or not re.fullmatch(r"[0-9a-f]{64}", asset.sha256) or "/" in asset.name or "\\" in asset.name:
            raise UpdateError("invalid", f"the update manifest of {tag} lists an invalid asset")
        assets.append(asset)
    if not assets:
        raise UpdateError("invalid", f"the update manifest of {tag} lists no files")
    return Manifest(product.id, version, tag, tuple(assets), str(raw.get("published") or ""))


def build_manifest(product: Product, version: str, files: dict[str, Path], published: str | None = None) -> bytes:
    """Manifest bytes for a release: ``files`` maps kind ('portable' / 'installer') to the built file."""
    if parse_version(version) is None:
        raise ValueError(f"version {version!r} is not X.Y.Z")
    assets = []
    for kind, path in sorted(files.items()):
        path = Path(path)
        assets.append(
            {"kind": kind, "platform": PLATFORM, "name": path.name, "size": path.stat().st_size, "sha256": file_sha256(path)}
        )
    body = {
        "schema": SCHEMA,
        "product": product.id,
        "version": version,
        "tag": product.tag_for(version),
        "published": published or _iso(utc_now()),
        "assets": assets,
    }
    return (json.dumps(body, indent=2, sort_keys=True) + "\n").encode("utf-8")


def file_sha256(path: Path, *, chunk: int = 4 * 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


# ---------------------------------------------------------------------------
# Feed (GitHub releases API, or a staging feed with the same shape)
# ---------------------------------------------------------------------------
def _http_error(exc: Exception, what: str) -> UpdateError:
    if isinstance(exc, urllib.error.HTTPError):
        remaining = exc.headers.get("X-RateLimit-Remaining") if exc.headers else None
        if exc.code in (403, 429) and (remaining == "0" or exc.code == 429):
            reset = exc.headers.get("X-RateLimit-Reset") or ""
            retry_at = float(reset) if reset.isdigit() else time.time() + 3600
            return UpdateError("rate_limited", "GitHub's limit for update checks was reached; checking again later", retry_at=retry_at)
        return UpdateError("http", f"{what} failed (HTTP {exc.code})")
    reason = getattr(exc, "reason", exc)
    if isinstance(reason, TimeoutError) or "timed out" in str(reason).lower():
        return UpdateError("timeout", f"{what} timed out")
    return UpdateError("offline", "No connection to GitHub")


class Feed:
    def __init__(self, api_base: str | None = None, owner: str = REPO_OWNER, repo: str = REPO_NAME):
        self.api_base = (api_base or os.environ.get(FEED_ENV) or API_BASE).rstrip("/")
        self.owner = owner
        self.repo = repo

    def _open(self, url: str, *, accept: str = "application/vnd.github+json", headers: dict | None = None, timeout=HTTP_TIMEOUT_S):
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": accept, **(headers or {})})
        return urllib.request.urlopen(request, timeout=timeout)

    def _json(self, url: str, what: str):
        try:
            with self._open(url) as response:
                return json.loads(response.read().decode("utf-8"))
        except (urllib.error.URLError, OSError, ValueError) as exc:
            if isinstance(exc, ValueError) and not isinstance(exc, urllib.error.URLError):
                raise UpdateError("http", f"{what} returned something unreadable") from exc
            raise _http_error(exc, what) from exc

    def releases(self) -> list[dict]:
        out: list[dict] = []
        for page in range(1, MAX_RELEASE_PAGES + 1):
            batch = self._json(
                f"{self.api_base}/repos/{self.owner}/{self.repo}/releases?per_page=100&page={page}", "The update check"
            )
            if not isinstance(batch, list):
                raise UpdateError("http", "The update check returned something unreadable")
            out.extend(item for item in batch if isinstance(item, dict))
            if len(batch) < 100:
                break
        return out

    def release_by_tag(self, tag: str) -> dict | None:
        try:
            item = self._json(f"{self.api_base}/repos/{self.owner}/{self.repo}/releases/tags/{tag}", "Reading a release")
        except UpdateError as exc:
            if exc.kind == "http":
                return None
            raise
        return item if isinstance(item, dict) else None

    def small_asset(self, url: str, limit: int = 1024 * 1024) -> bytes:
        try:
            with self._open(url, accept="application/octet-stream") as response:
                data = response.read(limit + 1)
        except (urllib.error.URLError, OSError) as exc:
            raise _http_error(exc, "Reading the update manifest") from exc
        if len(data) > limit:
            raise UpdateError("invalid", "the update manifest is too large")
        return data

    def download(self, url: str, dest: Path, size: int, *, progress=None, cancel: threading.Event | None = None) -> None:
        """Fetch `url` into `dest` (resuming a partial `.part`); stops at `size` bytes."""
        part = dest.with_name(dest.name + ".part")
        have = part.stat().st_size if part.exists() else 0
        if have > size:
            part.unlink()
            have = 0
        headers = {"Range": f"bytes={have}-"} if have else {}
        try:
            response = self._open(url, accept="application/octet-stream", headers=headers, timeout=HTTP_TIMEOUT_S)
        except urllib.error.HTTPError as exc:
            if exc.code == 416 and have == size:
                part.replace(dest)
                return
            raise _http_error(exc, "The download") from exc
        except (urllib.error.URLError, OSError) as exc:
            raise _http_error(exc, "The download") from exc
        with response:
            if have and getattr(response, "status", 200) != 206:
                have = 0  # the server sent the whole file again
            mode = "ab" if have else "wb"
            try:
                with open(part, mode) as fh:
                    done = have
                    while done < size:
                        if cancel is not None and cancel.is_set():
                            raise UpdateError("cancelled", "The download was stopped")
                        block = response.read(min(1024 * 1024, size - done))
                        if not block:
                            break
                        fh.write(block)
                        done += len(block)
                        if progress is not None:
                            progress(done, size)
            except (urllib.error.URLError, OSError) as exc:
                if isinstance(exc, OSError) and getattr(exc, "winerror", None) in (39, 112):
                    raise UpdateError("disk", "Not enough free disk space for the update") from exc
                raise _http_error(exc, "The download") from exc
        if part.stat().st_size != size:
            raise UpdateError("offline", "The download was interrupted; it continues at the next check")
        part.replace(dest)


# ---------------------------------------------------------------------------
# Offers
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Offer:
    product: str
    version: tuple[int, ...]
    tag: str
    kind: str
    asset: ManifestAsset
    url: str
    manifest_bytes: bytes
    signature: str
    published: str = ""

    @property
    def version_text(self) -> str:
        return version_text(self.version)


def _release_assets(release: dict) -> dict[str, dict]:
    return {str(a.get("name")): a for a in release.get("assets") or [] if isinstance(a, dict) and a.get("name")}


def offer_from_release(feed: Feed, product: Product, release: dict, kind: str) -> Offer:
    """The verified offer in one release, or UpdateError('invalid') saying why it is not usable."""
    tag = str(release.get("tag_name") or "")
    assets = _release_assets(release)
    manifest_meta = assets.get(product.manifest_name)
    signature_meta = assets.get(product.signature_name)
    if manifest_meta is None or signature_meta is None:
        raise UpdateError("invalid", f"{tag} has no signed update manifest (incomplete release)")
    data = feed.small_asset(str(manifest_meta.get("browser_download_url")))
    signature = feed.small_asset(str(signature_meta.get("browser_download_url")), limit=4096).decode("ascii", "replace")
    if not verify_signature(data, signature):
        raise UpdateError("invalid", f"the update manifest of {tag} is not signed with the release key")
    manifest = parse_manifest(product, data, tag=tag)
    asset = manifest.asset(kind)
    if asset is None:
        raise UpdateError("invalid", f"{tag} has no {kind} file for {PLATFORM}")
    attached = assets.get(asset.name)
    if attached is None or int(attached.get("size") or -1) != asset.size:
        raise UpdateError("invalid", f"{tag} does not carry {asset.name} as signed (missing or a different size)")
    return Offer(product.id, manifest.version, tag, kind, asset, str(attached.get("browser_download_url")), data, signature, manifest.published)


def find_offer(
    feed: Feed,
    product: Product,
    installed: tuple[int, ...],
    kind: str,
    *,
    skip: set[str] = frozenset(),
    log: Callable[[str], None] | None = None,
) -> Offer | None:
    """The newest usable release of `product` above `installed`, skipping versions in `skip`."""
    candidates = []
    for release in feed.releases():
        if release.get("draft") or release.get("prerelease"):
            continue
        version = product.tag_version(release.get("tag_name"))
        if version is None or version <= installed or version_text(version) in skip:
            continue
        candidates.append((version, release))
    for version, release in sorted(candidates, key=lambda item: item[0], reverse=True):
        try:
            return offer_from_release(feed, product, release, kind)
        except UpdateError as exc:
            if exc.kind != "invalid":
                raise
            if log is not None:
                log(f"Skipped {release.get('tag_name')}: {exc.message}")
    return None


# ---------------------------------------------------------------------------
# This installation
# ---------------------------------------------------------------------------
def frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def _inno_install_location(app_id: str) -> list[tuple[str, Path]]:
    if sys.platform != "win32":
        return []
    import winreg

    key_name = rf"Software\Microsoft\Windows\CurrentVersion\Uninstall\{app_id}_is1"
    found = []
    for hive, scope in ((winreg.HKEY_CURRENT_USER, SCOPE_CURRENT_USER), (winreg.HKEY_LOCAL_MACHINE, SCOPE_ALL_USERS)):
        for view in (winreg.KEY_WOW64_64KEY, winreg.KEY_WOW64_32KEY):
            try:
                with winreg.OpenKey(hive, key_name, 0, winreg.KEY_READ | view) as key:
                    location, _ = winreg.QueryValueEx(key, "InstallLocation")
            except OSError:
                continue
            if location:
                found.append((scope, Path(str(location))))
                break
    return found


def install_kind(product: Product, exe_path: Path | None = None) -> tuple[str, str | None]:
    """('portable' | 'installer' | 'source', install scope for an installer copy)."""
    if not frozen() and exe_path is None:
        return KIND_SOURCE, None
    exe = Path(exe_path or sys.executable).resolve()
    if product.inno_app_id and product.installer_asset:
        for scope, location in _inno_install_location(product.inno_app_id):
            try:
                if exe.parent == location.resolve():
                    return KIND_INSTALLER, scope
            except OSError:
                continue
    return KIND_PORTABLE, None


def data_dir(product: Product) -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    return base / product.data_folder / "updates"


def legacy_data_dirs(product: Product) -> list[Path]:
    base = Path(os.environ.get("LOCALAPPDATA") or (Path.home() / "AppData" / "Local"))
    return [base / name / "updates" for name in product.legacy_folders]


def folder_writable(folder: Path) -> bool:
    probe = Path(folder) / f".sensorz_update_probe_{os.getpid()}"
    try:
        with open(probe, "wb"):
            pass
        probe.unlink()
        return True
    except OSError:
        return False


# ---------------------------------------------------------------------------
# Single instance (Windows named mutex in this user's session)
# ---------------------------------------------------------------------------
_instance_handles: list = []


def acquire_instance_lock(product: Product) -> bool:
    """True when this is the only running copy of `product` for this user; held until the process ends."""
    if sys.platform != "win32":
        return True
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.argtypes = [wintypes.LPVOID, wintypes.BOOL, wintypes.LPCWSTR]
    kernel32.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel32.CreateMutexW(None, False, f"Local\\Sensorz.{product.id}.instance")
    if not handle:
        return True
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        kernel32.CloseHandle(handle)
        return False
    _instance_handles.append(handle)
    return True


def _process_images() -> list[str]:
    """Full image paths of the running processes this user can query (Windows)."""
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.QueryFullProcessImageNameW.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD)]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
    count = 4096
    while True:
        arr = (wintypes.DWORD * count)()
        used = wintypes.DWORD()
        if not kernel32.K32EnumProcesses(arr, ctypes.sizeof(arr), ctypes.byref(used)):
            return []
        n = used.value // ctypes.sizeof(wintypes.DWORD)
        if n < count:
            break
        count *= 2
    images = []
    for pid in arr[:n]:
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            continue
        size = wintypes.DWORD(32768)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            images.append(buf.value)
        kernel32.CloseHandle(handle)
    return images


# ---------------------------------------------------------------------------
# State
# ---------------------------------------------------------------------------
def _read_json(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
    os.replace(tmp, path)


@dataclass
class Staged:
    version: str
    kind: str
    path: Path
    sha256: str
    size: int
    tag: str
    rollback: dict | None = None  # installer copies: the installed version's verified setup

    def as_dict(self) -> dict:
        return {
            "version": self.version, "kind": self.kind, "path": str(self.path), "sha256": self.sha256,
            "size": self.size, "tag": self.tag, "rollback": self.rollback,
        }

    @classmethod
    def from_dict(cls, data) -> "Staged | None":
        try:
            return cls(str(data["version"]), str(data["kind"]), Path(data["path"]), str(data["sha256"]),
                       int(data["size"]), str(data["tag"]), data.get("rollback"))
        except (KeyError, TypeError, ValueError):
            return None


@dataclass
class Outcome:
    result: str  # updated | rolled_back | failed | declined | deferred
    from_version: str
    to_version: str
    message: str = ""


@dataclass
class CheckResult:
    message: str
    offer: Offer | None = None
    staged: Staged | None = None
    error: UpdateError | None = None
    quiet: bool = True  # nothing the user needs to see unless they asked


class Updater:
    """Checks, downloads and hands an update to the helper. Thread-safe; never touches UI."""

    def __init__(
        self,
        product: Product,
        current_version: str,
        *,
        exe_path: Path | None = None,
        state_dir: Path | None = None,
        feed: Feed | None = None,
        log: Callable[[str], None] | None = None,
    ):
        self.product = product
        self.current = parse_version(current_version) or (0, 0, 0)
        self.current_text = version_text(self.current)
        self.exe_path = Path(exe_path or sys.executable).resolve()
        self.kind, self.scope = install_kind(product, exe_path)
        self.state_dir = Path(state_dir or data_dir(product))
        self.legacy_dirs = [] if state_dir else legacy_data_dirs(product)
        self.feed = feed or Feed()
        self._log = log or (lambda _text: None)
        self._lock = threading.Lock()
        self._adopt_legacy_state()

    def _adopt_legacy_state(self) -> None:
        """After a rename of the data folder: keep the customer's choice (automatic updates, failed versions)."""
        if self.state_path.exists():
            return
        for folder in self.legacy_dirs:
            old = _read_json(folder / "state.json")
            if old:
                keep = {k: old[k] for k in ("auto", "failed", "pending", "last_check") if k in old}
                with contextlib.suppress(OSError):
                    _write_json(self.state_path, keep)
                return

    # ------------------------------------------------------------------ state
    @property
    def state_path(self) -> Path:
        return self.state_dir / "state.json"

    def state(self) -> dict:
        return _read_json(self.state_path)

    def _update_state(self, **changes) -> dict:
        with self._lock:
            data = self.state()
            data.update(changes)
            _write_json(self.state_path, data)
            return data

    @property
    def auto(self) -> bool:
        return bool(self.state().get("auto", False))

    def set_auto(self, enabled: bool) -> None:
        self._update_state(auto=bool(enabled))

    @property
    def supported(self) -> bool:
        return self.kind in (KIND_PORTABLE, KIND_INSTALLER)

    def describe_install(self) -> str:
        if self.kind == KIND_INSTALLER:
            return "installed for all users" if self.scope == SCOPE_ALL_USERS else "installed for this user"
        if self.kind == KIND_PORTABLE:
            return "portable"
        return "run from source (updates are for the packaged app)"

    def failed_versions(self) -> dict:
        failed = self.state().get("failed")
        return failed if isinstance(failed, dict) else {}

    def staged(self) -> Staged | None:
        staged = Staged.from_dict(self.state().get("staged"))
        if staged is None:
            return None
        if parse_version(staged.version) is None or parse_version(staged.version) <= self.current:
            return None
        if staged.version in self.failed_versions():
            return None  # it failed here once; offering it again would loop
        try:
            if staged.path.stat().st_size != staged.size:
                return None
        except OSError:
            return None
        return staged

    def due(self) -> bool:
        data = self.state()
        retry_at = data.get("retry_at")
        if isinstance(retry_at, (int, float)) and time.time() < retry_at:
            return False
        last = _parse_iso(data.get("last_check"))
        return last is None or utc_now() - last >= timedelta(seconds=CHECK_INTERVAL_S - 600)

    # ------------------------------------------------------------------ check + download
    def check(self, *, download: bool = True, manual: bool = False, progress=None, cancel=None) -> CheckResult:
        if not self.supported:
            return CheckResult("Updates are installed for the packaged app only.", quiet=not manual)
        for _attempt in range(3):
            skip = set(self.failed_versions())
            try:
                offer = find_offer(self.feed, self.product, self.current, self.kind, skip=skip, log=self._log)
            except UpdateError as exc:
                return self._failed_check(exc)
            if offer is None:
                self._checked()
                failed = sorted(skip, key=lambda v: parse_version(v) or (0,))
                note = f" Version {failed[-1]} could not be installed earlier and is not tried again." if failed and manual else ""
                return CheckResult(f"{self.product.display} {self.current_text} is up to date.{note}")
            staged = self.staged()
            if staged is not None and staged.version == offer.version_text:
                self._checked()
                return CheckResult(f"Version {offer.version_text} is ready to install.", offer=offer, staged=staged, quiet=False)
            if not download:
                return CheckResult(f"Version {offer.version_text} is available.", offer=offer, quiet=False)
            try:
                staged = self.download(offer, progress=progress, cancel=cancel)
            except UpdateError as exc:
                if exc.kind == "invalid":
                    # A release whose files do not match its signed manifest is set aside; the next one is tried.
                    self._mark_failed(offer.version_text, exc.message)
                    continue
                result = self._failed_check(exc)
                result.offer = offer
                return result
            self._checked()
            return CheckResult(f"Version {offer.version_text} is ready to install.", offer=offer, staged=staged, quiet=False)
        return CheckResult("No usable update was found.", error=UpdateError("invalid", "No usable update was found."))

    def _checked(self) -> None:
        self._update_state(last_check=_iso(utc_now()), last_error=None, retry_at=None)

    def _failed_check(self, exc: UpdateError) -> CheckResult:
        """Offline, timeouts, limits and interrupted downloads: tried again later, never shown as a popup."""
        try:
            retry_s = max(5.0, float(os.environ.get("SENSORZ_UPDATE_RETRY_S", RETRY_AFTER_S)))
        except ValueError:
            retry_s = RETRY_AFTER_S
        retry_at = exc.retry_at if exc.kind == "rate_limited" and exc.retry_at else time.time() + retry_s
        self._update_state(last_error=exc.message, retry_at=retry_at)
        return CheckResult(exc.message, error=exc)

    def _mark_failed(self, version: str, reason: str) -> None:
        failed = self.failed_versions()
        failed[version] = {"reason": reason, "at": _iso(utc_now())}
        self._update_state(failed=failed)
        self._log(f"Version {version} set aside: {reason}")

    def download(self, offer: Offer, *, progress=None, cancel=None) -> Staged:
        folder = self.state_dir / "staging" / offer.version_text
        folder.mkdir(parents=True, exist_ok=True)
        self._clean_staging(keep=offer.version_text)
        need = offer.asset.size + DISK_MARGIN_BYTES
        if shutil.disk_usage(folder).free < need:
            raise UpdateError("disk", f"Not enough free disk space for the update (needs {need // (1024 * 1024)} MB)")
        dest = folder / offer.asset.name
        if not (dest.exists() and dest.stat().st_size == offer.asset.size and file_sha256(dest) == offer.asset.sha256):
            if dest.exists():
                dest.unlink()
            self.feed.download(offer.url, dest, offer.asset.size, progress=progress, cancel=cancel)
            if file_sha256(dest) != offer.asset.sha256:
                dest.unlink()
                raise UpdateError("invalid", f"The download of {offer.version_text} does not match its signed checksum; it was discarded")
        (folder / self.product.manifest_name).write_bytes(offer.manifest_bytes)
        (folder / self.product.signature_name).write_text(offer.signature, encoding="ascii")
        rollback = self._rollback_package(cancel) if offer.kind == KIND_INSTALLER else None
        staged = Staged(offer.version_text, offer.kind, dest, offer.asset.sha256, offer.asset.size, offer.tag, rollback)
        self._update_state(staged=staged.as_dict())
        self._log(f"Update {offer.version_text} downloaded and verified ({offer.asset.name}).")
        return staged

    def _rollback_package(self, cancel) -> dict:
        """The installed version's own signed setup, kept so a failed upgrade can be undone."""
        tag = self.product.tag_for(self.current_text)
        folder = self.state_dir / "rollback" / self.current_text
        unavailable = f"The installer of the current version ({tag}) is not available to undo an update; trying again later"
        release = self.feed.release_by_tag(tag)
        if release is None:
            raise UpdateError("unavailable", unavailable)
        try:
            offer = offer_from_release(self.feed, self.product, release, KIND_INSTALLER)
        except UpdateError as exc:
            if exc.kind == "invalid":
                raise UpdateError("unavailable", unavailable) from exc
            raise
        folder.mkdir(parents=True, exist_ok=True)
        dest = folder / offer.asset.name
        if not (dest.exists() and dest.stat().st_size == offer.asset.size and file_sha256(dest) == offer.asset.sha256):
            if dest.exists():
                dest.unlink()
            self.feed.download(offer.url, dest, offer.asset.size, cancel=cancel)
            if file_sha256(dest) != offer.asset.sha256:
                dest.unlink()
                raise UpdateError("unavailable", unavailable)
        return {"version": self.current_text, "path": str(dest), "sha256": offer.asset.sha256, "size": offer.asset.size}

    def _clean_staging(self, keep: str) -> None:
        root = self.state_dir / "staging"
        for child in root.iterdir() if root.is_dir() else []:
            if child.is_dir() and child.name != keep:
                shutil.rmtree(child, ignore_errors=True)

    # ------------------------------------------------------------------ install
    def needs_elevation(self) -> bool:
        if self.kind == KIND_INSTALLER:
            return self.scope == SCOPE_ALL_USERS
        return not folder_writable(self.exe_path.parent)

    def prepare_install(
        self,
        staged: Staged,
        *,
        restart: bool,
        helper_source: Path,
        backup: list[Path] = (),
        app_pid: int | None = None,
        app_args: list[str] = (),
    ) -> Path:
        """Verify the staged files again, back up settings and write the helper's plan. Returns the plan path."""
        if staged.version in self.failed_versions():
            raise UpdateError("invalid", f"Version {staged.version} could not be installed earlier and is not tried again")
        if file_sha256(staged.path) != staged.sha256:
            self._update_state(staged=None)
            raise UpdateError("invalid", "The downloaded update changed on disk and was discarded")
        if staged.kind == KIND_INSTALLER:
            rollback = staged.rollback or {}
            path = Path(str(rollback.get("path") or ""))
            if not path.is_file() or file_sha256(path) != rollback.get("sha256"):
                raise UpdateError("invalid", "The current version's installer (kept to undo the update) is missing")
        if not Path(helper_source).is_file():
            raise UpdateError("invalid", "The update helper is missing from this build")
        work = self.state_dir / "apply" / uuid.uuid4().hex[:12]
        work.mkdir(parents=True, exist_ok=True)
        helper = work / HELPER_NAME
        shutil.copy2(helper_source, helper)
        backups = []
        for index, source in enumerate(Path(p) for p in backup):
            if source.is_file():
                copy = work / "backup" / f"{index:03d}_{source.name}"
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, copy)
                backups.append({"source": str(source), "copy": str(copy)})
        token = uuid.uuid4().hex
        plan = {
            "schema": SCHEMA,
            "product": self.product.id,
            "display": self.product.display,
            "from_version": self.current_text,
            "to_version": staged.version,
            "kind": staged.kind,
            "scope": self.scope,
            "package": str(staged.path),
            "sha256": staged.sha256,
            "size": staged.size,
            "rollback": staged.rollback,
            "target_exe": str(self.exe_path),
            "app_pid": int(app_pid or os.getpid()),
            "app_args": list(app_args),
            "restart": bool(restart),
            "token": token,
            "state_dir": str(self.state_dir),
            "work_dir": str(work),
            "outcome_path": str(self.state_dir / "outcome.json"),
            "startup_marker": str(self.state_dir / f"startup-{token}.json"),
            "log_path": str(self.state_dir / "update.log"),
            "backups": backups,
            "wait_exit_s": 900,
            "selftest_timeout_s": 240,
            "startup_timeout_s": 180,
        }
        plan_path = work / "plan.json"
        _write_json(plan_path, plan)
        self._update_state(pending={"token": token, "from": self.current_text, "to": staged.version, "at": _iso(utc_now())})
        return plan_path

    def launch_helper(self, plan_path: Path) -> None:
        plan = _read_json(plan_path)
        helper = Path(plan["work_dir"]) / HELPER_NAME
        flags = 0
        if sys.platform == "win32":
            flags = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
        args = [str(helper), "--plan", str(plan_path)]
        try:
            subprocess.Popen(args, creationflags=flags | 0x01000000, close_fds=True, cwd=str(helper.parent))  # BREAKAWAY_FROM_JOB
        except OSError:
            subprocess.Popen(args, creationflags=flags, close_fds=True, cwd=str(helper.parent))

    # ------------------------------------------------------------------ after a restart
    def consume_outcome(self) -> Outcome | None:
        """What the helper reported (once). Also settles an update whose helper was stopped midway."""
        outcome_path = self.state_dir / "outcome.json"
        data = _read_json(outcome_path)
        for folder in self.legacy_dirs:
            if not data and (folder / "outcome.json").exists():
                # The update was installed by an older version, which reports in its own folder.
                outcome_path = folder / "outcome.json"
                data = _read_json(outcome_path)
        state = self.state()
        pending = state.get("pending") if isinstance(state.get("pending"), dict) else None
        if not data and pending and self._helper_running():
            # The helper is still checking this start (it may yet put the previous version back): not settled here.
            return None
        if not data and pending:
            age = utc_now() - (_parse_iso(pending.get("at")) or utc_now())
            if version_text(self.current) == pending.get("to"):
                data = {"result": "updated", "from": pending.get("from"), "to": pending.get("to"), "message": ""}
            elif age > timedelta(minutes=30):
                data = {"result": "failed", "from": pending.get("from"), "to": pending.get("to"),
                        "message": "the installation did not finish"}
        if not data:
            return None
        outcome = Outcome(str(data.get("result")), str(data.get("from") or ""), str(data.get("to") or ""), str(data.get("message") or ""))
        changes: dict = {"pending": None}
        if outcome.result in ("rolled_back", "failed"):
            failed = self.failed_versions()
            failed[outcome.to_version] = {"reason": outcome.message, "at": _iso(utc_now())}
            changes["failed"] = failed
        if outcome.result == "declined":
            changes["declined_at"] = _iso(utc_now())  # kept staged: installed only when Restart and update is pressed again
        elif outcome.result == "deferred":
            pass  # nothing changed and the cause was temporary (file in use, app still open): tried again next time
        else:
            changes["staged"] = None
            shutil.rmtree(self.state_dir / "staging", ignore_errors=True)
        self._update_state(**changes)
        with contextlib.suppress(OSError):
            outcome_path.unlink()
        if outcome.result == "updated":
            self._clean_after_update()
        return outcome

    def _helper_running(self) -> bool:
        """True while an update helper started from this product's update folders is still running."""
        folders = [self.state_dir, *self.legacy_dirs]
        images = [p / HELPER_NAME for f in folders if (f / "apply").is_dir() for p in (f / "apply").iterdir() if p.is_dir()]
        if not images or sys.platform != "win32":
            return False
        wanted = {os.path.normcase(str(p)) for p in images}
        return any(os.path.normcase(image) in wanted for image in _process_images())

    def _clean_after_update(self) -> None:
        previous = self.exe_path.with_name(self.exe_path.name + ".previous")
        with contextlib.suppress(OSError):
            previous.unlink()
        shutil.rmtree(self.state_dir / "apply", ignore_errors=True)
        for folder in self.legacy_dirs:
            for leftover in ("staging", "apply", "rollback"):
                shutil.rmtree(folder / leftover, ignore_errors=True)
        rollback = self.state_dir / "rollback"
        for child in rollback.iterdir() if rollback.is_dir() else []:
            if child.name != self.current_text:
                shutil.rmtree(child, ignore_errors=True)


# ---------------------------------------------------------------------------
# Command-line hooks used by both apps
# ---------------------------------------------------------------------------
SELFTEST_FLAG = "--update-selftest"
STARTED_FLAG = "--update-done"
FAILED_FLAG = "--update-failed"


def write_selftest_result(path: str, product: Product, version: str) -> None:
    _write_json(Path(path), {"product": product.id, "version": version, "pid": os.getpid()})


def note_started(argv: list[str], product: Product, version: str) -> None:
    """Tell the helper this version reached its main window (``--update-done <token>``)."""
    if STARTED_FLAG not in argv:
        return
    index = argv.index(STARTED_FLAG)
    token = argv[index + 1] if index + 1 < len(argv) else ""
    if not re.fullmatch(r"[0-9a-f]{32}", token):
        return
    marker = {"product": product.id, "version": version, "pid": os.getpid()}
    with contextlib.suppress(OSError):
        _write_json(data_dir(product) / f"startup-{token}.json", marker)
    for folder in legacy_data_dirs(product):
        # A helper started by a version that used an older folder name waits there.
        if folder.is_dir():
            with contextlib.suppress(OSError):
                _write_json(folder / f"startup-{token}.json", marker)


def helper_source() -> Path:
    """The helper EXE bundled with this app."""
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
    for candidate in (base / "update_helper" / HELPER_NAME, Path(__file__).resolve().parent / "dist" / HELPER_NAME):
        if candidate.is_file():
            return candidate
    return base / "update_helper" / HELPER_NAME


def outcome_text(outcome: Outcome, display: str) -> tuple[str, bool]:
    """(short message, is_error) for an outcome shown once after start."""
    if outcome.result == "updated":
        return f"{display} was updated to {outcome.to_version}.", False
    if outcome.result == "declined":
        return f"The update to {outcome.to_version} was not installed: Windows permission was not given.", True
    if outcome.result == "deferred":
        return f"The update to {outcome.to_version} will be installed later ({outcome.message}).", False
    reason = f" ({outcome.message})" if outcome.message else ""
    return f"The update to {outcome.to_version} could not be installed{reason}. {outcome.from_version} is still in use.", True
