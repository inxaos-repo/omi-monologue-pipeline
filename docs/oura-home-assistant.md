# Oura ring in Home Assistant

omi-ingest serves `GET /v1/oura/summary` (bearer = the ingest token) from the health
Postgres (`health-pgsql`, Archives reference/health-data-storage):

```json
{"sleep_minutes": {"deep": 80, "light": 210, "rem": 95, "awake": 30}, "sleep_total_min": 385,
 "sleep_start": "...", "sleep_end": "...", "resting_hr_bpm": 52, "avg_hrv_ms": 41.5,
 "latest_hr_bpm": 64, "latest_hr_at": "...", "battery_percent": 63, "last_sync": "..."}
```

"Last night" is the 18 h before the request. Timestamps are estimated until the phone sends
a ring-clock anchor (see health_db.py), so sleep start/end can be off by the phone's upload lag.

## HA package (not applied; paste into `packages/oura.yaml` after review)

Needs `homeassistant: packages: !include_dir_named packages` and a `!secret omi_ingest_bearer`
holding `Bearer <ingest token>`.

```yaml
rest:
  - resource: http://omi-ingest-main.omi-ingest.svc.cluster.local:8080/v1/oura/summary
    headers:
      Authorization: !secret omi_ingest_bearer
    scan_interval: 900
    sensor:
      - name: Oura sleep total
        unique_id: oura_sleep_total
        value_template: "{{ value_json.sleep_total_min }}"
        unit_of_measurement: min
        device_class: duration
      - name: Oura deep sleep
        unique_id: oura_sleep_deep
        value_template: "{{ value_json.sleep_minutes.deep | default(0) }}"
        unit_of_measurement: min
        device_class: duration
      - name: Oura REM sleep
        unique_id: oura_sleep_rem
        value_template: "{{ value_json.sleep_minutes.rem | default(0) }}"
        unit_of_measurement: min
        device_class: duration
      - name: Oura resting heart rate
        unique_id: oura_resting_hr
        value_template: "{{ value_json.resting_hr_bpm }}"
        unit_of_measurement: bpm
      - name: Oura HRV
        unique_id: oura_hrv
        value_template: "{{ value_json.avg_hrv_ms }}"
        unit_of_measurement: ms
      - name: Oura ring battery
        unique_id: oura_battery
        value_template: "{{ value_json.battery_percent }}"
        unit_of_measurement: "%"
        device_class: battery
      - name: Oura last sync
        unique_id: oura_last_sync
        value_template: "{{ value_json.last_sync }}"
        device_class: timestamp
```
