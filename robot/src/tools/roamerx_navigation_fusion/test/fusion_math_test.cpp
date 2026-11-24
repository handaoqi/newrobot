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
