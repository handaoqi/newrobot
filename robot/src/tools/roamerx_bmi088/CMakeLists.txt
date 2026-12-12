cmake_minimum_required(VERSION 3.16)
project(roamerx_bmi088)

set(CMAKE_CXX_STANDARD 17)
find_package(ament_cmake REQUIRED)
find_package(rclcpp REQUIRED)
find_package(sensor_msgs REQUIRED)

add_executable(bmi088_publisher src/bmi088_publisher.cpp)
target_include_directories(bmi088_publisher PRIVATE include)
ament_target_dependencies(bmi088_publisher rclcpp sensor_msgs)
install(TARGETS bmi088_publisher DESTINATION lib/${PROJECT_NAME})
install(DIRECTORY config DESTINATION share/${PROJECT_NAME})

if(BUILD_TESTING)
  find_package(ament_cmake_gtest REQUIRED)
  ament_add_gtest(calibration_test test/calibration_test.cpp)
  target_include_directories(calibration_test PRIVATE include)
endif()

ament_package()
