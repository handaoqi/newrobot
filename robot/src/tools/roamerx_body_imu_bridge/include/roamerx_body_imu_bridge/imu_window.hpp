#pragma once

#include <array>
#include <cstdint>
#include <sensor_msgs/msg/imu.hpp>

namespace roamerx_body_imu_bridge
{
class ImuWindow
{
public:
  bool add(const sensor_msgs::msg::Imu & sample, sensor_msgs::msg::Imu & output)
  {
    const auto stamp = static_cast<int64_t>(sample.header.stamp.sec) * 1000000000LL +
      sample.header.stamp.nanosec;
    if (sample.orientation_covariance[0] < 0 ||
      (last_stamp_ != 0 && (stamp <= last_stamp_ || stamp - last_stamp_ > 200000000LL)))
    {
      count_ = 0;
      sum_.fill(0.0);
    }
    last_stamp_ = stamp;
    if (sample.orientation_covariance[0] < 0) {
      return false;
    }
    const auto gravity = gravity_body(sample);
    sum_[0] += sample.linear_acceleration.x - gravity[0];
    sum_[1] += sample.linear_acceleration.y - gravity[1];
    sum_[2] += sample.linear_acceleration.z - gravity[2];
    sum_[3] += sample.angular_velocity.x;
    sum_[4] += sample.angular_velocity.y;
    sum_[5] += sample.angular_velocity.z;
    if (++count_ < 5) {
      return false;
    }
    output = sample;
    // Restore gravity for the last orientation so consumers can remove it
    // exactly, including when the robot tilted within this five-sample window.
    output.linear_acceleration.x = sum_[0] / count_ + gravity[0];
    output.linear_acceleration.y = sum_[1] / count_ + gravity[1];
    output.linear_acceleration.z = sum_[2] / count_ + gravity[2];
    output.angular_velocity.x = sum_[3] / count_;
    output.angular_velocity.y = sum_[4] / count_;
    output.angular_velocity.z = sum_[5] / count_;
    count_ = 0;
    sum_.fill(0.0);
    return true;
  }

  static std::array<double, 3> gravity_body(const sensor_msgs::msg::Imu & sample)
  {
    const auto & q = sample.orientation;
    return {2.0 * (q.x * q.z - q.w * q.y) * 9.81,
      2.0 * (q.y * q.z + q.w * q.x) * 9.81,
      (1.0 - 2.0 * (q.x * q.x + q.y * q.y)) * 9.81};
  }

private:
  int count_{0};
  int64_t last_stamp_{0};
  std::array<double, 6> sum_{};
};
}  // namespace roamerx_body_imu_bridge
