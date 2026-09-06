"""Extract payload offset/size/headers from a remote OTA update.zip using HTTP
Range requests — the package is never downloaded in full."""

import io
import struct
import urllib.request
import zipfile

TAIL_LEN = 256 * 1024


class _SparseTail(io.RawIOBase):
    """Seekable file-like of the full package size where only the tail bytes are
    real; everything before reads as zeros. Lets zipfile parse the central
    directory without holding a multi-GB buffer in memory."""

    def __init__(self, size: int, tail: bytes):
        self.size = size
        self.tail = tail
        self.tail_start = size - len(tail)
        self.pos = 0

    def seekable(self):
        return True

    def readable(self):
        return True

    def seek(self, pos, whence=0):
        if whence == 0:
            self.pos = pos
        elif whence == 1:
            self.pos += pos
        elif whence == 2:
            self.pos = self.size + pos
        return self.pos

    def tell(self):
        return self.pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self.size - self.pos
        n = max(0, min(n, self.size - self.pos))
        if n == 0:
            return b""
        start, end = self.pos, self.pos + n
        out = bytearray()
        if start < self.tail_start:
            out += b"\x00" * (min(end, self.tail_start) - start)
        if end > self.tail_start:
            t0 = max(start, self.tail_start) - self.tail_start
            out += self.tail[t0:end - self.tail_start]
        self.pos = end
        return bytes(out)

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)


def _fetch_range(url: str, start: int, length: int, timeout: int = 60) -> bytes:
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{start + length - 1}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def inspect_ota_package(url: str) -> dict:
    head = urllib.request.Request(url, method="HEAD")
    with urllib.request.urlopen(head, timeout=20) as r:
        size = int(r.headers["Content-Length"])

    tail_len = min(size, TAIL_LEN)
    tail = _fetch_range(url, size - tail_len, tail_len)

    with zipfile.ZipFile(io.BufferedReader(_SparseTail(size, tail))) as z:
        info = z.getinfo("payload.bin")
        header_offset = info.header_offset
        payload_size = info.file_size
        headers = z.read("payload_properties.txt").decode()

    # The local file header's name/extra lengths can differ from the central
    # directory's, so read the real LFH to compute where the payload data starts.
    lfh = _fetch_range(url, header_offset, 30, timeout=30)
    fn_len, extra_len = struct.unpack("<HH", lfh[26:30])
    payload_offset = header_offset + 30 + fn_len + extra_len

    return {
        "payload_offset": payload_offset,
        "payload_size": payload_size,
        "payload_headers": [line.strip() for line in headers.splitlines() if line.strip()],
    }
