"""Automatic updates: choosing, verifying, downloading and handing over an update. No network, no GUI.

A local staging feed (release/staging_feed.py) stands in for GitHub; manifests are signed
with a throwaway key that the test installs as the only trusted key.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

import app_update as au
from release.staging_feed import FeedServer

KEY = Ed25519PrivateKey.generate()
PUB = base64.b64encode(KEY.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()


@pytest.fixture(autouse=True)
def trusted_test_key(monkeypatch):
    monkeypatch.setattr(au, "PUBLIC_KEYS", (PUB,))


def publish(root: Path, product: au.Product, version: str, *, payload: bytes | None = None, installer: bytes | None = None,
            draft=False, prerelease=False, sign=True, key=KEY, manifest_product=None, tamper=False, drop=None):
    """One release folder in the staging feed, laid out as publish_update.py does on GitHub."""
    tag = product.tag_for(version)
    folder = root / tag
    folder.mkdir(parents=True)
    files = {"portable": folder / product.portable_asset}
    files["portable"].write_bytes(payload if payload is not None else f"{product.id} {version}".encode() * 1000)
    if product.installer_asset:
        files["installer"] = folder / product.installer_asset
        files["installer"].write_bytes(installer if installer is not None else f"setup {version}".encode() * 1000)
    data = au.build_manifest(product, version, files)
    if manifest_product:
        raw = json.loads(data)
        raw["product"] = manifest_product
        data = json.dumps(raw).encode()
    if sign:
        (folder / product.manifest_name).write_bytes(data)
        (folder / product.signature_name).write_text(base64.b64encode(key.sign(data)).decode(), encoding="ascii")
    if tamper:
        raw = bytearray(files["portable"].read_bytes())
        raw[10] ^= 0xFF
        files["portable"].write_bytes(bytes(raw))
    for name in drop or ():
        (folder / name).unlink()
    (folder / "release.json").write_text(json.dumps({"draft": draft, "prerelease": prerelease}), encoding="utf-8")
    return folder


@pytest.fixture
def feed(tmp_path):
    server = FeedServer(tmp_path / "feed").start()
    (tmp_path / "feed").mkdir()
    yield server
    server.shutdown()


def updater(tmp_path, feed, product=au.CONVERTER, version="1.8.0", kind="portable"):
    exe = tmp_path / "app" / product.exe_name
    exe.parent.mkdir(parents=True, exist_ok=True)
    exe.write_bytes(b"old exe")
    u = au.Updater(product, version, exe_path=exe, state_dir=tmp_path / "state", feed=au.Feed(api_base=feed.url))
    u.kind = kind
    u.scope = au.SCOPE_CURRENT_USER if kind == "installer" else None
    return u


# ---------------------------------------------------------------------------
# Versions and tags
# ---------------------------------------------------------------------------
def test_versions_compare_numerically_and_tags_belong_to_one_product():
    assert au.parse_version("1.10.0") > au.parse_version("1.9.9")
    assert au.parse_version("1.9") is None and au.parse_version("v1.9.0") is None
    assert au.RECORDER.tag_version("v1.20.0") == (1, 20, 0)
    assert au.RECORDER.tag_version("converter-v1.8.0") is None, "the Converter's tags are not the Recorder's"
    assert au.CONVERTER.tag_version("converter-v1.10.2") == (1, 10, 2)
    assert au.CONVERTER.tag_version("v1.8.0") is None
    assert au.CONVERTER.tag_version("converter-v1.8.0-beta") is None
    assert au.RECORDER.tag_for("1.20.0") == "v1.20.0" and au.CONVERTER.tag_for("1.8.0") == "converter-v1.8.0"


# ---------------------------------------------------------------------------
# Choosing a release
# ---------------------------------------------------------------------------
def test_newest_usable_release_of_this_product_only(tmp_path, feed):
    root = feed.root
    publish(root, au.CONVERTER, "1.8.5")
    publish(root, au.CONVERTER, "1.9.0", prerelease=True)
    publish(root, au.CONVERTER, "1.10.0", draft=True)
    publish(root, au.CONVERTER, "1.9.5", sign=False)  # incomplete: no manifest
    publish(root, au.CONVERTER, "1.9.9", key=Ed25519PrivateKey.generate())  # signed with another key
    publish(root, au.CONVERTER, "1.9.7", manifest_product="crfs-iq-recorder")
    publish(root, au.CONVERTER, "1.9.6", drop=[au.CONVERTER.portable_asset])  # manifest but no EXE
    publish(root, au.RECORDER, "1.99.0")  # the other app, newest in the repository
    skipped = []
    offer = au.find_offer(au.Feed(api_base=feed.url), au.CONVERTER, (1, 8, 0), "portable", log=skipped.append)
    assert offer is not None and offer.version_text == "1.8.5"
    assert offer.asset.name == "IQ_Spectrogram_Converter.exe"
    text = " | ".join(skipped)
    for tag, why in (("1.9.9", "not signed"), ("1.9.7", "crfs-iq-recorder"), ("1.9.6", "does not carry"), ("1.9.5", "incomplete")):
        assert f"converter-v{tag}" in text and why in text, (tag, text)
    assert "1.9.0" not in text and "1.10.0" not in text, "drafts and prereleases are not even considered"
    assert au.find_offer(au.Feed(api_base=feed.url), au.CONVERTER, (1, 8, 5), "portable") is None, "never the same or older"
    rec = au.find_offer(au.Feed(api_base=feed.url), au.RECORDER, (1, 19, 1), "installer")
    assert rec is not None and rec.version_text == "1.99.0" and rec.asset.name == "CRFS_IQ_Recorder_Setup.exe"


def test_no_downgrade_and_failed_versions_are_skipped(tmp_path, feed):
    publish(feed.root, au.CONVERTER, "1.8.1")
    publish(feed.root, au.CONVERTER, "1.8.2")
    u = updater(tmp_path, feed, version="1.8.3")
    assert u.check(download=False).offer is None
    u = updater(tmp_path, feed, version="1.8.0")
    u._mark_failed("1.8.2", "did not start")
    result = u.check(download=False, manual=True)
    assert result.offer.version_text == "1.8.1"


# ---------------------------------------------------------------------------
# Downloading
# ---------------------------------------------------------------------------
def test_download_is_verified_staged_and_reused(tmp_path, feed):
    publish(feed.root, au.CONVERTER, "1.8.1")
    u = updater(tmp_path, feed)
    seen = []
    result = u.check(progress=lambda done, total: seen.append((done, total)))
    assert result.error is None and result.staged is not None, result.message
    staged = u.staged()
    assert staged.version == "1.8.1" and staged.path.read_bytes() == (feed.root / "converter-v1.8.1" / au.CONVERTER.portable_asset).read_bytes()
    assert seen and seen[-1][0] == seen[-1][1]
    assert (staged.path.parent / au.CONVERTER.manifest_name).is_file()
    downloads = sum(1 for path, _ in feed.requests if path.startswith("/download/") and path.endswith(".exe"))
    assert u.check().staged.version == "1.8.1"
    assert sum(1 for path, _ in feed.requests if path.startswith("/download/") and path.endswith(".exe")) == downloads, "not downloaded twice"


def test_tampered_file_is_discarded_and_the_next_release_offered(tmp_path, feed):
    publish(feed.root, au.CONVERTER, "1.8.1")
    publish(feed.root, au.CONVERTER, "1.8.2", tamper=True)
    u = updater(tmp_path, feed)
    result = u.check()
    assert result.staged is not None and result.staged.version == "1.8.1"
    assert "signed checksum" in u.failed_versions()["1.8.2"]["reason"]
    assert not list((tmp_path / "state" / "staging").glob("1.8.2/*.exe"))


def test_interrupted_download_resumes(tmp_path, feed):
    publish(feed.root, au.CONVERTER, "1.8.1", payload=os.urandom(300_000))
    feed.cut_next_download_at = 120_000
    u = updater(tmp_path, feed)
    first = u.check()
    assert first.error is not None and first.error.kind in ("offline", "timeout"), first.message
    assert u.staged() is None
    second = u.check()
    assert second.staged is not None, second.message
    ranges = [h.get("Range") for path, h in feed.requests if path.endswith(".exe")]
    assert any(r and r.startswith("bytes=") and r != "bytes=0-" for r in ranges), ranges


def test_offline_rate_limit_and_disk_space_never_raise(tmp_path, feed, monkeypatch):
    publish(feed.root, au.CONVERTER, "1.8.1")
    offline = au.Updater(au.CONVERTER, "1.8.0", exe_path=tmp_path / "x.exe", state_dir=tmp_path / "s1",
                         feed=au.Feed(api_base="http://127.0.0.1:9"))
    offline.kind = "portable"
    started = time.monotonic()
    result = offline.check()
    assert result.error.kind in ("offline", "timeout") and time.monotonic() - started < 25
    feed.rate_limited = True
    u = updater(tmp_path, feed)
    result = u.check()
    assert result.error.kind == "rate_limited" and not u.due()
    feed.rate_limited = False
    u._update_state(retry_at=None)
    monkeypatch.setattr(au.shutil, "disk_usage", lambda _p: shutil._ntuple_diskusage(10**9, 10**9 - 1000, 1000))
    result = u.check()
    assert result.error.kind == "disk" and "disk space" in result.message


def test_installer_copies_also_keep_the_current_versions_setup(tmp_path, feed):
    publish(feed.root, au.RECORDER, "1.20.0", installer=b"setup 1.20.0" * 500)
    publish(feed.root, au.RECORDER, "1.20.1")
    u = updater(tmp_path, feed, product=au.RECORDER, version="1.20.0", kind="installer")
    staged = u.check().staged
    assert staged.kind == "installer" and staged.path.name == "CRFS_IQ_Recorder_Setup.exe"
    assert staged.rollback["version"] == "1.20.0"
    assert Path(staged.rollback["path"]).read_bytes() == b"setup 1.20.0" * 500
    shutil.rmtree(feed.root / "v1.20.0")
    u2 = updater(tmp_path / "other", feed, product=au.RECORDER, version="1.20.0", kind="installer")
    result = u2.check()
    assert result.error.kind == "unavailable" and "1.20.1" not in u2.failed_versions(), "the new version is not blamed"


# ---------------------------------------------------------------------------
# Handing over to the helper, and what happens after
# ---------------------------------------------------------------------------
def test_install_plan_backs_up_settings_and_rechecks_the_download(tmp_path, feed):
    publish(feed.root, au.CONVERTER, "1.8.1")
    u = updater(tmp_path, feed)
    staged = u.check().staged
    helper = tmp_path / "helper.exe"
    helper.write_bytes(b"helper")
    settings = tmp_path / "app" / ".iq_gui_settings.json"
    settings.write_text('{"rbw": "15000"}', encoding="utf-8")
    plan_path = u.prepare_install(staged, restart=True, helper_source=helper, backup=[settings], app_pid=1234)
    plan = json.loads(plan_path.read_text(encoding="utf-8"))
    assert plan["to_version"] == "1.8.1" and plan["from_version"] == "1.8.0" and plan["restart"] is True
    assert plan["sha256"] == staged.sha256 and Path(plan["work_dir"], au.HELPER_NAME).is_file()
    assert Path(plan["backups"][0]["copy"]).read_text(encoding="utf-8") == '{"rbw": "15000"}'
    assert u.state()["pending"]["to"] == "1.8.1"
    staged.path.write_bytes(b"changed")
    with pytest.raises(au.UpdateError, match="changed on disk"):
        u.prepare_install(staged, restart=False, helper_source=helper)


def test_a_rolled_back_version_is_discarded_and_never_offered_again(tmp_path, feed):
    """Found by the packaged test: the undone version must not stay 'ready', or every close reinstalls it."""
    publish(feed.root, au.CONVERTER, "1.8.1")
    u = updater(tmp_path, feed)
    staged = u.check().staged
    helper = tmp_path / "helper.exe"
    helper.write_bytes(b"helper")
    u.prepare_install(staged, restart=True, helper_source=helper)
    (tmp_path / "state" / "outcome.json").write_text(json.dumps({"result": "rolled_back", "from": "1.8.0", "to": "1.8.1",
                                                               "message": "the new version closed while starting"}))
    assert u.consume_outcome().result == "rolled_back"
    assert u.staged() is None and not (tmp_path / "state" / "staging").exists()
    assert u.check().offer is None, "not offered again"
    with pytest.raises(au.UpdateError, match="not tried again"):
        u.prepare_install(staged, restart=False, helper_source=helper)
    publish(feed.root, au.CONVERTER, "1.8.2")
    assert u.check().staged.version == "1.8.2", "a newer version is offered"


def test_outcomes_are_shown_once_and_failures_not_retried(tmp_path, feed):
    u = updater(tmp_path, feed)
    (tmp_path / "state").mkdir(exist_ok=True)
    (tmp_path / "state" / "outcome.json").write_text(json.dumps({"result": "rolled_back", "from": "1.8.0", "to": "1.8.1",
                                                               "message": "the new version did not start"}), encoding="utf-8")
    outcome = u.consume_outcome()
    assert outcome.result == "rolled_back" and "1.8.1" in u.failed_versions()
    assert u.consume_outcome() is None
    text, error = au.outcome_text(outcome, "IQ Spectrogram Converter")
    assert error and "1.8.0 is still in use" in text
    # A helper stopped midway: judged by the version that is running now.
    u2 = updater(tmp_path / "b", feed, version="1.8.2")
    u2._update_state(pending={"from": "1.8.0", "to": "1.8.2", "at": au._iso(au.utc_now())})
    assert u2.consume_outcome().result == "updated"


def test_renamed_data_folder_keeps_the_choice_and_hears_the_old_helper(tmp_path, monkeypatch):
    """Converter 1.9.0 renamed its folder; an update started by 1.8.0 reports in the old one."""
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    old = tmp_path / "CRFS IQ Spectrogram Converter" / "updates"
    old.mkdir(parents=True)
    (old / "state.json").write_text(json.dumps({"auto": True, "failed": {"1.8.5": {"reason": "x"}}, "staged": {"version": "1.9.0"}}))
    (old / "outcome.json").write_text(json.dumps({"result": "updated", "from": "1.8.0", "to": "1.9.0"}))
    exe = tmp_path / "app" / "IQ_Spectrogram_Converter.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"x")
    u = au.Updater(au.CONVERTER, "1.9.0", exe_path=exe)
    assert u.state_dir == tmp_path / "IQ Spectrogram Converter" / "updates"
    assert u.auto is True and "1.8.5" in u.failed_versions(), "the customer's choice is kept"
    assert "staged" not in u.state(), "nothing half-finished is carried over"
    outcome = u.consume_outcome()
    assert outcome is not None and outcome.result == "updated" and not (old / "outcome.json").exists()
    token = "a" * 32
    au.note_started(["--update-done", token], au.CONVERTER, "1.9.0")
    assert (old / f"startup-{token}.json").exists(), "the old version's helper waits in the old folder"
    assert (u.state_dir / f"startup-{token}.json").exists()


def test_a_pending_update_is_not_settled_while_its_helper_still_checks_it(tmp_path, feed):
    """Found by the packaged 1.8.0 -> 1.9.0 test: the restarted app must not remove the previous EXE while
    the helper may still need it to roll back."""
    u = updater(tmp_path, feed, version="1.8.1")
    u._update_state(pending={"from": "1.8.0", "to": "1.8.1", "at": au._iso(au.utc_now())})
    previous = u.exe_path.with_name(u.exe_path.name + ".previous")
    previous.write_bytes(b"old")
    fake_helper = tmp_path / "state" / "apply" / "abc" / au.HELPER_NAME
    fake_helper.parent.mkdir(parents=True)
    # Any standalone EXE stands in for the helper; only its image path matters.
    shutil.copy2(Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", fake_helper)
    proc = subprocess.Popen([str(fake_helper), "-n", "30", "127.0.0.1"], stdout=subprocess.DEVNULL)
    try:
        time.sleep(0.5)
        assert u.consume_outcome() is None and previous.exists() and u.state()["pending"]
    finally:
        proc.kill()
        proc.wait()
    assert u.consume_outcome().result == "updated" and not previous.exists()


def test_single_instance_lock():
    product = au.Product("test-lock-" + str(os.getpid()), "T", r"t(\d+)\.(\d+)\.(\d+)", "m", "a", None, "a.exe", None, "T")
    assert au.acquire_instance_lock(product) is True
    assert au.acquire_instance_lock(product) is False


# ---------------------------------------------------------------------------
# The helper's file steps (the full flow runs on the packaged apps)
# ---------------------------------------------------------------------------
def _helper_run(tmp_path, package: bytes, target: bytes):
    import update_helper as uh

    work = tmp_path / "work"
    work.mkdir()
    pkg = tmp_path / "new.exe"
    pkg.write_bytes(package)
    exe = tmp_path / "app dir עברית" / "App.exe"
    exe.parent.mkdir()
    exe.write_bytes(target)
    plan = {"product": "p", "from_version": "1.0.0", "to_version": "1.0.1", "kind": "portable", "package": str(pkg),
            "sha256": au.file_sha256(pkg), "size": pkg.stat().st_size, "target_exe": str(exe), "work_dir": str(work),
            "log_path": str(tmp_path / "log.txt"), "outcome_path": str(tmp_path / "outcome.json")}
    (work / "plan.json").write_text(json.dumps(plan), encoding="utf-8")
    return uh, uh.Run(work / "plan.json"), exe


def test_helper_swaps_atomically_keeps_the_previous_exe_and_restores_it(tmp_path):
    uh, run, exe = _helper_run(tmp_path, b"new version", b"old version")
    run._swap()
    assert exe.read_bytes() == b"new version"
    assert exe.with_name("App.exe.previous").read_bytes() == b"old version"
    assert not exe.with_name("App.exe.new").exists()
    run._restore()
    assert exe.read_bytes() == b"old version" and not exe.with_name("App.exe.previous").exists()


@pytest.mark.parametrize("share", [0, 1], ids=["no-sharing", "read-sharing"])
def test_helper_reports_a_locked_exe_and_changes_nothing(tmp_path, monkeypatch, share):
    """A lock (antivirus, backup) is 'in use, try later': never a permission prompt, never a failed version."""
    uh, run, exe = _helper_run(tmp_path, b"new version", b"old version")
    monkeypatch.setattr(uh, "shell_run", lambda *a, **k: pytest.fail("no elevation for a locked file"))
    handle = uh.kernel32.CreateFileW(str(exe), uh.GENERIC_READ, share, None, uh.OPEN_EXISTING, 0, None)
    try:
        with pytest.raises(uh.Deferred, match="in use"):
            run.file_op("swap")
    finally:
        uh.kernel32.CloseHandle(handle)
    assert exe.read_bytes() == b"old version"
    assert not exe.with_name("App.exe.new").exists() and not exe.with_name("App.exe.previous").exists()


def test_a_deferred_install_keeps_the_update_for_next_time(tmp_path, feed):
    publish(feed.root, au.CONVERTER, "1.8.1")
    u = updater(tmp_path, feed)
    u.check()
    (tmp_path / "state" / "outcome.json").write_text(json.dumps({"result": "deferred", "from": "1.8.0", "to": "1.8.1",
                                                               "message": "App.exe is in use by another program"}))
    outcome = u.consume_outcome()
    assert outcome.result == "deferred" and "1.8.1" not in u.failed_versions()
    assert u.staged() is not None and u.staged().version == "1.8.1"
    assert au.outcome_text(outcome, "X") == ("The update to 1.8.1 will be installed later (App.exe is in use by another program).", False)


def test_helper_finds_and_waits_for_the_running_app(tmp_path):
    import update_helper as uh

    proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        assert proc.pid in uh.pids_running(Path(sys.executable).resolve()) or proc.pid in uh.pids_running(Path(sys.executable))
        assert uh.wait_pid(proc.pid, 0.2) is False
    finally:
        proc.kill()
        proc.wait()
    assert uh.wait_pid(proc.pid, 5) is True
