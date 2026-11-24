#include <algorithm>
#include <chrono>
#include <cmath>
#include <deque>
#include <map>
#include <memory>
#include <set>
#include <string>
#include <vector>

#include <gtsam/inference/Symbol.h>
#include <gtsam/base/numericalDerivative.h>
#include <gtsam/navigation/CombinedImuFactor.h>
#include <gtsam/nonlinear/NonlinearFactor.h>
#include <gtsam/slam/PriorFactor.h>
#include <gtsam_unstable/nonlinear/IncrementalFixedLagSmoother.h>
#include <geometry_msgs/msg/transform_stamped.hpp>
#include <nav_msgs/msg/odometry.hpp>
#include <nlohmann/json.hpp>
#include <rclcpp/rclcpp.hpp>
#include <sensor_msgs/msg/imu.hpp>
#include <std_msgs/msg/string.hpp>
#include <std_srvs/srv/trigger.hpp>

#include "roamerx_navigation_fusion/fusion_math.hpp"

using Json = nlohmann::json;
using gtsam::symbol_shorthand::X;
using gtsam::symbol_shorthand::V;
using gtsam::symbol_shorthand::B;
using roamerx_navigation_fusion::PlanarObservation;
using roamerx_navigation_fusion::wrap;

// A planar map observation constrains only measured axes, never roll/pitch/Z.
class PlanarFactor : public gtsam::NoiseModelFactor1<gtsam::Pose3> {
public:
  PlanarFactor(gtsam::Key key, const PlanarObservation & observation)
    : NoiseModelFactor1(gtsam::noiseModel::Robust::Create(
        gtsam::noiseModel::mEstimator::Huber::Create(1.345),
        gtsam::noiseModel::Gaussian::Covariance(observation.covariance)), key),
      value_(observation.value) {}
  gtsam::Vector evaluateError(const gtsam::Pose3 & pose,
      boost::optional<gtsam::Matrix &> h = boost::none) const override {
    const auto fn = [this](const gtsam::Pose3 & p) -> gtsam::Vector3 {
      return {p.x()-value_.x(), p.y()-value_.y(), wrap(p.rotation().yaw()-value_.z())};
    };
    if (h) *h = gtsam::numericalDerivative11<gtsam::Vector3, gtsam::Pose3>(fn, pose);
    return fn(pose);
  }
private:
  gtsam::Vector3 value_;
};

struct Observation {
  std::string source, id;
  double stamp{0};
  gtsam::Point3 position;
  double yaw{0};
  bool heading{false}, antenna{false};
  Eigen::Matrix3d covariance;
};

class NavigationFusion : public rclcpp::Node {
public:
  NavigationFusion() : Node("navigation_fusion") {
    auto p = gtsam::PreintegrationCombinedParams::MakeSharedU(9.80665);
    p->accelerometerCovariance = gtsam::I_3x3*std::pow(declare_parameter("acceleration_noise", .05), 2);
    p->gyroscopeCovariance = gtsam::I_3x3*std::pow(declare_parameter("gyro_noise", .005), 2);
    p->integrationCovariance = gtsam::I_3x3*1e-8;
    p->biasAccCovariance = gtsam::I_3x3*1e-6;
    p->biasOmegaCovariance = gtsam::I_3x3*1e-8;
    p->biasAccOmegaInt = gtsam::Matrix6::Zero();
    p->biasAccOmegaInt.diagonal() << .0025, .0025, .0025, .000025, .000025, .000025;
    params_ = p;
    inertial_max_seconds_ = declare_parameter("inertial_max_seconds", 10.);
    inertial_max_distance_m_ = declare_parameter("inertial_max_distance_m", 10.);
    inertial_max_xy_sigma_m_ = declare_parameter("inertial_max_xy_sigma_m", .30);
    if (!std::isfinite(inertial_max_seconds_) || inertial_max_seconds_ <= 0 ||
        !std::isfinite(inertial_max_distance_m_) || inertial_max_distance_m_ <= 0 ||
        !std::isfinite(inertial_max_xy_sigma_m_) || inertial_max_xy_sigma_m_ <= 0)
      throw std::invalid_argument("Inertial window limits must be finite and positive");
    const auto lever = declare_parameter<std::vector<double>>("gnss_lever_arm_base", {-.05, 0., .15});
    if (lever.size() != 3) throw std::invalid_argument("gnss_lever_arm_base needs XYZ");
    lever_ = gtsam::Vector3(lever[0], lever[1], lever[2]);
    odom_pub_ = create_publisher<nav_msgs::msg::Odometry>("/odom/navigation_fused", 20);
    local_pub_ = create_publisher<nav_msgs::msg::Odometry>("/odom/navigation_local", 20);
    transform_pub_ = create_publisher<geometry_msgs::msg::TransformStamped>("/navigation/map_to_odom", 20);
    status_pub_ = create_publisher<std_msgs::msg::String>("/navigation/automatic_status", 10);
    imu_sub_ = create_subscription<sensor_msgs::msg::Imu>("/imu/body",
      rclcpp::SensorDataQoS().keep_last(2000), [this](sensor_msgs::msg::Imu::ConstSharedPtr m) { receiveImu(*m); });
    clock_sub_ = create_subscription<std_msgs::msg::String>("/navigation/clock_mapping", 10,
      [this](std_msgs::msg::String::ConstSharedPtr m) { receiveClock(m->data); });
    observation_sub_ = create_subscription<std_msgs::msg::String>("/navigation/observations", 100,
      [this](std_msgs::msg::String::ConstSharedPtr m) { receiveObservation(m->data); });
    policy_sub_ = create_subscription<std_msgs::msg::String>("/navigation/automatic_policy", 10,
      [this](std_msgs::msg::String::ConstSharedPtr m) { receivePolicy(m->data); });
    for (const std::string source : {"rtk", "lio", "real"}) {
      source_subs_.push_back(create_subscription<std_msgs::msg::String>("/navigation/sources/"+source, 10,
        [this,source](std_msgs::msg::String::ConstSharedPtr m) {
          try { source_health_[source]=Json::parse(m->data); } catch (const std::exception &) { }
        }));
    }
    reset_service_ = create_service<std_srvs::srv::Trigger>("/navigation/reset_fusion",
      [this](std::shared_ptr<std_srvs::srv::Trigger::Request>,
             std::shared_ptr<std_srvs::srv::Trigger::Response> response) {
        reset("reset_requested"); response->success = true;
      });
    timer_ = create_wall_timer(std::chrono::milliseconds(100), [this]() { report(); });
    reset("waiting_policy_and_clock");
  }

private:
  double nowSeconds() { return get_clock()->now().seconds(); }
  void resetCalibration() {
    calibration_count_=0; calibration_start_=0;
    acc_bias_sum_.setZero(); gyro_bias_sum_.setZero();
    acc_m2_.setZero(); gyro_m2_.setZero();
  }
  void reset(const std::string & reason) {
    if (initialized_) RCLCPP_WARN(get_logger(), "Resetting navigation fusion: %s (IMU age %.6fs, interval %.6fs, max optimization %.6fs)",
      reason.c_str(), imu_age_, imu_interval_, max_optimization_seconds_);
    last_reset_reason_=reason;
    initialized_ = false;
    smoother_.reset(); preintegration_.reset();
    observations_.clear(); latest_.clear(); used_.clear(); keys_.clear();
    resetCalibration(); last_imu_ = 0;
    selector_ = {}; phase_ = "initializing"; reason_ = reason;
    conflict_ = false; stable_since_ = 0; stable_ids_.clear(); last_observation_id_.clear();
    position_since_=0; position_ids_.clear(); position_ready_=false; position_within_=false;
    last_output_ = 0; fused_sources_.clear();
    pending_anchor_.clear(); handoff_ack_.clear();
    last_anchor_ = 0; last_correction_ = 0; ++generation_;
    inertial_window_.reset(0);
  }

  void receiveClock(const std::string & text) {
    try {
      const auto next = Json::parse(text);
      if (next.at("valid") != true) { clock_valid_ = false; reason_ = next.value("reason", "clock_invalid"); return; }
      const int generation = next.at("generation").get<int>();
      if (clock_valid_ && generation != clock_generation_) reset("clock_generation_changed");
      clock_generation_ = generation;
      offset_ = next.at("offsets").at("rk_utc").get<double>();
      clock_updated_ = next.at("updated").get<double>();
      const double error = next.at("error").get<double>();
      clock_valid_ = std::isfinite(offset_) && std::isfinite(error) && error >= 0 && error <= .005;
    } catch (const std::exception &) { clock_valid_ = false; }
  }

  void receivePolicy(const std::string & text) {
    try {
      const auto next = Json::parse(text);
      if (next.value("strategy", "legacy") != "imu_waypoint_auto" || !next.value("enabled", false)) {
        policy_valid_ = false; return;
      }
      const std::string version = next.at("map_version").get<std::string>();
      const std::string task = next.at("task_id").get<std::string>();
      if (version.empty() || task.empty()) throw std::invalid_argument("map/task identity missing");
      if (version != map_version_ || task != task_) {
        reset("map_or_task_changed"); map_version_ = version; task_ = task;
      }
      const std::string goal = next.at("waypoint_id").get<std::string>();
      if (goal != goal_) {
        goal_ = goal; phase_ = "cruise"; stable_since_ = 0; stable_ids_.clear();
        position_since_=0; position_ids_.clear(); position_ready_=false; position_within_=false;
      }
      goal_x_ = next.at("target_x").get<double>(); goal_y_ = next.at("target_y").get<double>();
      goal_yaw_ = next.value("target_yaw", 0.);
      require_yaw_ = next.value("require_yaw", false);
      stop_ = next.value("stop", true);
      tolerance_ = next.value("docking", false) ? .08 : .15;
      stationary_policy_ = next.value("phase", "moving") == "stationary";
      handoff_ack_ = next.value("anchor_handoff_ack", "");
      lease_ = nowSeconds()+std::clamp(next.value("lease_seconds", 1.5), .1, 2.);
      policy_valid_ = std::isfinite(goal_x_) && std::isfinite(goal_y_) && std::isfinite(goal_yaw_);
    } catch (const std::exception &) { policy_valid_ = false; }
  }

  void receiveObservation(const std::string & text) {
    try {
      const auto item = Json::parse(text);
      if (!clock_valid_ || item.at("clock_generation").get<int>() != clock_generation_ ||
          item.at("map_version").get<std::string>() != map_version_) return;
      Observation o;
      o.source = item.at("source"); o.id = item.at("id"); o.stamp = item.at("stamp");
      if (o.source != "rtk" && o.source != "lio" && o.source != "real") return;
      const Json expected = o.source == "rtk" ? Json::array({"gnss"}) :
        o.source == "lio" ? Json::array({"lidar", "lidar_imu", "lidar_map"}) :
        Json::array({"rgb", "depth", "visual_map"});
      if (item.at("inputs") != expected || used_.count(o.id)) return;
      const auto p = item.at("position").get<std::vector<double>>();
      const auto covariance = item.at("covariance").get<std::vector<double>>();
      if (p.size() != 3 || covariance.size() != 9) return;
      o.position = {p[0], p[1], p[2]};
      o.heading = !item.at("yaw").is_null();
      o.yaw = o.heading ? item.at("yaw").get<double>() : 0;
      o.antenna = item.value("antenna", false);
      if (o.antenna != (o.source == "rtk")) return;
      for (int i = 0; i < 3; ++i) for (int j = 0; j < 3; ++j) o.covariance(i,j) = covariance[3*i+j];
      if (!o.position.allFinite() || !std::isfinite(o.yaw) ||
          !roamerx_navigation_fusion::validCovariance(o.covariance)) return;
      const double age = nowSeconds()-o.stamp;
      if (!std::isfinite(age) || age < -.005 || age > (o.source == "rtk" ? .5 : .3)) return;
      if (latest_.count(o.source) && o.stamp <= latest_[o.source].stamp) return;
      latest_[o.source] = o;
      observations_.push_back(o);
      while (observations_.size() > 200) observations_.pop_front();
    } catch (const std::exception &) { }
  }

  bool prerequisites(double now) const {
    return policy_valid_ && now <= lease_ && clock_valid_ && now-clock_updated_ <= 5 && now-clock_updated_ >= -.005;
  }

  std::map<std::string, double> scores(double stamp) const {
    std::map<std::string, double> result;
    for (const auto & [name, o] : latest_) {
      if (stamp-o.stamp < -.03 || stamp-o.stamp > (name == "rtk" ? .5 : .3)) continue;
      if (require_yaw_ && !o.heading) continue;
      result[name] = std::sqrt(o.covariance.topLeftCorner<2,2>().eigenvalues().real().maxCoeff())+
        (require_yaw_ ? .5*std::sqrt(o.covariance(2,2)) : 0.);
    }
    return result;
  }

  PlanarObservation planar(const Observation & o, const gtsam::Pose3 & prediction) const {
    PlanarObservation result;
    const double yaw = o.heading ? o.yaw : prediction.rotation().yaw();
    const gtsam::Vector3 body = o.position-(o.antenna ? gtsam::Rot3::Rz(yaw).rotate(lever_) : gtsam::Vector3::Zero());
    result.value = {body.x(), body.y(), yaw}; result.covariance = o.covariance;
    if (o.antenna) {
      const double lever_sigma = lever_.head<2>().norm()*std::sqrt(std::min(o.covariance(2,2), 1.));
      result.covariance(0,0) += lever_sigma*lever_sigma;
      result.covariance(1,1) += lever_sigma*lever_sigma;
    }
    if (!o.heading) result.covariance(2,2) = 1e6;
    return result;
  }

  void initialize(const sensor_msgs::msg::Imu & m, double stamp) {
    const auto available = scores(nowSeconds());
    std::string best;
    double score = 1e9;
    for (const auto & [name, value] : available) if (latest_[name].heading && value < score) { best = name; score = value; }
    if (best.empty()) { reason_ = "waiting_map_anchor_with_heading"; return; }
    const auto & o = latest_[best];
    const gtsam::Rot3 body_rotation = gtsam::Rot3::Quaternion(m.orientation.w, m.orientation.x, m.orientation.y, m.orientation.z);
    const auto rpy = body_rotation.rpy();
    const auto rotation = gtsam::Rot3::RzRyRx(rpy.x(), rpy.y(), o.yaw);
    const gtsam::Vector3 position = o.position-(o.antenna ? rotation.rotate(lever_) : gtsam::Vector3::Zero());
    state_ = gtsam::NavState(gtsam::Pose3(rotation, position), gtsam::Vector3::Zero());
    local_state_ = gtsam::NavState(gtsam::Pose3(rotation, gtsam::Point3::Zero()), gtsam::Vector3::Zero());
    bias_ = gtsam::imuBias::ConstantBias(acc_bias_sum_/calibration_count_, gyro_bias_sum_/calibration_count_);
    gtsam::ISAM2Params smoothing;
    smoothing.findUnusedFactorSlots = true;
    // QR handles the large uncertainty contrast when absolute anchors return.
    smoothing.factorization = gtsam::ISAM2Params::QR;
    smoother_ = std::make_unique<gtsam::IncrementalFixedLagSmoother>(5., smoothing);
    preintegration_ = std::make_unique<gtsam::PreintegratedCombinedMeasurements>(params_, bias_);
    gtsam::NonlinearFactorGraph graph;
    graph.add(gtsam::PriorFactor<gtsam::Pose3>(X(0), state_.pose(),
      gtsam::noiseModel::Diagonal::Sigmas((gtsam::Vector6() << .03, .03,
        std::sqrt(o.covariance(2,2)), std::sqrt(o.covariance(0,0)), std::sqrt(o.covariance(1,1)), .1).finished())));
    graph.add(gtsam::PriorFactor<gtsam::Vector3>(V(0), state_.velocity(), gtsam::noiseModel::Isotropic::Sigma(3, .02)));
    graph.add(gtsam::PriorFactor<gtsam::imuBias::ConstantBias>(B(0), bias_,
      gtsam::noiseModel::Diagonal::Sigmas((gtsam::Vector6() << .05, .05, .05, .005, .005, .005).finished())));
    gtsam::Values values;
    values.insert(X(0), state_.pose()); values.insert(V(0), state_.velocity()); values.insert(B(0), bias_);
    smoother_->update(graph, values, {{X(0),stamp}, {V(0),stamp}, {B(0),stamp}});
    index_ = 0; key_stamp_ = stamp; last_anchor_ = stamp; last_correction_ = stamp;
    inertial_window_.reset(stamp);
    keys_.emplace_back(stamp, 0); used_.insert(o.id); selector_.selected = best; selector_.selected_at = stamp;
    initialized_ = true; reason_.clear(); phase_ = "cruise";
    pose_cov_ = smoother_->marginalCovariance(X(0));
  }

  void receiveImu(const sensor_msgs::msg::Imu & m) {
    const double now = nowSeconds();
    ++imu_received_;
    if (!prerequisites(now)) { reason_ = "policy_or_clock_unavailable"; return; }
    const double stamp = rclcpp::Time(m.header.stamp).seconds()+offset_;
    const double dt = stamp-last_imu_;
    imu_age_=now-stamp; imu_interval_=dt;
    if (!std::isfinite(stamp) || now-stamp < -.005 || now-stamp > .2) {
      if (initialized_) reset("imu_stale_or_future"); return;
    }
    if (last_imu_ != 0 && (dt <= 0 || dt > .02)) { reset("imu_gap_or_time_jump"); return; }
    last_imu_ = stamp;
    const gtsam::Vector3 acc(m.linear_acceleration.x, m.linear_acceleration.y, m.linear_acceleration.z);
    const gtsam::Vector3 gyro(m.angular_velocity.x, m.angular_velocity.y, m.angular_velocity.z);
    const double qnorm = std::sqrt(m.orientation.w*m.orientation.w+m.orientation.x*m.orientation.x+
      m.orientation.y*m.orientation.y+m.orientation.z*m.orientation.z);
    if (m.header.frame_id != "base_link" || !acc.allFinite() || !gyro.allFinite() ||
        m.orientation_covariance[0] < 0 || !std::isfinite(qnorm) || std::abs(qnorm-1) > .01) {
      reset("invalid_body_imu"); return;
    }
    try {
      if (!initialized_) {
        if (gyro.norm() > .05 || std::abs(acc.norm()-9.80665) > .5) {
          resetCalibration();
          reason_ = "stationary_calibration_required"; return;
        }
        if (!calibration_start_) calibration_start_ = stamp;
        auto orientation = gtsam::Rot3::Quaternion(m.orientation.w, m.orientation.x, m.orientation.y, m.orientation.z);
        const gtsam::Vector3 linear=acc-orientation.unrotate(gtsam::Vector3(0,0,9.80665));
        const gtsam::Vector3 acc_mean=calibration_count_ ? (acc_bias_sum_/calibration_count_).eval() : gtsam::Vector3::Zero();
        const gtsam::Vector3 gyro_mean=calibration_count_ ? (gyro_bias_sum_/calibration_count_).eval() : gtsam::Vector3::Zero();
        acc_bias_sum_+=linear; gyro_bias_sum_+=gyro; ++calibration_count_;
        acc_m2_+=(linear-acc_mean).cwiseProduct(linear-acc_bias_sum_/calibration_count_);
        gyro_m2_+=(gyro-gyro_mean).cwiseProduct(gyro-gyro_bias_sum_/calibration_count_);
        if (stamp-calibration_start_ >= 3 && calibration_count_ >= 2700) {
          if ((acc_m2_/(calibration_count_-1)).maxCoeff()>.05 ||
              (gyro_m2_/(calibration_count_-1)).maxCoeff()>.0004) {
            resetCalibration(); reason_="stationary_calibration_variance_exceeded";
          } else initialize(m, stamp);
        }
        return;
      }
      preintegration_->integrateMeasurement(acc, gyro, dt);
      gtsam::PreintegratedCombinedMeasurements step(params_, bias_);
      step.integrateMeasurement(acc, gyro, dt);
      local_state_ = step.predict(local_state_, bias_);
      last_gyro_ = gyro-bias_.gyroscope();
      if (stamp-key_stamp_ >= .05) optimize(stamp);
      const auto prediction = preintegration_->predict(state_, bias_);
      inertial_window_.advance(stamp, prediction.velocity().head<2>().norm());
      updatePhase(prediction, stamp);
      if (stamp-last_output_ >= .0099) { publish(prediction, stamp); last_output_ = stamp; }
    } catch (const std::exception & e) {
      RCLCPP_ERROR_THROTTLE(get_logger(), *get_clock(), 5000, "Fusion reset: %s", e.what());
      reset("optimizer_failure");
    }
  }

  void optimize(double stamp) {
    const auto optimization_start=std::chrono::steady_clock::now();
    const size_t previous = index_++;
    const auto prediction = preintegration_->predict(state_, bias_);
    gtsam::NonlinearFactorGraph graph;
    graph.add(gtsam::CombinedImuFactor(X(previous), V(previous), X(index_), V(index_),
      B(previous), B(index_), *preintegration_));
    gtsam::Values values;
    values.insert(X(index_), prediction.pose()); values.insert(V(index_), prediction.velocity()); values.insert(B(index_), bias_);
    keys_.emplace_back(stamp, index_);
    while (!keys_.empty() && stamp-keys_.front().first > 4.9) keys_.pop_front();
    const auto available = scores(nowSeconds());
    std::string best; double best_score = 1e9;
    for (const auto & [name, score] : available) if (score < best_score) { best=name; best_score=score; }
    const auto previous_anchor=selector_.selected;
    const auto proposed=best.empty() ? previous_anchor : selector_.update(best, best_score,
      available.count(selector_.selected) ? available.at(selector_.selected) : INFINITY, stamp);
    if (!proposed.empty() && proposed != previous_anchor) {
      selector_.selected=previous_anchor;
      if (pending_anchor_ != proposed) {
        pending_anchor_=proposed;
        handoff_id_=std::to_string(generation_)+":"+std::to_string(++handoff_generation_);
      }
    }
    if (!pending_anchor_.empty() && !available.count(pending_anchor_)) {
      pending_anchor_.clear(); handoff_id_.clear();
    }
    if (!pending_anchor_.empty() && handoff_ack_ == handoff_id_ &&
        prediction.velocity().head<2>().norm() < .02 && std::abs(last_gyro_.z()) < M_PI/180.) {
      selector_.selected=pending_anchor_; selector_.selected_at=stamp;
      pending_anchor_.clear(); handoff_id_.clear();
    }
    bool batch_conflict = false;
    std::map<size_t, std::vector<Observation>> batches;
    while (!observations_.empty()) {
      const auto o = observations_.front();
      if (o.stamp > stamp+.001) break;
      observations_.pop_front();
      if (used_.count(o.id) || stamp-o.stamp > .5 || o.stamp < keys_.front().first) continue;
      if (!pending_anchor_.empty()) continue;
      if (phase_ == "cruise" && stamp-last_correction_ < 1.) continue;
      if ((phase_ == "approach" || phase_ == "coarse_approach") && o.source != selector_.selected) continue;
      auto key = std::min_element(keys_.begin(), keys_.end(), [&](auto a, auto b) {
        return std::abs(a.first-o.stamp) < std::abs(b.first-o.stamp);
      });
      if (std::abs(key->first-o.stamp) > .03) continue;
      batches[key->second].push_back(o);
    }
    for (const auto & [key, observations] : batches) {
      const auto pose = key == index_ ? prediction.pose() : smoother_->calculateEstimate<gtsam::Pose3>(X(key));
      bool have = false;
      PlanarObservation composite;
      for (const auto & o : observations) {
        auto measured = planar(o, pose);
        // Include timestamp quantization and conservative map matching floors.
        measured.covariance(0,0) += .0004; measured.covariance(1,1) += .0004;
        if (o.heading) measured.covariance(2,2) += std::pow(.5*M_PI/180., 2);
        Eigen::Vector3d residual = measured.value-Eigen::Vector3d(pose.x(),pose.y(),pose.rotation().yaw());
        residual.z() = wrap(residual.z());
        Eigen::Matrix3d prior = Eigen::Matrix3d::Zero();
        prior(0,0)=pose_cov_(3,3); prior(1,1)=pose_cov_(4,4); prior(2,2)=pose_cov_(2,2);
        if ((residual.transpose()*(prior+measured.covariance).inverse()*residual)(0,0) > 16.27) {
          reason_ = "anchor_innovation_conflict"; batch_conflict = true; continue;
        }
        if (have) {
          Eigen::Vector3d difference = composite.value-measured.value;
          difference.z() = wrap(difference.z());
          if ((difference.transpose()*(composite.covariance+measured.covariance).inverse()*difference)(0,0) > 16.27) {
            batch_conflict = true; reason_ = "independent_sources_disagree"; break;
          }
          composite = roamerx_navigation_fusion::covarianceIntersection(composite, measured);
        } else { composite = measured; have = true; }
      }
      if (batch_conflict) conflict_ = true;
      if (have && !batch_conflict) {
        conflict_ = false;
        fused_sources_.clear();
        graph.add(boost::make_shared<PlanarFactor>(X(key), composite));
        for (const auto & o : observations) {
          used_.insert(o.id); fused_sources_.push_back(o.source); last_observation_id_ = o.id;
          last_anchor_ = std::max(last_anchor_, o.stamp);
        }
        last_correction_ = stamp;
        inertial_window_.reset(stamp);
      }
    }
    smoother_->update(graph, values, {{X(index_),stamp}, {V(index_),stamp}, {B(index_),stamp}});
    state_ = gtsam::NavState(smoother_->calculateEstimate<gtsam::Pose3>(X(index_)),
                            smoother_->calculateEstimate<gtsam::Vector3>(V(index_)));
    bias_ = smoother_->calculateEstimate<gtsam::imuBias::ConstantBias>(B(index_));
    pose_cov_ = smoother_->marginalCovariance(X(index_));
    preintegration_->resetIntegrationAndSetBias(bias_);
    key_stamp_ = stamp;
    // Observation ids are timestamped; retain only a bounded deduplication set.
    if (used_.size() > 2000) used_.clear();
    max_optimization_seconds_=std::max(max_optimization_seconds_,
      std::chrono::duration<double>(std::chrono::steady_clock::now()-optimization_start).count());
  }

  double xySigma() const {
    const auto rotation=state_.attitude().matrix();
    const Eigen::Matrix3d covariance=rotation*pose_cov_.bottomRightCorner<3,3>()*rotation.transpose();
    return std::sqrt(Eigen::SelfAdjointEigenSolver<Eigen::Matrix2d>(covariance.topLeftCorner<2,2>()).eigenvalues().maxCoeff());
  }
  bool ready(double now) const {
    return initialized_ && prerequisites(now) && now-last_imu_ <= .2 &&
      last_anchor_ > 0 && inertial_window_.within(now, inertial_max_seconds_, inertial_max_distance_m_) &&
      (phase_ == "cruise" || now-last_anchor_ <= 2.) &&
      xySigma() <= (phase_=="cruise" ? inertial_max_xy_sigma_m_ : .30) && !conflict_ && pending_anchor_.empty();
  }

  void updatePhase(const gtsam::NavState & prediction, double stamp) {
    if (!ready(nowSeconds())) {
      stable_since_=0; stable_ids_.clear(); position_since_=0; position_ids_.clear();
      position_ready_=false; position_within_=false; return;
    }
    if (!stop_) {
      phase_="cruise";
      stable_since_=0; stable_ids_.clear(); position_since_=0; position_ids_.clear();
      position_ready_=false; position_within_=false; return;
    }
    const double distance = std::hypot(prediction.position().x()-goal_x_, prediction.position().y()-goal_y_);
    const double speed = prediction.velocity().head<2>().norm();
    if (phase_ == "cruise" && distance <= std::max(2., speed*speed/(2*.3)+3*xySigma())) phase_="approach";
    if (phase_ == "approach") phase_="coarse_approach";
    if ((phase_ == "coarse_approach" && distance <= .5) || stationary_policy_) phase_="fine_stop";
    const double yaw_error = std::abs(wrap(prediction.attitude().yaw()-goal_yaw_));
    position_within_ = (phase_ == "fine_stop" || phase_ == "reached") && nowSeconds()-last_anchor_ <= .5 &&
      distance+2.448*xySigma() <= tolerance_;
    if (position_within_ && speed < .02) {
      if (!position_since_) position_since_=stamp;
      position_ids_.insert(last_observation_id_);
      position_ready_=stamp-position_since_>=1. && position_ids_.size()>=5;
    } else {
      position_since_=0; position_ids_.clear(); position_ready_=false;
    }
    const bool arrived = position_ready_ &&
      (!require_yaw_ || yaw_error+1.96*std::sqrt(pose_cov_(2,2)) <= 5*M_PI/180) &&
      speed < .02 && std::abs(last_gyro_.z()) < M_PI/180;
    if (!arrived) {
      if (phase_ == "reached") phase_="fine_stop";
      stable_since_=0; stable_ids_.clear(); return;
    }
    if (!stable_since_) stable_since_=stamp;
    stable_ids_.insert(last_observation_id_);
    if (stamp-stable_since_ >= 1. && stable_ids_.size() >= 5) phase_="reached";
  }

  void publish(const gtsam::NavState & prediction, double stamp) {
    nav_msgs::msg::Odometry output;
    output.header.stamp = rclcpp::Time(static_cast<int64_t>(stamp*1e9));
    output.header.frame_id = "map"; output.child_frame_id = "base_link";
    auto fillPose = [](auto & pose, const gtsam::Pose3 & value) {
      pose.position.x=value.x(); pose.position.y=value.y(); pose.position.z=value.z();
      const auto q=value.rotation().toQuaternion();
      pose.orientation.x=q.x(); pose.orientation.y=q.y(); pose.orientation.z=q.z(); pose.orientation.w=q.w();
    };
    fillPose(output.pose.pose, prediction.pose());
    const int order[6]={3,4,5,0,1,2};
    for (int i=0;i<6;++i) for (int j=0;j<6;++j) output.pose.covariance[6*i+j]=pose_cov_(order[i],order[j]);
    const auto velocity = prediction.attitude().unrotate(prediction.velocity());
    output.twist.twist.linear.x=velocity.x(); output.twist.twist.linear.y=velocity.y();
    output.twist.twist.angular.z=last_gyro_.z();
    auto local=output; local.header.frame_id="odom"; fillPose(local.pose.pose, local_state_.pose());
    local_pub_->publish(local);
    if (!ready(nowSeconds())) return;
    odom_pub_->publish(output);
    const auto correction = prediction.pose()*local_state_.pose().inverse();
    geometry_msgs::msg::TransformStamped transform;
    transform.header=output.header; transform.child_frame_id="odom";
    transform.transform.translation.x=correction.x(); transform.transform.translation.y=correction.y();
    const auto q=correction.rotation().toQuaternion();
    transform.transform.rotation.x=q.x(); transform.transform.rotation.y=q.y();
    transform.transform.rotation.z=q.z(); transform.transform.rotation.w=q.w();
    transform_pub_->publish(transform);
  }

  void report() {
    const double now = nowSeconds();
    Json status={{"strategy","imu_waypoint_auto"},{"ready",ready(now)},{"phase",ready(now)?phase_:"safe_hold"},
      {"reason",ready(now)?"":reason_},{"selected_anchor",selector_.selected},{"fused_sources",fused_sources_},
      {"map_version",map_version_},{"task_id",task_},{"waypoint_id",goal_},{"generation",generation_},
      {"clock_generation",clock_generation_},{"reported_at_unix",now},{"absolute_stable",ready(now)&&now-last_anchor_<=.5},
      {"last_observation_id",last_observation_id_},{"anchor_age_seconds",last_anchor_>0?now-last_anchor_:1e9},
      {"xy_sigma",initialized_?xySigma():1e9},{"yaw_sigma",initialized_?std::sqrt(pose_cov_(2,2)):1e9},
      {"arrival_ready",ready(now)&&phase_=="reached"}};
    status["calibration_samples"]=calibration_count_;
    status["last_reset_reason"]=last_reset_reason_;
    status["imu_samples_received"]=imu_received_;
    status["imu_age_seconds"]=imu_age_;
    status["imu_interval_seconds"]=imu_interval_;
    status["max_optimization_seconds"]=max_optimization_seconds_;
    const double inertial_elapsed=initialized_ ? inertial_window_.elapsed(now) : 0.;
    status["inertial_active"]=ready(now)&&phase_=="cruise"&&now-last_anchor_>.5;
    status["inertial_elapsed_seconds"]=inertial_elapsed;
    status["inertial_distance_m"]=inertial_window_.distance();
    status["inertial_max_seconds"]=inertial_max_seconds_;
    status["inertial_max_distance_m"]=inertial_max_distance_m_;
    status["inertial_max_xy_sigma_m"]=inertial_max_xy_sigma_m_;
    status["inertial_remaining_seconds"]=std::max(0., inertial_max_seconds_-inertial_elapsed);
    status["inertial_remaining_distance_m"]=std::max(0., inertial_max_distance_m_-inertial_window_.distance());
    status["position_within_bound"]=ready(now)&&position_within_;
    status["position_ready"]=ready(now)&&position_ready_;
    status["pending_anchor"]=pending_anchor_;
    status["handoff_id"]=handoff_id_;
    status["source_health"]=source_health_;
    for (auto & [name, health] : status["source_health"].items()) {
      if (now-health.value("reported_at_unix", 0.) > 1.) {
        health["ready"]=false; health["reason"]="source_status_stale";
      }
      if (latest_.count(name)) {
        health["age_seconds"]=now-latest_[name].stamp;
        health["xy_sigma"]=std::sqrt(latest_[name].covariance.topLeftCorner<2,2>().eigenvalues().real().maxCoeff());
        if (now-latest_[name].stamp > (name=="rtk" ? .5 : .3)) {
          health["ready"]=false; health["reason"]="measurement_stale";
        }
      }
    }
    if (!prerequisites(now)) status["reason"]="policy_or_clock_unavailable";
    else if (initialized_ && inertial_window_.elapsed(now)>=inertial_max_seconds_) status["reason"]="inertial_time_limit";
    else if (initialized_ && inertial_window_.distance()>=inertial_max_distance_m_) status["reason"]="inertial_distance_limit";
    else if (initialized_ && phase_!="cruise" && now-last_anchor_>2) status["reason"]="external_anchor_timeout";
    else if (initialized_ && now-last_imu_>.2) status["reason"]="imu_timeout";
    else if (initialized_ && xySigma()>(phase_=="cruise" ? inertial_max_xy_sigma_m_ : .30)) status["reason"]="inertial_uncertainty_limit";
    if (!pending_anchor_.empty()) status["reason"]="anchor_handoff_requires_stop";
    std_msgs::msg::String message; message.data=status.dump(); status_pub_->publish(message);
  }

  boost::shared_ptr<gtsam::PreintegrationCombinedParams> params_;
  std::unique_ptr<gtsam::IncrementalFixedLagSmoother> smoother_;
  std::unique_ptr<gtsam::PreintegratedCombinedMeasurements> preintegration_;
  gtsam::NavState state_, local_state_;
  gtsam::imuBias::ConstantBias bias_;
  gtsam::Vector3 lever_, acc_bias_sum_, gyro_bias_sum_, last_gyro_{gtsam::Vector3::Zero()};
  gtsam::Vector3 acc_m2_, gyro_m2_;
  gtsam::Matrix6 pose_cov_{gtsam::Matrix6::Identity()};
  roamerx_navigation_fusion::AnchorSelector selector_;
  roamerx_navigation_fusion::InertialWindow inertial_window_;
  double inertial_max_seconds_, inertial_max_distance_m_, inertial_max_xy_sigma_m_;
  std::map<std::string,Observation> latest_;
  std::deque<Observation> observations_;
  std::deque<std::pair<double,size_t>> keys_;
  std::set<std::string> used_, stable_ids_;
  std::set<std::string> position_ids_;
  std::vector<std::string> fused_sources_;
  std::string map_version_, task_, goal_, phase_, reason_, last_observation_id_;
  std::string last_reset_reason_;
  std::string pending_anchor_, handoff_id_, handoff_ack_;
  int handoff_generation_{0};
  bool policy_valid_{false}, clock_valid_{false}, initialized_{false}, conflict_{false};
  bool require_yaw_{false}, stop_{true}, stationary_policy_{false};
  bool position_ready_{false}, position_within_{false};
  int clock_generation_{0}, generation_{0}, calibration_count_{0};
  size_t index_{0};
  uint64_t imu_received_{0};
  double imu_age_{0}, imu_interval_{0}, max_optimization_seconds_{0};
  double offset_{0}, clock_updated_{0}, lease_{0}, last_imu_{0}, calibration_start_{0};
  double key_stamp_{0}, last_output_{0}, last_anchor_{0}, last_correction_{0}, stable_since_{0};
  double goal_x_{0}, goal_y_{0}, goal_yaw_{0}, tolerance_{.15};
  double position_since_{0};
  rclcpp::Publisher<nav_msgs::msg::Odometry>::SharedPtr odom_pub_, local_pub_;
  rclcpp::Publisher<geometry_msgs::msg::TransformStamped>::SharedPtr transform_pub_;
  rclcpp::Publisher<std_msgs::msg::String>::SharedPtr status_pub_;
  rclcpp::Subscription<sensor_msgs::msg::Imu>::SharedPtr imu_sub_;
  rclcpp::Subscription<std_msgs::msg::String>::SharedPtr clock_sub_, observation_sub_, policy_sub_;
  std::vector<rclcpp::Subscription<std_msgs::msg::String>::SharedPtr> source_subs_;
  Json source_health_ = Json::object();
  rclcpp::Service<std_srvs::srv::Trigger>::SharedPtr reset_service_;
  rclcpp::TimerBase::SharedPtr timer_;
};

int main(int argc, char ** argv) {
  rclcpp::init(argc,argv);
  rclcpp::spin(std::make_shared<NavigationFusion>());
  rclcpp::shutdown();
}
