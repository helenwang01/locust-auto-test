from __future__ import annotations

import re

import pytest


class TestTextMessageFactory:
    _ENGLISH_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ"
    _SIZE_RE = re.compile(r"^\s*(\d+)\s*([kK][bB]?)?\s*$")

    @classmethod
    def _parse_size(cls, size: int | str) -> int:
        if isinstance(size, int):
            if size <= 0:
                raise ValueError("size must be > 0")
            return size

        match = cls._SIZE_RE.match(size)
        if not match:
            raise ValueError(f"unsupported size format: {size!r}")

        value = int(match.group(1))
        if value <= 0:
            raise ValueError("size must be > 0")

        unit = match.group(2)
        return value * 1024 if unit else value

    @classmethod
    def build_english_text_message(cls, size: int | str) -> str:
        target_len = cls._parse_size(size)
        source = cls._ENGLISH_CHARS
        repeated = (source * ((target_len // len(source)) + 1))[:target_len]
        return repeated

    @pytest.mark.parametrize(
        ("size", "expected_len"),
        [
            # (80, 80),
            # ("80", 80),
            ("5KB", 5 * 1024),
        ],
    )
    def test_build_pure_english_text_message_by_size(self, size: int | str, expected_len: int):
        message = self.build_english_text_message(size)
        print(message)
        assert len(message) == expected_len
        assert len(message.encode("utf-8")) == expected_len
        assert message.isascii()
        assert message.isalpha()

    @pytest.mark.parametrize("size", [0, -1, "", "abc", "80MB"])
    def test_build_text_message_rejects_invalid_size(self, size: int | str):
        with pytest.raises(ValueError):
            self.build_english_text_message(size)
