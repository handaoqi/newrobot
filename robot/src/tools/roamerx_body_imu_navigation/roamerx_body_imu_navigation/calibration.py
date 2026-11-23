"""Stationary bias calibration and a fixed source-to-local clock mapping."""

import math


def gravity_in_body(q, gravity=9.81):
    x, y, z, w = q
    norm = math.sqrt(sum(v*v for v in q))
    if not math.isfinite(norm) or norm < 0.5:
        raise ValueError('Invalid IMU orientation')
    x, y, z, w = (v/norm for v in q)
    return (2*(x*z-w*y)*gravity, 2*(y*z+w*x)*gravity,
            (1-2*(x*x+y*y))*gravity)


class StationaryCalibration:
    def __init__(self, duration=3.0, min_samples=2700):
        self.duration = duration
        self.min_samples = min_samples
        self.reset()

    def reset(self):
        self.count = 0
        self.first_stamp = None
        self.last_stamp = None
        self.offset_ns = None
        self.mean = [0.0]*6
        self.m2 = [0.0]*6
        self.ready = False

    def add(self, stamp_ns, receive_ns, acceleration, gyro, quaternion):
        gravity = gravity_in_body(quaternion)
        values = [a-g for a, g in zip(acceleration, gravity)] + list(gyro)
        if not all(math.isfinite(v) for v in values) or stamp_ns <= 0:
            raise ValueError('Invalid IMU sample')
        if self.last_stamp is not None and stamp_ns <= self.last_stamp:
            return False
        if self.last_stamp is not None and stamp_ns-self.last_stamp > 200_000_000:
            self.reset()
        self.last_stamp = stamp_ns
        if self.ready:
            return True
        # Calibration requires a stationary robot; restart the window on motion.
        if math.sqrt(sum(v*v for v in gyro)) > 0.05 or abs(
                math.sqrt(sum(v*v for v in acceleration))-9.81) > 0.5:
            self.reset()
            return False
        if self.first_stamp is None:
            self.first_stamp = stamp_ns
        offset = receive_ns-stamp_ns
        self.offset_ns = offset if self.offset_ns is None else min(self.offset_ns, offset)
        self.count += 1
        for index, value in enumerate(values):
            delta = value-self.mean[index]
            self.mean[index] += delta/self.count
            self.m2[index] += delta*(value-self.mean[index])
        if stamp_ns-self.first_stamp >= self.duration*1e9 and self.count >= self.min_samples:
            if max(self.variance[:3]) > 0.05 or max(self.variance[3:]) > 0.0004:
                self.reset()
            else:
                self.ready = True
        return self.ready

    @property
    def variance(self):
        return [v/max(1, self.count-1) for v in self.m2]
