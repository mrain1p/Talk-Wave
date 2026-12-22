"""A live Ogg Opus stream, one page at a time, for the station's live mic.

SUB/WAVE's mic socket (S20, `WS /dj/mic`) takes Ogg Opus and relays each page into the mixer
as it arrives; 300 ms without one closes the mic. So the stream has to be produced a frame at
a time, in real time, with nothing buffered between the encoder and the socket.

The Opus packets come from libopus through PyAV, which the image already carries for LiveKit
(pinned in constraints.txt). The Ogg pages are written here rather than by libavformat's
muxer: its page boundaries and its I/O buffer are its own business, and a muxer that sits on
a quarter-second of pages is a mic the station closes for having gone quiet. Ogg framing is
small and fixed (RFC 3533, and RFC 7845 for Opus in Ogg): one packet a page, the granule
position counting 48 kHz samples.

Everything is 48 kHz mono 16-bit. Clips arrive as WAVs at whatever rate the tee captured
them; `pcm48k_from_wav` brings them to that.
"""

from __future__ import annotations

import struct
import wave
from pathlib import Path

RATE = 48_000
FRAME_SAMPLES = 960                 # 20 ms
FRAME_BYTES = FRAME_SAMPLES * 2     # 16-bit mono
FRAME_SECS = FRAME_SAMPLES / RATE
SILENCE = bytes(FRAME_BYTES)
# libopus's lookahead at 48 kHz; a decoder drops this many samples from the start.
_PRE_SKIP = 312


def _crc_table() -> list[int]:
    table = []
    for i in range(256):
        r = i << 24
        for _ in range(8):
            r = ((r << 1) ^ 0x04C11DB7) & 0xFFFFFFFF if r & 0x80000000 else (r << 1) & 0xFFFFFFFF
        table.append(r)
    return table


_CRC = _crc_table()


def _crc(data: bytes) -> int:
    """Ogg's CRC-32: polynomial 0x04c11db7, no reflection, zero start, no final xor."""
    crc = 0
    for b in data:
        crc = ((crc << 8) & 0xFFFFFFFF) ^ _CRC[((crc >> 24) & 0xFF) ^ b]
    return crc


def page(packet: bytes, *, serial: int, seq: int, granule: int, flags: int = 0) -> bytes:
    """One Ogg page carrying one whole packet."""
    lacing = [255] * (len(packet) // 255) + [len(packet) % 255]
    head = struct.pack("<4sBBqIII", b"OggS", 0, flags, granule, serial, seq, 0)
    head += bytes([len(lacing)]) + bytes(lacing)
    body = head + packet
    return body[:22] + struct.pack("<I", _crc(body)) + body[26:]


def available() -> bool:
    """Whether this build can encode for the mic at all."""
    try:
        import av

        return "libopus" in av.codecs_available
    except Exception:                                              # noqa: BLE001
        return False


class OpusOggStream:
    """Encode 20 ms PCM frames to Ogg pages. `headers()` first, then `feed()` per frame."""

    def __init__(self, serial: int = 0x54574D43, bitrate: int = 48_000) -> None:
        import av

        self._av = av
        self.serial = serial
        self._seq = 0
        self._granule = 0
        self._pts = 0
        ctx = av.CodecContext.create("libopus", "w")
        ctx.sample_rate = RATE
        ctx.layout = "mono"
        ctx.format = "s16"
        ctx.bit_rate = bitrate
        ctx.open()
        self._ctx = ctx

    def _page(self, packet: bytes, granule: int, flags: int = 0) -> bytes:
        out = page(packet, serial=self.serial, seq=self._seq, granule=granule, flags=flags)
        self._seq += 1
        return out

    def headers(self) -> bytes:
        """The two header pages every Ogg Opus stream opens with."""
        head = struct.pack("<8sBBHIhB", b"OpusHead", 1, 1, _PRE_SKIP, RATE, 0, 0)
        vendor = b"talkwave"
        tags = b"OpusTags" + struct.pack("<I", len(vendor)) + vendor + struct.pack("<I", 0)
        return self._page(head, 0, flags=0x02) + self._page(tags, 0)

    def feed(self, pcm: bytes) -> bytes:
        """One 20 ms frame in (exactly FRAME_BYTES), zero or more pages out. The encoder holds
        its first frame back as lookahead, so the first call can answer nothing."""
        frame = self._av.AudioFrame(format="s16", layout="mono", samples=FRAME_SAMPLES)
        frame.planes[0].update(pcm)
        frame.sample_rate = RATE
        frame.pts = self._pts
        self._pts += FRAME_SAMPLES
        out = b""
        for packet in self._ctx.encode(frame):
            self._granule += FRAME_SAMPLES
            out += self._page(bytes(packet), self._granule)
        return out


def pcm48k_from_wav(path: Path) -> bytes:
    """A clip as 48 kHz mono 16-bit PCM, padded with silence to a whole number of frames."""
    import av

    with wave.open(str(path), "rb") as w:
        rate, channels, width = w.getframerate(), w.getnchannels(), w.getsampwidth()
        raw = w.readframes(w.getnframes())
    if width != 2 or channels not in (1, 2) or not raw:
        return b""
    if rate == RATE and channels == 1:
        pcm = raw
    else:
        layout = "mono" if channels == 1 else "stereo"
        frame = av.AudioFrame(format="s16", layout=layout, samples=len(raw) // (2 * channels))
        frame.planes[0].update(raw)
        frame.sample_rate = rate
        resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
        pcm = b"".join(bytes(f.planes[0])[: f.samples * 2]
                       for f in resampler.resample(frame) + resampler.resample(None))
    pad = (-len(pcm)) % FRAME_BYTES
    return pcm + bytes(pad)


def pcm48k_from_bytes(data: bytes) -> bytes:
    """Any audio file's bytes (the station's bed is an mp3 or a wav) as 48 kHz mono PCM."""
    import io

    import av

    resampler = av.AudioResampler(format="s16", layout="mono", rate=RATE)
    out = b""
    with av.open(io.BytesIO(data)) as container:
        for frame in container.decode(audio=0):
            for got in resampler.resample(frame):
                out += bytes(got.planes[0])[: got.samples * 2]
    for got in resampler.resample(None):
        out += bytes(got.planes[0])[: got.samples * 2]
    return out


def scaled(pcm: bytes, gain: float) -> bytes:
    """`pcm` at `gain` (linear), done once so the per-frame mix is only an add."""
    from array import array

    samples = array("h")
    samples.frombytes(pcm[: len(pcm) // 2 * 2])
    return array("h", (int(x * gain) for x in samples)).tobytes()


def mixed(voice: bytes, under: bytes) -> bytes:
    """One frame of `voice` with `under` beneath it, clipped to 16 bits."""
    from array import array

    a, b = array("h"), array("h")
    a.frombytes(voice)
    b.frombytes(under)
    return array("h", (max(-32768, min(32767, x + y)) for x, y in zip(a, b))).tobytes()
