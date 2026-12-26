# RK3588 MediaTek Bluetooth

The MediaTek USB device `0e8d:7663` provides Wi-Fi on interface 2 and
Bluetooth on interfaces 0 and 1. The charge-pile serial module on
`/dev/ttyUSB0` is a separate device.

The vendor kernel `5.10.160-rt78-preempt` ships only `rtk_btusb`, which
does not drive this MediaTek interface. The replacement modules are
`btintel.ko` and `btusb.ko`. The latter corrects an incorrectly advertised
optional Read Local Simple Pairing Options command for firmware revision
`0x35aa`; the device rejects opcode `0x100c` during initialization.
The change is preserved in `mt7663-35aa-command-support.patch`.

Build workspace on NX:

`/home/dogrobot/runtime/nx-edge/data/bluetooth/kernel-build-5.10.160-rt78/`

It contains Linux 5.10.160, the RT78 patch, the board's configuration,
Rockchip vendor header overlays, and the firmware-specific driver fix.
The Linux archive SHA-256 is
`30d5076acae863941045880c4c5c5109d26a54a932168fa1324237e8aeaa840b`.

Build the modules from `linux-5.10.160/` in that workspace with:

```sh
make -j2 ARCH=arm64 M=drivers/bluetooth KBUILD_MODPOST_WARN=1 \
  KCFLAGS=-g CFLAGS_MODULE=-mstack-protector-guard-offset=1040 modules
```

The original build tree and Module.symvers are absent on the board. Check
all imports against the board's System.map and btintel exports before use.
Compatibility was checked against its kernel Image and shipped module:

- `sizeof(struct hci_dev)`: 4944; open/send callbacks: 4840/4880.
- `sizeof(struct device)`: 880; skb data/length: 200/112.
- Module init/exit relocation offsets: `0x160`/`0x350`; size: `0x380`.
- The actual kernel uses task stack canary offset 1040. Pass this through
  `CFLAGS_MODULE`, which follows the generated architecture flags.

Keep verified modules on the board under
`/home/firefly/dogrobot-runtime/install/bluetooth/5.10.160-rt78-preempt/`.
Place `modules-load.conf` in the parent directory, then run:

```sh
sudo /home/firefly/dogrobot-runtime/scripts/install-bluetooth.sh
```

This installs the modules under `updates/roamerx-bluetooth`, refreshes
module dependencies, enables boot loading, and unblocks Bluetooth.
Bluetooth audio additionally requires the matching Ubuntu
`pulseaudio-module-bluetooth` package, version
`1:15.99.1+dfsg1-1ubuntu2.2` on this board.

Audio control, persistent PulseAudio, startup reconnection and synchronized
alerts are described in [the audio runbook](../../../../docs/BLUETOOTH_AUDIO.md).
