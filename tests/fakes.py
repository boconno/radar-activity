"""Fake serial ports and clock for tests. No real device is ever opened."""

from __future__ import annotations

from collections.abc import Callable, Iterable

PROMPT = b"mmwDemo:/>"


def done_reply(line: str) -> bytes:
    """Default: echo, Done, then the prompt (no newline). See docs/observed_board.md."""
    return line.encode() + b"\r\n" + no_echo_done_reply(line)


def no_echo_done_reply(line: str) -> bytes:
    """Variant without the echo; the sender must not depend on the echo."""
    return b"Done\r\n" + PROMPT


def not_recognized_reply(line: str, echo: bool = True) -> bytes:
    """The observed unknown-command reply: error line, then prompt, NO Done."""
    head = line.encode() + b"\r\n" if echo else b""
    return head + f"'{line}' is not recognized as a CLI command\r\n".encode() + PROMPT


class FakeCliPort:
    """Replies to each written command line using ``responder``.

    ``chunk`` limits ``in_waiting``/``read`` to that many bytes, forcing
    replies to arrive as partial lines.
    """

    def __init__(
        self,
        responder: Callable[[str], bytes] = done_reply,
        terminator: str = "\n",
        chunk: int | None = None,
        initial: bytes = b"",
    ):
        self.responder = responder
        self.terminator = terminator.encode()
        self.chunk = chunk
        self.written: list[str] = []
        self.closed = False
        self._pending = bytearray()
        self._out = bytearray(initial)

    def write(self, data: bytes) -> int:
        self._pending += data
        while (i := self._pending.find(self.terminator)) >= 0:
            line = self._pending[:i].decode()
            del self._pending[: i + len(self.terminator)]
            self.written.append(line)
            self._out += self.responder(line)
        return len(data)

    @property
    def in_waiting(self) -> int:
        n = len(self._out)
        return min(n, self.chunk) if self.chunk else n

    def read(self, size: int = 1) -> bytes:
        if self.chunk:
            size = min(size, self.chunk)
        data = bytes(self._out[:size])
        del self._out[:size]
        return data

    def reset_input_buffer(self) -> None:
        self._out.clear()

    def close(self) -> None:
        self.closed = True


class FakeDataPort:
    """Returns pre-recorded chunks, then empty reads forever."""

    def __init__(self, chunks: Iterable[bytes]):
        self._chunks = list(chunks)
        self.closed = False

    def read(self, size: int = 1) -> bytes:
        return self._chunks.pop(0) if self._chunks else b""

    def close(self) -> None:
        self.closed = True


class FakeClock:
    """Advances by ``step`` seconds every time it is read."""

    def __init__(self, step: float = 0.01):
        self.now = 0.0
        self.step = step

    def __call__(self) -> float:
        self.now += self.step
        return self.now


def chunked(data: bytes, sizes: Iterable[int]) -> list[bytes]:
    """Split ``data`` into chunks of the given sizes (cycled), for partial-read tests."""
    sizes = list(sizes)
    out, pos, i = [], 0, 0
    while pos < len(data):
        n = sizes[i % len(sizes)]
        out.append(data[pos : pos + n])
        pos += n
        i += 1
    return out
