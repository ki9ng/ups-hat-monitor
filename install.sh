#!/bin/bash
# UPS HAT (D) Web Monitor — installer
# Deploys the coulomb-counting CGI monitor + dashboard + log analyzer on a
# Raspberry Pi (Debian / Raspberry Pi OS). Run as root.
set -euo pipefail

echo "========================================="
echo " UPS HAT (D) Web Monitor — install"
echo "========================================="

if [ "$EUID" -ne 0 ]; then echo "Please run as root (sudo)"; exit 1; fi

SRC="$(cd "$(dirname "$0")" && pwd)"

# 1. Packages
echo "[1/8] Installing packages..."
apt-get update
apt-get install -y python3 python3-smbus i2c-tools apache2

# 2. Enable I2C
echo "[2/8] Enabling I2C..."
for CFG in /boot/firmware/config.txt /boot/config.txt; do
    if [ -f "$CFG" ]; then
        grep -q "^dtparam=i2c_arm=on" "$CFG" || echo "dtparam=i2c_arm=on" >> "$CFG"
        echo "  i2c enabled in $CFG"; break
    fi
done
modprobe i2c-dev || true
grep -q "^i2c-dev" /etc/modules || echo "i2c-dev" >> /etc/modules

# 3. Apache CGI
echo "[3/8] Enabling Apache CGI..."
a2enmod cgid 2>/dev/null || a2enmod cgi 2>/dev/null || true
mkdir -p /usr/lib/cgi-bin

# 4. CGI status script
echo "[4/8] Installing CGI script..."
install -m 0755 -o www-data -g www-data "$SRC/ups_status.py" /usr/lib/cgi-bin/ups_status.py

# 5. Dashboard
echo "[5/8] Installing dashboard..."
[ -d /var/www/html ] || mkdir -p /var/www/html
install -m 0644 -o www-data -g www-data "$SRC/ups_monitor.html" /var/www/html/ups_monitor.html

# 6. Writable state paths the CGI needs (www-data is the CGI user)
echo "[6/8] Creating state/log paths..."
install -d -m 0755 -o www-data -g www-data /var/lib/ups_monitor      # battery_profile.pkl
touch /var/log/ups_monitor.csv
chown www-data:www-data /var/log/ups_monitor.csv
chmod 0664 /var/log/ups_monitor.csv

# 7. I2C permissions for www-data
echo "[7/8] Granting www-data I2C access..."
usermod -a -G i2c www-data
cat > /etc/udev/rules.d/99-i2c.rules <<'EOF'
SUBSYSTEM=="i2c-dev", GROUP="i2c", MODE="0660"
EOF
udevadm control --reload-rules; udevadm trigger

# 8. Log analyzer + restart
echo "[8/8] Installing log analyzer and restarting Apache..."
install -m 0755 "$SRC/analyze_ups_logs.py" /usr/local/bin/analyze_ups_logs.py
systemctl restart apache2

echo ""
echo "Testing I2C bus 1 for UPS HAT at 0x43..."
if i2cdetect -y 1 2>/dev/null | grep -q "43"; then
    echo "  ✓ UPS HAT detected at 0x43"
else
    echo "  ⚠ Not detected yet — a reboot is usually needed after first I2C enable."
fi

IP="$(hostname -I | awk '{print $1}')"
echo ""
echo "Done. Dashboard:  http://${IP}/ups_monitor.html"
echo "Log:              /var/log/ups_monitor.csv   (analyze: analyze_ups_logs.py)"
echo "If 0x43 was not detected, run: sudo reboot"
