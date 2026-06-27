#!/usr/bin/env python3
"""
UPS Battery Monitor - Log Analyzer v10
Matches v10 log format: coulomb counting SOC, clean status
"""

import csv, os, sys
from datetime import datetime
from collections import defaultdict

LOG_FILE = '/var/log/ups_monitor.csv'

VCURVE = [
    (4.176,100),(4.100,94),(4.050,89),(4.000,83),(3.950,76),
    (3.900,69),(3.850,62),(3.800,55),(3.750,48),(3.700,41),
    (3.650,35),(3.600,28),(3.550,22),(3.500,17),(3.450,12),
    (3.400,8),(3.350,5),(3.300,3),(3.200,1.5),(3.100,0.5),(2.956,0)
]

def voltage_to_soc(v):
    if v >= VCURVE[0][0]: return 100.0
    if v <= VCURVE[-1][0]: return 0.0
    for i in range(len(VCURVE)-1):
        v1,s1 = VCURVE[i]; v2,s2 = VCURVE[i+1]
        if v2 <= v <= v1:
            t = (v-v2)/(v1-v2)
            return s2 + t*(s1-s2)
    return 0.0

def load_rows():
    rows = []
    try:
        with open(LOG_FILE, 'r') as f:
            reader = csv.DictReader(f)
            for row in reader:
                try:
                    rows.append({
                        'ts':        float(row.get('timestamp', 0)),
                        'dt':        row.get('datetime',''),
                        'voltage':   float(row.get('voltage', 0)),
                        'current':   float(row.get('current', 0)),
                        'power':     float(row.get('power', 0)),
                        'soc':       float(row.get('soc_pct', row.get('percentage', 0))),
                        'soc_src':   row.get('soc_source', 'voltage'),
                        'status':    row.get('status', ''),
                        'wh_used':   float(row.get('wh_used', row.get('wh_used_since_full', 0))),
                        'wh_rem':    float(row.get('wh_remaining', 0)),
                        'total_wh':  float(row.get('total_wh', row.get('total_capacity_wh', 0))),
                        'cycles':    int(float(row.get('charge_cycles', row.get('charge_cycles_completed', 0)))),
                        'usb':       row.get('usb_connected', 'False') == 'True',
                    })
                except (ValueError, KeyError):
                    continue
    except FileNotFoundError:
        print(f"Log file not found: {LOG_FILE}")
        sys.exit(1)
    return rows

def fmt_duration(hours):
    d = int(hours // 24)
    h = int(hours % 24)
    m = int((hours * 60) % 60)
    if d > 0: return f"{d}d {h}h {m}m"
    if h > 0: return f"{h}h {m}m"
    return f"{m}m"

def main():
    rows = load_rows()
    if not rows:
        print("No data found.")
        return

    W = 70
    print("=" * W)
    print("  UPS BATTERY MONITOR — LOG ANALYSIS v10")
    print("=" * W)
    print()

    # Duration
    t0, t1 = rows[0]['ts'], rows[-1]['ts']
    dur_h = (t1 - t0) / 3600
    dt0 = rows[0]['dt'][:16]
    dt1 = rows[-1]['dt'][:16]
    print(f"  Readings : {len(rows):,}")
    print(f"  From     : {dt0}")
    print(f"  To       : {dt1}")
    print(f"  Duration : {fmt_duration(dur_h)}")
    print()

    voltages = [r['voltage'] for r in rows]
    currents = [r['current'] for r in rows]
    powers   = [r['power']   for r in rows]

    print(f"  VOLTAGE  min={min(voltages):.3f}V  max={max(voltages):.3f}V  avg={sum(voltages)/len(voltages):.3f}V")
    print(f"  CURRENT  min={min(currents):.3f}A  max={max(currents):.3f}A  avg={sum(currents)/len(currents):.3f}A")
    print(f"  POWER    min={min(powers):.3f}W  max={max(powers):.3f}W  avg={sum(powers)/len(powers):.3f}W")
    print()

    # Status breakdown
    status_counts = defaultdict(int)
    for r in rows:
        status_counts[r['status']] += 1
    total = len(rows)
    print("  STATUS BREAKDOWN")
    for s in ['Discharging','Charging','Standby','Stabilizing']:
        n = status_counts.get(s, 0)
        bar = '█' * int(n/total*40)
        print(f"    {s:12s} {n:6,}  ({n/total*100:5.1f}%)  {bar}")
    print()

    # SOC source breakdown
    src_counts = defaultdict(int)
    for r in rows:
        src_counts[r['soc_src']] += 1
    if src_counts:
        print("  SOC SOURCE")
        for src, n in src_counts.items():
            print(f"    {src:12s} {n:6,}  ({n/total*100:5.1f}%)")
        print()

    # Energy
    wh_vals = [r['wh_used'] for r in rows if r['wh_used'] > 0]
    max_wh = max(wh_vals) if wh_vals else 0
    cur_wh = rows[-1]['wh_used']
    max_cycles = max(r['cycles'] for r in rows)
    total_wh_latest = rows[-1]['total_wh']

    print("  ENERGY")
    print(f"    Capacity (learned)  : {total_wh_latest:.2f} Wh")
    print(f"    Max Wh in session   : {max_wh:.3f} Wh")
    print(f"    Current Wh used     : {cur_wh:.3f} Wh")
    print(f"    Charge cycles       : {max_cycles}")
    print()

    # Full discharge sessions
    # Find sessions where voltage went from >3.9V to <3.3V
    sessions = []
    in_discharge = False
    session_start = None
    session_start_v = None

    for r in rows:
        if not in_discharge and r['voltage'] > 3.9 and r['status'] == 'Discharging':
            in_discharge = True
            session_start = r
            session_start_v = r['voltage']
        elif in_discharge and r['voltage'] < 3.2:
            # Calculate session
            wh = r['wh_used'] - session_start['wh_used'] if r['wh_used'] >= session_start['wh_used'] else r['wh_used']
            dur = (r['ts'] - session_start['ts']) / 3600
            if dur > 1:  # at least 1 hour
                sessions.append({
                    'start': session_start['dt'][:16],
                    'end': r['dt'][:16],
                    'start_v': session_start_v,
                    'end_v': r['voltage'],
                    'wh': wh,
                    'hours': dur
                })
            in_discharge = False

    if sessions:
        print("  DISCHARGE SESSIONS DETECTED")
        for i, s in enumerate(sessions):
            print(f"    Session {i+1}: {s['start']} → {s['end']}")
            print(f"      {s['start_v']:.3f}V → {s['end_v']:.3f}V  |  {s['hours']:.1f}h  |  {s['wh']:.1f} Wh")
        print()

    # USB time
    usb_n = sum(1 for r in rows if r['usb'])
    print(f"  USB CONNECTED  {usb_n:,} readings ({usb_n/total*100:.1f}%)")
    print()

    # Current readings
    print("  RECENT READINGS (last 20)")
    print(f"  {'Time':16s}  {'Volt':6s}  {'Cur':7s}  {'Pwr':6s}  {'SOC':6s}  {'Src':8s}  {'Status':12s}  {'WhUsed':8s}")
    print("  " + "─"*78)
    for r in rows[-20:]:
        t = r['dt'][5:16].replace('T',' ')
        print(f"  {t:16s}  {r['voltage']:.3f}V  {r['current']:+.3f}A  {r['power']:.2f}W  {r['soc']:5.1f}%  {r['soc_src']:8s}  {r['status']:12s}  {r['wh_used']:.3f}Wh")

    print()
    print("=" * W)

if __name__ == '__main__':
    main()
