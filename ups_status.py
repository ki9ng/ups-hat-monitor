#!/usr/bin/env python3
"""
UPS HAT (D) Status - v10 Clean Rewrite
Architecture:
  - SOC via coulomb counting (Wh integration) when full-charge reference exists
  - Voltage curve fallback when no reference (e.g. after reboot mid-discharge)
  - Status from current direction (positive=charging, negative=discharging)
  - All learned data persists in /var/lib/ups_monitor/
"""

import smbus, json, os, time, pickle, csv
from datetime import datetime

# ── INA219 driver ─────────────────────────────────────────────────────────────

class INA219:
    _REG_CONFIG      = 0x00
    _REG_SHUNTVOLTAGE = 0x01
    _REG_BUSVOLTAGE  = 0x02
    _REG_POWER       = 0x03
    _REG_CURRENT     = 0x04
    _REG_CALIBRATION = 0x05

    def __init__(self, bus=1, addr=0x43):
        self._bus  = smbus.SMBus(bus)
        self._addr = addr
        self._cal  = 26868
        self._ilsb = 0.1524   # mA per LSB
        self._plsb = 0.003048 # W per LSB
        self._configure()

    def _w(self, reg, val):
        self._bus.write_i2c_block_data(
            self._addr, reg, [(val >> 8) & 0xFF, val & 0xFF])

    def _r(self, reg):
        d = self._bus.read_i2c_block_data(self._addr, reg, 2)
        return (d[0] << 8) | d[1]

    def _r_signed(self, reg):
        v = self._r(reg)
        return v - 65536 if v > 32767 else v

    def _configure(self):
        self._w(self._REG_CALIBRATION, self._cal)
        # 16V range, gain /2 (80mV), 12-bit 32-sample avg, continuous
        cfg = (0 << 13) | (1 << 11) | (0x0D << 7) | (0x0D << 3) | 0x07
        self._w(self._REG_CONFIG, cfg)

    def voltage(self):
        self._w(self._REG_CALIBRATION, self._cal)
        return (self._r(self._REG_BUSVOLTAGE) >> 3) * 0.004

    def current_a(self):
        """Positive = charging battery, Negative = discharging"""
        self._w(self._REG_CALIBRATION, self._cal)
        return -(self._r_signed(self._REG_CURRENT) * self._ilsb / 1000)

    def power_w(self):
        self._w(self._REG_CALIBRATION, self._cal)
        return abs(self._r_signed(self._REG_POWER) * self._plsb)

# ── Constants ──────────────────────────────────────────────────────────────────

PROFILE_FILE  = '/var/lib/ups_monitor/battery_profile.pkl'
HISTORY_FILE  = '/tmp/ups_voltage_history.pkl'
LOG_FILE      = '/var/log/ups_monitor.csv'

# Your battery: 4× 5000mAh 21700 cells in parallel (1S4P)
RATED_WH         = 63.0   # Wh (from measured full discharge: 60.8 Wh)
FULL_VOLTAGE     = 4.014  # V (learned from your data)
CUTOFF_VOLTAGE   = 3.0    # V (1S Li-ion cutoff)
MIN_DISCHARGE_A  = 0.15   # A below this = not discharging
MIN_CHARGE_A     = 0.15   # A above this = charging

# Voltage→SOC lookup table built from YOUR actual discharge data
# Anchor: 4.176V=100%, 2.956V=0%, curve fitted to Li-ion chemistry
VCURVE = [
    (4.176, 100.0),
    (4.100,  94.0),
    (4.050,  89.0),
    (4.000,  83.0),
    (3.950,  76.0),
    (3.900,  69.0),
    (3.850,  62.0),
    (3.800,  55.0),
    (3.750,  48.0),
    (3.700,  41.0),
    (3.650,  35.0),
    (3.600,  28.0),
    (3.550,  22.0),
    (3.500,  17.0),
    (3.450,  12.0),
    (3.400,   8.0),
    (3.350,   5.0),
    (3.300,   3.0),
    (3.200,   1.5),
    (3.100,   0.5),
    (2.956,   0.0),
]

LOG_HEADERS = [
    'timestamp', 'datetime', 'voltage', 'current', 'power',
    'soc_pct', 'soc_source', 'status', 'wh_used', 'wh_remaining',
    'total_wh', 'full_voltage_learned', 'capacity_wh_learned',
    'charge_cycles', 'usb_connected'
]

# ── Voltage→SOC curve ─────────────────────────────────────────────────────────

def voltage_to_soc(v):
    """Interpolate SOC from voltage using the fitted curve."""
    if v >= VCURVE[0][0]:
        return 100.0
    if v <= VCURVE[-1][0]:
        return 0.0
    for i in range(len(VCURVE) - 1):
        v1, s1 = VCURVE[i]
        v2, s2 = VCURVE[i + 1]
        if v2 <= v <= v1:
            t = (v - v2) / (v1 - v2)
            return s2 + t * (s1 - s2)
    return 0.0

# ── Profile persistence ───────────────────────────────────────────────────────

def default_profile():
    return {
        'full_voltage_learned': FULL_VOLTAGE,
        'capacity_wh': RATED_WH,
        # Coulomb counting state
        'cc_active': False,       # True when we have a full-charge anchor
        'cc_wh_used': 0.0,        # Wh discharged since last full charge
        'cc_last_ts': None,       # Timestamp of last update
        # History
        'charge_cycles': 0,
        'full_voltage_observations': [],
        'created': time.time(),
    }

def load_profile():
    try:
        if os.path.exists(PROFILE_FILE):
            with open(PROFILE_FILE, 'rb') as f:
                p = pickle.load(f)
            # Migrate old fields
            for k, v in default_profile().items():
                if k not in p:
                    p[k] = v
            return p
    except:
        pass
    return default_profile()

def save_profile(p):
    try:
        os.makedirs(os.path.dirname(PROFILE_FILE), exist_ok=True)
        with open(PROFILE_FILE, 'wb') as f:
            pickle.dump(p, f)
        os.chmod(PROFILE_FILE, 0o666)
    except:
        pass

# ── Voltage history (for trend detection) ────────────────────────────────────

def load_history():
    try:
        if os.path.exists(HISTORY_FILE):
            with open(HISTORY_FILE, 'rb') as f:
                h = pickle.load(f)
            cutoff = time.time() - 600  # 10 min
            return [(t, v) for t, v in h if t > cutoff]
    except:
        pass
    return []

def save_history(h):
    try:
        with open(HISTORY_FILE, 'wb') as f:
            pickle.dump(h[-600:], f)
    except:
        pass

def voltage_trend_mv_per_min(history):
    """Return voltage trend in mV/min over last 30 seconds."""
    if len(history) < 2:
        return 0.0
    now = time.time()
    window = [(t, v) for t, v in history if now - t <= 30]
    if len(window) < 2:
        window = history[-5:]
    if len(window) < 2:
        return 0.0
    t0, v0 = window[0]
    t1, v1 = window[-1]
    dt = t1 - t0
    if dt < 1:
        return 0.0
    return (v1 - v0) / dt * 60 * 1000  # mV/min

# ── Status detection ──────────────────────────────────────────────────────────

def determine_status(current, trend_mv_min):
    """
    Current direction is ground truth.
    Positive current = battery receiving charge = Charging.
    Negative current = battery giving power = Discharging.
    Small current = use voltage trend to distinguish Standby vs slow charge/discharge.
    """
    if current > MIN_CHARGE_A:
        return 'Charging'
    if current < -MIN_DISCHARGE_A:
        return 'Discharging'
    # Dead zone: use trend
    if trend_mv_min > 1.0:
        return 'Charging'
    if trend_mv_min < -1.0:
        return 'Discharging'
    return 'Standby'

# ── Full-charge detection ─────────────────────────────────────────────────────

def is_at_full_charge(voltage, current, history):
    """
    Detect when battery has just reached full charge:
    - Voltage plateau (< 8mV variation over last 30s)
    - Low charge current (< 150mA) meaning charge controller tapering
    - Voltage > 3.9V
    """
    if voltage < 3.9:
        return False
    if abs(current) > 0.15:
        return False
    if len(history) < 10:
        return False
    recent_v = [v for _, v in history[-20:]]
    return (max(recent_v) - min(recent_v)) < 0.008

# ── SOC calculation ───────────────────────────────────────────────────────────

def update_soc(profile, voltage, current, power, status, history, now):
    """
    Update state-of-charge using coulomb counting when reference is available,
    voltage curve as fallback.
    Returns (soc_pct, soc_source, wh_used, wh_remaining)
    """
    capacity_wh = profile['capacity_wh']

    # Check for full charge event - reset coulomb counter
    if is_at_full_charge(voltage, current, history):
        if not profile['cc_active'] or profile['cc_wh_used'] > 1.0:
            # Fresh full charge detected
            if profile['cc_active'] and profile['cc_wh_used'] > 5.0:
                profile['charge_cycles'] += 1
                # Refine capacity estimate from this discharge
                # (only if we have a meaningful count)
                if profile['cc_wh_used'] > 20.0:
                    # Smooth update - 80% old, 20% new
                    old_cap = profile['capacity_wh']
                    # Approximate: if we used X Wh and voltage says Y% remains
                    soc_remaining = voltage_to_soc(voltage) / 100.0
                    implied_total = profile['cc_wh_used'] / (1.0 - soc_remaining) if soc_remaining < 0.99 else old_cap
                    if 30 < implied_total < 120:  # sanity check
                        profile['capacity_wh'] = 0.8 * old_cap + 0.2 * implied_total

        profile['cc_active'] = True
        profile['cc_wh_used'] = 0.0
        profile['cc_last_ts'] = now

        # Learn full voltage
        profile['full_voltage_observations'].append(voltage)
        profile['full_voltage_observations'] = profile['full_voltage_observations'][-50:]
        avg_full = sum(profile['full_voltage_observations']) / len(profile['full_voltage_observations'])
        if abs(avg_full - profile['full_voltage_learned']) < 0.3:
            profile['full_voltage_learned'] = 0.9 * profile['full_voltage_learned'] + 0.1 * avg_full

    # Integrate discharge energy
    if profile['cc_active'] and profile['cc_last_ts'] is not None:
        dt_hours = (now - profile['cc_last_ts']) / 3600.0
        if status == 'Discharging' and current < -0.05:
            profile['cc_wh_used'] += power * dt_hours
            # Clamp to capacity
            profile['cc_wh_used'] = min(profile['cc_wh_used'], capacity_wh)

    profile['cc_last_ts'] = now

    # Calculate SOC
    if profile['cc_active']:
        wh_used = profile['cc_wh_used']
        wh_remaining = max(0.0, capacity_wh - wh_used)
        soc_pct = (wh_remaining / capacity_wh) * 100.0
        # Sanity-check against voltage curve (don't let them diverge > 20%)
        vsoc = voltage_to_soc(voltage)
        if abs(soc_pct - vsoc) > 25:
            # Voltage says something very different - blend toward it slowly
            soc_pct = 0.8 * soc_pct + 0.2 * vsoc
        soc_source = 'coulomb'
    else:
        # No full-charge reference - use voltage curve
        soc_pct = voltage_to_soc(voltage)
        wh_remaining = capacity_wh * soc_pct / 100.0
        wh_used = capacity_wh - wh_remaining
        soc_source = 'voltage'

    return soc_pct, soc_source, wh_used, wh_remaining

# ── Logging ───────────────────────────────────────────────────────────────────

def ensure_log_headers():
    try:
        if not os.path.exists(LOG_FILE):
            os.makedirs(os.path.dirname(LOG_FILE), exist_ok=True)
            with open(LOG_FILE, 'w', newline='') as f:
                csv.writer(f).writerow(LOG_HEADERS)
            return
        with open(LOG_FILE, 'r') as f:
            first = f.readline().strip()
        if not first.startswith('timestamp'):
            # Prepend headers to existing file
            with open(LOG_FILE, 'r') as f:
                content = f.read()
            with open(LOG_FILE, 'w') as f:
                f.write(','.join(LOG_HEADERS) + '\n' + content)
    except:
        pass

def log_row(row):
    try:
        ensure_log_headers()
        with open(LOG_FILE, 'a', newline='') as f:
            csv.writer(f).writerow(row)
    except:
        pass

# ── Runtime estimate ──────────────────────────────────────────────────────────

def estimate_runtime(wh_remaining, power, status):
    """Return runtime dict or None."""
    if status != 'Discharging':
        return None
    if power < 0.5 or wh_remaining <= 0:
        return None
    hours = wh_remaining / power
    total_min = int(hours * 60)
    if total_min <= 0 or total_min > 1440:  # cap at 24h
        return None
    h, m = divmod(total_min, 60)
    return {
        'hours': h,
        'minutes': m,
        'total_minutes': total_min,
        'display': f'{h}h {m}m' if h > 0 else f'{m}m'
    }

def estimate_charge_time(wh_remaining, capacity_wh, current, status):
    """Return charge time dict or None."""
    if status != 'Charging':
        return None
    if current < 0.1:
        return None
    wh_needed = capacity_wh - wh_remaining
    if wh_needed <= 0:
        return None
    avg_charge_power = current * 3.7  # approximate
    hours = wh_needed / avg_charge_power
    total_min = int(hours * 60)
    if total_min <= 0 or total_min > 720:
        return None
    h, m = divmod(total_min, 60)
    return {
        'hours': h,
        'minutes': m,
        'total_minutes': total_min,
        'display': f'{h}h {m}m' if h > 0 else f'{m}m'
    }

# ── Main ──────────────────────────────────────────────────────────────────────

def get_status():
    try:
        ina = INA219()
        voltage = ina.voltage()
        current = ina.current_a()
        power   = ina.power_w()
    except Exception as e:
        return {'success': False, 'error': str(e)}

    now     = time.time()
    profile = load_profile()
    history = load_history()
    history.append((now, voltage))
    save_history(history)

    trend = voltage_trend_mv_per_min(history)
    status = determine_status(current, trend)

    soc_pct, soc_source, wh_used, wh_remaining = update_soc(
        profile, voltage, current, power, status, history, now)

    save_profile(profile)

    # Health
    if voltage < 3.2:
        health = 'Critical'
    elif voltage < 3.5:
        health = 'Low'
    elif soc_pct >= 80:
        health = 'Good'
    else:
        health = 'Fair'

    # USB detection: charging but no clear USB indicator -
    # infer from current direction and magnitude
    usb_connected = (current > 0.05)

    runtime     = estimate_runtime(wh_remaining, power, status)
    charge_time = estimate_charge_time(wh_remaining, profile['capacity_wh'], current, status)

    # Log
    log_row([
        round(now, 3),
        datetime.now().isoformat(),
        round(voltage, 4),
        round(current, 4),
        round(power, 4),
        round(soc_pct, 2),
        soc_source,
        status,
        round(wh_used, 3),
        round(wh_remaining, 3),
        round(profile['capacity_wh'], 2),
        round(profile['full_voltage_learned'], 4),
        round(profile['capacity_wh'], 2),
        profile['charge_cycles'],
        usb_connected,
    ])

    result = {
        'success': True,
        'voltage': round(voltage, 3),
        'current': round(current, 3),
        'power': round(power, 3),
        'soc_pct': round(soc_pct, 1),
        'soc_source': soc_source,
        'status': status,
        'health': health,
        'usb_connected': usb_connected,
        'voltage_trend_mv_min': round(trend, 2),
        'wh_used': round(wh_used, 3),
        'wh_remaining': round(wh_remaining, 3),
        'capacity_wh': round(profile['capacity_wh'], 2),
        'full_voltage_learned': round(profile['full_voltage_learned'], 3),
        'cc_active': profile['cc_active'],
        'charge_cycles': profile['charge_cycles'],
    }

    if runtime:
        result['runtime'] = runtime
    if charge_time:
        result['charge_time'] = charge_time

    return result


if __name__ == '__main__':
    print('Content-Type: application/json')
    print()
    print(json.dumps(get_status(), indent=2))
