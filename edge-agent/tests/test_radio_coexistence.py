import importlib.util
import json
from pathlib import Path
import stat
import sys
from types import SimpleNamespace

import pytest


def helper():
    path = Path(__file__).parents[2] / "runtime/3588-motion/scripts/configure-radio-coexistence.py"
    spec = importlib.util.spec_from_file_location("radio_coexistence", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


CONFIG = (
    "# vendor AP\ninterface=ap0\nbridge=br0\nssid=test-hotspot\n"
    "hw_mode=g\nchannel=6\nieee80211n=1\nieee80211ac=1\n"
    "wpa=2\nwpa_key_mgmt=WPA-PSK\nwpa_passphrase=test-only-pass\n"
)


def test_5ghz_profile_preserves_identity_credentials_and_bridge():
    radio = helper()
    output = radio.render_config(CONFIG, "CN", 36)
    assert "hw_mode=a\n" in output
    assert "channel=36\n" in output
    assert "country_code=CN\n" in output
    assert "ht_capab=[SHORT-GI-20]\n" in output
    assert "vht_oper_chwidth=0\n" in output
    for line in CONFIG.splitlines():
        if line.startswith(("ssid=", "wpa", "bridge=", "interface=")):
            assert line + "\n" in output
    assert radio.render_config(output, "CN", 36) == output


@pytest.mark.parametrize("country,channel", [("00", 36), ("C", 36), ("CN", 6), ("CN", 52)])
def test_unknown_country_and_dfs_or_2g_channels_are_rejected(country, channel):
    with pytest.raises(ValueError):
        helper().render_config(CONFIG, country, channel)


@pytest.mark.parametrize("suffix", ["channel=11\n", "bss=ap1\n"])
def test_ambiguous_or_multi_bss_configs_are_not_rewritten(suffix):
    with pytest.raises(ValueError):
        helper().render_config(CONFIG + suffix, "CN", 36)


def test_apply_requires_client_rejoin_and_keeps_root_only_backup(tmp_path, monkeypatch):
    radio = helper()
    config, profile = tmp_path / "hostapd.conf", tmp_path / "profile.json"
    config.write_text(CONFIG)
    config.chmod(0o640)
    monkeypatch.setattr(radio, "ap_status", lambda: {"num_sta[0]": "1"})
    restarts = []
    monkeypatch.setattr(radio, "restart_hostapd", lambda: restarts.append(True))

    def wait(channel, require_client, timeout):
        assert (channel, require_client, timeout) == (36, True, 60)
        assert json.loads(profile.read_text())["channel"] == 36
        assert "channel=36\n" in config.read_text()
        return {"freq": "5180", "num_sta[0]": "1"}

    monkeypatch.setattr(radio, "wait_for_ap", wait)
    result = radio.apply_configuration(config, profile, tmp_path / "backups", "CN", 36)
    assert result["applied"] is True
    assert result["clients"] == 1
    backup = Path(result["backup"]) / "hostapd.conf"
    assert backup.read_text() == CONFIG
    assert stat.S_IMODE(backup.stat().st_mode) == 0o600
    assert stat.S_IMODE(config.stat().st_mode) == 0o640
    assert len(restarts) == 1


@pytest.mark.parametrize("existing_profile", [False, True])
def test_failed_rejoin_restores_config_and_previous_profile(tmp_path, monkeypatch, existing_profile):
    radio = helper()
    config, profile = tmp_path / "hostapd.conf", tmp_path / "profile.json"
    config.write_text(CONFIG)
    previous = b'{"country":"CN","channel":40,"width_mhz":20}'
    if existing_profile:
        profile.write_bytes(previous)
    monkeypatch.setattr(radio, "ap_status", lambda: {"num_sta[0]": "1"})
    restarts = []
    monkeypatch.setattr(radio, "restart_hostapd", lambda: restarts.append(True))
    monkeypatch.setattr(radio, "wait_for_ap", lambda *_: (_ for _ in ()).throw(RuntimeError("no client")))

    with pytest.raises(RuntimeError, match="no client"):
        radio.apply_configuration(config, profile, tmp_path / "backups", "CN", 36)

    assert config.read_text() == CONFIG
    assert len(restarts) == 2
    if existing_profile:
        assert profile.read_bytes() == previous
    else:
        assert not profile.exists()


def test_startup_hook_reapplies_saved_profile_after_vendor_template_reset(tmp_path, monkeypatch):
    radio = helper()
    config, profile = tmp_path / "hostapd.conf", tmp_path / "profile.json"
    config.write_text(CONFIG)
    profile.write_text('{"country":"CN","channel":40,"width_mhz":20}')
    monkeypatch.setattr(sys, "argv", ["configure-radio-coexistence", "--prepare",
                                    "--config", str(config), "--profile", str(profile)])
    monkeypatch.setattr(radio, "restart_hostapd", lambda: pytest.fail("startup hook must not restart hostapd"))

    radio.main()

    assert "channel=40\n" in config.read_text()
    assert "hw_mode=a\n" in config.read_text()
    assert "wpa_passphrase=test-only-pass\n" in config.read_text()


def test_startup_hook_is_inert_until_a_profile_is_explicitly_applied(tmp_path, monkeypatch):
    radio = helper()
    config = tmp_path / "hostapd.conf"
    config.write_text(CONFIG)
    monkeypatch.setattr(sys, "argv", ["configure-radio-coexistence", "--prepare",
                                    "--config", str(config), "--profile", str(tmp_path / "missing.json")])

    radio.main()

    assert config.read_text() == CONFIG


def test_watchdog_resumes_even_when_configuration_is_interrupted(monkeypatch):
    radio = helper()
    process = SimpleNamespace(parent=SimpleNamespace(name="993"),
                              read_bytes=lambda: b"/bin/bash\0/usr/local/bin/robot_ap_run.sh\0")
    monkeypatch.setattr(radio.Path, "glob", lambda *_: [process])
    signals = []
    monkeypatch.setattr(radio.os, "kill", lambda pid, sig: signals.append((pid, sig)))

    with pytest.raises(InterruptedError):
        with radio.quiesce_ap_watchdog():
            assert signals == [(993, radio.signal.SIGSTOP)]
            radio.interrupted(radio.signal.SIGTERM, None)

    assert signals == [(993, radio.signal.SIGSTOP), (993, radio.signal.SIGCONT)]
