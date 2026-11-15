import pytest
import serial
from fakes import (
    PROMPT,
    FakeCliPort,
    FakeClock,
    done_reply,
    no_echo_done_reply,
    not_recognized_reply,
)

from radar_activity.cli_config import (
    CommandFailed,
    CommandTimeout,
    LineReader,
    parse_cfg,
    send_config,
)

# Dummy commands only: these are not a real radar configuration.
COMMANDS = ["dummyA 1 2", "dummyB", "dummyC 3"]


def test_parse_cfg_skips_comments_and_blanks():
    text = "% header comment\n\n  dummyA 1 2  \r\n%another\n\t\ndummyB\n"
    assert parse_cfg(text) == ["dummyA 1 2", "dummyB"]


def test_send_config_success():
    port = FakeCliPort()
    replies = []
    send_config(
        port, COMMANDS, clock=FakeClock(), on_reply=lambda c, lines: replies.append((c, lines))
    )
    assert port.written == COMMANDS
    assert replies == [(c, ["Done"]) for c in COMMANDS]


def test_output_lines_before_done():
    port = FakeCliPort(lambda line: b"some output\r\nmore output\r\nDone\r\n" + PROMPT)
    replies = []
    send_config(
        port, ["dummyA"], clock=FakeClock(), on_reply=lambda c, lines: replies.append(lines)
    )
    assert replies == [["some output", "more output", "Done"]]


def test_reply_without_echo_is_tolerated():
    port = FakeCliPort(no_echo_done_reply)
    replies = []
    send_config(port, COMMANDS, clock=FakeClock(), on_reply=lambda c, lines: replies.append(lines))
    assert replies == [["Done"]] * len(COMMANDS)


def test_custom_terminator():
    port = FakeCliPort(terminator="\r\n")
    send_config(port, COMMANDS, terminator="\r\n", clock=FakeClock())
    assert port.written == COMMANDS


def test_partial_lines_byte_by_byte():
    port = FakeCliPort(chunk=1)
    send_config(port, COMMANDS, clock=FakeClock(step=1e-6))
    assert port.written == COMMANDS


def test_done_split_across_reads():
    # "Do" arrives in one read and "ne\r\n" in the next.
    reader = LineReader(FakeCliPort(chunk=2, initial=b"Done\r\n"))
    assert reader.read_line(deadline=1.0, clock=FakeClock()) == "Done"


def test_stops_on_first_error():
    def responder(line):
        if line == "dummyB":
            return b"Error -1\r\n" + PROMPT
        return done_reply(line)

    port = FakeCliPort(responder)
    with pytest.raises(CommandFailed) as exc:
        send_config(port, COMMANDS, clock=FakeClock())
    assert exc.value.command == "dummyB"
    assert exc.value.lines == ["Error -1"]
    assert port.written == ["dummyA 1 2", "dummyB"]  # dummyC never sent


@pytest.mark.parametrize("echo", [True, False])
def test_observed_not_recognized_reply(echo):
    # Exact reply seen on the board: error line, then the prompt, and no Done.
    port = FakeCliPort(lambda line: not_recognized_reply(line, echo=echo))
    with pytest.raises(CommandFailed) as exc:
        send_config(port, ["notacommand", "dummyB"], clock=FakeClock())
    assert exc.value.command == "notacommand"
    assert exc.value.lines == ["'notacommand' is not recognized as a CLI command"]
    assert port.written == ["notacommand"]


def test_echo_after_prompt_is_skipped():
    # The board's echo shows up right after the previous prompt: "mmwDemo:/>dummyB".
    port = FakeCliPort(initial=b"")
    replies = []
    send_config(port, COMMANDS, clock=FakeClock(), on_reply=lambda c, lines: replies.append(lines))
    assert replies == [["Done"]] * len(COMMANDS)


def test_known_commands_and_unknown():
    from radar_activity.cli_config import KNOWN_COMMANDS, unknown_commands

    assert len(KNOWN_COMMANDS) == 37  # as listed by the firmware's help output
    assert {"sensorStart", "advFrameCfg", "contModeCfg", "bpmCfgAdvanced"} <= KNOWN_COMMANDS
    cmds = ["sensorStop", "profileCfg 0 1", "notacommand 3", "SensorStop", "advancedFrameCfg"]
    assert unknown_commands(cmds) == ["notacommand 3", "SensorStop", "advancedFrameCfg"]


@pytest.mark.parametrize(
    "reply", [b"Error -1", b"Invalid usage of the CLI command", b"Exception: something"]
)
def test_other_error_lines(reply):
    port = FakeCliPort(lambda line: reply + b"\r\n" + PROMPT)
    with pytest.raises(CommandFailed):
        send_config(port, COMMANDS, clock=FakeClock())
    assert len(port.written) == 1


def test_informational_lines_before_done_are_ok():
    port = FakeCliPort(lambda line: b"Ignored: Sensor is already stopped\r\nDone\r\n" + PROMPT)
    replies = []
    send_config(
        port, ["dummyA"], clock=FakeClock(), on_reply=lambda c, lines: replies.append(lines)
    )
    assert replies == [["Ignored: Sensor is already stopped", "Done"]]


def test_no_reply_times_out():
    port = FakeCliPort(lambda line: b"")
    with pytest.raises(CommandTimeout) as exc:
        send_config(port, COMMANDS, timeout=2.0, clock=FakeClock(step=0.1))
    assert exc.value.command == "dummyA 1 2"
    assert exc.value.lines == []
    assert port.written == ["dummyA 1 2"]


def test_echo_without_done_times_out():
    port = FakeCliPort(lambda line: line.encode() + b"\r\n" + PROMPT)
    with pytest.raises(CommandTimeout):
        send_config(port, COMMANDS, clock=FakeClock(step=0.1))


def test_partial_line_without_newline_times_out():
    port = FakeCliPort(lambda line: b"Do")  # never completes the line
    with pytest.raises(CommandTimeout):
        send_config(port, COMMANDS, clock=FakeClock(step=0.1))


def test_stale_done_in_buffer_is_discarded():
    port = FakeCliPort(lambda line: b"", initial=b"Done\r\n")
    with pytest.raises(CommandTimeout):
        send_config(port, ["dummyA"], clock=FakeClock(step=0.1))


def test_pyserial_loopback_times_out():
    # loop:// echoes our command back and never says Done.
    port = serial.serial_for_url("loop://", baudrate=115200, timeout=0.01)
    try:
        with pytest.raises(CommandTimeout):
            send_config(port, ["dummyA"], timeout=0.2)
    finally:
        port.close()
