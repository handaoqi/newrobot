# Edge Lifecycle And Recovery

Edge owns SIGINT/SIGTERM; rclpy's automatic signal handler is disabled.
Shutdown is idempotent and bounded to ten seconds. It first stops application
work, wakes and joins the ROS spin thread, waits for executor callbacks and
the Humble worker pool, and only then removes/destroys the node and closes
the ROS context. A timed-out live node is retained until process termination.

MQTT presence and a minimal not-ready status start before ROS initialization.
During initialization commands receive EDGE_INITIALIZING, ROS/navigation
readiness remains false, and heartbeat/watchdog reporting continues. Startup
has an absolute 180-second deadline. Ready command handlers replace the
initialization gate only after service reconciliation and ROS startup.

The runtime watchdog checks that heartbeat and status loops have both made
progress within 60 seconds and the ROS executor is alive. Failure stops
watchdog notifications. Systemd uses WatchdogSec=180, Restart=always,
RestartSec=5, TimeoutAbortSec=10, and KillMode=process. Explicit systemctl stop
remains stopped even if cleanup exits abnormally. A crash or watchdog timeout
restarts Edge without rebooting a board or stopping networking. Automatic
recovery does not start a patrol or issue a posture command.

Python fatal stacks are stored next to edge.db under crashes/, retaining
five per-process files. Lifecycle messages include initialization completion
and shutdown failure stages. Presence online does not imply ROS readiness.

## Pinned Humble Runtime

The NX previously ran rclpy 3.3.21 and rmw_zenoh_cpp 0.1.8. Stop regression
observed native SIGSEGV and SIGABRT, including an abort after Python frames
were gone. The application cleanup changes are paired with a service-scoped
runtime overlay; globally installed ROS packages remain in place.

The installer pins and verifies these arm64 Debian packages:

- ros-humble-rclpy 3.3.22-1jammy.20261106.154437
- ros-humble-rmw-zenoh-cpp 0.1.11-1jammy.20261106.124730
- ros-humble-zenoh-cpp-vendor 0.1.11-1jammy.20261027.195405

The matching vendor library is required: mixing the newer middleware config
with the old libzenohc rejects fields such as region_name. The overlay sets
both the ROS lib path and opt/zenoh_cpp_vendor/lib, its ament index, and its
Python package path after sensor startup. Existing independent systemd
services retain their own environments.

Run `sudo bash edge-agent/tools/install_ros_runtime_overlay.sh` to provision
the overlay. The NX deployment invokes it when installing the Edge unit.
The prefix is persisted below runtime/nx-edge/data/ros-runtime/. The installer
reuses completed overlays and refuses to replace an incomplete overlay mapped
by a live Edge process. Restart Edge separately to activate it.

Rollback stops Edge, removes only the ros-runtime.conf service drop-in,
reloads systemd, and starts Edge with its original globally installed runtime.
Keep the application shutdown fixes and crash logs during diagnosis.
