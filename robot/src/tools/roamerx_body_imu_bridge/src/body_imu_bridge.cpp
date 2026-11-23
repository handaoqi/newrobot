#include <atomic>
#include <chrono>
#include <cstdint>
#include <memory>
#include <mutex>
#include <string>

#include <ecal/ecal.h>
#include <ecal/msg/protobuf/subscriber.h>
#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/imu.hpp>

#include "roamerx_body_imu_bridge/imu_conversion.hpp"
#include "roamerx_body_imu_bridge/imu_window.hpp"

class BodyImuBridge : public rclcpp::Node
{
public:
  BodyImuBridge() : Node("body_imu_bridge")
  {
    const auto input = declare_parameter<std::string>("source_topic", "attitude_data");
    const auto output = declare_parameter<std::string>("output_topic", "/imu/body");
    frame_ = declare_parameter<std::string>("frame_id", "base_link");
    publisher_ = create_publisher<sensor_msgs::msg::Imu>(output, rclcpp::SensorDataQoS().keep_last(1000));
    window_publisher_ = create_publisher<sensor_msgs::msg::Imu>(
      output + "/windowed", rclcpp::SensorDataQoS().keep_last(200));
    subscriber_.Create(input);
    subscriber_.AddReceiveCallback(
      [this](const char *, const attitude_data::AttitudeData & data, long long, long long, long long) {
        std::lock_guard<std::mutex> lock(receive_mutex_);
        sensor_msgs::msg::Imu message;
        if (!roamerx_body_imu_bridge::convert_imu(data, frame_, message)) {
          ++invalid_;
          return;
        }
        const auto previous = last_timestamp_.load();
        if (previous != 0 && data.timestamp() <= previous) {
          ++invalid_;
          return;
        }
        publisher_->publish(message);
        sensor_msgs::msg::Imu windowed;
        if (window_.add(message, windowed)) {
          window_publisher_->publish(windowed);
        }
        last_timestamp_.store(data.timestamp());
        ++published_;
      });
    last_report_ = std::chrono::steady_clock::now();
    timer_ = create_wall_timer(std::chrono::seconds(5), [this]() { report(); });
    RCLCPP_INFO(get_logger(), "Forwarding eCAL %s to %s frame=%s; one ROS message per source sample",
      input.c_str(), output.c_str(), frame_.c_str());
  }

  ~BodyImuBridge() override
  {
    subscriber_.RemReceiveCallback();
    subscriber_.Destroy();
  }

private:
  void report()
  {
    const auto now = std::chrono::steady_clock::now();
    const auto count = published_.load();
    const auto stamp = last_timestamp_.load();
    const double elapsed = std::chrono::duration<double>(now - last_report_).count();
    const double receive_hz = static_cast<double>(count - last_count_) / elapsed;
    const double source_hz = last_source_stamp_ != 0 && stamp > last_source_stamp_ ?
      static_cast<double>(count - last_count_) * 1e9 / static_cast<double>(stamp - last_source_stamp_) : 0.0;
    RCLCPP_INFO(get_logger(), "published=%lu receive_hz=%.1f source_hz=%.1f invalid=%lu source_stamp_ns=%lu",
      static_cast<unsigned long>(count), receive_hz, source_hz,
      static_cast<unsigned long>(invalid_.load()), static_cast<unsigned long>(stamp));
    last_report_ = now;
    last_count_ = count;
    last_source_stamp_ = stamp;
  }

  std::string frame_;
  rclcpp::Publisher<sensor_msgs::msg::Imu>::SharedPtr publisher_;
  rclcpp::Publisher<sensor_msgs::msg::Imu>::SharedPtr window_publisher_;
  roamerx_body_imu_bridge::ImuWindow window_;
  eCAL::protobuf::CSubscriber<attitude_data::AttitudeData> subscriber_;
  rclcpp::TimerBase::SharedPtr timer_;
  std::atomic<uint64_t> published_{0};
  std::atomic<uint64_t> invalid_{0};
  std::atomic<uint64_t> last_timestamp_{0};
  std::mutex receive_mutex_;
  uint64_t last_count_{0};
  uint64_t last_source_stamp_{0};
  std::chrono::steady_clock::time_point last_report_;
};

int main(int argc, char ** argv)
{
  rclcpp::init(argc, argv);
  eCAL::Initialize(argc, argv, "roamerx_body_imu_bridge");
  {
    auto node = std::make_shared<BodyImuBridge>();
    rclcpp::spin(node);
  }
  eCAL::Finalize();
  rclcpp::shutdown();
  return 0;
}
