"""Readiness of an explicitly selected, independently integrated body IMU."""

import math
import time


def automatic_source_ready(decision: dict, *, absolute: bool = False) -> bool:
    try:
        fresh = 0 <= time.time()-float(decision['reported_at_unix']) <= .5
        pose_fresh = 0 <= float(decision['sample_age_seconds']) <= .2
        anchored = not absolute or (decision.get('absolute_stable') is True
                                    and 0 <= float(decision['anchor_age_seconds']) <= .5)
    except (KeyError, TypeError, ValueError):
        return False
    return bool(decision.get('active_source') == 'body_fused'
                and decision.get('navigation_strategy') == 'imu_waypoint_auto'
                and decision.get('ready') is True and fresh and pose_fresh and anchored)


def body_inertial_source_ready(decision: dict) -> bool:
    if not (
        decision.get('active_source') == 'body_imu_ins'
        and decision.get('continuous_source') == 'body_imu_ins'
        and decision.get('body_imu_healthy') is True
        and decision.get('body_imu_map_aligned') is True
    ):
        return False
    try:
        age = float(decision['body_imu_sample_age_seconds'])
        decision_age = float(decision.get('sample_age_seconds', 0.0))
        report_age = time.time()-float(decision['body_imu_reported_at_unix'])
    except (KeyError, TypeError, ValueError):
        return False
    return (math.isfinite(age) and 0.0 <= age <= 0.2
            and math.isfinite(decision_age) and 0.0 <= decision_age <= 0.5
            and math.isfinite(report_age) and 0.0 <= report_age <= 0.5)
