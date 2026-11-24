#include <gtest/gtest.h>
#include "roamerx_navigation_fusion/fusion_math.hpp"
using namespace roamerx_navigation_fusion;

TEST(CovarianceIntersection, CorrelatedDuplicateDoesNotInventPrecision) {
  PlanarObservation a;
  a.value << 2., 3., .4;
  a.covariance = Eigen::Matrix3d::Identity()*.01;
  const auto combined = covarianceIntersection(a, a);
  EXPECT_TRUE(combined.covariance.isApprox(a.covariance));
  EXPECT_TRUE(combined.value.isApprox(a.value));
}

TEST(CovarianceIntersection, HeadingCrossesPiWithoutFlipping) {
  PlanarObservation a, b;
  a.value.z() = M_PI-.01;
  b.value.z() = -M_PI+.01;
  const auto result = covarianceIntersection(a,b);
  EXPECT_LT(std::abs(wrap(result.value.z()-M_PI)), .011);
}

TEST(AnchorSelector, ImprovementRequiresDwellAndHoldTime) {
  AnchorSelector s;
  EXPECT_EQ(s.update("rtk", .1, INFINITY, 10), "rtk");
  EXPECT_EQ(s.update("real", .09, .1, 11), "rtk");
  EXPECT_EQ(s.update("real", .07, .1, 11), "rtk");
  EXPECT_EQ(s.update("real", .07, .1, 11.9), "rtk");
  EXPECT_EQ(s.update("real", .07, .1, 12), "real");
  EXPECT_EQ(s.update("lio", .2, INFINITY, 12.1), "lio");
}

TEST(Observation, RejectsIndefiniteAndNonFiniteCovariance) {
  auto p=Eigen::Matrix3d::Identity().eval();
  p(0,0)=-1;
  EXPECT_FALSE(validCovariance(p));
  p(0,0)=NAN;
  EXPECT_FALSE(validCovariance(p));
}

TEST(InertialWindow, StationaryTimeExpiresAtTenSeconds) {
  InertialWindow window;
  window.reset(100.);
  window.advance(109.999, 0.);
  EXPECT_TRUE(window.within(109.999, 10., 10.));
  EXPECT_FALSE(window.within(110., 10., 10.));
  EXPECT_DOUBLE_EQ(window.distance(), 0.);
}

TEST(InertialWindow, TravelExpiresBeforeTimeAtTenMetres) {
  InertialWindow window;
  window.reset(100.);
  window.advance(102., 2.);
  EXPECT_TRUE(window.within(102., 10., 10.));
  window.advance(105., 2.);
  EXPECT_DOUBLE_EQ(window.distance(), 10.);
  EXPECT_FALSE(window.within(105., 10., 10.));
}

TEST(InertialWindow, ReverseTravelDoesNotCancelDistanceAndCorrectionRenewsBudget) {
  InertialWindow window;
  window.reset(100.);
  window.advance(102., 2.);
  window.advance(104., -2.);
  EXPECT_DOUBLE_EQ(window.distance(), 8.);
  window.reset(104.);
  window.advance(105., 1.);
  EXPECT_DOUBLE_EQ(window.distance(), 1.);
  EXPECT_DOUBLE_EQ(window.elapsed(105.), 1.);
}
