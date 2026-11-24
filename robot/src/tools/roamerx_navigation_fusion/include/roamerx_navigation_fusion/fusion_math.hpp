#pragma once

#include <algorithm>
#include <cmath>
#include <limits>
#include <string>
#include <Eigen/Core>
#include <Eigen/Cholesky>
#include <Eigen/Eigenvalues>

namespace roamerx_navigation_fusion {
inline double wrap(double x) { return std::atan2(std::sin(x), std::cos(x)); }

struct PlanarObservation {
  Eigen::Vector3d value{Eigen::Vector3d::Zero()};
  Eigen::Matrix3d covariance{Eigen::Matrix3d::Identity()};
};

class InertialWindow {
public:
  void reset(double stamp) {
    anchor_stamp_ = last_stamp_ = stamp;
    distance_m_ = 0.;
  }
  void advance(double stamp, double planar_speed) {
    // Integrate speed, so turns and reverse travel count without map-pose jumps.
    if (stamp > last_stamp_) distance_m_ += std::abs(planar_speed)*(stamp-last_stamp_);
    last_stamp_ = stamp;
  }
  double elapsed(double now) const { return std::max(0., now-anchor_stamp_); }
  double distance() const { return distance_m_; }
  bool within(double now, double max_seconds, double max_distance_m) const {
    return elapsed(now) < max_seconds && distance_m_ < max_distance_m;
  }
private:
  double anchor_stamp_{0}, last_stamp_{0}, distance_m_{0};
};

inline bool validCovariance(const Eigen::Matrix3d & p) {
  return p.allFinite() && p.isApprox(p.transpose(), 1e-8) &&
    Eigen::SelfAdjointEigenSolver<Eigen::Matrix3d>(p).eigenvalues().minCoeff() > 0;
}

inline PlanarObservation covarianceIntersection(
    const PlanarObservation & a, const PlanarObservation & b) {
  const Eigen::Matrix3d ai = a.covariance.inverse(), bi = b.covariance.inverse();
  Eigen::Vector3d value = b.value;
  value.z() = a.value.z()+wrap(value.z()-a.value.z());
  PlanarObservation best;
  double best_log_det = std::numeric_limits<double>::infinity();
  for (int step = 0; step <= 20; ++step) {
    const double weight = step/20.;
    Eigen::Matrix3d p = (weight*ai+(1-weight)*bi).inverse();
    const double log_det = std::log(p.determinant());
    if (log_det < best_log_det) {
      best_log_det = log_det;
      best.covariance = p;
      best.value = p*(weight*ai*a.value+(1-weight)*bi*value);
    }
  }
  best.value.z() = wrap(best.value.z());
  return best;
}

class AnchorSelector {
public:
  std::string selected;
  std::string candidate;
  double selected_at{0}, candidate_at{0};
  std::string update(const std::string & best, double score, double current_score, double now) {
    if (best.empty()) { selected.clear(); candidate.clear(); return selected; }
    if (selected.empty() || !std::isfinite(current_score)) {
      selected = best; selected_at = now; candidate.clear(); return selected;
    }
    if (best == selected || score > .8*current_score) { candidate.clear(); return selected; }
    if (candidate != best) { candidate = best; candidate_at = now; }
    if (now-candidate_at >= 1. && now-selected_at >= 2.) {
      selected = best; selected_at = now; candidate.clear();
    }
    return selected;
  }
};
}  // namespace roamerx_navigation_fusion
