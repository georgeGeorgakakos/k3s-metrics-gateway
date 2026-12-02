#!/bin/sh
# Runs PowerJoular in "latest reading" mode (-o: file overwritten every second, no header,
# columns: Timestamp,CPU Usage,Total Power,CPU Power,GPU Power) and converts the reading
# into Prometheus text format for the node_exporter textfile collector.
set -eu
OUT="${OUT:-/textfile/powerjoular.prom}"
RAW="${RAW:-/tmp/powerjoular.now}"
INTERVAL="${INTERVAL:-5}"
PJ_BIN="${PJ_BIN:-powerjoular}"

$PJ_BIN -o "$RAW" &
PJ=$!
trap 'kill "$PJ" 2>/dev/null; exit 0' TERM INT

while kill -0 "$PJ" 2>/dev/null; do
  if [ -s "$RAW" ]; then
    tail -n 1 "$RAW" | awk -F, '
      NF >= 4 && $3 != "" {
        print "# HELP powerjoular_total_power_watts Estimated total power (CPU + GPU) from PowerJoular models."
        print "# TYPE powerjoular_total_power_watts gauge"
        printf "powerjoular_total_power_watts %s\n", $3
        print "# HELP powerjoular_cpu_power_watts Estimated CPU power from PowerJoular models."
        print "# TYPE powerjoular_cpu_power_watts gauge"
        printf "powerjoular_cpu_power_watts %s\n", $4
        print "# HELP powerjoular_cpu_usage CPU usage reported by PowerJoular."
        print "# TYPE powerjoular_cpu_usage gauge"
        printf "powerjoular_cpu_usage %s\n", $2
        ok = 1
      }
      END { exit ok ? 0 : 1 }' > "$OUT.tmp" && mv "$OUT.tmp" "$OUT" || rm -f "$OUT.tmp"
  fi
  sleep "$INTERVAL"
done
echo "powerjoular exited" >&2
exit 1
