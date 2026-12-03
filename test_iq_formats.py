"""Every recording format a CRFS sensor writes (WAVE, XDAT, NCP, HDF5). No GUI window.

The same int16 I/Q samples are written to tmp_path as a WAVE and in each other
format, laid out the way the sensor stores them. Each format must give exactly
the spectrogram the WAVE gives, plus the frequency facts it carries itself.
"""

from __future__ import annotations

import json
import os
import struct
import subprocess
import sys
import time
import wave
from pathlib import Path

import numpy as np
import pytest

import iq_data
import iq_formats

HERE = Path(__file__).resolve().parent
FS = 200_000
CENTRE_HZ = 466_400_000.0
BANDWIDTH_HZ = 150_000.0
# Lopsided on purpose: I and Q swapped would mirror the strong tone to -25 kHz.
TONES = ((25_000.0, 0.5), (-60_000.0, 0.02))
BLOCK = 20_000
COMPARED = ("freqs_hz", "spectrum_mean_db", "spectrum_peak_db", "waterfall_db")
START_S = 1_769_007_066
START_NS = 1_065_592


def _pairs(n=2 * BLOCK, seed=7):
    t = np.arange(n, dtype=np.float64) / FS
    rng = np.random.default_rng(seed)
    iq = 0.003 * (rng.standard_normal(n) + 1j * rng.standard_normal(n))
    for f0, amp in TONES:
        iq += amp * np.exp(2j * np.pi * f0 * t)
    pcm = np.empty((n, 2), dtype="<i2")
    pcm[:, 0] = np.clip(np.round(iq.real * 32767), -32768, 32767)
    pcm[:, 1] = np.clip(np.round(iq.imag * 32767), -32768, 32767)
    return pcm


def write_wave(path: Path, pcm):
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(FS)
        handle.writeframes(pcm.tobytes())
    return path


XHDR = """<?xml version="1.0" encoding="utf-8"?>
<xcom_header header_version="1.0" name="{stem}">
<device type="RFeye R40-8" ip="192.0.2.10" mac="00:00:5e:00:53:01"/>
<captures>
<capture name="rfeye100400" channel="1" center_frequency="{centre:g}" acq_scale_factor="2.31435e-13" acquisition_bandwidth="{bandwidth:g}" sample_rate="{rate}" start_capture="2026:021:14:51:06.001065592" stop_capture="2026:021:14:51:06.201065592" timestamp_source="NMEA"/>
</captures>
<data_files>
<data name="{stem}.xdat" channel_count="1" sample_resolution="16" iq_interleave="True" little_endian="True" protected="False" signed_type="True" data_encoding="{encoding}" samples="{samples}"/>
</data_files>
<marker_files>
<marker name="{stem}.xmrk" format="XML" count="1"/>
</marker_files>
</xcom_header>
"""


def write_xdat(path: Path, pcm, *, header=True, encoding="int16", listed=None, cut=0):
    data = pcm.tobytes()
    path.write_bytes(data[: len(data) - cut] if cut else data)
    if header:
        path.with_suffix(".xhdr").write_text(
            XHDR.format(
                stem=path.stem, centre=CENTRE_HZ, bandwidth=BANDWIDTH_HZ, rate=FS, encoding=encoding,
                samples=len(pcm) if listed is None else listed,
            ),
            encoding="utf-8",
        )
        path.with_suffix(".xmrk").write_text("<markers/>", encoding="utf-8")
    return path


# NCP as CRFS ncplib encodes it: 32-byte packet header, fields of typed parameters, 8-byte footer.
I32, STRING, I16_ARRAY, I32_ARRAY = 0x00, 0x02, 0x85, 0x86


def _param(name, value, type_id):
    if type_id == I32:
        raw = struct.pack("<i", value)
    elif type_id == STRING:
        raw = value.encode() + b"\x00"
    else:
        raw = bytes(value)
    raw += b"\x00" * (-len(raw) % 4)
    return name.encode().ljust(4) + ((8 + len(raw)) // 4).to_bytes(3, "little") + bytes([type_id]) + raw


def _field(name, params):
    body = b"".join(_param(*p) for p in params)
    return name.encode().ljust(4) + ((12 + len(body)) // 4).to_bytes(3, "little") + b"\x00" + struct.pack("<I", 1) + body


def _packet(fields, seconds):
    body = b"".join(_field(*f) for f in fields)
    words = (32 + len(body) + 8) // 4
    head = struct.pack("<4s4sII4sII4s", b"\xdd\xcc\xbb\xaa", b"DSPC", words, 1, (1).to_bytes(4, "little"), seconds, 0, b"\x00" * 4)
    return head + body + b"\x00" * 4 + b"\xaa\xbb\xcc\xdd"


def ncp_block(pcm, start_ns, *, centre_hz=CENTRE_HZ, deci=256, length_ns=None, iq_type=I16_ARRAY, gps=True):
    """One DSPC packet with the TIME parameters the sensor writes (51.2 MHz / 256 = 200 kS/s)."""
    whole, milli = divmod(int(round(centre_hz * 1000)), 1_000_000_000)
    n = len(pcm)
    data = pcm.astype("<i4").tobytes() if iq_type == I32_ARRAY else pcm.tobytes()
    seconds, nanos = divmod(start_ns, 1_000_000_000)
    time_params = [
        ("AGC", 1, I32), ("DECI", deci, I32), ("DIQT", data, iq_type),
        ("FCTM", milli, I32), ("FCTR", whole, I32),
        ("LNAN", length_ns if length_ns is not None else n * 1_000_000_000 // FS, I32),
        ("NANO", nanos, I32), ("RBME", 0, I32), ("RBMI", int(BANDWIDTH_HZ * 1000), I32),
        ("SAMP", n, I32), ("SRTM", 200_000_000, I32), ("SRTT", 51, I32), ("UTIM", seconds, I32),
    ]
    fields = [("TIME", time_params)]
    if gps:
        fields.append(("SGPS", [("DYMO", "Stationary", STRING), ("LATI", 0, I32), ("TSTR", "2026/01/21 14:51:05", STRING)]))
    return _packet(fields, seconds)


def write_ncp(path: Path, pcm, *, gap_ns=0, **block):
    start = START_S * 1_000_000_000 + START_NS
    first = ncp_block(pcm[:BLOCK], start, **block)
    second = ncp_block(pcm[BLOCK:], start + BLOCK * 1_000_000_000 // FS + gap_ns, **block)
    path.write_bytes(first + second)
    return path


ITU_TEXT = "Integer types, used to store I/Q data, are interpreted as fix point numbers with the radix point right to the most significant bit."


def _itu_set(group, name, pcm, *, inverted=False, flat=False):
    if flat:
        # As a Narda SignalShark writes it: flat float32 members and a bit field.
        dtype = np.dtype([("Channel_one.Real", "<f4"), ("Channel_one.Imag", "<f4"), ("Bitfield", "<u2")])
        data = np.zeros(len(pcm), dtype=dtype)
        data["Channel_one.Real"] = pcm[:, 0] / np.float32(32768.0)
        data["Channel_one.Imag"] = pcm[:, 1] / np.float32(32768.0)
    else:
        dtype = np.dtype([("Channel_1", [("Real", "<i2"), ("Imag", "<i2")])])
        data = np.empty(len(pcm), dtype=dtype)
        data["Channel_1"]["Real"] = pcm[:, 0]
        data["Channel_1"]["Imag"] = -pcm[:, 1] if inverted else pcm[:, 1]
    ds = group.create_dataset(name, data=data)
    attrs = [
        ("ITU-R data set class", "I/Q"), ("ITU-R Recommendation", "Rec. ITU-R SM.2117-0"),
        ("RF carrier frequency (Hz)", np.float64(CENTRE_HZ)), ("Sampling frequency (Hz)", np.float64(FS)),
        ("Data set type interpretation", ITU_TEXT), ("Data set unit", ""), ("Data set scaling factor", np.float32(1.0)),
        ("Device", "rfeye100400"), ("Filter bandwidth (Hz)", np.float64(BANDWIDTH_HZ)),
        ("Timestamp coarse (s)", np.uint32(0 if flat else START_S)), ("Timestamp fine (ns)", np.uint32(0 if flat else START_NS)),
    ]
    if inverted:
        attrs.append(("Spectral inversion flag", np.uint8(1)))
    for key, value in attrs:
        ds.attrs[key] = value
    return ds


def write_hdf5(path: Path, pcm, *, sectors=False, inverted=False, flat=False):
    h5py = pytest.importorskip("h5py")
    with h5py.File(path, "w") as fh:
        if sectors:
            group = fh.create_group("recording")
            _itu_set(group, "Multisector_IQ_0000000001", pcm[BLOCK:], inverted=inverted)
            _itu_set(group, "Multisector_IQ_0000000000", pcm[:BLOCK], inverted=inverted)
        elif flat:
            group = fh.create_group("sword_iq_walkie")
            _itu_set(group, "IQAnalyzerDataset", pcm, flat=True)
            group.create_dataset("Spectrum", data=np.zeros(801, dtype=[("Level_pPk", "<f4"), ("Level_RMS", "<f4")]))
        else:
            _itu_set(fh, "IQ", pcm, inverted=inverted)
    return path


def write_sigmf(path: Path, pcm, *, archive=False):
    """SigMF metadata + data (ci16_le), or both packed in an uncompressed .sigmf archive."""
    meta = {
        "global": {"core:datatype": "ci16_le", "core:sample_rate": FS, "core:version": "1.0.0", "core:hw": "test-sdr"},
        "captures": [{"core:sample_start": 0, "core:frequency": CENTRE_HZ, "core:datetime": "2026-01-21T14:51:06.001Z"}],
        "annotations": [],
    }
    if not archive:
        path.with_suffix(".sigmf-data").write_bytes(pcm.tobytes())
        path.with_suffix(".sigmf-meta").write_text(json.dumps(meta), encoding="utf-8")
        return path.with_suffix(".sigmf-meta")
    import io
    import tarfile

    with tarfile.open(path, "w") as tar:
        for name, data in (("rec/rec.sigmf-meta", json.dumps(meta).encode()), ("rec/rec.sigmf-data", pcm.tobytes())):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def write_raw(path: Path, pcm):
    path.write_bytes(pcm.tobytes())
    return path


RAW = iq_formats.RawParams(FS, None, CENTRE_HZ)


def convert(path, out, rbw=500.0, raw=None):
    stats = {}
    iq_data.process_file(str(path), str(out), rbw, stats=stats, range_markers=False, raw_params=raw)
    return stats


@pytest.fixture
def reference(tmp_path):
    pcm = _pairs()
    wav = write_wave(tmp_path / "ref.wav", pcm)
    return pcm, convert(wav, tmp_path / "out_wav")


# ---------------------------------------------------------------------------
# Same samples, same spectrogram
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "fmt, writer, name",
    [
        ("XDAT", write_xdat, "rec.xdat"),
        ("NCP", write_ncp, "rec.ncp"),
        ("HDF5", write_hdf5, "rec.h5"),
        ("HDF5", lambda p, pcm: write_hdf5(p, pcm, sectors=True), "sectors.hdf5"),
        ("HDF5", lambda p, pcm: write_hdf5(p, pcm, inverted=True), "inverted.h5"),
        ("HDF5", lambda p, pcm: write_hdf5(p, pcm, flat=True), "signalshark.h5"),
    ],
)
def test_each_format_gives_the_wave_spectrogram_and_its_own_centre(tmp_path, reference, fmt, writer, name):
    pcm, ref = reference
    path = writer(tmp_path / name, pcm)
    stats = convert(path, tmp_path / "out")
    assert stats["source"]["format"] == fmt
    assert stats["n_samples"] == len(pcm) and stats["fs"] == FS
    for key in COMPARED:
        np.testing.assert_array_equal(stats[key], ref[key], err_msg=key)
    assert stats["frequency_axis"]["absolute"] and stats["frequency_axis"]["centre_hz"] == CENTRE_HZ
    assert abs(stats["peak_rf_hz"] - (CENTRE_HZ + TONES[0][0])) <= stats["df_hz"]
    meta = stats["file_meta"]
    assert meta["centre_verified"] and meta["bandwidth_hz"] == BANDWIDTH_HZ and meta["sample_rate_hz"] == FS
    assert Path(stats["out_path"]).is_file()
    assert not ref["frequency_axis"]["absolute"], "the plain WAVE carries no centre"


def test_header_info_and_metadata_for_every_format(tmp_path):
    pcm = _pairs()
    files = {
        "WAVE": write_wave(tmp_path / "a.wav", pcm),
        "XDAT": write_xdat(tmp_path / "b.xdat", pcm),
        "NCP": write_ncp(tmp_path / "c.ncp", pcm),
        "HDF5": write_hdf5(tmp_path / "d.hdf5", pcm),
    }
    for fmt, path in files.items():
        info = iq_data.iq_file_info(path)
        assert info["format"] == fmt and info["frames"] == len(pcm) and info["channels"] == 2
        assert info["samplerate"] == FS and info["duration"] == pytest.approx(len(pcm) / FS)
        assert info["notes"] == [], (fmt, info["notes"])
    assert iq_data.wav_info(files["WAVE"])["frames"] == len(pcm)
    assert iq_formats.read_meta(files["XDAT"]).receiver == "rfeye100400", "the serial in the .xhdr capture name"
    assert iq_formats.read_meta(files["HDF5"]).receiver == "rfeye100400"
    with iq_formats.open_iq(files["NCP"]) as reader:
        assert reader.start_utc.timestamp() == pytest.approx(START_S + START_NS * 1e-9, abs=1e-6)
        assert reader.layout == "int16 I/Q in 2 NCP blocks"
        first = reader.read(5)
        np.testing.assert_array_equal(first, pcm[:5].astype(np.float32) / 32768.0)
        rest = reader.read(10 * BLOCK)
        assert len(rest) == len(pcm) - 5 and reader.tell() == len(pcm)
        np.testing.assert_array_equal(rest[BLOCK - 5 : BLOCK - 3], pcm[BLOCK : BLOCK + 2].astype(np.float32) / 32768.0)
    with iq_formats.open_iq(files["XDAT"]) as reader:
        assert reader.start_utc.isoformat() == "2026-01-21T14:51:06.001065+00:00"
    for fmt, path in files.items():
        overview = iq_data.frequency_overview(path, look_up_request=False)
        expected = "Centre unknown" if fmt == "WAVE" else "Centre 466.4 MHz"
        assert overview["text"].startswith(expected), (fmt, overview["text"])


@pytest.mark.parametrize(
    "fmt, writer, name",
    [
        ("SigMF", write_sigmf, "rec.sigmf-meta"),
        ("SigMF", lambda p, pcm: write_sigmf(p, pcm, archive=True), "rec.sigmf"),
        ("Raw IQ", write_raw, "rec.cs16"),
    ],
)
def test_sigmf_and_raw_give_the_wave_spectrogram(tmp_path, reference, fmt, writer, name):
    pcm, ref = reference
    path = writer(tmp_path / name, pcm)
    stats = convert(path, tmp_path / "out", raw=RAW)
    assert stats["source"]["format"] == fmt and stats["n_samples"] == len(pcm) and stats["fs"] == FS
    for key in COMPARED:
        np.testing.assert_array_equal(stats[key], ref[key], err_msg=key)
    assert stats["frequency_axis"]["absolute"] and stats["frequency_axis"]["centre_hz"] == CENTRE_HZ
    assert abs(stats["peak_rf_hz"] - (CENTRE_HZ + TONES[0][0])) <= stats["df_hz"]
    origin = "entered in Settings" if fmt == "Raw IQ" else "file metadata"
    assert stats["file_meta"]["origin"] == origin


@pytest.mark.parametrize("type_name, encode", [
    ("cf32_le", lambda iq: np.column_stack((iq.real, iq.imag)).astype("<f4")),
    ("cf64_le", lambda iq: np.column_stack((iq.real, iq.imag)).astype("<f8")),
    ("ci8", lambda iq: np.clip(np.round(np.column_stack((iq.real, iq.imag)) * 127), -128, 127).astype("i1")),
    ("cu8", lambda iq: np.clip(np.round(np.column_stack((iq.real, iq.imag)) * 127 + 128), 0, 255).astype("u1")),
    ("ci16_be", lambda iq: np.round(np.column_stack((iq.real, iq.imag)) * 32767).astype(">i2")),
])
def test_raw_sample_types_put_the_tone_in_the_right_place(tmp_path, type_name, encode):
    n = 8000
    t = np.arange(n) / FS
    iq = 0.6 * np.exp(2j * np.pi * 25_000.0 * t)
    path = tmp_path / "rec.raw"
    path.write_bytes(encode(iq).tobytes())
    stats = convert(path, tmp_path / "out", raw=iq_formats.RawParams(FS, type_name, None))
    assert stats["n_samples"] == n and not stats["frequency_axis"]["absolute"]
    assert abs(stats["peak_freq_hz"] - 25_000.0) <= stats["df_hz"], type_name
    assert stats["peak_db"] > -10, f"{type_name}: full scale is kept ({stats['peak_db']:.1f} dBFS)"


def test_raw_and_sigmf_refuse_what_they_cannot_know(tmp_path):
    pcm = _pairs(4000)
    raw = write_raw(tmp_path / "x.iq", pcm)
    with pytest.raises(iq_formats.IQFileError, match="Enter its sample rate"):
        iq_formats.open_iq(raw)
    with pytest.raises(iq_formats.IQFileError, match="choose the sample type"):
        iq_formats.open_iq(raw, iq_formats.RawParams(FS))
    assert iq_formats.iq_info(tmp_path / "x.iq", iq_formats.RawParams(FS, "ci16_le"))["frames"] == 4000
    cu8 = write_raw(tmp_path / "y.cu8", pcm)
    assert iq_formats.iq_info(cu8, iq_formats.RawParams(FS))["layout"].startswith("cu8 raw I/Q"), "type from the extension"
    meta = write_sigmf(tmp_path / "s.sigmf-meta", pcm)
    data = json.loads(meta.read_text(encoding="utf-8"))
    data["global"]["core:datatype"] = "rf32_le"
    meta.write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(iq_formats.IQFileError, match="real samples"):
        iq_formats.open_iq(meta)
    meta.with_suffix(".sigmf-data").unlink()
    with pytest.raises(iq_formats.IQFileError, match="no s.sigmf-data"):
        iq_formats.open_iq(meta)
    (tmp_path / "orphan.sigmf-data").write_bytes(pcm.tobytes())
    assert iq_formats.iq_file_for(tmp_path / "orphan.sigmf-data") is None, "samples without metadata are not a recording"
    write_sigmf(tmp_path / "t.sigmf-meta", pcm)
    assert iq_formats.iq_file_for(tmp_path / "t.sigmf-data") == tmp_path / "t.sigmf-meta"


def test_folder_listing_subfolders_planning_and_skipping(tmp_path):
    pcm = _pairs(4000)
    root = tmp_path / "in"
    (root / "day 1").mkdir(parents=True)
    write_wave(root / "a.wav", pcm)
    write_raw(root / "a.cu8", pcm)
    write_sigmf(root / "day 1" / "b.sigmf-meta", pcm)
    write_raw(root / "day 1" / "notes.bin", pcm)  # .bin only when chosen one by one
    top = [p.name for p in iq_formats.list_iq_files(root)]
    assert top == ["a.cu8", "a.wav"]
    deep = [p.relative_to(root).as_posix() for p in iq_formats.list_iq_files(root, recursive=True)]
    assert deep == ["a.cu8", "a.wav", "day 1/b.sigmf-meta"]
    out = tmp_path / "out"
    plan = iq_data.plan_batch(iq_formats.list_iq_files(root, recursive=True), out, root=root)
    assert [(p.name, d.relative_to(out).as_posix(), n) for p, d, n in plan] == [
        ("a.cu8", ".", "a.png"), ("a.wav", ".", "a (2).png"), ("b.sigmf-meta", ".", "day 1 - b.png"),
    ]
    names = [n for _p, _d, n in iq_data.plan_batch([root / "x10.wav", root / "x2.wav", root / "x1.wav"], out)]
    assert names == ["x1.png", "x2.png", "x10.png"], "natural order = conversion order = viewer order"
    assert iq_data.batch_run_folder(out, "run") == out / "run"
    (out / "run").mkdir(parents=True)
    assert iq_data.batch_run_folder(out, "run") == out / "run", "an empty folder is reused"
    (out / "run" / "old.png").write_bytes(b"png")
    assert iq_data.batch_run_folder(out, "run") == out / "run (2)"
    assert iq_data.batch_run_folder(out, "run", reuse=True) == out / "run"
    png = out / "day 1" / "b.png"
    png.parent.mkdir(parents=True)
    png.write_bytes(b"png")
    assert iq_data.already_converted(root / "day 1" / "b.sigmf-meta", png)
    os.utime(root / "day 1" / "b.sigmf-data", (time.time() + 60, time.time() + 60))
    assert not iq_data.already_converted(root / "day 1" / "b.sigmf-meta", png), "changed samples are converted again"


# ---------------------------------------------------------------------------
# XDAT
# ---------------------------------------------------------------------------
def test_xdat_needs_its_header_and_a_layout_it_states(tmp_path):
    pcm = _pairs(4000)
    with pytest.raises(iq_formats.IQFileError, match=r"no rec\.xhdr beside it"):
        iq_formats.open_iq(write_xdat(tmp_path / "rec.xdat", pcm, header=False))
    with pytest.raises(iq_formats.IQFileError, match="only int16"):
        iq_formats.open_iq(write_xdat(tmp_path / "wide.xdat", pcm, encoding="int32"))
    (tmp_path / "bad.xdat").write_bytes(pcm.tobytes())
    (tmp_path / "bad.xhdr").write_text("<other/>", encoding="utf-8")
    with pytest.raises(iq_formats.IQFileError, match="not an XDAT header"):
        iq_formats.open_iq(tmp_path / "bad.xdat")


def test_xdat_cut_short_or_longer_than_its_header_reads_what_is_there(tmp_path):
    pcm = _pairs(4000)
    with iq_formats.open_iq(write_xdat(tmp_path / "short.xdat", pcm, cut=400)) as reader:
        assert reader.frames == 3900
        assert reader.notes == ["truncated: the .xdat holds 3,900 of the 4,000 samples its .xhdr lists"]
    with iq_formats.open_iq(write_xdat(tmp_path / "long.xdat", pcm, listed=3000)) as reader:
        assert reader.frames == 3000 and "only those are read" in reader.notes[0]


# ---------------------------------------------------------------------------
# NCP
# ---------------------------------------------------------------------------
def test_ncp_refuses_what_it_cannot_read_honestly(tmp_path):
    pcm = _pairs()
    junk = tmp_path / "junk.ncp"
    junk.write_bytes(b"not a packet" * 10)
    with pytest.raises(iq_formats.IQFileError, match="not an NCP recording"):
        iq_formats.open_iq(junk)
    start = START_S * 1_000_000_000
    retuned = tmp_path / "retuned.ncp"
    retuned.write_bytes(ncp_block(pcm[:BLOCK], start) + ncp_block(pcm[BLOCK:], start + 10**8, centre_hz=CENTRE_HZ + 1e6))
    with pytest.raises(iq_formats.IQFileError, match="centre frequency changes"):
        iq_formats.open_iq(retuned)
    with pytest.raises(iq_formats.IQFileError, match="two different sample rates"):
        iq_formats.open_iq(write_ncp(tmp_path / "rates.ncp", pcm, length_ns=50_000_000))
    with pytest.raises(iq_formats.IQFileError, match="only int16"):
        iq_formats.open_iq(write_ncp(tmp_path / "wide.ncp", pcm, iq_type=I32_ARRAY))
    no_iq = tmp_path / "status.ncp"
    no_iq.write_bytes(_packet([("SGPS", [("LATI", 1, I32)])], START_S))
    with pytest.raises(iq_formats.IQFileError, match="no I/Q samples"):
        iq_formats.open_iq(no_iq)


def test_ncp_gap_and_cut_last_packet_are_reported_not_hidden(tmp_path):
    pcm = _pairs()
    with iq_formats.open_iq(write_ncp(tmp_path / "gap.ncp", pcm, gap_ns=2_000_000)) as reader:
        assert reader.frames == len(pcm)
        assert reader.notes == ["gap of 2.000 ms before packet 2; the spectrogram shows the blocks back to back"]
    whole = write_ncp(tmp_path / "whole.ncp", pcm).read_bytes()
    cut = tmp_path / "cut.ncp"
    cut.write_bytes(whole[:-1000])
    with iq_formats.open_iq(cut) as reader:
        assert reader.frames == BLOCK
        assert reader.notes and reader.notes[0].startswith("the last packet is cut short")
    stats = convert(cut, tmp_path / "out")
    assert stats["source"]["notes"] == reader.notes and stats["n_samples"] == BLOCK


# ---------------------------------------------------------------------------
# HDF5
# ---------------------------------------------------------------------------
def test_hdf5_other_layouts_are_listed_not_guessed(tmp_path):
    h5py = pytest.importorskip("h5py")
    path = tmp_path / "other.h5"
    with h5py.File(path, "w") as fh:
        fh.create_dataset("samples", data=np.zeros((100, 2), dtype=np.float32))
    with pytest.raises(iq_formats.IQFileError, match=r"not recognised[\s\S]*Found: samples \(100, 2\) float32"):
        iq_formats.open_iq(path)
    spectrum = tmp_path / "spectrum.hdf5"
    with h5py.File(spectrum, "w") as fh:
        ds = fh.create_dataset("Spectrum", shape=(801,), dtype=[("Level_pFk", "<f4"), ("Level_RMS", "<f4")])
        ds.attrs[iq_formats.ITU_CLASS] = "Spectrum"
    with pytest.raises(iq_formats.IQFileError) as info:
        iq_formats.open_iq(spectrum)
    first, details = str(info.value).split("\n", 1)
    assert first == (
        "This HDF5 holds spectrum levels (Level_pFk, Level_RMS), not I/Q samples, "
        "so it can't be converted. Record IQ instead."
    )
    assert "Found: Spectrum (801,)" in details and "Level_RMS" in details
    two = tmp_path / "two.h5"
    pcm = _pairs(4000)
    with h5py.File(two, "w") as fh:
        _itu_set(fh, "first", pcm)
        _itu_set(fh, "second", pcm)
    with pytest.raises(iq_formats.IQFileError, match="2 separate I/Q data sets"):
        iq_formats.open_iq(two)
    not_hdf5 = tmp_path / "text.hdf5"
    not_hdf5.write_text("hello", encoding="utf-8")
    with pytest.raises(iq_formats.IQFileError, match="as HDF5"):
        iq_formats.open_iq(not_hdf5)


def test_hdf5_inverted_spectrum_is_noted(tmp_path):
    with iq_formats.open_iq(write_hdf5(tmp_path / "inv.h5", _pairs(4000), inverted=True)) as reader:
        assert reader.notes == ["the file flags an inverted spectrum; it is shown the right way round"]


def test_hdf5_flat_channel_members_and_unknown_timestamp(tmp_path):
    with iq_formats.open_iq(write_hdf5(tmp_path / "flat.h5", _pairs(4000), flat=True)) as reader:
        assert reader.layout == "ITU-R SM.2117 I/Q (float32 Channel_one)"
        assert reader.float_samples and reader.notes == []
        assert reader.start_utc is None, "a zero timestamp is unknown, not 1970"


# ---------------------------------------------------------------------------
# File choice, split parts, folders
# ---------------------------------------------------------------------------
def test_file_types_folder_listing_and_xdat_sidecars(tmp_path):
    pcm = _pairs(4000)
    write_xdat(tmp_path / "x.xdat", pcm)
    write_ncp(tmp_path / "n.ncp", _pairs())
    write_wave(tmp_path / "w.wav", pcm)
    (tmp_path / "w.cellular.json").write_text("{}", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("", encoding="utf-8")
    assert [p.name for p in iq_formats.list_iq_files(tmp_path)] == ["n.ncp", "w.wav", "x.xdat"]
    assert iq_formats.iq_file_for(tmp_path / "x.xhdr") == tmp_path / "x.xdat"
    assert iq_formats.iq_file_for(tmp_path / "x.xmrk") == tmp_path / "x.xdat"
    assert iq_formats.iq_file_for(tmp_path / "notes.txt") is None
    assert [iq_formats.format_of(n) for n in ("a.WAV", "b.h5", "c.HDF5", "d.ncp", "e.xdat", "f.flac")] == [
        "WAVE", "HDF5", "HDF5", "NCP", "XDAT", None,
    ]
    with pytest.raises(iq_formats.IQFileError, match="not an IQ recording"):
        iq_formats.open_iq(tmp_path / "notes.txt")

    import iq_gui

    picked = iq_gui.iq_targets([tmp_path / "x.xdat", tmp_path / "x.xhdr", tmp_path / "notes.txt", tmp_path / "w.wav"])
    assert picked == [tmp_path / "x.xdat", tmp_path / "w.wav"]


def test_split_parts_of_any_format_and_names_ending_in_a_year(tmp_path):
    pcm = _pairs()
    write_ncp(tmp_path / "rec_0001.ncp", pcm)
    write_ncp(tmp_path / "rec_0002.ncp", pcm)
    assert iq_data.part_time_offset(tmp_path / "rec_0002.ncp") == (2, pytest.approx(len(pcm) / FS))
    year = write_ncp(tmp_path / "DMR_Device1_Jan21_2026.ncp", pcm)
    assert iq_data.part_time_offset(year) == (None, None)
    stats = convert(year, tmp_path / "out")
    assert "part" not in stats["title"]


def test_command_line_folder_converts_every_format(tmp_path):
    pcm = _pairs()
    folder = tmp_path / "in"
    folder.mkdir()
    write_wave(folder / "a.wav", pcm)
    write_xdat(folder / "b.xdat", pcm)
    write_ncp(folder / "c.ncp", pcm)
    write_hdf5(folder / "d.h5", pcm)
    out = tmp_path / "out"
    env = {**os.environ, "IQ_RECORDER_HISTORY": str(tmp_path / "none.json"), "MPLBACKEND": "Agg"}
    done = subprocess.run(
        [sys.executable, str(HERE / "iq_data.py"), "--folder", str(folder), "--output", str(out), "--rbw", "2000"],
        capture_output=True, text=True, env=env, cwd=str(tmp_path), timeout=300,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Found 4 IQ recording(s)" in done.stdout
    assert sorted(p.name for p in out.glob("*.png")) == ["a.png", "b.png", "c.png", "d.png"]
    assert "Format         : NCP (int16 I/Q in 2 NCP blocks)" in done.stdout
