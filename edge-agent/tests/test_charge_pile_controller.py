import os
from pathlib import Path
import subprocess
import time

import pytest


SCRIPT = Path(__file__).parents[2] / "robot/script/robot/charge_pile_controller.sh"


@pytest.fixture
def controller(tmp_path):
    gpio = tmp_path / "gpio"
    gpio.write_text("0\n")
    state = tmp_path / "state"
    events = tmp_path / "events"
    for name in ("dog_lying_down", "dog_returning", "dog_status_unknown"):
        executable = tmp_path / name
        executable.write_text(
            '#!/bin/sh\n'
            'printf "%s gpio=%s\\n" "$0" "$(cat "$CHARGE_PILE_MODE_GPIO")" >> "$TEST_EVENTS"\n'
            'printf "0\\n" > "$CHARGE_PILE_MODE_GPIO"\n'
            'if test "${TEST_WAIT:-0}" = 1; then exec sleep 30; fi\n'
            'exit "${TEST_EXIT:-0}"\n'
        )
        executable.chmod(0o755)
    environment = {
        **os.environ,
        "CHARGE_PILE_STATE_FILE": str(state),
        "CHARGE_PILE_BIN_DIR": str(tmp_path),
        "CHARGE_PILE_MODE_GPIO": str(gpio),
        "CHARGE_PILE_MODE_SETTLE_SECONDS": "0",
        "CHARGE_PILE_DIAGNOSTICS_DIR": str(tmp_path / "diagnostics"),
        "TEST_EVENTS": str(events),
    }
    return environment, state, gpio, events


@pytest.mark.parametrize("state_name,executable", [
    ("lying", "dog_lying_down"),
    ("return", "dog_returning"),
    ("unknown", "dog_status_unknown"),
])
def test_vendor_three_states_and_clean_data_mode(controller, state_name, executable):
    environment, state, gpio, events = controller
    state.write_text(state_name + "\n")
    result = subprocess.run(["bash", str(SCRIPT)], env=environment,
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 0, result.stderr
    assert events.read_text().endswith(f"/{executable} gpio=1\n")
    assert gpio.read_text() == "1\n"


def test_constructor_abort_retains_failure_and_restores_data_mode(controller):
    environment, state, gpio, _ = controller
    state.write_text("unknown\n")
    result = subprocess.run(["bash", str(SCRIPT)], env={**environment, "TEST_EXIT": "134"},
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 134
    assert gpio.read_text() == "1\n"
    records = list(Path(environment['CHARGE_PILE_DIAGNOSTICS_DIR']).glob('failure-*.log'))
    assert len(records) == 1
    assert 'mode_gpio_before_cleanup=0' in records[0].read_text()
    assert 'exit_status=134' in records[0].read_text()
    assert records[0].stat().st_mode & 0o777 == 0o600


def test_invalid_state_does_not_run_a_vendor_program(controller):
    environment, state, _, events = controller
    state.write_text("lyign\n")
    result = subprocess.run(["bash", str(SCRIPT)], env=environment,
                            capture_output=True, text=True, timeout=5)
    assert result.returncode == 2
    assert not events.exists()


def test_service_stop_reaps_helper_before_restoring_data_mode(controller):
    environment, state, gpio, events = controller
    state.write_text("unknown\n")
    process = subprocess.Popen(["bash", str(SCRIPT)], env={**environment, "TEST_WAIT": "1"})
    try:
        deadline = time.monotonic() + 3
        while (not events.exists() or gpio.read_text() != "0\n") and time.monotonic() < deadline:
            time.sleep(0.01)
        assert events.exists()
        process.terminate()
        assert process.wait(timeout=5) == 143
        assert gpio.read_text() == "1\n"
    finally:
        if process.poll() is None:
            process.kill()
            process.wait(timeout=5)
