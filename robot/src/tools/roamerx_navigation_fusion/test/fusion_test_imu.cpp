#include <chrono>
#include <cstdlib>
#include <cmath>
#include <memory>
#include <string>
#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/imu.hpp>

class SyntheticImu : public rclcpp::Node {
public:
  SyntheticImu() : Node("isolated_synthetic_body_imu") {
    publisher_ = create_publisher<sensor_msgs::msg::Imu>("/imu/body", rclcpp::SensorDataQoS().keep_last(2000));
    stamp_ = get_clock()->now().nanoseconds();
    timer_ = create_wall_timer(std::chrono::milliseconds(1), [this]() {
      const auto now = get_clock()->now().nanoseconds();
      // Preserve acquisition time through occasional scheduler delays.
      while (stamp_ <= now) {
        sensor_msgs::msg::Imu sample;
        sample.header.stamp = rclcpp::Time(stamp_);
        sample.header.frame_id = "base_link";
        sample.orientation.w = 1.;
        // Match the real sensor's gravity bias and stationary vibration.
        const double phase=2*M_PI*20*(stamp_%1000000000)/1e9;
        sample.linear_acceleration.z = 9.80665+.17+.2*std::sin(phase);
        sample.angular_velocity.z = .003;
        publisher_->publish(sample);
        stamp_ += 1000000;
      }
    });
  }
private:
  int64_t stamp_;
  rclcpp::Publisher<sensor_msgs::msg::Imu>::SharedPtr publisher_;
  rclcpp::TimerBase::SharedPtr timer_;
};

int main(int argc,char ** argv) {
  const auto domain=std::getenv("ROS_DOMAIN_ID");
  const auto enabled=std::getenv("ROAMERX_RUN_ROS_INTEGRATION");
  const auto rmw=std::getenv("RMW_IMPLEMENTATION");
  const auto local=std::getenv("ROS_LOCALHOST_ONLY");
  if (!domain || std::string(domain)!="124" || !enabled || std::string(enabled)!="1" ||
      !rmw || std::string(rmw)!="rmw_fastrtps_cpp" || !local || std::string(local)!="1") return 2;
  rclcpp::init(argc,argv);
  rclcpp::spin(std::make_shared<SyntheticImu>());
  rclcpp::shutdown();
}
