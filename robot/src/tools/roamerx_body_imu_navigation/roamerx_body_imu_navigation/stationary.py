"""Conservative quiet-IMU window for display-only zero velocity updates."""

from collections import deque
import math


class StationaryWindow:
    def __init__(self, duration=1.0):
        self.duration = duration
        self.reset()

    def reset(self):
        self.samples = deque(maxlen=300)

    def add(self, stamp, acceleration, gyro):
        values = tuple(acceleration) + tuple(gyro)
        if (not all(math.isfinite(v) for v in (stamp, *values))
                or math.sqrt(sum(v*v for v in acceleration)) > .12
                or math.sqrt(sum(v*v for v in gyro)) > .015):
            self.reset()
            return False
        if self.samples and not 0 < stamp-self.samples[-1][0] <= .2:
            self.reset()
        self.samples.append((stamp, values))
        while len(self.samples) > 2 and stamp-self.samples[1][0] >= self.duration:
            self.samples.popleft()
        if len(self.samples) < 40 or stamp-self.samples[0][0] < self.duration:
            return False
        count = len(self.samples)
        means = [sum(item[1][axis] for item in self.samples)/count for axis in range(6)]
        variances = [sum((item[1][axis]-means[axis])**2 for item in self.samples)/(count-1)
                     for axis in range(6)]
        return max(variances[:3]) < .0025 and max(variances[3:]) < .000025
