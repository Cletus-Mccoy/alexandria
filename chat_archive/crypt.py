"""Optional age encryption of the landing zone.

CHAT_ARCHIVE_LANDING_RECIPIENTS holds one or more age public keys (age1...). Importers only need those; the
private key is needed to read an original back, or once for encrypt-landing. Files are standard age around
gzip: age -d -i key.txt FILE.gz.age | gunzip
"""
from __future__ import annotations

import hashlib
import os
import re
import zlib
from pathlib import Path

CHUNK = 1 << 20
GZIP = 31  # zlib wbits for a gzip stream


def recipients() -> list:
    """Empty when encryption is off. A malformed key raises: originals never fall back to plaintext."""
    keys = [k for k in re.split(r"[\s,]+", os.environ.get("CHAT_ARCHIVE_LANDING_RECIPIENTS", "")) if k]
    if not keys:
        return []
    from pyrage import RecipientError, x25519
    try:
        return [x25519.Recipient.from_str(k) for k in keys]
    except RecipientError:
        raise ValueError("CHAT_ARCHIVE_LANDING_RECIPIENTS holds something that is not an age public key") from None


def load_identities(path: Path) -> list:
    """Private keys from an age-keygen file."""
    from pyrage import IdentityError, x25519
    keys = [line.strip() for line in path.read_text().splitlines() if line.startswith("AGE-SECRET-KEY-")]
    try:
        identities = [x25519.Identity.from_str(k) for k in keys]
    except IdentityError:
        identities = []
    if not identities:
        raise ValueError(f"no usable age private key in {path}")
    return identities


class _Source:
    """File-like reader for pyrage. Keeps the original read error, which pyrage may wrap in its own type."""

    def __init__(self, fin, compress: bool):
        self.fin = fin
        self.z = zlib.compressobj(6, zlib.DEFLATED, GZIP) if compress else None
        self.buf = bytearray()
        self.done = False
        self.error: OSError | None = None

    def read(self, n: int = -1) -> bytes:
        try:
            while not self.done and (n < 0 or len(self.buf) < n):
                chunk = self.fin.read(CHUNK)
                self.done = not chunk
                if self.z:
                    self.buf += self.z.compress(chunk) if chunk else self.z.flush()
                else:
                    self.buf += chunk
        except OSError as e:
            self.error = e
            raise
        n = len(self.buf) if n < 0 else n
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out


def encrypt(src: Path, dst: Path, keys: list, *, compress: bool) -> None:
    import pyrage
    with open(src, "rb") as fin, open(dst, "wb") as fout:
        source = _Source(fin, compress)
        try:
            pyrage.encrypt_io(source, fout, keys)
        except Exception:
            if source.error:
                raise source.error
            raise
        fout.flush()
        os.fsync(fout.fileno())


class _GunzipHash:
    """Write-only file: gunzips what it gets and hashes the result."""

    def __init__(self):
        self.z = zlib.decompressobj(GZIP)
        self.sha = hashlib.sha256()

    def write(self, data) -> int:
        chunk = self.z.decompress(data, CHUNK)
        while chunk:
            self.sha.update(chunk)
            chunk = self.z.decompress(self.z.unconsumed_tail, CHUNK)
        return len(data)

    def flush(self) -> None:
        pass

    def hexdigest(self) -> str:
        if not self.z.eof:
            raise ValueError("truncated gzip stream")
        return self.sha.hexdigest()


def original_sha256(path: Path, identities: list | None = None) -> str:
    """SHA-256 of the original inside a landed .gz (no identities) or .gz.age file."""
    out = _GunzipHash()
    with open(path, "rb") as f:
        if identities:
            import pyrage
            pyrage.decrypt_io(f, out, identities)
        else:
            for chunk in iter(lambda: f.read(CHUNK), b""):
                out.write(chunk)
    return out.hexdigest()
