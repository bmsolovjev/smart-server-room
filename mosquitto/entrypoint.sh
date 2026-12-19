#!/bin/sh
set -eu
mkdir -p /mosquitto/auth
PASSFILE=/mosquitto/auth/passwords
rm -f "$PASSFILE"
mosquitto_passwd -b -c "$PASSFILE" backend "${MQTT_PASSWORD:?}"
mosquitto_passwd -b "$PASSFILE" climate "${CLIMATE_PASSWORD:?}"
mosquitto_passwd -b "$PASSFILE" power "${POWER_PASSWORD:?}"
mosquitto_passwd -b "$PASSFILE" security "${SECURITY_PASSWORD:?}"
chown mosquitto:mosquitto "$PASSFILE"
chmod 600 "$PASSFILE"
exec mosquitto -c /mosquitto/config/mosquitto.conf
