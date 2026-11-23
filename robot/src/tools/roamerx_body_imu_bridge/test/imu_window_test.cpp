#include <cmath>
#include <gtest/gtest.h>
#include "roamerx_body_imu_bridge/imu_window.hpp"

TEST(ImuWindow, PreservesMeanUnitsAndLastSourceTimestamp)
{
  roamerx_body_imu_bridge::ImuWindow window;
  sensor_msgs::msg::Imu sample, output;
  sample.header.frame_id = "base_link";
  sample.header.stamp.sec = 1795460000;
  sample.orientation.w = 1.0;
  sample.linear_acceleration.z = 9.93;
  for (int index = 0; index < 5; ++index) {
    sample.header.stamp.nanosec = index * 1000000;
    sample.angular_velocity.z = index * 0.01;
    EXPECT_EQ(window.add(sample, output), index == 4);
  }
  EXPECT_EQ(output.header.stamp.nanosec, 4000000U);
  EXPECT_EQ(output.header.frame_id, "base_link");
  EXPECT_NEAR(output.linear_acceleration.z, 9.93, 1e-10);
  EXPECT_NEAR(output.angular_velocity.z, 0.02, 1e-10);
}

TEST(ImuWindow, RemovesGravityBeforeAveragingChangingOrientations)
{
  roamerx_body_imu_bridge::ImuWindow window;
  sensor_msgs::msg::Imu sample, output;
  sample.header.stamp.sec = 1795460000;
  for (int index = 0; index < 5; ++index) {
    const auto roll = index * 0.01;
    sample.orientation.x = std::sin(roll / 2.0);
    sample.orientation.w = std::cos(roll / 2.0);
    sample.header.stamp.nanosec = index * 1000000;
    const auto gravity = roamerx_body_imu_bridge::ImuWindow::gravity_body(sample);
    sample.linear_acceleration.x = gravity[0] + 0.2;
    sample.linear_acceleration.y = gravity[1];
    sample.linear_acceleration.z = gravity[2];
    window.add(sample, output);
  }
  const auto gravity = roamerx_body_imu_bridge::ImuWindow::gravity_body(output);
  EXPECT_NEAR(output.linear_acceleration.x - gravity[0], 0.2, 1e-10);
  EXPECT_NEAR(output.linear_acceleration.y - gravity[1], 0.0, 1e-10);
  EXPECT_NEAR(output.linear_acceleration.z - gravity[2], 0.0, 1e-10);
}

TEST(ImuWindow, DoesNotCombineSamplesAcrossAnOutage)
{
  roamerx_body_imu_bridge::ImuWindow window;
  sensor_msgs::msg::Imu sample, output;
  sample.header.stamp.sec = 1795460000;
  sample.orientation.w = 1.0;
  sample.linear_acceleration.z = 9.81;
  EXPECT_FALSE(window.add(sample, output));
  for (int index = 0; index < 5; ++index) {
    sample.header.stamp.nanosec = 300000000 + index * 1000000;
    EXPECT_EQ(window.add(sample, output), index == 4);
  }
}
