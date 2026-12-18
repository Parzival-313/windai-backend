# Bangladesh Mainland Coastal and Inland Reference Sites

The remaining five Bangladesh reference sites cover mainland southeastern coastal zones and one inland northern site (`sirajganj`).

## Site-by-Site ERA5 Summary (2 MW generic reference sizing)

1. **Feni Coastal (`feni_coastal`):**
   `lat 22.80°, lon 91.80°` | `mean_ws_ms = 4.4123 m/s` (`weibull_a = 4.8252`, `k = 2.0935`) | `dominant_dir = 192.53°` | `air_density = 1.1525 kg/m³` | `physics_cf = 0.080320` (`15` turbines, `21,108.1 MWh/yr`).
2. **Cox's Bazar (`cox_bazar`):**
   `lat 21.45°, lon 91.98°` | `mean_ws_ms = 4.3148 m/s` (`weibull_a = 4.8365`, `k = 2.1471`) | `dominant_dir = 231.19°` | `air_density = 1.1442 kg/m³` | `physics_cf = 0.078221` (`30` turbines, `41,112.8 MWh/yr`). Under the US-trained ML correction, reference CF shifts from `~0.078` to an upper-range scenario of `~0.23`.
3. **Chittagong Coast (`chittagong_coast`):**
   `lat 22.35°, lon 91.80°` | `mean_ws_ms = 4.3146 m/s` (`weibull_a = 4.8354`, `k = 2.0738`) | `dominant_dir = 199.92°` | `air_density = 1.1479 kg/m³` | `physics_cf = 0.081424` (`30` turbines, `42,796.7 MWh/yr`).
4. **Teknaf (`teknaf`):**
   `lat 20.86°, lon 92.30°` | `mean_ws_ms = 4.1977 m/s` (`weibull_a = 4.5904`, `k = 2.0891`) | `dominant_dir = 265.13°` | `air_density = 1.1456 kg/m³` | `physics_cf = 0.067262` (`20` turbines, `23,568.7 MWh/yr`).
5. **Sirajganj (`sirajganj` — Inland Special Case):**
   `lat 24.45°, lon 89.72°` | `mean_ws_ms = 3.7482 m/s` (`weibull_a = 4.0991`, `k = 2.1039`) | `dominant_dir = 159.16°` | `air_density = 1.1539 kg/m³` | `physics_cf = 0.044306` (`25` turbines, `19,405.9 MWh/yr`).
   - Triggers `OUTSIDE_STUDY_REGION` because `24.45°N > 23.0°N`.
   - Triggers `extrapolating = true` because `3.7482 m/s < 4.0616 m/s` (minimum US training wind speed), producing the largest ML multiplier (`~3.697x`).

All figures are `demo screening data, not bankable`.
