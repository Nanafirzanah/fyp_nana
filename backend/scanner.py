"""
ClamAV client. The backend never starts a scan process per file: it sends the
bytes to the clamd daemon over TCP with the INSTREAM command and reads one reply.

    zINSTREAM\\0, then chunks as <4-byte big-endian length><bytes>, then length 0.
    reply: "stream: OK" | "stream: <Signature> FOUND" | "... ERROR"

Results:
    clean              nothing found
    infected           a virus or malware signature matched (the signature is returned)
    not_fully_scanned  the file carries its own password (encrypted ZIP, RAR, 7z, PDF,
                       Office), so ClamAV could not look inside. clamd reports this as
                       "Heuristics.Encrypted.*" when AlertEncrypted is enabled.

If clamd cannot be reached or answers with an error, ScannerUnavailable is raised and
the caller refuses the request (the system fails closed).
"""

import socket
import struct
from typing import Iterable, NamedTuple

import config

SEND_CHUNK_BYTES = 64 * 1024


class ScannerUnavailable(Exception):
    """clamd could not be reached or did not give a usable answer."""


class ScanResult(NamedTuple):
    status: str  # "clean" | "infected" | "not_fully_scanned"
    signature: str | None = None


def _parse_reply(reply: bytes) -> ScanResult:
    text = reply.decode("utf-8", errors="replace").strip("\x00 \r\n")
    if text.endswith("OK"):
        return ScanResult("clean")
    if text.endswith("FOUND"):
        signature = text.split(":", 1)[-1].strip()[: -len("FOUND")].strip()
        if signature.startswith("Heuristics.Encrypted"):
            return ScanResult("not_fully_scanned", signature)
        return ScanResult("infected", signature)
    raise ScannerUnavailable(f"Unexpected reply from clamd: {text or '(empty)'}")


def scan_chunks(chunks: Iterable[bytes]) -> ScanResult:
    """Stream the chunks to clamd and return the verdict."""
    timeout = config.CLAMD_TIMEOUT_SECONDS
    try:
        with socket.create_connection((config.CLAMD_HOST, config.CLAMD_PORT), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b"zINSTREAM\0")
            for chunk in chunks:
                for start in range(0, len(chunk), SEND_CHUNK_BYTES):
                    piece = chunk[start : start + SEND_CHUNK_BYTES]
                    sock.sendall(struct.pack(">I", len(piece)) + piece)
            sock.sendall(struct.pack(">I", 0))
            reply = b""
            while not reply.endswith(b"\0"):
                part = sock.recv(4096)
                if not part:
                    break
                reply += part
    except OSError as exc:
        raise ScannerUnavailable(f"Cannot reach clamd: {exc}") from exc
    return _parse_reply(reply)


def scan_bytes(data: bytes) -> ScanResult:
    return scan_chunks([data])
