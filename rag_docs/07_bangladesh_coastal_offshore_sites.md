# Bangladesh Coastal and Offshore Reference Sites

Five of the 10 Bangladesh reference sites in `app/data/reference_sites.json` represent island, estuary, and Bay of Bengal coastal/offshore locations. All fall within the AEOLUS study region (`89–93°E, 15.5–23°N`) and within the ML model's wind speed training range (`4.0616–7.2996 m/s`, so `extrapolating = false`).

## Site-by-Site ERA5 Summary (2 MW generic reference sizing)

1. **Hatiya Island (`hatiya_island`):**
   `lat 22.50°, lon 91.10°` | `mean_ws_ms = 5.0761 m/s` (`weibull_a = 5.6866`, `k = 2.0155`) | `dominant_dir = 209.96°` | `air_density = 1.1514 kg/m³` | `physics_cf = 0.140544` (`25` turbines, `61,558.2 MWh/yr`). Highest mean wind speed among the 10 BD sites; ML correction factor `~2.193`.
2. **Sandwip Offshore (`sandwip_offshore`):**
   `lat 22.48°, lon 91.58°` | `mean_ws_ms = 4.9943 m/s` (`weibull_a = 5.6370`, `k = 2.0333`) | `dominant_dir = 203.12°` | `air_density = 1.1511 kg/m³` | `physics_cf = 0.135954` (`30` turbines, `71,457.4 MWh/yr`). Strong Q2–Q3 monsoon winds (`5.85–6.26 m/s`).
3. **Kutubdia Island (`kutubdia_island`):**
   `lat 21.83°, lon 91.85°` | `mean_ws_ms = 4.7064 m/s` (`weibull_a = 5.2752`, `k = 2.1162`) | `dominant_dir = 211.44°` | `air_density = 1.1484 kg/m³` | `physics_cf = 0.106579` (`25` turbines, `46,681.5 MWh/yr`).
4. **Bay of Bengal North (`bob_north`):**
   `lat 23.00°, lon 90.50°` | `mean_ws_ms = 4.6981 m/s` (`weibull_a = 5.3046`, `k = 2.1124`) | `dominant_dir = 234.96°` | `air_density = 1.1464 kg/m³` | `physics_cf = 0.108506` (`40` turbines, `76,040.7 MWh/yr`).
5. **St. Martin's Island (`st_martins`):**
   `lat 20.63°, lon 92.33°` | `mean_ws_ms = 4.5426 m/s` (`weibull_a = 4.9665`, `k = 2.0457`) | `dominant_dir = 268.63°` | `air_density = 1.1497 kg/m³` | `physics_cf = 0.090562` (`10` turbines, `15,866.4 MWh/yr`).

All yields are `demo screening data, not bankable`.
