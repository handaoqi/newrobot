#!/usr/bin/env bash
set -euo pipefail

if [[ $EUID -ne 0 ]]; then
    echo "Run this installer as root." >&2
    exit 1
fi
[[ $(dpkg --print-architecture) == arm64 ]]
source_root=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
overlay_root=/home/dogrobot/runtime/nx-edge/data/ros-runtime/humble-20261227
package_cache=${ROS_RUNTIME_PACKAGE_CACHE:-$overlay_root/packages}
mkdir -p "$overlay_root" "$package_cache"

packages=(
    ros-humble-rmw-zenoh-cpp_0.1.11-1jammy.20261106.124730_arm64.deb
    ros-humble-rclpy_3.3.22-1jammy.20261106.154437_arm64.deb
    ros-humble-zenoh-cpp-vendor_0.1.11-1jammy.20261027.195405_arm64.deb
)
hashes=(
    94876f711d75b25337b72773db4ca8acddaf3539f766a8f43c702b27ec321893
    72e8b6295afc9fde40d7d27f729b9d3e92efe6a8f32b1ba21a9ccc5a4deb31cf
    14017bafc7703701481b7ba6f5f9d5d0c53c79f319ba8ae1a5d32bb1fd034e0c
)
directories=(ros-humble-rmw-zenoh-cpp ros-humble-rclpy ros-humble-zenoh-cpp-vendor)
if [[ ! -f "$overlay_root/.complete" ]]; then
    main_pid=$(systemctl show roamerx-edge-agent.service -p MainPID --value 2>/dev/null || true)
    if [[ ${main_pid:-0} != 0 ]] && grep -q "$overlay_root" "/proc/$main_pid/maps"; then
        echo "Stop Edge before replacing an incomplete ROS overlay." >&2
        exit 76
    fi
for index in 0 1 2; do
    package=${packages[$index]}
    archive=$package_cache/$package
    if [[ ! -f "$archive" ]]; then
        curl --noproxy '*' -fL --retry 2 --connect-timeout 10 --max-time 120 \
            "https://mirrors.tuna.tsinghua.edu.cn/ros2/ubuntu/pool/main/r/${directories[$index]}/$package" \
            -o "$archive"
    fi
    printf '%s  %s\n' "${hashes[$index]}" "$archive" | sha256sum -c -
    dpkg-deb --extract "$archive" "$overlay_root"
done
fi
test -f "$overlay_root/opt/ros/humble/lib/librmw_zenoh_cpp.so"
test -f "$overlay_root/opt/ros/humble/local/lib/python3.10/dist-packages/rclpy/__init__.py"
test -f "$overlay_root/opt/ros/humble/opt/zenoh_cpp_vendor/lib/libzenohc.so"
touch "$overlay_root/.complete"
install -d /etc/systemd/system/roamerx-edge-agent.service.d
install -m 0644 "$source_root/systemd/roamerx-edge-agent.service.d/ros-runtime.conf" \
    /etc/systemd/system/roamerx-edge-agent.service.d/ros-runtime.conf
systemctl daemon-reload
echo "Edge ROS overlay installed. Restart roamerx-edge-agent.service to activate."
