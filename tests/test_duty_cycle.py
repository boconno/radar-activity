"""Duty-cycle estimator tests.

Commands are built from dummy, round numbers chosen to make the arithmetic
obvious. Only the fields the estimator reads are meaningful. These are not
radar configurations.
"""

import pytest

from radar_activity.duty_cycle import DutyCycleError, check_duty_cycle, estimate_duty_cycle


def profile(pid, idle_us, ramp_us):
    # positions: id startFreq idleTime adcStart rampEnd + 9 unused fields
    return f"profileCfg {pid} 0 {idle_us} 0 {ramp_us} " + " ".join(["0"] * 9)


def chirp(start, end, pid, idle_var=0):
    return f"chirpCfg {start} {end} {pid} 0 0 {idle_var} 0 1"


def frame(start, end, loops, period_ms):
    return f"frameCfg {start} {end} {loops} 0 {period_ms} 1 0"


def test_single_profile():
    # 2 chirps x 16 loops x (10 + 40) us = 1600 us per 100 ms -> 1.6 %
    est = estimate_duty_cycle([profile(0, 10, 40), chirp(0, 1, 0), frame(0, 1, 16, 100)])
    assert est.chirps_per_frame == 32
    assert est.active_us == pytest.approx(1600)
    assert est.ramp_us == pytest.approx(1280)
    assert est.duty_cycle == pytest.approx(0.016)
    assert est.ramp_duty_cycle == pytest.approx(0.0128)
    assert "ESTIMATED" in est.describe()


def test_multiple_profiles_and_idle_var():
    cmds = [
        profile(0, 10, 40),
        profile(1, 20, 80),
        chirp(0, 0, 0),
        chirp(1, 1, 1, idle_var=5),
        frame(0, 1, 10, 10),
    ]
    # loops 10 x ((10+40) + (20+5+80)) = 1550 us per 10 ms
    assert estimate_duty_cycle(cmds).duty_cycle == pytest.approx(0.155)


def test_later_chirpcfg_overrides_earlier():
    cmds = [
        profile(0, 10, 40),
        profile(1, 0, 10),
        chirp(0, 3, 0),
        chirp(2, 3, 1),
        frame(0, 3, 1, 1),
    ]
    # chirps 0,1 -> 50 us each; chirps 2,3 -> 10 us each; 120 us per 1 ms
    assert estimate_duty_cycle(cmds).active_us == pytest.approx(120)


def test_last_framecfg_wins():
    cmds = [profile(0, 10, 40), chirp(0, 0, 0), frame(0, 0, 1, 1), frame(0, 0, 1, 10)]
    assert estimate_duty_cycle(cmds).frame_period_us == pytest.approx(10_000)


def test_no_radar_commands_returns_none():
    assert estimate_duty_cycle(["sensorStop", "flushCfg"]) is None


@pytest.mark.parametrize(
    ("cmds", "match"),
    [
        ([profile(0, 10, 40), chirp(0, 0, 0)], "no frameCfg"),
        ([profile(0, 10, 40), frame(0, 0, 1, 10)], "no chirpCfg covers"),
        ([profile(0, 10, 40), chirp(0, 0, 5), frame(0, 0, 1, 10)], "undefined profile 5"),
        ([profile(0, 10, 40), chirp(0, 0, 0), frame(0, 0, 1, 0)], "framePeriodicity"),
        ([profile(0, 10, 40), chirp(0, 0, 0), frame(1, 0, 1, 10)], "chirpEndIdx"),
        ([profile(0, 10, 40), chirp(0, 0, 0), frame(0, 0, 0, 10)], "numLoops"),
        (["profileCfg 0 1 2", chirp(0, 0, 0), frame(0, 0, 1, 10)], "expects 14"),
        ([profile(0, "x", 40), chirp(0, 0, 0), frame(0, 0, 1, 10)], "non-numeric"),
        (["advFrameCfg 1 0 0 1 0"], "advFrameCfg is not supported"),
        (["advancedFrameCfg 1 0 0 1 0"], "not supported"),
        (["subFrameCfg 0 0 0 1 1 100 0 1 1 0"], "not supported"),
        (["contModeCfg 60 0 0 0 0 0 0 30 0 0 0"], "contModeCfg is not supported"),
    ],
)
def test_cannot_estimate(cmds, match):
    with pytest.raises(DutyCycleError, match=match):
        estimate_duty_cycle(cmds)


HIGH = [profile(0, 10, 40), chirp(0, 1, 0), frame(0, 1, 16, 1)]  # 1600 us / 1 ms = 160 %
EXACT_HALF = [profile(0, 10, 40), chirp(0, 1, 0), frame(0, 1, 16, 3.2)]  # 1600 / 3200 us


def test_check_refuses_above_limit():
    allowed, msg = check_duty_cycle(HIGH)
    assert not allowed
    assert "160.0%" in msg and "--force" in msg


def test_check_force_overrides():
    allowed, msg = check_duty_cycle(HIGH, force=True)
    assert allowed and "--force given" in msg


def test_check_allows_exactly_limit():
    assert check_duty_cycle(EXACT_HALF)[0]


def test_check_refuses_when_unestimable_unless_forced():
    cmds = [profile(0, 10, 40), chirp(0, 0, 0)]
    assert check_duty_cycle(cmds) == (
        False,
        "cannot estimate duty cycle: profileCfg/chirpCfg present but no frameCfg",
    )
    assert check_duty_cycle(cmds, force=True)[0]


def test_contmode_alone_is_refused_unless_forced():
    # Previously this would have passed as "nothing to estimate".
    assert not check_duty_cycle(["contModeCfg 0"])[0]
    assert check_duty_cycle(["contModeCfg 0"], force=True)[0]


def test_check_allows_config_without_radar_commands():
    assert check_duty_cycle(["sensorStop"])[0]
