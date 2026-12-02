"""Publish a Recorder or Converter release that the apps' automatic updates can find.

    python release/publish_update.py publish --product crfs-iq-recorder --version 1.20.0 \\
        --asset portable=crfs_iq_recorder/dist/release-1.20.0/CRFS_IQ_Recorder.exe \\
        --asset installer=crfs_iq_recorder/dist/release-1.20.0/CRFS_IQ_Recorder_Setup.exe \\
        --notes release_notes.md
    python release/publish_update.py withdraw --tag v1.20.1 --reason "crashes on start with ..."
    python release/publish_update.py restore --tag v1.20.1
    python release/publish_update.py sign ...      (manifest + signature only, for a staging feed)

``publish`` checks the version against the source, signs the update manifest with the key
kept outside the repository (``SENSORZ_UPDATE_SIGNING_KEY``, default
``%USERPROFILE%\\.sensorz-update-signing\\update_signing_key.pem``), creates the GitHub
release as a draft with every file, reads the files back from GitHub and checks their
SHA-256 and the signature, and only then publishes it. Customers' apps never see a draft,
so a release is offered only once it is complete. ``withdraw`` marks a release as a
prerelease (apps skip prereleases; nothing is deleted); ``restore`` undoes that.
Needs the GitHub CLI signed in (``gh auth login``).
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import app_update  # noqa: E402

REPO = f"{app_update.REPO_OWNER}/{app_update.REPO_NAME}"
DEFAULT_KEY = Path(os.environ.get("USERPROFILE", str(Path.home()))) / ".sensorz-update-signing" / "update_signing_key.pem"


def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    raise SystemExit(1)


def gh(*args: str, capture: bool = True) -> str:
    done = subprocess.run(["gh", *args], capture_output=capture, text=True, encoding="utf-8")
    if done.returncode != 0:
        fail(f"gh {' '.join(args[:3])} failed: {(done.stderr or done.stdout or '').strip()}")
    return done.stdout or ""


def source_version(product: app_update.Product) -> str:
    if product is app_update.RECORDER:
        text = (ROOT / "crfs_iq_recorder" / "crfs_iq_recorder" / "__init__.py").read_text(encoding="utf-8")
    else:
        text = (ROOT / "iq_gui.py").read_text(encoding="utf-8")
    match = re.search(r'^__version__\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return match.group(1) if match else ""


def load_key(path: Path):
    from cryptography.hazmat.primitives import serialization

    if not path.is_file():
        fail(f"Signing key not found: {path}. Set SENSORZ_UPDATE_SIGNING_KEY or restore the key from its backup.")
    return serialization.load_pem_private_key(path.read_bytes(), None)


def sign_manifest(product: app_update.Product, version: str, assets: dict[str, Path], key_path: Path, out: Path) -> tuple[Path, Path]:
    for kind, path in assets.items():
        if kind not in (app_update.KIND_PORTABLE, app_update.KIND_INSTALLER):
            fail(f"unknown asset kind {kind!r}")
        if not path.is_file():
            fail(f"missing file {path}")
    if set(assets) != ({"portable", "installer"} if product.installer_asset else {"portable"}):
        fail(f"{product.display} needs: " + (", ".join(["portable", "installer"] if product.installer_asset else ["portable"])))
    expected = {"portable": product.portable_asset, "installer": product.installer_asset}
    for kind, path in assets.items():
        if path.name != expected[kind]:
            fail(f"the {kind} file must be named {expected[kind]}, not {path.name}")
    data = app_update.build_manifest(product, version, assets)
    signature = base64.b64encode(load_key(key_path).sign(data)).decode("ascii")
    if not app_update.verify_signature(data, signature):
        fail("the signature does not verify with the public key built into the apps (wrong signing key?)")
    out.mkdir(parents=True, exist_ok=True)
    manifest = out / product.manifest_name
    sig = out / product.signature_name
    manifest.write_bytes(data)
    sig.write_text(signature + "\n", encoding="ascii")
    return manifest, sig


def parse_assets(items: list[str]) -> dict[str, Path]:
    out = {}
    for item in items:
        kind, _, path = item.partition("=")
        out[kind.strip()] = Path(path.strip()).resolve()
    return out


def cmd_sign(args) -> None:
    product = app_update.PRODUCTS[args.product]
    manifest, sig = sign_manifest(product, args.version, parse_assets(args.asset), Path(args.key), Path(args.out))
    print(f"Signed {manifest} and {sig}")


def cmd_publish(args) -> None:
    product = app_update.PRODUCTS[args.product]
    version = args.version
    if app_update.parse_version(version) is None:
        fail("version must be X.Y.Z")
    if source_version(product) != version:
        fail(f"the source says {source_version(product)}, not {version}")
    tag = product.tag_for(version)
    remote_tags = subprocess.run(["git", "ls-remote", "--tags", "personal", f"refs/tags/{tag}"], capture_output=True, text=True, cwd=ROOT)
    if tag not in (remote_tags.stdout or ""):
        fail(f"tag {tag} is not on the remote yet (create and push it first)")
    existing = subprocess.run(["gh", "release", "view", tag, "--repo", REPO], capture_output=True, text=True)
    if existing.returncode == 0:
        fail(f"a release {tag} already exists; versioned assets are never replaced. Publish a new version instead.")
    assets = parse_assets(args.asset)
    work = Path(tempfile.mkdtemp(prefix="sensorz_release_"))
    manifest, sig = sign_manifest(product, version, assets, Path(args.key), work)
    title = f"{product.display} {version}"
    print(f"Creating draft release {tag} ...")
    gh("release", "create", tag, "--repo", REPO, "--draft", "--verify-tag", "--title", title,
       "--notes-file", str(Path(args.notes).resolve()), *[str(p) for p in assets.values()])
    gh("release", "upload", tag, "--repo", REPO, str(manifest), str(sig))
    print("Reading the draft back from GitHub ...")
    info = json.loads(gh("release", "view", tag, "--repo", REPO, "--json", "assets,isDraft"))
    remote = {a["name"]: a for a in info["assets"]}
    for path in [*assets.values(), manifest, sig]:
        item = remote.get(path.name)
        if item is None or int(item["size"]) != path.stat().st_size:
            fail(f"{path.name} is missing or incomplete on GitHub; the release stays a draft")
        digest = str(item.get("digest") or "")
        if digest and digest != "sha256:" + app_update.file_sha256(path):
            fail(f"{path.name} on GitHub does not match the local file; the release stays a draft")
    back = work / "back"
    gh("release", "download", tag, "--repo", REPO, "-p", product.manifest_name, "-p", product.signature_name, "-D", str(back))
    data = (back / product.manifest_name).read_bytes()
    if not app_update.verify_signature(data, (back / product.signature_name).read_text(encoding="ascii")):
        fail("the manifest on GitHub does not verify; the release stays a draft")
    app_update.parse_manifest(product, data, tag=tag)
    print("Publishing ...")
    gh("release", "edit", tag, "--repo", REPO, "--draft=false")
    feed = app_update.Feed(api_base=app_update.API_BASE)
    for kind in assets:
        offer = None
        for _attempt in range(7):  # GitHub's public API can lag a few seconds behind a publish
            offer = app_update.find_offer(feed, product, (0, 0, 0), kind)
            if offer is not None and offer.version_text == version:
                break
            time.sleep(10)
        if offer is None or offer.version_text != version:
            print(f"WARNING: an anonymous check does not offer {version} ({kind}) yet; check again in a few minutes.")
        else:
            print(f"Discoverable: {product.display} {version} ({kind}) is offered to older versions.")
    print(f"Done: https://github.com/{REPO}/releases/tag/{tag}")


def cmd_withdraw(args) -> None:
    info = json.loads(gh("release", "view", args.tag, "--repo", REPO, "--json", "body"))
    body = (info.get("body") or "").rstrip()
    note = f"\n\n**Withdrawn from automatic updates**: {args.reason}" if args.reason else "\n\n**Withdrawn from automatic updates.**"
    notes = Path(tempfile.mkdtemp()) / "notes.md"
    notes.write_text(body + note + "\n", encoding="utf-8")
    gh("release", "edit", args.tag, "--repo", REPO, "--prerelease", "--latest=false", "--notes-file", str(notes))
    print(f"{args.tag} is now a prerelease: apps no longer offer it. Its files stay available for anyone who needs them.")


def cmd_restore(args) -> None:
    gh("release", "edit", args.tag, "--repo", REPO, "--prerelease=false")
    print(f"{args.tag} is offered again.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("sign", "publish"):
        p = sub.add_parser(name)
        p.add_argument("--product", required=True, choices=sorted(app_update.PRODUCTS))
        p.add_argument("--version", required=True)
        p.add_argument("--asset", action="append", default=[], help="kind=path (portable, installer)")
        p.add_argument("--key", default=os.environ.get("SENSORZ_UPDATE_SIGNING_KEY", str(DEFAULT_KEY)))
        if name == "sign":
            p.add_argument("--out", required=True)
        else:
            p.add_argument("--notes", required=True)
    w = sub.add_parser("withdraw")
    w.add_argument("--tag", required=True)
    w.add_argument("--reason", default="")
    r = sub.add_parser("restore")
    r.add_argument("--tag", required=True)
    args = parser.parse_args()
    {"sign": cmd_sign, "publish": cmd_publish, "withdraw": cmd_withdraw, "restore": cmd_restore}[args.command](args)


if __name__ == "__main__":
    main()
