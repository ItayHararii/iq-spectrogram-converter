"""Readers for common IQ recording formats from monitoring sensors: WAVE, XDAT, NCP and HDF5.

Every reader gives the same view of a recording: I/Q pairs as float32 (I, Q)
scaled so that +-1.0 is full scale (an int16 sample is divided by 32768, as
soundfile does for a 16-bit WAVE), the sample rate, the sample count, and the
file's own frequency facts as an ``iq_metadata.FileMeta``. Only what the file
states is used; nothing is taken from file names, and a layout a reader does
not recognise is refused with what was found instead of being guessed.

- WAVE (``.wav``): stereo, I left and Q right; facts from the sensor's ``meta`` chunk when present.
- XDAT (``.xdat``): samples as its ``.xhdr`` (X-COM header, written beside it
  by the sensor) describes them; decoded when that is int16 interleaved
  little-endian I/Q on one channel.
- NCP (``.ncp``): Node Communication Protocol packets as the sensor
  stores them. Each ``DSPC`` packet's ``TIME`` field holds one block of int16
  I/Q (``DIQT``) with its centre frequency, sample rate and start time.
- HDF5 (``.h5``, ``.hdf5``): an I/Q data set as defined by Rec. ITU-R SM.2117
  (attribute ``ITU-R data set class`` = ``I/Q``). Needs the h5py package.
"""

from __future__ import annotations

import math
import os
import re
import struct
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path

import iq_metadata

# numpy, soundfile and h5py load when a file is opened: the GUI imports this
# module for its file-type checks before its window is on screen.

FORMAT_WAVE = "WAVE"
FORMAT_XDAT = "XDAT"
FORMAT_NCP = "NCP"
FORMAT_HDF5 = "HDF5"
FORMAT_BY_SUFFIX = {
    ".wav": FORMAT_WAVE,
    ".xdat": FORMAT_XDAT,
    ".ncp": FORMAT_NCP,
    ".h5": FORMAT_HDF5,
    ".hdf5": FORMAT_HDF5,
}
SUPPORTED_SUFFIXES = tuple(FORMAT_BY_SUFFIX)
FORMATS_TEXT = "WAVE, XDAT, NCP or HDF5"
SUFFIXES_TEXT = ".wav, .xdat, .ncp, .h5 or .hdf5"
FILE_DIALOG_TYPES = [
    ("IQ recordings", "*.wav *.xdat *.ncp *.h5 *.hdf5"),
    ("WAVE", "*.wav"),
    ("XDAT", "*.xdat"),
    ("NCP", "*.ncp"),
    ("HDF5", "*.h5 *.hdf5"),
    ("All files", "*.*"),
]
# Files the sensor writes beside an .xdat; choosing one means its recording.
XDAT_SIDECAR_SUFFIXES = (".xhdr", ".xmrk")

INT16_SCALE = 1.0 / 32768.0
INT32_SCALE = 1.0 / 2147483648.0


class IQFileError(ValueError):
    """The file cannot be read as an IQ recording; the message says why."""


def format_of(path):
    """'WAVE', 'XDAT', 'NCP', 'HDF5', or None for any other file name."""
    return FORMAT_BY_SUFFIX.get(Path(os.fspath(path)).suffix.lower())


def is_iq_file(path):
    return format_of(path) is not None


def iq_file_for(path):
    """The recording to convert for a chosen file: itself, or the .xdat a .xhdr / .xmrk belongs to."""
    p = Path(os.fspath(path))
    if is_iq_file(p):
        return p
    if p.suffix.lower() in XDAT_SIDECAR_SUFFIXES:
        sibling = p.with_suffix(".xdat")
        if sibling.is_file():
            return sibling
    return None


def list_iq_files(folder):
    """Every recording in a folder, sorted by name (an .xdat's .xhdr and .xmrk are not listed)."""
    folder = Path(folder)
    try:
        return sorted(p for p in folder.iterdir() if p.is_file() and is_iq_file(p))
    except OSError:
        return []


def _scalar(value):
    """A one-element array (as HDF5 attributes often are) as its element; bytes as text."""
    if hasattr(value, "reshape") and getattr(value, "size", 0) == 1:
        value = value.reshape(-1)[0]
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return value


def _num(value):
    value = _scalar(value)
    if hasattr(value, "shape") and getattr(value, "size", 1) != 1:
        return None
    try:
        out = float(str(value).strip()) if isinstance(value, str) else float(value)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def _text(value):
    return str(_scalar(value) if value is not None else "").replace("\x00", "").strip()


def _positive(value):
    return value if value is not None and value > 0 else None


# ---------------------------------------------------------------------------
# Common reader
# ---------------------------------------------------------------------------
class IQReader:
    """An open recording. ``read(n)`` returns up to n rows of float32 (I, Q)."""

    format = ""
    layout = ""

    def __init__(self, path):
        self.path = os.fspath(path)
        self.samplerate = 0.0
        self.frames = 0
        self.channels = 2
        self.float_samples = False
        self.start_utc = None
        self.notes = []
        self._meta = None

    @property
    def meta(self):
        return self._meta if self._meta is not None else iq_metadata.FileMeta()

    @property
    def size(self):
        return os.path.getsize(self.path)

    def read(self, n):
        raise NotImplementedError

    def tell(self):
        raise NotImplementedError

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()
        return False

    def info(self):
        fs = float(self.samplerate)
        return {
            "format": self.format,
            "layout": self.layout,
            "samplerate": fs,
            "frames": int(self.frames),
            "channels": int(self.channels),
            "duration": (int(self.frames) / fs) if fs else 0.0,
            "size": self.size,
            "notes": list(self.notes),
        }


class _WaveReader(IQReader):
    format = FORMAT_WAVE

    def __init__(self, path):
        import soundfile as sf

        super().__init__(path)
        try:
            self._snd = sf.SoundFile(self.path)
        except Exception as exc:
            raise IQFileError(f"Could not read this WAV file (it may be truncated or invalid):\n{exc}") from exc
        self.samplerate = float(self._snd.samplerate)
        self.frames = int(len(self._snd))
        self.channels = int(self._snd.channels)
        self.float_samples = str(getattr(self._snd, "subtype", "") or "").upper().startswith(("FLOAT", "DOUBLE"))
        self.layout = "stereo I/Q WAVE (I left, Q right)" if self.channels == 2 else f"{self.channels}-channel WAVE"

    @property
    def meta(self):
        if self._meta is None:
            try:
                self._meta = iq_metadata.read_file_meta(self.path, self.samplerate)
            except Exception:
                self._meta = iq_metadata.FileMeta()
        return self._meta

    def read(self, n):
        return self._snd.read(int(n), dtype="float32", always_2d=True)

    def tell(self):
        return self._snd.tell()

    def close(self):
        self._snd.close()


class _Int16BlockReader(IQReader):
    """int16 I/Q pairs stored as one or more contiguous byte ranges of one file."""

    def __init__(self, path, blocks):
        super().__init__(path)
        # (byte offset, I/Q pairs) per block, in recording order.
        self._blocks = [(int(off), int(n)) for off, n in blocks if int(n) > 0]
        self.frames = sum(n for _off, n in self._blocks)
        self._fh = None
        self._pos = 0
        self._block = 0
        self._in_block = 0

    def _handle(self):
        if self._fh is None:
            self._fh = open(self.path, "rb")
        return self._fh

    def read(self, n):
        import numpy as np

        want = max(0, min(int(n), self.frames - self._pos))
        out = np.empty((want, 2), dtype=np.float32)
        done = 0
        fh = self._handle()
        while done < want and self._block < len(self._blocks):
            off, count = self._blocks[self._block]
            take = min(want - done, count - self._in_block)
            fh.seek(off + self._in_block * 4)
            raw = fh.read(take * 4)
            got = len(raw) // 4
            if got:
                pairs = np.frombuffer(raw[: got * 4], dtype="<i2").reshape(-1, 2)
                np.multiply(pairs, np.float32(INT16_SCALE), out=out[done : done + got])
            done += got
            self._in_block += got
            if got < take:
                break
            if self._in_block >= count:
                self._block += 1
                self._in_block = 0
        self._pos += done
        return out[:done]

    def tell(self):
        return self._pos

    def close(self):
        if self._fh is not None:
            self._fh.close()
            self._fh = None


# ---------------------------------------------------------------------------
# XDAT: .xdat samples described by the .xhdr beside them
# ---------------------------------------------------------------------------
_CAPTURE_TIME = re.compile(r"^\s*(\d{4}):(\d{1,3}):(\d{1,2}):(\d{1,2}):(\d{1,2})(?:\.(\d{1,9}))?\s*$")


def parse_xdat_time(text):
    """``2026:308:19:25:18.001002104`` (UTC, day of year) -> aware UTC datetime, or None."""
    match = _CAPTURE_TIME.match(str(text or ""))
    if not match:
        return None
    year, doy, hour, minute, second, frac = match.groups()
    try:
        base = datetime(int(year), 1, 1, tzinfo=timezone.utc) + timedelta(days=int(doy) - 1)
        micro = int((frac or "0").ljust(9, "0")[:6])
        return base.replace(hour=int(hour), minute=int(minute), second=int(second), microsecond=micro)
    except (ValueError, OverflowError):
        return None


def _truthy(value):
    text = str(value if value is not None else "").strip().casefold()
    if text in {"true", "1", "yes"}:
        return True
    if text in {"false", "0", "no"}:
        return False
    return None


class _XdatReader(_Int16BlockReader):
    format = FORMAT_XDAT
    layout = "int16 interleaved I/Q (layout from its .xhdr)"

    def __init__(self, path):
        path = os.fspath(path)
        name = Path(path).name
        header = Path(path).with_suffix(".xhdr")
        try:
            text = header.read_bytes().decode("utf-8", errors="replace")
        except FileNotFoundError:
            raise IQFileError(
                f"{name}: no {header.name} beside it. The sensor writes the .xhdr with the .xdat; "
                "it says how the samples are stored, so the .xdat cannot be read without it."
            ) from None
        except OSError as exc:
            raise IQFileError(f"{name}: cannot read {header.name} ({exc.strerror or exc}).") from exc
        try:
            root = ET.fromstring(text.strip())
        except ET.ParseError as exc:
            raise IQFileError(f"{header.name} is not well-formed XML ({exc}).") from exc
        if root.tag != "xcom_header":
            raise IQFileError(f"{header.name} is not an XDAT header (root <{root.tag}>, expected <xcom_header>).")
        capture = root.find("captures/capture")
        data = root.find("data_files/data")
        cap = capture.attrib if capture is not None else {}
        dat = data.attrib if data is not None else {}

        encoding = str(dat.get("data_encoding", "")).strip()
        bits = _num(dat.get("sample_resolution"))
        channels = _num(dat.get("channel_count"))
        if encoding.casefold() != "int16" or bits != 16:
            raise IQFileError(
                f"{name}: {header.name} gives sample layout {encoding or 'unknown'}/{int(bits) if bits else '?'} bit; "
                "only int16 I/Q is decoded."
            )
        if _truthy(dat.get("iq_interleave")) is not True:
            raise IQFileError(f"{name}: {header.name} does not state interleaved I/Q.")
        if _truthy(dat.get("little_endian")) is not True:
            raise IQFileError(f"{name}: {header.name} does not state little-endian samples.")
        if _truthy(dat.get("signed_type")) is False:
            raise IQFileError(f"{name}: {header.name} states unsigned samples.")
        if channels is not None and int(channels) != 1:
            raise IQFileError(f"{name}: {header.name} lists {int(channels)} channels; one I/Q channel is decoded.")
        rate = _positive(_num(cap.get("sample_rate")))
        if rate is None:
            raise IQFileError(f"{name}: {header.name} gives no sample rate.")

        size = os.path.getsize(path)
        frames = size // 4
        listed = _num(dat.get("samples"))
        notes = []
        if size % 4:
            notes.append(f"the .xdat ends in the middle of a sample ({size:,} bytes)")
        if listed is not None:
            listed = int(listed)
            if frames < listed:
                notes.append(f"truncated: the .xdat holds {frames:,} of the {listed:,} samples its .xhdr lists")
            elif frames > listed:
                notes.append(f"the .xdat holds {frames:,} samples, its .xhdr lists {listed:,}; only those are read")
                frames = listed
        super().__init__(path, [(0, frames)])
        self.samplerate = float(rate)
        self.start_utc = parse_xdat_time(cap.get("start_capture"))
        self.notes = notes
        self._meta = iq_metadata.FileMeta(
            present=True,
            centre_hz=_positive(_num(cap.get("center_frequency"))),
            bandwidth_hz=_positive(_num(cap.get("acquisition_bandwidth"))),
            sample_rate_hz=float(rate),
            data_type="complex",
            receiver=iq_metadata._known_text(cap.get("name")),
        )


# ---------------------------------------------------------------------------
# NCP: Node Communication Protocol packets
# ---------------------------------------------------------------------------
NCP_HEADER = b"\xdd\xcc\xbb\xaa"
NCP_FOOTER = b"\xaa\xbb\xcc\xdd"
_NCP_PACKET = struct.Struct("<4s4sII4sII4s")
_NCP_FIELD = struct.Struct("<4s3s1sI")
_NCP_PARAM = struct.Struct("<4s3sB")
_NCP_SCALARS = {0x00: "<i", 0x01: "<I", 0x03: "<q", 0x04: "<Q", 0x10: "<f", 0x11: "<d"}
_NCP_STRING = 0x02
_NCP_ARRAY_I16 = 0x85
_NCP_MAX_SMALL = 4096
# Two readings of the sample rate (ADC rate / decimation, samples / block length) agree this closely.
_NCP_RATE_TOLERANCE = 1e-3


def _ncp_mhz(params, whole, milli):
    """NCP splits frequencies into whole MHz and a millihertz remainder (FCTR + FCTM)."""
    if whole not in params:
        return None
    return float(params[whole]) * 1e6 + float(params.get(milli, 0)) / 1000.0


def _ncp_index(path):
    """Read packet, field and parameter headers only; returns the I/Q blocks with their parameters."""
    name = Path(path).name
    size = os.path.getsize(path)
    blocks = []
    notes = []
    with open(path, "rb") as fh:
        off = 0
        index = 0
        while off < size:
            fh.seek(off)
            head = fh.read(_NCP_PACKET.size)
            where = f"packet {index + 1} (byte {off:,})"
            if len(head) < _NCP_PACKET.size or head[:4] != NCP_HEADER:
                if not blocks:
                    raise IQFileError(f"{name} is not an NCP recording: no NCP packet header at {where}.")
                notes.append(f"{size - off:,} bytes after the last packet are not an NCP packet and were skipped")
                break
            _magic, ptype, words, _pid, _fmt, _t_s, _t_ns, _info = _NCP_PACKET.unpack(head)
            end = off + words * 4
            if words * 4 < _NCP_PACKET.size + 8 or end > size:
                if not blocks:
                    raise IQFileError(f"{name}: {where} is cut short or damaged.")
                notes.append(f"the last packet is cut short ({size - off:,} of {words * 4:,} bytes) and was skipped")
                break
            fh.seek(end - 4)
            if fh.read(4) != NCP_FOOTER:
                raise IQFileError(f"{name}: {where} has no NCP packet footer; the file is damaged.")
            pos = off + _NCP_PACKET.size
            body_end = end - 8
            while pos + _NCP_FIELD.size <= body_end:
                fh.seek(pos)
                fname, fsize, _ftype, _fid = _NCP_FIELD.unpack(fh.read(_NCP_FIELD.size))
                fend = pos + int.from_bytes(fsize, "little") * 4
                if fend <= pos or fend > body_end:
                    raise IQFileError(f"{name}: a field in {where} runs past its packet; the file is damaged.")
                params = {}
                diqt = None
                ppos = pos + _NCP_FIELD.size
                while ppos + _NCP_PARAM.size <= fend:
                    fh.seek(ppos)
                    pname, psize, ptype_id = _NCP_PARAM.unpack(fh.read(_NCP_PARAM.size))
                    pend = ppos + int.from_bytes(psize, "little") * 4
                    if pend < ppos + _NCP_PARAM.size or pend > fend:
                        raise IQFileError(f"{name}: a parameter in {where} runs past its field; the file is damaged.")
                    key = pname.rstrip(b" \x00").decode("latin-1")
                    length = pend - ppos - _NCP_PARAM.size
                    if key == "DIQT":
                        diqt = (ppos + _NCP_PARAM.size, length, ptype_id)
                    elif ptype_id in _NCP_SCALARS and length >= struct.calcsize(_NCP_SCALARS[ptype_id]):
                        fmt = _NCP_SCALARS[ptype_id]
                        params[key] = struct.unpack(fmt, fh.read(struct.calcsize(fmt)))[0]
                    elif ptype_id == _NCP_STRING and length <= _NCP_MAX_SMALL:
                        params[key] = fh.read(length).split(b"\x00", 1)[0].decode("utf-8", errors="replace")
                    ppos = pend
                if fname.rstrip(b" \x00") == b"TIME" and diqt is not None:
                    blocks.append((index, ptype.rstrip(b" \x00").decode("latin-1"), diqt, params))
                pos = fend
            off = end
            index += 1
    return blocks, notes


class _NcpReader(_Int16BlockReader):
    format = FORMAT_NCP

    def __init__(self, path):
        path = os.fspath(path)
        name = Path(path).name
        found, notes = _ncp_index(path)
        if not found:
            raise IQFileError(f"{name}: no I/Q samples found (no NCP TIME field with DIQT data).")
        blocks = []
        rows = []
        for packet, _ptype, (data_off, data_len, type_id), params in found:
            if type_id != _NCP_ARRAY_I16:
                raise IQFileError(
                    f"{name}: packet {packet + 1} stores its I/Q samples as NCP type 0x{type_id:02x}; only int16 I/Q is decoded."
                )
            pairs = data_len // 4
            listed = params.get("SAMP")
            if isinstance(listed, int) and listed >= 0:
                if listed > pairs:
                    notes.append(f"packet {packet + 1} lists {listed:,} samples but holds {pairs:,}")
                else:
                    pairs = listed
            centre = _ncp_mhz(params, "FCTR", "FCTM")
            adc = _ncp_mhz(params, "SRTT", "SRTM")
            deci = params.get("DECI")
            rate = adc / float(deci) if adc and isinstance(deci, int) and deci > 0 else None
            length_ns = params.get("LNAN")
            timed = pairs / (float(length_ns) * 1e-9) if isinstance(length_ns, int) and length_ns > 0 and pairs else None
            if rate and timed and abs(rate - timed) > _NCP_RATE_TOLERANCE * rate:
                raise IQFileError(
                    f"{name}: packet {packet + 1} gives two different sample rates ({rate:,.3f} S/s from its "
                    f"converter rate and decimation, {timed:,.3f} S/s from its sample count and length)."
                )
            rate = rate or timed
            if not rate:
                raise IQFileError(f"{name}: packet {packet + 1} gives no sample rate.")
            start = None
            if isinstance(params.get("UTIM"), int):
                start = float(params["UTIM"]) + float(params.get("NANO", 0)) * 1e-9
            bandwidth = None
            if "RBME" in params or "RBMI" in params:
                bandwidth = _ncp_mhz({"RBME": 0, **params}, "RBME", "RBMI")
            blocks.append((data_off, pairs))
            rows.append({"packet": packet, "pairs": pairs, "centre": centre, "rate": rate, "start": start, "bandwidth": bandwidth})

        first = rows[0]
        for row in rows[1:]:
            if (row["centre"] is None) != (first["centre"] is None) or (
                row["centre"] is not None and abs(row["centre"] - first["centre"]) > iq_metadata.HZ_TOLERANCE
            ):
                raise IQFileError(
                    f"{name}: the centre frequency changes inside the file (packet {row['packet'] + 1}); "
                    "one spectrogram cannot show blocks recorded at different frequencies."
                )
            if abs(row["rate"] - first["rate"]) > 1e-6 * first["rate"]:
                raise IQFileError(f"{name}: the sample rate changes inside the file (packet {row['packet'] + 1}).")
        for prev, row in zip(rows, rows[1:]):
            if prev["start"] is None or row["start"] is None:
                continue
            gap = row["start"] - (prev["start"] + prev["pairs"] / prev["rate"])
            if abs(gap) > 2.0 / first["rate"]:
                kind = "gap" if gap > 0 else "overlap"
                notes.append(
                    f"{kind} of {abs(gap) * 1e3:.3f} ms before packet {row['packet'] + 1}; "
                    "the spectrogram shows the blocks back to back"
                )

        super().__init__(path, blocks)
        self.samplerate = float(first["rate"])
        self.notes = notes
        if first["start"] is not None:
            self.start_utc = datetime.fromtimestamp(first["start"], tz=timezone.utc)
        bandwidth = first["bandwidth"]
        self.layout = f"int16 I/Q in {len(blocks)} NCP block{'s' if len(blocks) != 1 else ''}"
        self._meta = iq_metadata.FileMeta(
            present=True,
            centre_hz=_positive(first["centre"]),
            bandwidth_hz=_positive(bandwidth) if bandwidth is not None and bandwidth <= self.samplerate else None,
            sample_rate_hz=self.samplerate,
            data_type="complex",
        )


# ---------------------------------------------------------------------------
# HDF5: Rec. ITU-R SM.2117 I/Q data sets
# ---------------------------------------------------------------------------
ITU_CLASS = "ITU-R data set class"
ITU_CARRIER = "RF carrier frequency (Hz)"
ITU_RATE = "Sampling frequency (Hz)"
ITU_FILTER = "Filter bandwidth (Hz)"
ITU_DEVICE = "Device"
ITU_TIME_S = "Timestamp coarse (s)"
ITU_TIME_NS = "Timestamp fine (ns)"
ITU_INVERTED = "Spectral inversion flag"
_MULTISECTOR = re.compile(r"^(?P<prefix>.*?)(?P<number>\d{10})$")
# Rec. ITU-R SM.2117 sample types and the factor that maps each to +-1.0 full scale.
_ITU_SCALES = {"<i2": INT16_SCALE, "<i4": INT32_SCALE, "<f4": 1.0}


def _itu_channels(dtype):
    """(channel, real key, imag key, real type, imag type) for each Channel_ member of an I/Q data set.

    Rec. ITU-R SM.2117 nests Real and Imag inside each Channel_ member; some writers
    (Narda SignalShark) store them as flat members named ``Channel_one.Real`` and
    ``Channel_one.Imag``. The keys index a read slice down to the values.
    """
    out = []
    for member in dtype.names:
        if not member.startswith("Channel_"):
            continue
        inner = dtype.fields[member][0]
        if inner.names is not None and tuple(inner.names[:2]) == ("Real", "Imag"):
            out.append((member, (member, "Real"), (member, "Imag"), inner.fields["Real"][0], inner.fields["Imag"][0]))
        elif member.endswith(".Real") and member[:-5] + ".Imag" in dtype.names:
            imag = member[:-5] + ".Imag"
            out.append((member[:-5], (member,), (imag,), inner, dtype.fields[imag][0]))
    return out


def _h5py():
    # Network shares and read-only folders refuse HDF5's lock file; reading needs no lock.
    os.environ.setdefault("HDF5_USE_FILE_LOCKING", "FALSE")
    try:
        import h5py
    except ImportError:
        raise IQFileError("Reading HDF5 recordings needs the h5py package (pip install h5py).") from None
    return h5py


class _Hdf5Reader(IQReader):
    format = FORMAT_HDF5

    def __init__(self, path):
        super().__init__(path)
        h5py = _h5py()
        name = Path(self.path).name
        try:
            self._file = h5py.File(self.path, "r")
        except Exception as exc:
            raise IQFileError(f"Could not open {name} as HDF5 (it may be truncated or not HDF5):\n{exc}") from exc
        try:
            self._open(h5py, name)
        except Exception:
            self._file.close()
            raise

    def _open(self, h5py, name):
        found = []
        others = []

        def visit(item_name, obj):
            if isinstance(obj, h5py.Dataset):
                if _text(obj.attrs.get(ITU_CLASS)) == "I/Q":
                    found.append(obj)
                elif len(others) < 6:
                    others.append(f"{item_name} {obj.shape} {obj.dtype}")

        self._file.visititems(visit)
        if not found:
            listed = "; ".join(others) if others else "no data sets"
            raise IQFileError(
                f"{name}: no I/Q data set in the ITU-R SM.2117 layout (attribute '{ITU_CLASS}' = 'I/Q'). "
                f"This HDF5 layout is not recognised. Found: {listed}."
            )
        sets = self._sectors(found, name)
        first = sets[0]
        if first.ndim != 1 or first.dtype.names is None:
            raise IQFileError(f"{name}: the I/Q data set {first.name} is not a one-dimensional compound data set.")
        members = _itu_channels(first.dtype)
        if not members:
            raise IQFileError(
                f"{name}: the I/Q data set {first.name} has no Channel_ member with Real and Imag values "
                f"(members: {', '.join(first.dtype.names)})."
            )
        channel, self._real_key, self._imag_key, base, imag_base = members[0]
        if base != imag_base or base.str not in _ITU_SCALES:
            raise IQFileError(f"{name}: {channel} stores {base}; ITU-R SM.2117 allows int16, int32 or float32.")
        self._scale = _ITU_SCALES[base.str]
        self.float_samples = base.kind == "f"

        attrs = first.attrs
        rate = _positive(_num(attrs.get(ITU_RATE)))
        if rate is None:
            raise IQFileError(f"{name}: the I/Q data set gives no '{ITU_RATE}'.")
        centre = _positive(_num(attrs.get(ITU_CARRIER)))
        for ds in sets[1:]:
            if _num(ds.attrs.get(ITU_RATE)) != _num(attrs.get(ITU_RATE)) or _num(ds.attrs.get(ITU_CARRIER)) != _num(attrs.get(ITU_CARRIER)):
                raise IQFileError(f"{name}: the sectors of {first.parent.name} have different sample rates or carrier frequencies.")
            if ds.dtype != first.dtype:
                raise IQFileError(f"{name}: the sectors of {first.parent.name} store their samples differently.")
        self._sets = sets
        self._lengths = [int(ds.shape[0]) for ds in sets]
        self._invert = bool(_num(attrs.get(ITU_INVERTED)) or 0)
        self._pos = 0
        self.samplerate = float(rate)
        self.frames = sum(self._lengths)
        self.layout = f"ITU-R SM.2117 I/Q ({base} {channel}" + (f", {len(sets)} sectors)" if len(sets) > 1 else ")")
        if len(members) > 1:
            self.notes.append(f"{len(members)} channels in the data set; {channel} is shown")
        if self._invert:
            self.notes.append("the file flags an inverted spectrum; it is shown the right way round")
        coarse = _num(attrs.get(ITU_TIME_S))
        if coarse:
            self.start_utc = datetime.fromtimestamp(coarse + (_num(attrs.get(ITU_TIME_NS)) or 0.0) * 1e-9, tz=timezone.utc)
        filt = _positive(_num(attrs.get(ITU_FILTER)))
        self._meta = iq_metadata.FileMeta(
            present=True,
            centre_hz=centre,
            bandwidth_hz=filt if filt is not None and filt <= rate else None,
            sample_rate_hz=float(rate),
            data_type="complex",
            receiver=iq_metadata._known_text(_text(attrs.get(ITU_DEVICE))),
        )

    @staticmethod
    def _sectors(found, name):
        if len(found) == 1:
            return found
        parents = {ds.parent.name for ds in found}
        numbered = [(_MULTISECTOR.match(ds.name.rsplit("/", 1)[-1]), ds) for ds in found]
        prefixes = {m.group("prefix") for m, _ds in numbered if m}
        if len(parents) == 1 and len(prefixes) == 1 and all(m for m, _ds in numbered):
            return [ds for _m, ds in sorted(numbered, key=lambda item: int(item[0].group("number")))]
        listed = ", ".join(ds.name for ds in found[:6])
        raise IQFileError(f"{name}: {len(found)} separate I/Q data sets ({listed}); one recording per file is converted.")

    def read(self, n):
        import numpy as np

        want = max(0, min(int(n), self.frames - self._pos))
        out = np.empty((want, 2), dtype=np.float32)
        scale = np.float32(self._scale)
        done = 0
        start = self._pos
        offset = 0
        for ds, length in zip(self._sets, self._lengths):
            if done >= want:
                break
            if start + done >= offset + length:
                offset += length
                continue
            a = start + done - offset
            b = min(length, a + (want - done))
            chunk = ds[a:b]
            real, imag = chunk, chunk
            for key in self._real_key:
                real = real[key]
            for key in self._imag_key:
                imag = imag[key]
            out[done : done + (b - a), 0] = real.astype(np.float32) * scale
            out[done : done + (b - a), 1] = imag.astype(np.float32) * scale
            done += b - a
            offset += length
        if self._invert:
            out[:done, 1] *= np.float32(-1.0)
        self._pos += done
        return out[:done]

    def tell(self):
        return self._pos

    def close(self):
        try:
            self._file.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Entry points
# ---------------------------------------------------------------------------
_READERS = {
    FORMAT_WAVE: _WaveReader,
    FORMAT_XDAT: _XdatReader,
    FORMAT_NCP: _NcpReader,
    FORMAT_HDF5: _Hdf5Reader,
}


def open_iq(path):
    """Open a recording by its file type; raises IQFileError when it cannot be read."""
    path = os.fspath(path)
    fmt = format_of(path)
    if fmt is None:
        raise IQFileError(f"{Path(path).name} is not an IQ recording this app reads ({SUFFIXES_TEXT}).")
    if not os.path.isfile(path):
        raise FileNotFoundError(f"Input file not found:\n{path}")
    try:
        return _READERS[fmt](path)
    except (IQFileError, FileNotFoundError):
        raise
    except OSError as exc:
        raise IQFileError(f"Cannot read {Path(path).name} ({exc.strerror or exc}).") from exc


def iq_info(path):
    """Format, sample rate, sample count, channels, duration and size from the headers only."""
    with open_iq(path) as reader:
        return reader.info()


def read_meta(path):
    """The file's own frequency facts (centre, bandwidth, sample rate, receiver), headers only."""
    with open_iq(path) as reader:
        return reader.meta
