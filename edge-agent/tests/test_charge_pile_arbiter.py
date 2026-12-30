import os
from pathlib import Path
import subprocess

import pytest


SCRIPT = Path(__file__).parents[2] / "robot/script/robot/charge_pile_arbiter.sh"


@pytest.fixture
def arbiter(tmp_path):
    commands = tmp_path / "commands"
    commands.mkdir()
    tools = {
        "sudo": 'exec "$@"',
        "robot-launch": '''
printf '%s\n' "$*" >> "$TEST_EVENTS"
case "$1" in
  egg) if test -f "$TEST_ARC"; then echo running; else echo stopped; fi ;;
  stop) rm -f "$TEST_ARC" ;;
  start)
    touch "$TEST_ARC"
    if test "${TEST_STUCK_AT:-0}" = 1; then printf '0\\n' > "$CHARGE_PILE_MODE_GPIO"; fi ;;
esac''',
        "lsof": '''
if test -f "$TEST_LEGACY"; then echo 4243; exit 0; fi
test -f "$TEST_ARC" || exit 1
if test "${TEST_CRASH_ARC:-0}" = 1; then date +%s%N; else echo 4242; fi''',
        "ps": 'if test "$2" = 4243; then echo dog_lying_down; else echo /usr/local/bin/arc_platform; fi',
        "pkill": "exit 0",
        "systemctl": 'if test "$1" = is-active; then test -f "$TEST_LEGACY"; fi',
        "timeout": 'shift 3; exec "$@"',
        "dog_returning": '''
if test "${TEST_HELPER:-ok}" = abort; then echo 'AT+ROLE? timeout' >&2; exit 134; fi
if test "${TEST_HELPER:-ok}" = stall; then exit 124; fi
echo 'AT+MAC? returned OK=test'
echo 'connected=yes'
exit 124''',
    }
    for name, body in tools.items():
        path = commands / name
        path.write_text("#!/bin/sh\n" + body + "\n")
        path.chmod(0o755)
    gpio = tmp_path / "gpio"
    gpio.write_text("1\n")
    events = tmp_path / "events"
    events.touch()
    environment = {
        **os.environ,
        "PATH": f"{commands}:/usr/bin:/bin",
        "TEST_EVENTS": str(events), "TEST_ARC": str(tmp_path / "arc"),
        "TEST_LEGACY": str(tmp_path / "legacy"),
        "CHARGE_PILE_BIN_DIR": str(commands),
        "CHARGE_PILE_LOCK_FILE": str(tmp_path / "lock"),
        "CHARGE_PILE_STATE_FILE": str(tmp_path / "state"),
        "CHARGE_PILE_MODULE_FILE": str(tmp_path / "module"),
        "CHARGE_PILE_RETURN_LOG": str(tmp_path / "return.log"),
        "CHARGE_PILE_MODE_GPIO": str(gpio),
        "CHARGE_PILE_HEALTH_SECONDS": "1", "CHARGE_PILE_READY_TIMEOUT": "3",
    }

    def run(action, **overrides):
        return subprocess.run(["bash", str(SCRIPT), action], env={**environment, **overrides},
                              capture_output=True, text=True, timeout=12)

    return run, events


@pytest.mark.parametrize("helper", ["abort", "stall"])
def test_return_abort_or_timeout_without_protocol_progress_is_not_success(arbiter, helper):
    run, events = arbiter
    result = run("legacy-return", TEST_HELPER=helper)
    assert result.returncode != 0
    assert "no confirmed protocol progress" in result.stderr
    assert "start arc_platform" not in events.read_text()
    if helper == "abort":
        assert "AT+ROLE? timeout" in result.stderr


def test_looping_return_helper_requires_protocol_progress_and_healthy_arc(arbiter):
    run, events = arbiter
    result = run("legacy-return")
    assert result.returncode == 0, result.stderr
    assert events.read_text().count("start arc_platform") == 1


def test_arc_restarting_during_health_window_is_rejected_and_stopped(arbiter):
    run, events = arbiter
    result = run("legacy-return", TEST_CRASH_ARC="1")
    assert result.returncode != 0
    assert "did not remain healthy" in result.stderr
    assert events.read_text().strip().endswith("stop arc_platform")


def test_status_poll_does_not_start_helpers_or_restart_arc(arbiter):
    run, events = arbiter
    result = run("legacy-status")
    assert result.returncode == 0
    assert events.read_text().splitlines() == ["egg arc_platform"]


def test_running_process_still_in_at_mode_is_not_a_healthy_arc(arbiter, tmp_path):
    run, events = arbiter
    gpio = tmp_path / "at-mode"
    gpio.write_text("0\n")
    result = run("arc", CHARGE_PILE_MODE_GPIO=str(gpio), TEST_STUCK_AT="1")
    assert result.returncode != 0
    assert "did not remain healthy" in result.stderr
    assert events.read_text().strip().endswith("stop arc_platform")


def test_failed_return_restores_data_mode_without_starting_another_owner(arbiter, tmp_path):
    run, events = arbiter
    gpio = tmp_path / "at-mode"
    gpio.write_text("0\n")
    result = run("legacy-return", TEST_HELPER="abort", CHARGE_PILE_MODE_GPIO=str(gpio))
    assert result.returncode != 0
    assert gpio.read_text() == "1\n"
    assert "start arc_platform" not in events.read_text()


def test_healthy_legacy_lying_handoff_is_idempotent(arbiter, tmp_path):
    run, events = arbiter
    (tmp_path / "legacy").touch()
    (tmp_path / "state").write_text("lying\n")
    result = run("legacy-lying")
    assert result.returncode == 0, result.stderr
    assert events.read_text() == ""
