from __future__ import annotations

import binascii
import struct

MAX_ORIGINAL_LENGTH = 512 * 1024 * 1024
CRC32_LENGTH = 4
DICT_SIZE = 64 * 1024


class Lz4FrameError(ValueError):
    """Raised when an LZ4 transport frame is invalid."""


def _load_lz4_block():
    try:
        import lz4.block
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise Lz4FrameError("LZ4 support requires dependency: pip install lz4") from exc
    return lz4.block


def crc32(data: bytes) -> int:
    return binascii.crc32(data) & 0xFFFFFFFF


def encode_leb128(length: int) -> bytes:
    if length < 0:
        raise Lz4FrameError("original length must be non-negative")
    result = bytearray()
    value = int(length)
    while value >= 0x80:
        result.append((value & 0x7F) | 0x80)
        value >>= 7
    result.append(value & 0x7F)
    return bytes(result)


def decode_leb128(data: bytes | bytearray, offset: int = 0) -> tuple[int, int]:
    result = 0
    shift = 0
    index = offset
    while index < len(data):
        byte = int(data[index])
        index += 1
        result |= (byte & 0x7F) << shift
        if (byte & 0x80) == 0:
            return result, index
        shift += 7
        if shift >= 32:
            raise Lz4FrameError("invalid LEB128 original length")
    raise Lz4FrameError("truncated LEB128 original length")


def _validate_original_length(length: int) -> None:
    if length <= 0 or length > MAX_ORIGINAL_LENGTH:
        raise Lz4FrameError(f"invalid original length: {length}")


def _update_dictionary(dictionary: bytes, payload: bytes) -> bytes:
    combined = dictionary + payload
    if len(combined) <= DICT_SIZE:
        return combined
    return combined[-DICT_SIZE:]


class Lz4TransportCodec:
    """Stateful LZ4 transport codec using the previous 64KB as dictionary."""

    def __init__(self):
        self._dictionary = b""

    @property
    def dictionary_size(self) -> int:
        return len(self._dictionary)

    def reset(self) -> None:
        self._dictionary = b""

    def compress(self, payload: bytes) -> bytes:
        original_length = len(payload)
        _validate_original_length(original_length)
        lz4_block = _load_lz4_block()
        compressed = lz4_block.compress(payload, store_size=False, dict=self._dictionary)
        checksum = struct.pack(">I", crc32(payload))
        self._dictionary = _update_dictionary(self._dictionary, payload)
        return encode_leb128(original_length) + checksum + compressed

    def decompress(self, frame_body: bytes) -> bytes:
        original_length, offset = decode_leb128(frame_body)
        _validate_original_length(original_length)
        if len(frame_body) < offset + CRC32_LENGTH:
            raise Lz4FrameError("truncated LZ4 frame checksum")

        expected_crc = struct.unpack(">I", frame_body[offset : offset + CRC32_LENGTH])[0]
        compressed = frame_body[offset + CRC32_LENGTH :]
        if not compressed:
            raise Lz4FrameError("truncated LZ4 compressed payload")

        lz4_block = _load_lz4_block()
        try:
            payload = lz4_block.decompress(compressed, uncompressed_size=original_length, dict=self._dictionary)
        except Exception as exc:  # noqa: BLE001
            raise Lz4FrameError(f"LZ4 decompress failed: {exc}") from exc

        if len(payload) != original_length:
            raise Lz4FrameError(f"LZ4 decompressed size mismatch: {len(payload)} != {original_length}")
        actual_crc = crc32(payload)
        if actual_crc != expected_crc:
            raise Lz4FrameError(f"CRC32 mismatch: peer={expected_crc} calculated={actual_crc}")

        self._dictionary = _update_dictionary(self._dictionary, payload)
        return payload
