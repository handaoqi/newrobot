"""Optional RGB-D companion captured alongside the canonical LiDAR mapper."""

import json
import os
from pathlib import Path
import shutil
import signal
import subprocess


class VisualMappingCompanion:
    def __init__(self, root):
        self.root = Path(root)
        self.process = self.log = None
        self.directory = None
        self.session = None
        self.state = {'available': False, 'reason': 'camera_calibration_missing'}

    def start(self, session):
        if self.session == session:
            return
        self.stop()
        self.session = session
        calibration = Path(os.environ.get('ROAMERX_CAMERA_CALIBRATION',
            '/home/dogrobot/runtime/nx-edge/conf/camera-extrinsic.json'))
        executable = Path('/home/dogrobot/robot/install/roamerx_navigation_fusion/lib/roamerx_navigation_fusion/visual_companion')
        if not calibration.is_file() or not executable.is_file():
            self.state = {'available': False, 'reason': 'camera_calibration_or_visual_runtime_missing'}
            return
        try:
            metadata = json.loads(calibration.read_text())
            serial = metadata['camera_serial']
            self.directory = self.root/'.visual_sessions'/session
            self.directory.mkdir(parents=True, exist_ok=True)
            self.log = (self.directory/'capture.log').open('a')
            self.process = subprocess.Popen([str(executable), 'create', '--map-dir', str(self.directory),
                '--map-version', session, '--serial', serial, '--calibration', str(calibration)],
                stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
            self.state = {'available': False, 'state': 'capturing', 'reason': 'final_map_alignment_required'}
        except (OSError, KeyError, ValueError) as exc:
            self.state = {'available': False, 'reason': str(exc)}

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.send_signal(signal.SIGINT)
            try:
                self.process.wait(timeout=20)
            except subprocess.TimeoutExpired:
                os.killpg(self.process.pid, signal.SIGTERM)
                try:
                    self.process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    os.killpg(self.process.pid, signal.SIGKILL)
                    self.process.wait()
        if self.process and self.process.returncode not in (0, -signal.SIGINT):
            self.state = {'available': False, 'reason': 'visual_capture_failed'}
        self.process = None
        if self.log:
            self.log.close()
            self.log = None

    def attach(self, map_directory, version):
        self.stop()
        if self.directory is None:
            return
        source = self.directory/'visual'
        if not (source/'rtabmap.db').is_file() or not (source/'manifest.json').is_file():
            return
        target = Path(map_directory)/'visual'
        if target.exists():
            return
        shutil.copytree(source, target)
        manifest = json.loads((target/'manifest.json').read_text())
        manifest.update(map_version=version, alignment={'validated': False,
                        'reason': 'alignment_against_final_map_required'})
        (target/'manifest.json').write_text(json.dumps(manifest, indent=2)+'\n')
        self.state = {'available': False, 'state': 'captured', 'reason': 'final_map_alignment_required'}

    def status(self):
        if self.process and self.process.poll() is not None:
            return {'available': False, 'reason': 'visual_capture_exited'}
        return dict(self.state)
