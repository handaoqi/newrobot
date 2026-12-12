#include <gtest/gtest.h>
#include <limits>
#include "roamerx_bmi088/calibration.hpp"

using roamerx_bmi088::AxisCalibration;

TEST(Calibration, GenericDefaultsPreserveNativeSiSamples)
{
  const std::array<double, 3> sample{0.2, -9.80665, 1.1};
  EXPECT_EQ(AxisCalibration().apply(sample), sample);
}

TEST(Calibration, AppliesSiBiasBeforeRowMajorScaleAndCrossAxisCorrection)
{
  const AxisCalibration calibration({1.0, 2.0, 3.0},
    {2.0, 0.5, 0.0, 0.0, 3.0, 1.0, 0.25, 0.0, 4.0});
  const auto result = calibration.apply({2.0, 4.0, 6.0});
  EXPECT_DOUBLE_EQ(result[0], 3.0);
  EXPECT_DOUBLE_EQ(result[1], 9.0);
  EXPECT_DOUBLE_EQ(result[2], 12.25);
}

TEST(Calibration, RejectsMalformedNonfiniteAndSingularParameters)
{
  EXPECT_THROW(AxisCalibration({0.0, 0.0}), std::invalid_argument);
  EXPECT_THROW(AxisCalibration({0.0, 0.0, 0.0}, {1.0, 1.0}), std::invalid_argument);
  EXPECT_THROW(AxisCalibration({0.0, std::numeric_limits<double>::quiet_NaN(), 0.0}), std::invalid_argument);
  EXPECT_THROW(AxisCalibration({0.0, 0.0, 0.0}, std::vector<double>(9, 0.0)), std::invalid_argument);
}

TEST(Calibration, MessageCovarianceContainsVarianceRatherThanStandardDeviation)
{
  const auto result = roamerx_bmi088::variances({0.1, 0.2, 0.3}, "accel");
  EXPECT_NEAR(result[0], 0.01, 1e-12);
  EXPECT_NEAR(result[1], 0.04, 1e-12);
  EXPECT_NEAR(result[2], 0.09, 1e-12);
  EXPECT_THROW(roamerx_bmi088::variances({0.1, -0.2, 0.3}, "accel"), std::invalid_argument);
  EXPECT_THROW(roamerx_bmi088::variances({0.1, 0.0, 0.3}, "accel"), std::invalid_argument);
}
