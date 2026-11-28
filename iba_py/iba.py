"""Reader and writer for the PDA2 3.2 RLE layout used by this project."""

import math
import re
from datetime import datetime
from os import PathLike
from struct import Struct, error as StructError
from typing import IO, Iterable, TypeVar

__all__ = ["dec", "enc", "decadr", "encadr", "encrle", "FormatError", "UnsupportedFormatError"]

_MAGIC = b"PDA2\x3e\xc2\x8f\x9d"
_DATA_START = 32
_UINT32 = Struct("<I")
_CHUNK = Struct("<HI")
_FLOAT = Struct("<f")
_BITS = {b"\x40": False, b"\xc0": True}
_TAGS = frozenset((b"beginheader", b"beginchannel", b"endheader", b"endchannel"))
_START_TIME = re.compile(rb"\d{2}\.\d{2}\.\d{4} \d{2}:\d{2}:\d{2}(?:\.\d{1,4})?")
_Path = str | PathLike[str]
_Sample = float | bool
_T = TypeVar("_T")


class FormatError(ValueError):
    """Invalid input data or an invalid DAT file."""


class UnsupportedFormatError(FormatError):
    """DAT layout or encoding outside the implemented subset."""


def decadr(b: int) -> int:
    """Decode the supported O-prefixed offset token into a 24-bit address."""
    b0, b1, _, b3, b4, b5, b6, b7 = b.to_bytes(8, "little")
    return (b6 ^ b0) | (b5 ^ b4 ^ b3) << 8 | (b7 ^ b1) << 16


def encadr(a: int, b7=0, b6=3, b5=72, b4=97) -> int:
    """Generate an offset token with the original project's byte constants."""
    a0, a1, a2 = a.to_bytes(3, "little")
    b0, b1, b2 = a0 ^ b6, a2 ^ b7, a1 ^ b5 ^ b4
    return b0 | b1 << 8 | b2 << 16 | b2 << 24 | b4 << 32 | b5 << 40 | b6 << 48 | b7 << 56


def encrle(A: Iterable[_T], maxrun=255, maxchunk=5000) -> Iterable[list[tuple[int, _T]]]:
    """Group runs into chunks without dropping or duplicating samples."""
    if maxrun < 1 or maxchunk < 1:
        raise ValueError("run and chunk limits must be positive")
    items = iter(A)
    try:
        previous = next(items)
    except StopIteration:
        return
    count = 1
    chunk = []
    for value in items:
        if value == previous and count < maxrun:
            count += 1
            continue
        chunk.append((count, previous))
        if len(chunk) == maxchunk:
            yield chunk
            chunk = []
        previous, count = value, 1
    chunk.append((count, previous))
    yield chunk


def _begin_time(begin: str | datetime | None) -> datetime:
    if begin is None:
        return datetime.now()
    if isinstance(begin, str):
        try:
            if not re.match(r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}", begin):
                raise ValueError
            begin = datetime.fromisoformat(begin)
        except ValueError as exc:
            raise FormatError("begin must be an ISO 8601 date and time") from exc
    if not isinstance(begin, datetime) or begin.utcoffset() is not None:
        raise FormatError("begin must be a date and time without a time zone")
    return begin


def _interval(value) -> float:
    if type(value) not in (int, float):
        raise FormatError("interval must be a finite positive number of seconds")
    try:
        seconds = float(value)
    except OverflowError as exc:
        raise FormatError("interval must be a finite positive number of seconds") from exc
    if not math.isfinite(seconds) or seconds <= 0:
        raise FormatError("interval must be a finite positive number of seconds")
    return seconds


def _name(name: str) -> bytes:
    if not isinstance(name, str) or not name.strip() or any(c in name for c in "\r\n\0"):
        raise FormatError("channel names must be nonblank strings without CR, LF, or NUL")
    try:
        return name.encode("utf-8")
    except UnicodeError as exc:
        raise FormatError("channel names must be valid UTF-8") from exc


def _samples(name: str, values: list[_Sample], digital: bool) -> Iterable[bytes]:
    for value in values:
        if digital:
            if type(value) is not bool:
                raise FormatError(f"channel {name!r} mixes booleans and other values")
            yield b"\xc0" if value else b"\x40"
        else:
            if type(value) not in (float, int):
                raise FormatError(f"channel {name!r} must contain only numbers or only booleans")
            try:
                finite = math.isfinite(value)
                packed = _FLOAT.pack(value) if finite else None
            except (OverflowError, StructError) as exc:
                raise FormatError(f"channel {name!r} contains a sample outside float32 range") from exc
            if packed is None:
                raise FormatError(f"channel {name!r} contains a non-finite sample")
            yield packed


def _encode(begin, interval, channels) -> Iterable[bytes]:
    # Validate everything before the caller opens an output path.
    start = _begin_time(begin)
    seconds = _interval(interval)
    if not isinstance(channels, dict) or not channels:
        raise FormatError("at least one channel is required")
    prepared = []
    frames = None
    for i, (name, values) in enumerate(channels.items()):
        label = _name(name)
        if not isinstance(values, list) or not values:
            raise FormatError(f"channel {name!r} must be a nonempty list")
        if frames is not None and len(values) != frames:
            raise FormatError("all channels must contain the same number of samples")
        frames = len(values)
        digital = type(values[0]) is bool
        number = 64 * (i // 32) + i % 32 + 32 * digital
        chunks = [b"".join(bytes((count,)) + sample for count, sample in chunk)
                  for chunk in encrle(_samples(name, values, digital))]
        prepared.append((digital, number, label, chunks))

    prepared.sort(key=lambda channel: channel[0])  # Original on-disk order: analog, then digital.
    pos = _DATA_START
    channel_headers = []
    data = []
    for digital, number, label, chunks in prepared:
        if pos >= 1 << 24:
            raise FormatError("a channel start exceeds the 24-bit DAT offset range")
        channel_headers.extend((
            f"beginchannel:{number}\r\nname:".encode(), label,
            f"\r\nchannel_offset:O{encadr(pos):x}\r\n".encode(),
            b"digchannel:\r\n" if digital else b"", b"endchannel:\r\n",
        ))
        entry_size = 2 if digital else 5
        for index, chunk in enumerate(chunks):
            pos += _CHUNK.size + len(chunk)
            if pos >= 1 << 32:
                raise FormatError("the DAT data section exceeds its 32-bit offset range")
            data.extend((_CHUNK.pack(len(chunk) // entry_size, pos if index + 1 < len(chunks) else 0), chunk))

    stamp = (f"{start.day:02}.{start.month:02}.{start.year:04} "
             f"{start:%H:%M:%S}.{start.microsecond // 100:04}")
    # str()/repr() of a float is the shortest text that reads back to the same
    # value, so no interval loses precision on the way through the header.
    step = str(interval) if type(interval) is int else repr(seconds)
    kind = "int16" if prepared[0][0] else "real"
    header = (f"beginheader:\r\nstarttime:{stamp}\r\nclk:{step}\r\n"
              f"ibaFiles:3.2\r\ntyp:{kind}\r\nframes:{frames}\r\nendheader:\r\n").encode()
    return (_MAGIC, _UINT32.pack(pos), bytes(20), *data, header, *channel_headers)


def enc(f: _Path | IO[bytes], begin: str | datetime | None, interval: float,
        chVals: dict[str, list[_Sample]]) -> None:
    """Write a PDA2 RLE DAT file to a path or a binary stream positioned at byte zero."""
    parts = _encode(begin, interval, chVals)
    if isinstance(f, (str, PathLike)):
        with open(f, "wb") as stream:
            stream.writelines(parts)
    else:
        for part in parts:
            f.write(part)


def _sections(raw: bytes) -> tuple[dict[bytes, bytes], list[dict[bytes, bytes]]]:
    header = None
    channels = []
    fields = None
    closing = None
    for line in raw.split(b"\r\n"):
        if not line:
            continue
        key, sep, value = line.partition(b":")
        if not sep:
            raise FormatError("invalid DAT header line")
        if fields is None:
            fields = {}
            if key == b"beginheader" and header is None:
                header, closing = fields, b"endheader"
            elif key == b"beginchannel" and header is not None:
                channels.append(fields)
                closing = b"endchannel"
            else:
                raise FormatError(f"unexpected DAT header tag {key!r}")
        elif key == closing:
            fields = None
        elif key in _TAGS:
            raise FormatError(f"unexpected DAT header tag {key!r}")
        elif key in (b"starttime", b"clk", b"ibaFiles", b"typ", b"frames", b"name", b"channel_offset", b"digchannel"):
            if key in fields:
                raise FormatError(f"duplicate DAT field {key!r}")
            fields[key] = value
    if fields is not None or header is None or not channels:
        raise FormatError("incomplete DAT header or no channels")
    # A truncated file whose cut falls right after a closing tag would otherwise
    # look like a shorter, valid file. The coverage check in _decode catches that;
    # this only catches a tag the parser gave up on.
    if sum(line.startswith(b"beginchannel:") for line in raw.split(b"\r\n")) != len(channels):
        raise FormatError("DAT channel table is incomplete; the file may be truncated")
    return header, channels


def _read_exact(stream: IO[bytes], size: int) -> bytes:
    data = stream.read(size)
    if len(data) != size:
        raise FormatError("truncated DAT file")
    return data


def _read_samples(f: IO[bytes], pos: int, end: int, frames: int, digital: bool, name: str,
                  spans: list[tuple[int, int]]) -> list[_Sample]:
    values = []
    seen = set()
    entry_size = 2 if digital else 5
    while pos:
        if pos in seen:
            raise FormatError(f"channel {name!r}: cyclic chunk chain")
        seen.add(pos)
        if pos < _DATA_START or pos + _CHUNK.size > end:
            raise FormatError(f"channel {name!r}: chunk offset outside DAT data section")
        f.seek(pos)
        n, next_pos = _CHUNK.unpack(_read_exact(f, _CHUNK.size))
        if not n or pos + _CHUNK.size + n * entry_size > end:
            raise FormatError(f"channel {name!r}: invalid chunk length")
        raw = _read_exact(f, n * entry_size)
        spans.append((pos, pos + _CHUNK.size + len(raw)))
        for p in range(0, len(raw), entry_size):
            count = raw[p]
            if not count or len(values) + count > frames:
                raise FormatError(f"channel {name!r}: invalid run or sample count exceeds frames")
            if digital:
                try:
                    sample = _BITS[raw[p + 1:p + 2]]
                except KeyError as exc:
                    raise UnsupportedFormatError(f"channel {name!r}: unsupported digital sample encoding") from exc
            else:
                sample, = _FLOAT.unpack_from(raw, p + 1)
                if not math.isfinite(sample):
                    raise FormatError(f"channel {name!r}: non-finite analog sample")
            values.extend([sample] * count)
        pos = next_pos
    if len(values) != frames:
        raise FormatError(f"channel {name!r}: sample count does not match frames")
    return values


def _decode(f: IO[bytes]) -> tuple[datetime, float, dict[str, list[_Sample]]]:
    f.seek(0)
    magic = f.read(len(_MAGIC))
    for prefix, wrapper in ((b"\x1f\x8b", "gzip"), (b"PK\x03\x04", "ZIP"), (b"PK\x05\x06", "ZIP")):
        if magic.startswith(prefix):
            raise UnsupportedFormatError(f"{wrapper}-wrapped input is unsupported; extract the DAT first")
    if len(magic) != len(_MAGIC):
        raise FormatError("truncated DAT signature")
    if magic[:4] != b"PDA2":
        raise FormatError("not a PDA2 DAT file (invalid signature)")
    if magic != _MAGIC:
        raise UnsupportedFormatError("unsupported PDA2 signature; only the documented RLE layout is supported")
    end, = _UINT32.unpack(_read_exact(f, _UINT32.size))
    file_size = f.seek(0, 2)
    if not _DATA_START < end < file_size:
        raise FormatError("DAT header offset outside file")
    f.seek(end)
    tail = f.read()
    if not tail.startswith(b"beginheader:"):
        raise FormatError("header offset does not point to a beginheader tag")
    header, channels = _sections(tail)
    version, kind = header.get(b"ibaFiles", b"").strip(), header.get(b"typ", b"").strip()
    if not version or not kind:
        raise FormatError("missing DAT version or sample type")
    if version != b"3.2":
        raise UnsupportedFormatError(f"unsupported ibaFiles version {version!r}; expected 3.2")
    if kind not in (b"real", b"int16"):
        raise UnsupportedFormatError(f"unsupported DAT sample type {kind!r}")
    try:
        stamp = header[b"starttime"].strip()
        if not _START_TIME.fullmatch(stamp):
            raise ValueError("invalid date and time")
        pattern = "%d.%m.%Y %H:%M:%S"
        begin = datetime.strptime(stamp.decode("ascii"), pattern + (".%f" if len(stamp) > 19 else ""))
        seconds = _interval(float(header[b"clk"]))
        frames = int(header[b"frames"])
        if frames < 1:
            raise ValueError("frames must be positive")
    except (ValueError, KeyError) as exc:
        raise FormatError(f"invalid or missing DAT header field: {exc}") from exc
    result = {}
    spans: list[tuple[int, int]] = []  # byte range of every chunk read
    for channel in channels:
        try:
            name = channel[b"name"].decode("utf-8")
            _name(name)
            addr = channel[b"channel_offset"].strip()
        except (ValueError, KeyError) as exc:
            raise FormatError(f"invalid or missing DAT channel field: {exc}") from exc
        if not re.fullmatch(rb"O[0-9A-Fa-f]{1,16}", addr):
            raise UnsupportedFormatError(f"channel {name!r}: unsupported channel offset encoding")
        if name in result:
            raise FormatError(f"duplicate DAT channel name {name!r}")
        digital = b"digchannel" in channel
        if not digital and kind != b"real":
            raise UnsupportedFormatError(f"channel {name!r}: {kind!r} analog samples are unsupported")
        result[name] = _read_samples(f, decadr(int(addr[1:], 16)), end, frames, digital, name, spans)
    # Every byte before the header must belong to some channel's block. A file cut
    # at a channel boundary would otherwise read as a shorter, valid-looking file.
    # Overlapping blocks are tolerated (channels may share data); a gap is not.
    covered = _DATA_START
    for start, stop in sorted(spans):
        if start > covered:
            raise UnsupportedFormatError(
                f"{start - covered} unreferenced byte(s) at offset {covered} of the data section "
                "(truncated file, or a layout this tool does not know)")
        covered = max(covered, stop)
    if covered < end:
        raise UnsupportedFormatError(
            f"{end - covered} unreferenced byte(s) before the header "
            "(truncated file, or a layout this tool does not know)")
    return begin, seconds, result


def dec(f: _Path | IO[bytes]) -> tuple[datetime, float, dict[str, list[_Sample]]]:
    """Read a supported DAT file from a path or a seekable binary stream."""
    if isinstance(f, (str, PathLike)):
        with open(f, "rb") as stream:
            return _decode(stream)
    return _decode(f)
