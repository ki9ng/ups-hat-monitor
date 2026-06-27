# UPS HAT (D) Web Monitor

A lightweight battery monitor for the **Waveshare UPS HAT (D)** on a Raspberry Pi.
It reads the on-board INA219 over I²C and serves a live web dashboard showing
voltage, current, power, state of charge, charge/discharge status, and time
estimates — plus a CSV log and a log analyzer.

No daemon and no cron: the dashboard polls a small Apache CGI script that reads
the HAT on each request and appends a row to the log. Designed to run happily on
a Pi 3B+.

## Hardware

- **Waveshare UPS HAT (D)** — INA219 fuel-gauge sense on **I²C bus 1, address `0x43`**.
- Battery pack as configured in `ups_status.py`: 4× 5000 mAh 21700 cells in
  parallel (1S4P), ~63 Wh rated (measured ~60.8 Wh full discharge).
  Adjust `RATED_WH` and the cell config near the top of `ups_status.py` for a
  different pack.

## How it works

- **State of charge** is primarily **coulomb-counted** — power (Wh) is integrated
  over time against a learned full-charge reference stored in
  `/var/lib/ups_monitor/battery_profile.pkl`.
- When no reference exists yet (e.g. first run, or a reboot mid-discharge), it
  **falls back to a voltage curve** until a full charge is observed and the
  reference is (re)learned.
- **Charge/discharge** is derived from current direction (positive = charging).
- A short voltage-trend history (`/tmp/ups_voltage_history.pkl`) drives the
  "time to full / time remaining" estimates.

The CGI returns JSON (`/cgi-bin/ups_status.py`); the dashboard
(`ups_monitor.html`) polls it ~once per second.

## Install

On the target Pi:

```bash
git clone https://github.com/ki9ng/ups-hat-monitor.git
cd ups-hat-monitor
sudo ./install.sh
# if 0x43 isn't detected on first run (I2C was just enabled):
sudo reboot
```

Then open `http://<pi-ip>/ups_monitor.html`.

`install.sh` installs `apache2`/`python3-smbus`/`i2c-tools`, enables I²C, deploys
the CGI + dashboard, grants `www-data` I²C access, and creates the writable
state/log paths.

## Layout once installed

| File | Installed to | Purpose |
|------|--------------|---------|
| `ups_status.py` | `/usr/lib/cgi-bin/ups_status.py` | Apache CGI — reads HAT, returns JSON, appends log |
| `ups_monitor.html` | `/var/www/html/ups_monitor.html` | Live dashboard |
| `analyze_ups_logs.py` | `/usr/local/bin/analyze_ups_logs.py` | Summarize the CSV log |
| — | `/var/lib/ups_monitor/battery_profile.pkl` | Learned full-charge reference (SOC) |
| — | `/var/log/ups_monitor.csv` | Per-poll log (owned by `www-data`) |

`get_log_data.sh` is a small helper for pulling recent log rows.

## Logging & analysis

Every dashboard poll appends a timestamped row to `/var/log/ups_monitor.csv`.
Summarize it with:

```bash
analyze_ups_logs.py            # reads /var/log/ups_monitor.csv
```

## Deployment notes

This monitor runs on the **cyberdeck** (Pi 3B+), which shares a single UPS HAT /
battery / power supply with mobile node **604011** inside one Apache-brand
protective case. One shared battery → one monitor, so it runs only on the
cyberdeck.

> **Exposure:** Apache serves on port 80. On a host with a publicly reachable IP
> (e.g. the cyberdeck's 44Net address), the dashboard is public. Bind to LAN or
> add auth if that's not what you want.
