# Commands to get full day's data for analysis

# Run analyzer
sudo /usr/local/bin/analyze_ups_logs.py

# Get total line count
wc -l /var/log/ups_monitor.csv

# Show first 5 and last 50 entries
echo "=== FIRST 5 ENTRIES ==="
head -6 /var/log/ups_monitor.csv

echo ""
echo "=== LAST 50 ENTRIES ==="
tail -50 /var/log/ups_monitor.csv

# Get voltage statistics over time
echo ""
echo "=== VOLTAGE PROGRESSION ==="
awk -F, 'NR>1 {print $2, $3}' /var/log/ups_monitor.csv | head -10
echo "..."
awk -F, 'NR>1 {print $2, $3}' /var/log/ups_monitor.csv | tail -10

# Get discharge statistics
echo ""
echo "=== DISCHARGE ANALYSIS ==="
awk -F, 'NR>1 && $7=="Discharging" {sum+=$4; count++} END {print "Avg discharge current:", sum/count, "A over", count, "readings"}' /var/log/ups_monitor.csv

# Check for any charging periods
echo ""
echo "=== CHARGING PERIODS ==="
awk -F, 'NR>1 && $7=="Charging" {count++} END {print "Charging readings:", count}' /var/log/ups_monitor.csv
