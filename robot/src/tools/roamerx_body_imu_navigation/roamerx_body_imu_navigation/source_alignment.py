"""Planar alignment at an explicit source switch, without ongoing LIO fusion."""

import math


def yaw_of(q):
    return math.atan2(2*(q.w*q.z+q.x*q.y), 1-2*(q.y*q.y+q.z*q.z))


def map_alignment(map_pose, local_pose):
    yaw = yaw_of(map_pose.orientation)-yaw_of(local_pose.orientation)
    c, s = math.cos(yaw), math.sin(yaw)
    return (map_pose.position.x-c*local_pose.position.x+s*local_pose.position.y,
            map_pose.position.y-s*local_pose.position.x-c*local_pose.position.y, yaw)


def apply_alignment(alignment, local_pose):
    tx, ty, yaw = alignment
    c, s = math.cos(yaw), math.sin(yaw)
    return (tx+c*local_pose.position.x-s*local_pose.position.y,
            ty+s*local_pose.position.x+c*local_pose.position.y,
            yaw+yaw_of(local_pose.orientation))


def rotate_covariance(covariance, yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    rotation = ((c, -s, 0), (s, c, 0), (0, 0, 1))
    axes = (0, 1, 5)
    output = list(covariance)
    for row in range(3):
        for column in range(3):
            output[axes[row]*6+axes[column]] = sum(
                rotation[row][i]*covariance[axes[i]*6+axes[j]]*rotation[column][j]
                for i in range(3) for j in range(3))
    return output
