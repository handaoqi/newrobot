#include <array>
#include <cerrno>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <cstring>
#include <fcntl.h>
#include <fstream>
#include <memory>
#include <stdexcept>
#include <string>
#include <unistd.h>

#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/imu.hpp>
#include "roamerx_bmi088/calibration.hpp"

namespace
{
double read_number(const std::string & path)
{
  std::ifstream input(path);
  double value;
  if (!(input >> value)) {
    throw std::runtime_error("Cannot read " + path);
  }
  return value;
}

class RawChannel
{
public:
  explicit RawChannel(const std::string & path) : fd_(open(path.c_str(), O_RDONLY))
  {
    if (fd_ < 0) {
      throw std::runtime_error("Cannot open " + path + ": " + std::strerror(errno));
    }
  }
  ~RawChannel() {close(fd_);}
  RawChannel(const RawChannel &) = delete;
  RawChannel & operator=(const RawChannel &) = delete;

  int read() const
  {
    char buffer[64];
    const auto size = pread(fd_, buffer, sizeof(buffer) - 1, 0);
    if (size <= 0) {
      throw std::runtime_error("BMI088 channel read failed: " + std::string(std::strerror(errno)));
    }
    buffer[size] = '\0';
    char * end;
    const long value = std::strtol(buffer, &end, 10);
    if (end == buffer || value < -32768 || value > 32767) {
      throw std::runtime_error("Invalid BMI088 raw sample");
    }
    return static_cast<int>(value);
  }

private:
  int fd_;
};

class Bmi088Publisher : public rclcpp::Node
{
public:
  Bmi088Publisher() : Node("bmi088_publisher")
  {
    const auto accel = declare_parameter<std::string>("accel_device", "iio:device0");
    const auto gyro = declare_parameter<std::string>("gyro_device", "iio:device2");
    const auto base = std::string("/sys/bus/iio/devices/");
    const auto accel_path = base + accel + "/";
    const auto gyro_path = base + gyro + "/";
    const auto topic = declare_parameter<std::string>("topic", "/imu/bmi088");
    const auto frame = declare_parameter<std::string>("frame_id", "bmi088_link");
    const auto rate = declare_parameter<double>("publish_rate", 800.0);
    const double accel_rate = read_number(accel_path + "in_accel_sampling_frequency");
    const double gyro_rate = read_number(gyro_path + "in_anglvel_sampling_frequency");
    if (!std::isfinite(rate) || rate <= 0 || rate > accel_rate || rate > gyro_rate) {
      throw std::runtime_error("Publish rate must not exceed either sensor's sampling rate");
    }
    const double exposed_accel_scale = read_number(accel_path + "in_accel_scale");
    // This RK3588 kernel exposes the 6g accelerometer scale 100 times too large.
    // The root-owned setup verifies ACC_RANGE=0x01; use the physical 6g scale.
    constexpr double accel_scale = 6.0 * 9.80665 / 32768.0;
    if (std::abs(exposed_accel_scale - 0.179443359) > 1e-8) {
      throw std::runtime_error("Unexpected RK3588 BMI088 accelerometer scale; verify 6g range");
    }
    gyro_scale_ = read_number(gyro_path + "in_anglvel_scale");
    const auto calibration_source = declare_parameter<std::string>("calibration.source", "generic_defaults");
    const bool intrinsics_calibrated = declare_parameter<bool>("calibration.intrinsics_calibrated", false);
    declare_parameter<bool>("calibration.temperature_calibrated", false);
    accel_calibration_ = roamerx_bmi088::AxisCalibration(
      declare_parameter<std::vector<double>>("calibration.accel_bias", roamerx_bmi088::zero_bias),
      declare_parameter<std::vector<double>>("calibration.accel_matrix", roamerx_bmi088::identity_matrix),
      "calibration.accel");
    gyro_calibration_ = roamerx_bmi088::AxisCalibration(
      declare_parameter<std::vector<double>>("calibration.gyro_bias", roamerx_bmi088::zero_bias),
      declare_parameter<std::vector<double>>("calibration.gyro_matrix", roamerx_bmi088::identity_matrix),
      "calibration.gyro");
    const auto accel_variance = roamerx_bmi088::variances(
      declare_parameter<std::vector<double>>("covariance.accel_stddev", {0.1, 0.1, 0.1}),
      "covariance.accel_stddev");
    const auto gyro_variance = roamerx_bmi088::variances(
      declare_parameter<std::vector<double>>("covariance.gyro_stddev", {0.01, 0.01, 0.01}),
      "covariance.gyro_stddev");
    declare_parameter<double>("reference.temperature_c", 25.0);
    declare_parameter<std::vector<double>>("reference.accel_noise_density_ug_sqrt_hz", {160.0, 160.0, 190.0});
    declare_parameter<double>("reference.gyro_noise_density_dps_sqrt_hz", 0.014);
    declare_parameter<double>("reference.accel_zero_offset_mg", 20.0);
    declare_parameter<double>("reference.gyro_zero_offset_dps", 1.0);
    declare_parameter<double>("reference.accel_offset_temp_drift_mg_per_k", 0.2);
    declare_parameter<double>("reference.gyro_offset_temp_drift_dps_per_k", 0.015);
    const bool mounting_calibrated = declare_parameter<bool>("mounting.calibrated", false);
    declare_parameter<std::string>("mounting.parent_frame", "base_link");
    roamerx_bmi088::finite_array<3>(
      declare_parameter<std::vector<double>>("mounting.translation_m", roamerx_bmi088::zero_bias),
      "mounting.translation_m");
    roamerx_bmi088::finite_array<3>(
      declare_parameter<std::vector<double>>("mounting.rotation_rpy_rad", roamerx_bmi088::zero_bias),
      "mounting.rotation_rpy_rad");
    for (size_t axis = 0; axis < 3; ++axis) {
      message_.linear_acceleration_covariance[axis * 4] = accel_variance[axis];
      message_.angular_velocity_covariance[axis * 4] = gyro_variance[axis];
    }
    for (size_t axis = 0; axis < 3; ++axis) {
      const std::string name(1, "xyz"[axis]);
      channels_[axis] = std::make_unique<RawChannel>(accel_path + "in_accel_" + name + "_raw");
      channels_[axis + 3] = std::make_unique<RawChannel>(gyro_path + "in_anglvel_" + name + "_raw");
    }
    publisher_ = create_publisher<sensor_msgs::msg::Imu>(topic, rclcpp::SensorDataQoS().keep_last(1000));
    message_.header.frame_id = frame;
    message_.orientation_covariance[0] = -1.0;
    started_ = std::chrono::steady_clock::now();
    timer_ = create_wall_timer(
      std::chrono::nanoseconds(static_cast<int64_t>(1e9 / rate)), [this]() {
        try {
          const auto start = now();
          std::array<int, 6> raw;
          for (size_t axis = 0; axis < raw.size(); ++axis) {
            raw[axis] = channels_[axis]->read();
          }
          const auto finish = now();
          message_.header.stamp = rclcpp::Time(start.nanoseconds() +
            (finish.nanoseconds() - start.nanoseconds()) / 2, get_clock()->get_clock_type());
          const auto acceleration = accel_calibration_.apply(
            {raw[0] * accel_scale, raw[1] * accel_scale, raw[2] * accel_scale});
          const auto angular_velocity = gyro_calibration_.apply(
            {raw[3] * gyro_scale_, raw[4] * gyro_scale_, raw[5] * gyro_scale_});
          message_.linear_acceleration.x = acceleration[0];
          message_.linear_acceleration.y = acceleration[1];
          message_.linear_acceleration.z = acceleration[2];
          message_.angular_velocity.x = angular_velocity[0];
          message_.angular_velocity.y = angular_velocity[1];
          message_.angular_velocity.z = angular_velocity[2];
          publisher_->publish(message_);
          ++published_;
        } catch (const std::exception & error) {
          RCLCPP_ERROR_THROTTLE(get_logger(), *get_clock(), 5000, "%s", error.what());
          ++failed_;
        }
      });
    status_timer_ = create_wall_timer(std::chrono::seconds(5), [this]() {
      const auto elapsed = std::chrono::duration<double>(std::chrono::steady_clock::now() - started_).count();
      RCLCPP_INFO(get_logger(), "published=%lu mean_hz=%.1f failed=%lu",
        published_, published_ / elapsed, failed_);
    });
    RCLCPP_INFO(get_logger(),
      "BMI088 accel=6g/%.0fHz gyro=%.0fHz scale=%.9f rad/s/LSB publish=%.0fHz topic=%s frame=%s",
      accel_rate, gyro_rate, gyro_scale_, rate, topic.c_str(), frame.c_str());
    RCLCPP_INFO(get_logger(), "calibration_source=%s intrinsics_calibrated=%s mounting_calibrated=%s",
      calibration_source.c_str(), intrinsics_calibrated ? "true" : "false", mounting_calibrated ? "true" : "false");
    if (!intrinsics_calibrated || !mounting_calibrated) {
      RCLCPP_WARN(get_logger(), "Using provisional parameters; mounting placeholders are not applied to native sensor output");
    }
    parameter_callback_ = add_on_set_parameters_callback(
      [](const std::vector<rclcpp::Parameter> & parameters) {
        rcl_interfaces::msg::SetParametersResult result;
        result.successful = std::all_of(parameters.begin(), parameters.end(),
          [](const rclcpp::Parameter & parameter) {return parameter.get_name() == "use_sim_time";});
        if (!result.successful) {
          result.reason = "BMI088 parameters are startup-only; edit bmi088.yaml and restart the service";
        }
        return result;
      });
  }

private:
  std::array<std::unique_ptr<RawChannel>, 6> channels_;
  double gyro_scale_{};
  roamerx_bmi088::AxisCalibration accel_calibration_, gyro_calibration_;
  sensor_msgs::msg::Imu message_;
  rclcpp::Publisher<sensor_msgs::msg::Imu>::SharedPtr publisher_;
  rclcpp::TimerBase::SharedPtr timer_, status_timer_;
  rclcpp::node_interfaces::OnSetParametersCallbackHandle::SharedPtr parameter_callback_;
  std::chrono::steady_clock::time_point started_;
  uint64_t published_{0}, failed_{0};
};
}

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  try {
    rclcpp::spin(std::make_shared<Bmi088Publisher>());
  } catch (const std::exception & error) {
    RCLCPP_FATAL(rclcpp::get_logger("bmi088_publisher"), "%s", error.what());
    rclcpp::shutdown();
    return 1;
  }
  rclcpp::shutdown();
  return 0;
}
