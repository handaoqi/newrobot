"""Pure data contracts; RTK conversion has no other localization inputs."""

import math
from dataclasses import dataclass

import numpy as np


def wrap(angle):
    return math.atan2(math.sin(angle), math.cos(angle))


@dataclass(frozen=True)
class ClockMapping:
    offset: float
    error: float
    updated: float
    generation: int = 0

    def convert(self, stamp, now):
        if (not all(math.isfinite(v) for v in (stamp, now, self.offset, self.error, self.updated))
                or self.error < 0 or self.error > .005 or not 0 <= now-self.updated <= 5):
            raise ValueError('clock_mapping_unavailable')
        return stamp+self.offset


@dataclass(frozen=True)
class RtkMapTransform:
    latitude: float
    longitude: float
    altitude: float
    offset: tuple
    enu_yaw: float
    heading_offset: float

    @classmethod
    def from_metadata(cls, meta):
        if meta.get('alignment_locked') not in (True, 1):
            raise ValueError('gnss_alignment_not_locked')
        # A missing transform must not silently turn into identity alignment.
        values = [float(meta[k]) for k in (
            'origin_latitude', 'origin_longitude', 'origin_altitude',
            'map_offset_x', 'map_offset_y', 'map_offset_z', 'enu_to_map_yaw', 'heading_offset_deg')]
        if not all(math.isfinite(v) for v in values) or not -90 <= values[0] <= 90 or not -180 <= values[1] <= 180:
            raise ValueError('invalid_gnss_alignment')
        return cls(*values[:3], tuple(values[3:6]), values[6], math.radians(values[7]))

    def project(self, latitude, longitude, altitude):
        if not all(math.isfinite(v) for v in (latitude, longitude, altitude)):
            raise ValueError('invalid_gnss_position')
        # Existing GNSS map origins use this spherical ENU projection. Using
        # an ellipsoidal projection would change positions within saved maps.
        radius=6378137.
        east=math.radians(longitude-self.longitude)*math.cos(math.radians(self.latitude))*radius
        north=math.radians(latitude-self.latitude)*radius
        c, s = math.cos(self.enu_yaw), math.sin(self.enu_yaw)
        return [c*east-s*north+self.offset[0], s*east+c*north+self.offset[1],
                altitude-self.altitude+self.offset[2]]

    def heading(self, heading_deg):
        return wrap(math.pi/2-math.radians(heading_deg)+self.enu_yaw+self.heading_offset)


def valid_covariance(covariance):
    matrix = np.asarray(covariance, dtype=float).reshape(3, 3)
    return bool(np.isfinite(matrix).all() and np.allclose(matrix, matrix.T, atol=1e-8)
                and np.linalg.eigvalsh(matrix).min() > 0)


def qualify_rtk(bestnav, heading):
    position_ok = (bestnav.p_sol_status == 0 and bestnav.pos_type in (48, 49, 50)
                   and 0 <= bestnav.diff_age_s <= 5
                   and all(math.isfinite(v) and 0 < v <= .30 for v in (bestnav.lat_std, bestnav.lon_std)))
    heading_ok = (heading.sol_status == 0 and heading.heading_type in (48, 49, 50)
                  and math.isfinite(heading.base_line) and heading.base_line >= .20
                  and math.isfinite(heading.heading_deg)
                  and math.isfinite(heading.heading_std) and 0 < heading.heading_std <= 5)
    return bool(position_ok), bool(heading_ok)


def validate_camera_calibration(manifest, serial):
    if manifest.get('camera_serial') != serial or not serial:
        raise ValueError('camera_identity_mismatch')
    calibration = manifest.get('calibration') or {}
    if (calibration.get('validated') is not True
            or not calibration.get('version') or calibration.get('excitation_valid') is not True
            or not 0 <= float(calibration.get('translation_error_m', math.inf)) <= .02
            or not 0 <= float(calibration.get('rotation_error_deg', math.inf)) <= 1):
        raise ValueError('camera_calibration_unverified')
    extrinsic = np.asarray(calibration.get('base_T_camera'), dtype=float)
    for matrix in (extrinsic,):
        if (matrix.shape != (4, 4) or not np.isfinite(matrix).all()
                or not np.allclose(matrix[3], [0, 0, 0, 1])
                or not np.allclose(matrix[:3, :3].T @ matrix[:3, :3], np.eye(3), atol=1e-5)
                or abs(np.linalg.det(matrix[:3, :3])-1) > 1e-5):
            raise ValueError('invalid_visual_transform')
    return extrinsic


def validate_visual_manifest(manifest, map_version, serial):
    if manifest.get('map_version') != map_version:
        raise ValueError('visual_map_identity_mismatch')
    extrinsic = validate_camera_calibration(manifest, serial)
    alignment = manifest.get('alignment') or {}
    if (alignment.get('validated') is not True or alignment.get('map_version') != map_version
            or not 0 <= float(alignment.get('translation_error_m', math.inf)) <= .02
            or not 0 <= float(alignment.get('rotation_error_deg', math.inf)) <= 1):
        raise ValueError('visual_map_alignment_unverified')
    transform = np.asarray(manifest.get('map_T_visual'), dtype=float)
    if (transform.shape != (4, 4) or not np.isfinite(transform).all()
            or not np.allclose(transform[3], [0, 0, 0, 1])
            or not np.allclose(transform[:3, :3].T @ transform[:3, :3], np.eye(3), atol=1e-5)
            or abs(np.linalg.det(transform[:3,:3])-1) > 1e-5):
        raise ValueError('invalid_visual_transform')
    return transform, extrinsic
