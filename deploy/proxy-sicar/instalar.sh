#!/bin/sh
# Turns a small Brazilian VM (e.g. Oracle Cloud Always Free, region São Paulo) into the
# HTTPS proxy the CAR Aberto collector uses to reach Sicar, which answers only
# Brazilian addresses. Allows a single client IP and a single destination.
#
# Usage (as root on the VM):  sh instalar.sh <collector_ip> <proxy_user> <proxy_password>
# Then on the collector set SICAR_PROXY=http://<user>:<password>@<vm_ip>:8888
set -eu
CLIENT="$1"; USER="$2"; PASS="$3"
apt-get update -qq && apt-get install -y -qq tinyproxy >/dev/null
cat > /etc/tinyproxy/tinyproxy.conf <<CONF
User tinyproxy
Group tinyproxy
Port 8888
Timeout 600
MaxClients 20
LogLevel Notice
Syslog On
Allow $CLIENT
BasicAuth $USER $PASS
# Only CONNECT tunnels to Sicar's GeoServer: nothing else can be reached through this proxy.
ConnectPort 443
FilterDefaultDeny Yes
Filter "/etc/tinyproxy/filter"
FilterType ere
CONF
echo '^geoserver\.car\.gov\.br$' > /etc/tinyproxy/filter
chmod 640 /etc/tinyproxy/tinyproxy.conf; chgrp tinyproxy /etc/tinyproxy/tinyproxy.conf
systemctl enable --now tinyproxy && systemctl restart tinyproxy
# Host firewall: port 8888 only from the collector (Oracle images ship iptables rules).
iptables -I INPUT -p tcp --dport 8888 -s "$CLIENT" -j ACCEPT
iptables -A INPUT -p tcp --dport 8888 -j DROP
command -v netfilter-persistent >/dev/null && netfilter-persistent save || true
echo "proxy ready on :8888 for $CLIENT -> geoserver.car.gov.br"
