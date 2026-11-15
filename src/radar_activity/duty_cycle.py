"""ESTIMATE of the radar's transmit duty cycle from a .cfg command list.

This is a pre-flight sanity check, not a regulatory or thermal calculation.

    duty cycle ~= active chirp time per frame / frame period

    active chirp time per frame
        = numLoops * sum over chirps chirpStartIdx..chirpEndIdx of
          (profile idleTime + chirp idleTimeVar + profile rampEndTime)

Idle time is counted as active, which overstates the TX-on time (so the
check errs on the side of refusing). A ramp-only figure is reported too. TX
antenna count and power are ignored. Anything the estimator cannot model
(advFrameCfg/advancedFrameCfg, subFrameCfg, contModeCfg, missing or malformed
commands) raises DutyCycleError, and the caller refuses unless forced.
contModeCfg is continuous-wave mode, which this frame-based formula can't
bound.

Argument positions follow the TI mmWave SDK 3.x CLI:
    profileCfg  id startFreq idleTime adcStartTime rampEndTime ... (14 args)
    chirpCfg    startIdx endIdx profileId startFreqVar slopeVar idleTimeVar
                adcStartTimeVar txEnable                            (8 args)
    frameCfg    chirpStartIdx chirpEndIdx numLoops numFrames
                framePeriodicity(ms) triggerSelect triggerDelay     (7 args)
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

MAX_DUTY_CYCLE = 0.5

PROFILE_ARGS = 14
CHIRP_ARGS = 8
FRAME_ARGS = 7
# advFrameCfg is this firmware's spelling (from its help output); the longer
# name is kept in case other SDK versions use it.
UNSUPPORTED = ("advFrameCfg", "advancedFrameCfg", "subFrameCfg", "contModeCfg")


class DutyCycleError(ValueError):
    """The config can't be estimated."""


@dataclass(frozen=True, slots=True)
class DutyCycleEstimate:
    chirps_per_frame: int
    active_us: float  # idle + ramp, summed over the frame
    ramp_us: float  # ramp only, summed over the frame
    frame_period_us: float

    @property
    def duty_cycle(self) -> float:
        return self.active_us / self.frame_period_us

    @property
    def ramp_duty_cycle(self) -> float:
        return self.ramp_us / self.frame_period_us

    def describe(self) -> str:
        return (
            f"ESTIMATED duty cycle {self.duty_cycle:.1%} "
            f"({self.chirps_per_frame} chirps, {self.active_us:.1f} us active "
            f"per {self.frame_period_us / 1000:g} ms frame; "
            f"ramp-only {self.ramp_duty_cycle:.1%})"
        )


def _floats(name: str, args: list[str], expected: int) -> list[float]:
    if len(args) != expected:
        raise DutyCycleError(f"{name} expects {expected} arguments, got {len(args)}")
    try:
        return [float(a) for a in args]
    except ValueError as e:
        raise DutyCycleError(f"{name}: non-numeric argument ({e})") from None


def estimate_duty_cycle(commands: Iterable[str]) -> DutyCycleEstimate | None:
    """Estimate the duty cycle, or return None if no chirp/frame commands are present."""
    profiles: dict[int, tuple[float, float]] = {}  # id -> (idleTime, rampEndTime)
    chirps: list[tuple[int, int, int, float]] = []  # (start, end, profile, idleVar)
    frame: list[float] | None = None

    for command in commands:
        name, *args = command.split()
        if name in UNSUPPORTED:
            raise DutyCycleError(f"{name} is not supported by the estimator")
        if name == "profileCfg":
            v = _floats(name, args, PROFILE_ARGS)
            profiles[int(v[0])] = (v[2], v[4])
        elif name == "chirpCfg":
            v = _floats(name, args, CHIRP_ARGS)
            chirps.append((int(v[0]), int(v[1]), int(v[2]), v[5]))
        elif name == "frameCfg":
            frame = _floats(name, args, FRAME_ARGS)  # last one wins, as in the CLI

    if frame is None and not profiles and not chirps:
        return None
    if frame is None:
        raise DutyCycleError("profileCfg/chirpCfg present but no frameCfg")

    start, end, loops = int(frame[0]), int(frame[1]), int(frame[2])
    period_us = frame[4] * 1000.0
    if end < start:
        raise DutyCycleError(f"frameCfg chirpEndIdx {end} < chirpStartIdx {start}")
    if loops < 1:
        raise DutyCycleError(f"frameCfg numLoops must be >= 1, got {loops}")
    if period_us <= 0:
        raise DutyCycleError("frameCfg framePeriodicity must be > 0")

    active = ramp = 0.0
    for idx in range(start, end + 1):
        # A later chirpCfg overrides an earlier one for the same index.
        match = [c for c in chirps if c[0] <= idx <= c[1]]
        if not match:
            raise DutyCycleError(f"no chirpCfg covers chirp index {idx}")
        _, _, profile_id, idle_var = match[-1]
        if profile_id not in profiles:
            raise DutyCycleError(f"chirp {idx} uses undefined profile {profile_id}")
        idle, ramp_end = profiles[profile_id]
        active += idle + idle_var + ramp_end
        ramp += ramp_end

    n = end - start + 1
    return DutyCycleEstimate(
        chirps_per_frame=n * loops,
        active_us=active * loops,
        ramp_us=ramp * loops,
        frame_period_us=period_us,
    )


def check_duty_cycle(
    commands: Iterable[str], *, force: bool = False, limit: float = MAX_DUTY_CYCLE
) -> tuple[bool, str]:
    """Return (allowed, message). Refuses above ``limit`` or when it can't estimate."""
    try:
        est = estimate_duty_cycle(commands)
    except DutyCycleError as e:
        msg = f"cannot estimate duty cycle: {e}"
        return (True, msg + " (--force given, continuing)") if force else (False, msg)
    if est is None:
        return True, "no profileCfg/chirpCfg/frameCfg found; nothing to estimate"
    msg = est.describe()
    if est.duty_cycle > limit:
        if force:
            return True, f"{msg} exceeds {limit:.0%} (--force given, continuing)"
        return False, f"{msg} exceeds {limit:.0%}; refusing (use --force to override)"
    return True, msg
