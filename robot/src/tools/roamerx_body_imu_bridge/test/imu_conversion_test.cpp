#include <gtest/gtest.h>
#include <limits>
#include "roamerx_body_imu_bridge/imu_conversion.hpp"

TEST(ImuConversion, PreservesNanosecondStampAndSiUnits)
{
  attitude_data::AttitudeData source;
  source.set_timestamp(1795460000123456789ULL);
  source.mutable_acc()->set_z(9.81F);
  source.mutable_gyro()->set_z(0.25F);
  source.mutable_q()->set_z(1.0F);
  sensor_msgs::msg::Imu result;
  ASSERT_TRUE(roamerx_body_imu_bridge::convert_imu(source, "base_link", result));
  EXPECT_EQ(result.header.stamp.sec, 1795460000);
  EXPECT_EQ(result.header.stamp.nanosec, 123456789U);
  EXPECT_EQ(result.header.frame_id, "base_link");
  EXPECT_NEAR(result.linear_acceleration.z, 9.81, 1e-5);
  EXPECT_NEAR(result.angular_velocity.z, 0.25, 1e-7);
  EXPECT_DOUBLE_EQ(result.orientation.w, 1.0);
}

TEST(ImuConversion, CorrectsFactoryQuaternionWireOrder)
{
  attitude_data::AttitudeData source;
  source.set_timestamp(1795460000000000000ULL);
  source.mutable_acc()->set_z(9.81F);
  source.mutable_gyro()->set_z(0.0F);
  // Stationary live factory stream: physical XYZW, despite field names WXYZ.
  source.mutable_q()->set_w(0.005932F);
  source.mutable_q()->set_x(0.001860F);
  source.mutable_q()->set_y(0.433754F);
  source.mutable_q()->set_z(0.901010F);
  sensor_msgs::msg::Imu result;
  ASSERT_TRUE(roamerx_body_imu_bridge::convert_imu(source, "base_link", result));
  EXPECT_NEAR(result.orientation.x, 0.005932, 1e-6);
  EXPECT_NEAR(result.orientation.y, 0.001860, 1e-6);
  EXPECT_NEAR(result.orientation.z, 0.433754, 1e-6);
  EXPECT_NEAR(result.orientation.w, 0.901010, 1e-6);
}

TEST(ImuConversion, RejectsIncompleteOrNonFiniteSamples)
{
  attitude_data::AttitudeData source;
  sensor_msgs::msg::Imu result;
  EXPECT_FALSE(roamerx_body_imu_bridge::convert_imu(source, "base_link", result));
  source.set_timestamp(1795460000000000000ULL);
  source.mutable_acc()->set_x(std::numeric_limits<float>::quiet_NaN());
  source.mutable_gyro()->set_z(0.0F);
  EXPECT_FALSE(roamerx_body_imu_bridge::convert_imu(source, "base_link", result));
}

TEST(ImuConversion, MarksMissingOrientationUnknown)
{
  attitude_data::AttitudeData source;
  source.set_timestamp(1795460000000000000ULL);
  source.mutable_acc()->set_z(9.81F);
  source.mutable_gyro()->set_z(0.0F);
  sensor_msgs::msg::Imu result;
  ASSERT_TRUE(roamerx_body_imu_bridge::convert_imu(source, "base_link", result));
  EXPECT_DOUBLE_EQ(result.orientation_covariance[0], -1.0);
}
