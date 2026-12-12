#pragma once

#include <algorithm>
#include <array>
#include <cmath>
#include <stdexcept>
#include <string>
#include <vector>

namespace roamerx_bmi088
{
inline const std::vector<double> identity_matrix{1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0};
inline const std::vector<double> zero_bias{0.0, 0.0, 0.0};

template<size_t Size>
std::array<double, Size> finite_array(const std::vector<double> & values, const std::string & name)
{
  if (values.size() != Size ||
    !std::all_of(values.begin(), values.end(), [](double value) {return std::isfinite(value);}))
  {
    throw std::invalid_argument(name + " must contain " + std::to_string(Size) + " finite numbers");
  }
  std::array<double, Size> result;
  std::copy(values.begin(), values.end(), result.begin());
  return result;
}

class AxisCalibration
{
public:
  AxisCalibration(
    const std::vector<double> & bias = zero_bias,
    const std::vector<double> & matrix = identity_matrix,
    const std::string & name = "calibration")
  : bias_(finite_array<3>(bias, name + ".bias")),
    matrix_(finite_array<9>(matrix, name + ".matrix"))
  {
    const auto & m = matrix_;
    const double determinant = m[0] * (m[4] * m[8] - m[5] * m[7]) -
      m[1] * (m[3] * m[8] - m[5] * m[6]) + m[2] * (m[3] * m[7] - m[4] * m[6]);
    if (!std::isfinite(determinant) || std::abs(determinant) < 1e-12) {
      throw std::invalid_argument(name + ".matrix must be nonsingular");
    }
  }

  std::array<double, 3> apply(const std::array<double, 3> & si_sample) const
  {
    std::array<double, 3> result{};
    for (size_t row = 0; row < 3; ++row) {
      for (size_t column = 0; column < 3; ++column) {
        result[row] += matrix_[row * 3 + column] * (si_sample[column] - bias_[column]);
      }
    }
    return result;
  }

private:
  std::array<double, 3> bias_;
  std::array<double, 9> matrix_;
};

inline std::array<double, 3> variances(
  const std::vector<double> & standard_deviations, const std::string & name)
{
  auto result = finite_array<3>(standard_deviations, name);
  for (auto & value : result) {
    const double variance = value * value;
    if (value <= 0.0 || !std::isfinite(variance)) {
      throw std::invalid_argument(name + " must contain positive standard deviations with finite variances");
    }
    value = variance;
  }
  return result;
}
}
