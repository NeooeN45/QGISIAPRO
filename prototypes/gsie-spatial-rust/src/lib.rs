//! Experimental, dependency-free normalized-difference raster kernel.
//! Input bands must be aligned, scaled and masked by the caller.

/// One normalized-difference cell: (first - second) / (first + second).
///
/// Any non-finite input, zero denominator, non-finite intermediate or result
/// becomes NaN (NoData). Values are not clipped to [-1, 1]: valid negative
/// samples can produce results outside this range.
pub fn normalized_difference(first: f64, second: f64) -> f64 {
    if !first.is_finite() || !second.is_finite() {
        return f64::NAN;
    }
    let denominator = first + second;
    let numerator = first - second;
    if denominator == 0.0 || !denominator.is_finite() || !numerator.is_finite() {
        return f64::NAN;
    }
    let value = numerator / denominator;
    if value.is_finite() {
        value
    } else {
        f64::NAN
    }
}

#[cfg(test)]
mod tests {
    use super::normalized_difference;

    #[test]
    fn known_values_and_band_order() {
        assert!((normalized_difference(0.8, 0.2) - 0.6).abs() < 1e-12);
        assert!((normalized_difference(0.2, 0.8) + 0.6).abs() < 1e-12);
        assert_eq!(normalized_difference(0.7, 0.7), 0.0);
        assert_eq!(normalized_difference(1.0, 0.0), 1.0);
        assert_eq!(normalized_difference(0.0, 1.0), -1.0);
        assert_eq!(normalized_difference(2.0, -1.0), 3.0);
    }

    #[test]
    fn invalid_or_missing_values_are_nodata() {
        for (first, second) in [
            (0.0, 0.0),
            (1.0, -1.0),
            (f64::NAN, 1.0),
            (1.0, f64::NAN),
            (f64::INFINITY, 1.0),
            (1.0, f64::NEG_INFINITY),
            (f64::MAX, f64::MAX),
            (f64::MAX, -f64::MAX / 2.0),
        ] {
            assert!(normalized_difference(first, second).is_nan());
        }
    }

    #[test]
    fn tiny_nonzero_denominators_are_not_clamped() {
        assert_eq!(normalized_difference(1e-300, 0.0), 1.0);
    }
}
