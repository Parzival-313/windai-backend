# Turbine Classes and Wind Farm Layout Rules

AEOLUS includes three seeded utility-scale turbine classes in the `turbine_classes` table (`GET /api/v1/turbine-classes`) and enforces geometric spacing inside circular site boundaries.

## Available Turbine Classes

- **`g36` — 3.6 MW class:** Rotor diameter `120 m`, hub height `90 m`, rated power `3,600 kW`, `v_in = 3.0 m/s`, `v_rated = 11.5 m/s`, `v_out = 25.0 m/s`, rotor speed `5.5–14.9 rpm`. Used as the default class when seeding the 10 Bangladesh reference sites.
- **`g45` — 4.5 MW class:** Rotor diameter `145 m`, hub height `105 m`, rated power `4,500 kW`, `v_in = 3.0 m/s`, `v_rated = 11.0 m/s`, `v_out = 25.0 m/s`, rotor speed `4.8–12.3 rpm`.
- **`g62` — 6.2 MW class:** Rotor diameter `170 m`, hub height `125 m`, rated power `6,200 kW`, `v_in = 3.0 m/s`, `v_rated = 10.5 m/s`, `v_out = 25.0 m/s`, rotor speed `4.0–10.6 rpm`.

## Power Curve Regions (`app/physics/power.py`)

For any turbine class:
- Below `v_in` (`3.0 m/s`) or at/above `v_out` (`25.0 m/s`): power output is `0 kW`.
- Between `v_in` and `v_rated`: power ramps smoothly with wind speed cubed up to `rated_kw`.
- Between `v_rated` and `v_out`: power stays constant at `rated_kw`.

## Layout Alignment and Turbine Placement

- Seeded sites default to `radius_m = 3000 m` and align `layout_dir_deg` to the nearest integer degree of the site's `dominant_dir_deg` (`round(dominant_dir_deg) % 360`).
- Changing `turbine_class_id`, `radius`, `count`, or `layoutDir` regenerates auto-placed turbines while preserving manually dragged turbines.
- Moving the site center (`lat`/`lon`) clears all turbines and generates a fresh layout.
- Yield endpoints compute energy using the actual placed turbine count (`len(site.turbines)`).
