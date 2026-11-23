#pragma once

#include <cmath>
#include <cstdint>
#include <string>

#include <sensor_msgs/msg/imu.hpp>
#include "attitude_data.pb.h"

namespace roamerx_body_imu_bridge
{
inline bool convert_imu(
  const attitude_data::AttitudeData & source, const std::string & frame,
  sensor_msgs::msg::Imu & output)
{
  if (source.timestamp() == 0 || !source.has_acc() || !source.has_gyro()) {
    return false;
  }
  const auto & acc = source.acc();
  const auto & gyro = source.gyro();
  if (!std::isfinite(acc.x()) || !std::isfinite(acc.y()) || !std::isfinite(acc.z()) ||
    !std::isfinite(gyro.x()) || !std::isfinite(gyro.y()) || !std::isfinite(gyro.z()))
  {
    return false;
  }
  output = sensor_msgs::msg::Imu{};
  output.header.frame_id = frame;
  output.header.stamp.sec = static_cast<int32_t>(source.timestamp() / 1000000000ULL);
  output.header.stamp.nanosec = static_cast<uint32_t>(source.timestamp() % 1000000000ULL);
  // The factory attitude stream already uses m/s^2 and rad/s.
  output.linear_acceleration.x = acc.x();
  output.linear_acceleration.y = acc.y();
  output.linear_acceleration.z = acc.z();
  output.angular_velocity.x = gyro.x();
  output.angular_velocity.y = gyro.y();
  output.angular_velocity.z = gyro.z();
  const auto & q = source.q();
  const double norm = std::sqrt(q.w() * q.w() + q.x() * q.x() + q.y() * q.y() + q.z() * q.z());
  if (source.has_q() && std::isfinite(norm) && norm > 0.5) {
    // This factory imu_daemon fills protobuf w/x/y/z with its XYZW array.
    output.orientation.x = q.w() / norm;
    output.orientation.y = q.x() / norm;
    output.orientation.z = q.y() / norm;
    output.orientation.w = q.z() / norm;
  } else {
    output.orientation_covariance[0] = -1.0;
  }
  return true;
}
}  // namespace roamerx_body_imu_bridge
