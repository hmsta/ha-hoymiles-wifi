# Hoymiles for Home Assistant

This repository is a fork of [suaveolent/ha-hoymiles-wifi](https://github.com/suaveolent/ha-hoymiles-wifi). The original Home Assistant integration and parts of the original README text were written by [suaveolent](https://github.com/suaveolent).

The integration connects Hoymiles DTUs, HMS/HMT microinverters, and hybrid inverters to Home Assistant with live local data. It uses the [hoymiles-wifi](https://github.com/suaveolent/hoymiles-wifi) Python library to communicate directly with the devices on your local network, with no Hoymiles cloud connection required.

This fork keeps the original local communication model and adds changes focused on larger Home Assistant installations: multi-DTU ownership handling, shared meter data, serial-based device names, layout metadata, a Lovelace layout map, and native table cards.

> [!NOTE]
> This project is not affiliated with Hoymiles. Hoymiles trademarks and product names belong to their respective owners.

## Changes Made in This Fork

This fork keeps the upstream Hoymiles integration behavior, but adds several features for larger multi-DTU and multi-inverter installations.

### Meter Type Override

The setup and reconfigure flow includes a `Meter type` option:

- `Auto-detect`: keep the meter type reported by the DTU.
- `Single-phase`: force detected meters to single-phase.
- `Three-phase`: force detected meters to three-phase.

This is useful when a DTU reports a shared three-phase meter as single-phase even though the response contains phase B/C values.

When a meter is configured as three-phase, the Home Assistant device model is shown as `DTSU666`. Single-phase meters are shown as `DDSU666`.

### Shared Meter Handling

When adding or reconfiguring a DTU, detected meters are skipped automatically if another Hoymiles config entry already has the same meter serial number.

This avoids creating duplicate meter entities for installations where several DTUs report the same physical meter. The first configured DTU keeps the meter; later DTUs still add their inverter and panel entities, but do not add duplicate meter entities.

Meter runtime data is shared globally by meter serial number. Every DTU still polls only at its own configured update interval, but each poll response can update the shared meter store. Meter entities read from that shared store, so a DTU that reports live power but omits cumulative energy totals no longer clears the totals from another DTU.

Energy counters are accepted only when the new value is greater than or equal to the last accepted value. Missing energy fields are ignored. If any present energy counter in a DTU meter sample moves backward, the whole meter sample is treated as stale and none of its values are merged. Complete meter energy samples are also checked for internal consistency: exported energy must match the exported phase sum, and imported energy must match the consumed phase sum within the configured `Meter energy consistency tolerance`. The default tolerance is `1000` raw meter units. Instantaneous values such as power, voltage, current, power factor, and fault code otherwise use the newest DTU sample.

The meter device is shown as a standalone Hoymiles device, not as a child of one DTU. A diagnostic sensor, `Meter last source DTU`, shows which DTU last supplied an accepted shared meter update and includes source metadata in its attributes.

If the meter should be moved to another DTU, remove the meter device from the current DTU entry in Home Assistant first. The integration removes that meter from the stored config entry data, allowing another DTU to claim it during reconfigure.

### Inverter and panel reporting thresholds

Each DTU poll still reports to Home Assistant. For the following sensors, small changes hold the previous value until the difference from the last reported value reaches the threshold in either direction. This affects live readings, automations and history.

| Measurement | Minimum change | Always report |
| --- | ---: | --- |
| Panel DC voltage | 1 V with grid, 5 V below 10 V AC | First reading when grid voltage recovers |
| Panel DC current | 0.25 A | |
| Panel DC power | 10 W | Rising to 10 W or above, or falling below 10 W |
| Inverter grid frequency | 0.10 Hz | Dropping below 49.50 Hz, rising above 50.50 Hz, or returning to the inclusive range |
| Inverter temperature | 2 °C | Entering or leaving the ranges below 70 °C, 70 to below 80 °C, and 80 °C or above |
| Inverter signal strength | 3 dB | Entering or leaving the ranges at or above −75 dBm and at or below −99 dBm |

First readings, confirmed changes to or from zero, missing data and recovery bypass the thresholds. The existing zero confirmation still runs on each sample. The power and signal boundaries are fixed in the integration and independent of individual layout card settings. Panel daily energy, grid voltage, AC readings, DTU Wi-Fi signal and meter readings retain their original resolution.

Grid frequency reads as unknown when the inverter reports less than 10 V AC. On three-phase inverters, any phase or line voltage of at least 10 V counts as grid present. The first valid frequency after recovery is reported immediately at the original 0.01 Hz resolution.

Panel DC voltage uses the same grid check on its own inverter. Below 10 V AC, the panel still reports voltage changes of at least 5 V. At 10 V AC or above, it immediately reports the current panel voltage and resumes the 1 V threshold. Missing inverter telemetry still makes live panel readings unknown. The DC power and current thresholds stay the same in either grid condition.

### Optional panel lifetime energy and inverter reactive power

Per-port DC lifetime energy sensors (`sensor.inverter_<serial>_port_<n>_dc_total_energy`) are disabled by default. On upgrade, the integration disables existing panel lifetime counters once, preserving their entity IDs and stored history. They stop collecting new readings and statistics while disabled. To resume tracking a panel, enable its lifetime energy entity under **Settings → Devices & services → Entities**. The daily energy used by the solar map stays enabled.

Single-phase and three-phase inverter AC reactive power sensors (`sensor.inverter_<serial>_ac_reactive_power`) are also disabled by default and once on upgrade. You can re-enable individual sensors in **Entities**. This change leaves AC active power, power factor, meter and hybrid inverter sensors unchanged.

### Real-Data Startup Staggering

At Home Assistant startup or integration reload, every DTU is polled once immediately to populate its real-data sensors. The former `Startup cooldown (seconds)` option has been removed; previously saved cooldown values are ignored.

Initial real-data, configuration, app-information and energy-storage reads run in background tasks, so slow or offline DTUs do not hold up Home Assistant startup. Sensors receive data when the requests finish. Background reads are cancelled and scheduled polling is stopped when the integration unloads.

If an App Information read fails, that DTU retries after 5 minutes, then 10, then 20, then every 30 minutes. A successful read, including a manual Force Update, restores the normal two-hour interval. Other coordinators keep their usual polling schedules.

After that first attempt, DTU real-data polls are staggered evenly across the configured update interval. For example, five DTUs with a 300 second update interval poll about 60 seconds apart. Each DTU waits at least its configured interval before the next scheduled poll, so joining its staggered slot can add up to one interval to the first follow-up wait. Failed initial polls also retry on this schedule without delaying other DTUs.

This gives shared meter data more frequent combined updates without polling any single DTU more often than its configured interval. Initial readings can still arrive at slightly different times while network requests complete, but there is no deliberate startup delay or stagger. Config and app-info refreshes are not staggered by this setting.

### Inverter Ownership Moves Between DTUs

When adding or reconfiguring a DTU, detected inverters are automatically claimed by that DTU. If another Hoymiles config entry still has the same inverter serial number stored, the inverter and its port data are removed from the old entry and that entry is reloaded.

The inverter's existing entity IDs, customizations, recorder history, long-term statistics identity, location, and phase metadata follow it to the new DTU. Replacement entities created by older integration versions (often with an `_2` suffix) are collapsed back into the original registry entities during setup or the next destination-DTU reconfigure.

This handles physical inverter moves between DTUs without requiring a precise reconfigure order. Reconfigure whichever DTU currently detects the moved inverter; that DTU becomes the owner in Home Assistant. Shared meters are not affected by this behavior.

### Serial-Based Device Names

Hoymiles devices now use serial-based default names:

- `DTU <serial>`
- `Inverter <serial>`
- `Meter <serial>`
- `Hybrid inverter <serial>`

For newly created devices, this should also make generated entity IDs easier to identify, for example `sensor.inverter_1421a01a4525_ac_current` instead of `sensor.inverter_ac_current_12`.

Existing Home Assistant device and entity registry entries may keep their current names because Home Assistant stores registry names separately.

### Layout Metadata Entities

The Reconfigure flow can store optional site metadata:

- `dtu_location`: a text location for the DTU config entry.
- `inverter_location_map`: one `serial=location` line per inverter.
- `inverter_phase_map`: one `serial=phase` line per inverter. Phases `1`, `2`, `3`, `L1`, `L2`, and `L3` are accepted.

When metadata is configured, the integration creates diagnostic sensors attached to the existing Hoymiles devices:

- `sensor.inverter_<serial>_location`
- `sensor.inverter_<serial>_phase`
- `sensor.dtu_<serial>_location`

Serial numbers are normalized to lowercase. On Reconfigure, metadata lines for serials that do not belong to the current DTU entry are ignored, and only compact per-DTU dictionaries are stored. Empty metadata fields do not create metadata entities.

The Lovelace layout map loads the full Hoymiles JSON directly in the browser via `layout_url`; the backend does not store the large layout JSON.

### Noisy Diagnostics Disabled by Default

Some diagnostic entities are disabled by default because they are often useless or report `unknown`:

- inverter warning number
- inverter port error code
- inverter hardware version
- inverter software version

They can still be enabled manually from the Home Assistant entity registry if needed for troubleshooting.

### Clearer Meter Energy Names

The meter energy counters use clearer Home Assistant display names:

- `meter_energy_total_consumed`: shown as `Energy imported`
- `meter_energy_total_power`: shown as `Energy exported`

The underlying Hoymiles data keys and Home Assistant entity unique IDs are unchanged.

### Home Assistant Energy Dashboard

For a setup where the Hoymiles meter reports signed grid power and negative power means export, the Home Assistant Energy Dashboard can be configured like this. Replace the example serial placeholders with the actual entity IDs from your Home Assistant entity registry:

- Solar production energy: `sensor.dtu_<serial>_ac_daily_energy`
- Solar production power: `sensor.dtu_<serial>_ac_power`
- Energy imported from grid: `sensor.meter_<serial>_energy_imported`
- Energy exported to grid: `sensor.meter_<serial>_energy_exported`
- Type of power measurement: `INVERTED`
- Power measurement: `sensor.meter_<serial>_phase_total_power`

Home Assistant may create an inverted helper entity from that power measurement setup.

## Supported Devices

The custom component was successfully tested with:

- Hoymiles HMS-400W-1T
- Hoymiles HMS-800W-2T
- Hoymiles HMS-1000W-2T
- Hoymiles HMS-2000D-4T
- Hoymiles HMS-2000DW-4T
- Hoymiles HMT-2000-4T
- Hoymiles DTU-WLite
- Hoymiles DTU-Pro (S)
- Hoymiles HAS-5.0LV-EUG1
- Hoymiles HYS-4.6LV-EUG1
- Hoymiles HYT-5.0HV-EUG1
- Hoymiles HAT-8.0HV-EUG1
- Solenso H-1000 (not tested for command, only to get data)
- Solenso DTU_SLS (not tested for command, only to get data)

## Warning

> [!CAUTION]
> Please refrain from using the current power limitation feature for zero feed-in, as it may lead to damaging the inverter due to excessive writes to the EEPROM.

## Installation

1. Open the [HACS](https://hacs.xyz) panel in your Home Assistant frontend.

2. Navigate to the "Integrations" tab.

3. Click the three dots in the top-right corner and select "Custom Repositories."

4. Add a new custom repository:

- **URL:** `https://github.com/hmsta/ha-hoymiles-wifi`

- **Category:** Integration

5. Click "Add"

6. Click on the `Hoymiles` integration.

7. Click "DOWNLOAD"

8. Navigate to "Settings" - "Devices & Services"

9. Click "ADD INTEGRATION" and select the `Hoymiles` integration.

10. Enter the DTU or inverter host name/IP address in the `Host` field and click `SUBMIT`.

> [!NOTE]
> Home Assistant should install the pinned `hoymiles-wifi` Python requirement from the integration manifest. If that fails in your environment, use the Docker workaround below or install the dependency manually.

### Option 2: Manual Installation

1. Download the contents of this repository as a ZIP file.

2. Extract the ZIP file.

3. Copy the entire `custom_components/hoymiles_wifi` directory to your Home Assistant `custom_components` directory.

4. Restart your Home Assistant instance to install the integration requirement and apply the changes.

### Docker Users: Workaround for HTTP 500 Error

If you encounter an HTTP 500 error when adding the integration in a Home Assistant Docker container, follow this workaround:

1. Create a new Docker image for Home Assistant with the `hoymiles-wifi` library pre-installed:
   ```dockerfile
   FROM homeassistant/home-assistant
   RUN pip install hoymiles-wifi
   ```
2. Build the new Docker image:
   ```bash
   docker build -t ha-hoymiles .
   ```
3. Switch to this newly built image when running Home Assistant.

## Configuration

Configuration is done in the UI.

1. `Host`: Enter the IP address or the hostname of your inverter or DTU.

> [!NOTE]
> To find the IP address or hostname of your inverter/DTU, you can either access your router’s web interface to view connected devices, or use a network scanning tool (such as Fing or Angry IP Scanner) to identify the device on your local network.

2. `Update interval (seconds)`: This defines how frequently the system will request data from the inverter or DTU. Enter the desired time in seconds.

> [!NOTE]
> Setting the update interval below approximately 32 seconds (120 seconds for newer firmware versions) may disable Hoymiles cloud functionality. To ensure proper communication with Hoymiles servers, keep the update interval at or above this threshold.

3. `Meter energy consistency tolerance`: Maximum allowed difference between a meter total energy counter and the sum of its phase energy counters before the whole meter sample from that DTU poll is rejected. The default is `1000` raw meter units.

### Optional Reconfigure Metadata

After the DTU is configured, use Reconfigure to add optional metadata used by the table cards and diagnostic entities:

- `DTU location`: a short location label for this DTU.
- `Inverter location map`: one inverter location mapping per line.
- `Inverter phase map`: one inverter phase mapping per line.

Location map example:

```text
1421a01a4ff5=53
1421a01a5294=54
1421a01a53da=77
```

Phase map example:

```text
1421a01a4ff5=1
1421a01a5294=L2
1421a01a53da=3
```

Serial numbers are normalized to lowercase. Unknown serials are ignored for the current DTU, so the same source list can be pasted into several DTU entries if needed. Reconfiguring with an empty metadata field removes the corresponding generated metadata entities after reload.

## Hoymiles Layout Card

This fork includes a Lovelace custom card for rendering the Hoymiles cloud layout JSON on top of the cloud background image.

The integration auto-registers the frontend resources with a cache-busted URL. If your Home Assistant setup does not pick them up automatically, add the dashboard resources manually:

```yaml
url: /hoymiles_wifi_static/hoymiles-layout-card.js
type: module
```

```yaml
url: /hoymiles_wifi_static/hoymiles-table-cards.js
type: module
```

Bundled card JavaScript stays inside the integration and is served from `/hoymiles_wifi_static/...`. User-managed layout assets should go under `/config/www`, for example:

```text
/config/www/hoymiles_wifi/hoymiles-layout.json
/config/www/hoymiles_wifi/hoymiles-map.jpg
```

The layout JSON should reference the image as `/local/hoymiles_wifi/hoymiles-map.jpg`. Then configure the card with `layout_url`:

```yaml
type: custom:hoymiles-layout-card
layout_url: /local/hoymiles_wifi/hoymiles-layout.json
max_watts: 300
off_threshold_watts: 1
height: 80vh
min_height: 520px
initial_zoom: 1
max_zoom: 30
panel_text_min_size: 30
replay_step_seconds: 3600
replay_start_hour: "06:00"
replay_end_hour: "19:00"
signal_anchor_port: 3
rssi_ok_dbm: -75
rssi_bad_dbm: -90
```

Any `/local/...` path works, including `/local/community/hoymiles_wifi/...`, but `/local/hoymiles_wifi/...` keeps user-managed files separate from HACS-managed frontend folders. `background_url` is not needed because the card uses the background image URL inside the Hoymiles layout JSON. For debugging or one-off layouts, a pasted `layout:` value is still supported and takes precedence over `layout_url`.

The card does not expose one selector per panel. It reads the panel positions from the Hoymiles JSON and automatically matches integration entities named like:

- `sensor.inverter_1421a01a4ff5_port_1_dc_power`
- `sensor.inverter_1421a01a4ff5_port_1_dc_daily_energy`
- `sensor.inverter_1421a01a4ff5_signal_strength`

Hoymiles serial numbers from the layout JSON are lowercased before building these entity IDs.

The raw DTU link-status field is not exposed as a Home Assistant sensor:
it can report zero alongside updated inverter measurements. Existing link-status
entities are removed from the entity registry when the integration next loads.
The layout map uses the measurement and RSSI entities described below.

Use the `RSSI`/`°C`/`W`/`Wh` buttons on the card to switch between inverter signal strength, temperature, current DC power, and daily DC energy. In `°C` mode, one temperature marker is shown per inverter at the same position as RSSI: green below 70°C, orange from 70°C to below 80°C, and red at 80°C or above. Missing or unavailable temperatures appear gray. Readings are converted to Celsius if needed; clicking a marker opens its temperature sensor. Set `mode: temperature` to use this mode initially. Values are rounded to whole digits. In `RSSI` mode, panels are hidden and one signal marker is shown per inverter at `signal_anchor_port` (`3` by default). If `rssi_ok_dbm` and `rssi_bad_dbm` are both set, signal icons are green at or above `rssi_ok_dbm`, orange between the thresholds, and red at or below `rssi_bad_dbm`; missing, unavailable, or non-negative RSSI values are treated as offline/gray. Without valid thresholds the card keeps its default signal coloring. In `W` mode, panel fill uses `max_watts` as the 100% reference. In `Wh` mode, panel fill uses the highest visible panel daily-energy value as the 100% reference, ignoring values below `off_threshold_watts` so ghost production stays dark/off.

Set `height` to override the default aspect-ratio sizing, for example `height: 80vh` or `height: calc(100dvh - 120px)` for a phone dashboard. The aliases `map_height` and `card_height` are also accepted. Set `initial_zoom` for the starting zoom and `max_zoom` to allow deeper pinch/wheel zoom; the defaults are `1` and `15`. Set `panel_text_min_size` to control the rendered panel size where values and serial labels start showing; lower values show text sooner, and the default is `30`.

The `Replay` button switches the `W` view from live values to Home Assistant history for the current day. History is loaded only when replay is opened, compressed to hourly samples by default, and cached in the browser. The default replay window is 06:00-19:00. Set `show_replay_control: false` to hide the button, adjust `replay_step_seconds` for finer/coarser jumps, or set `replay_start_hour` / `replay_end_hour` to change the daily window. Replay hours accept values like `6`, `"06:00"`, or `"6am"`.

## Hoymiles Table Cards

This fork also includes native Lovelace table cards so large installations do not need custom scripts, generated YAML maps, or `custom:flex-table-card` dashboards.

```yaml
type: custom:hoymiles-inverter-card
```

```yaml
type: custom:hoymiles-panels-card
```

```yaml
type: custom:hoymiles-dtu-card
```

The table cards read directly from `hass.states`. They discover Hoymiles entities by the integration's serial-based entity IDs and use the metadata sensors from Reconfigure for location and phase filters.

Available table features:

- search
- DTU filter on the inverter table
- location and phase filters
- state/status filters
- sortable columns
- page size selector
- pagination
- mobile-friendly stacked rows
- click serial columns to open the Home Assistant device page
- click metric/status columns to open the matching Home Assistant more-info dialog

Default inverter columns are inverter, connected DTU, location, phase, grid profile, state, AC power, AC current, temperature, and RSSI. The connected DTU column is derived from Home Assistant's device-registry `via_device` relationship. Default panel columns are inverter, location, phase, port, DC power, DC voltage, DC current, and daily energy. Default DTU columns are DTU, location, status, IP, power, and daily energy.

Add `grid_profile` to an explicit inverter `columns` list to show the sortable **Grid Profile** column. The enabled diagnostic sensor `sensor.inverter_<serial>_grid_profile` shows the code and version together, for example `2816 (2.0.0)`. Its attributes are `profile_code`, `profile_version` and `profile_version_raw`. The existing App Information poll reads all inventory pages at startup and every two hours. The table shows an em dash when the DTU omits the profile.

Click a grid profile to open its saved settings and raw data. The dialog reads the Home Assistant cache without contacting the DTU. It shows the time of capture and identifies the source inverter. **A shared sample does not verify the individual settings of another inverter with the same code and version.** Changes that keep both identifiers unchanged will not trigger a new read.

After an inventory update, the integration requests one missing sample per code/version pair across DTUs using the read-only grid file command (action 41). It validates the response and saves the raw and decoded profile in Home Assistant storage (`hoymiles_wifi.grid_profiles`). Successful samples survive restarts. On failure, another DTU or the next inventory update can supply the sample. Disabling polling also pauses collection. There are no configuration writes to the inverter.

The decoder supports the verified Thai `TH_BE2559_PEA` layout for `2816 (2.0.0)` and recognized library profiles. Unrecognized layouts retain their raw bytes. A different revision, such as `2.0.2`, needs a verified layout before the dialog can show decoded settings.

Table cards render immediately when opened and then refresh at most every 300 seconds by default. Set `refresh_interval: 0` to disable passive refreshes; the card will still use the latest Home Assistant state when search, filters, sorting, page size, or pagination are changed. Set `show_filters: false` to hide the search/filter/page-size toolbar; this also hides the matched-row summary unless `show_summary: true` is set. Set `show_pagination: false` to hide the bottom pagination row. Default filters can be set with `filters`.

Panel production filters are `all`, `producing`, `online_zero`, `no_grid`, `unreachable`, and `unknown`. `online_zero` matches the old script behavior: inverter grid voltage above 100 V, panel DC voltage above 1 V, and panel DC current below 0.01 A.

Columns can be customized with short suffix names:

```yaml
type: custom:hoymiles-panels-card
columns:
  - inverter
  - location
  - phase
  - port
  - dc_power
  - dc_daily_energy
page_size: 50
filters:
  location: "53"
  phase: "1"
  production: online_zero
refresh_interval: 0
show_filters: false
show_summary: false
show_pagination: false
```

The same `filters` object works on all table cards. Inverter cards accept `search`, `dtu`, `location`, `phase`, and `state`; DTU cards accept `search`, `location`, and `status`; panel cards accept `search`, `location`, `phase`, and `production`. The inverter table's DTU dropdown is populated from the available DTU devices and currently connected inverter rows. Existing `production_status` is still accepted as a panel-card alias.

For DTU tables, `power_limit` resolves to the Home Assistant number entity `number.dtu_<serial>_power_limit`; other common DTU columns such as `ip`, `rssi`, `ac_power`, and `daily_energy` resolve to their matching sensor or binary-sensor entities.

Add `zero_export_enable` to a DTU card's `columns` list to show zero-export status (`on` = enabled, `off` = disabled). It resolves to `binary_sensor.dtu_<serial>_zero_export_enable` and uses the existing five-minute config polling. Missing or unrecognized flag values are reported as unknown.

## Screenshots

![Hoymiles layout map](screenshots/layout-map.png)
![Integration](screenshots/integration.png)
![Devices](screenshots/devices.png)
![Device](screenshots/device.png)

## Caution

This is a custom integration that communicates directly with inverter and DTU endpoints. Test changes carefully, especially write/control features.

## Known Limitations

> [!NOTE]
> **Update Frequency:** The library may experience limitations in fetching updates, potentially around twice per minute. The inverter firmware may enforce a mandatory wait period of approximately 30 seconds between requests.
> This issue can be identified when the data returned matches the response from the previous request.
> If you encounter this, you can try the _experimental_ performance data mode. (Needs to be enabled on each reboot of the DTU.)

## Attribution

This project was generated from [@oncleben31](https://github.com/oncleben31)'s [Home Assistant Custom Component Cookiecutter](https://github.com/oncleben31/cookiecutter-homeassistant-custom-component) template.
