# pipower on Raspberry Pi nodes (PiEnergyMetrics_estimator)

From release 0.6.0 every Raspberry Pi node of a k3s cluster runs **pipower**, from
[PiEnergyMetrics_estimator](https://github.com/georgeGeorgakakos/PiEnergyMetrics_estimator). pipower gives one
power reading per node, in watts, from OS-level commands only, with no extra hardware. Each sample says whether it
was **measured** or **estimated**:

| Board | pipower backend | How the watts are obtained | Served by the gateway at | Labels |
|---|---|---|---|---|
| Raspberry Pi 5, 500, 500+, CM5 | `pmic` | P = Σ V_rail × I_rail from `vcgencmd pmic_read_adc` | `/energy/metrics` | `quality="measured"` |
| Raspberry Pi 4, 400, CM4, 3 B, 3 B+ | `model` | P = P_idle + (P_max − P_idle) · u · f/f_max · (V/V_max)² | `/energy/estimates` (`ENERGY_DERIVED=true`) | `quality="estimated"`, `method="pipower-model"` |
| Zero, 1, 2 (no published profile) | `model` | the same model, with constants you supply | `/energy/estimates` | as above |

u is the CPU utilisation from `/proc/stat`, f the ARM clock (`vcgencmd measure_clock arm`), f_max the sysfs
`cpuinfo_max_freq`, and V the core voltage (`vcgencmd measure_volts core`). P_idle and P_max are published
whole-board figures per board, or your own. The method, the constants and their sources are documented in the
pipower repository: [methodology](https://github.com/georgeGeorgakakos/PiEnergyMetrics_estimator/blob/main/docs/methodology.md),
[CONSTANTS.md](https://github.com/georgeGeorgakakos/PiEnergyMetrics_estimator/blob/main/docs/CONSTANTS.md),
[ENERGY_METRICS_GUIDE.md](https://github.com/georgeGeorgakakos/PiEnergyMetrics_estimator/blob/main/docs/ENERGY_METRICS_GUIDE.md).

On a Pi 5 the PMIC rails are still published unchanged by `pi5-pmic` (`pi_pmic_rail_volts`, `pi_pmic_rail_amps`).
pipower adds their sum as one node value, with the CPU, clock, voltage, temperature and throttle signals next to it.
On a Pi 4, pipower replaces PowerJoular as the default estimator. PowerJoular can still run next to it
(`POWERJOULAR=on`), and the two then appear side by side with different `method` labels.

## 1. What runs on the node

`energy/derived/22-pipower.yaml`: DaemonSet `pipower` in `swch-energy`. It runs on every node that the energy-probe
labels `feature.node.kubernetes.io/energy-board=rpi` or `rpi5`.

1. The container runs `pipower watch --format json -i 5`, with pipower installed from its repository at a pinned
   commit. The image is `ghcr.io/georgegeorgakakos/pipower:<release>`, for linux/arm64 and linux/amd64.
2. pipower runs the **host's** `vcgencmd` through `chroot` into the host root, mounted read-only at `/host`.
   `/proc/stat` is host-wide in the container. `/proc/device-tree/model` is visible because the pod is privileged.
3. Every JSON sample is copied, unchanged, into `/var/lib/swch-energy/textfile/pipower.prom`.
4. node-exporter's textfile collector publishes the file. The gateway reads it like every other energy series.
   EMS receives it through the `energy-native` collector (Pi 5) and the `energy-estimates` collector (Pi 4).

## 2. Metrics

Every series carries `backend="pmic"`, `backend="model"`, or `backend="none"` if pipower could not start.

| pipower JSON field | Metric | Unit | Meaning |
|---|---|---|---|
| `watts` | `pipower_power_watts` | W | board power: PMIC sum (pmic) or model (model) |
| `util` | `pipower_cpu_utilization_ratio` | 0–1 | whole-system CPU utilisation over the sample interval |
| `freq_mhz` | `pipower_arm_frequency_megahertz` | MHz | actual ARM clock (drops when throttled) |
| `core_v` | `pipower_core_volts` | V | core voltage |
| `temp_c` | `pipower_soc_temperature_celsius` | °C | SoC temperature |
| `throttled` | `pipower_throttled_flags` | bit mask | `vcgencmd get_throttled`; bits 0–3 set = under-voltage / throttling **now**, so the reading is not trustworthy |
| `ts` | `pipower_sample_timestamp_seconds` | s (Unix) | when pipower took the sample |
| — | `pipower_info{board, profile, profile_source, p_idle, p_max, v_max, pipower_version, pipower_commit, interval_seconds}` | 1 | which board, which constants and where they come from; `error` when pipower stopped |
| — | `pipower_up` | 1 / 0 | pipower is producing samples |

No value is converted, rounded or combined. A field that pipower does not report on a board is left out, not
written as zero. Example from a Pi 4 (model):

```
pipower_up{backend="model"} 1
pipower_info{backend="model",board="Raspberry Pi 4 Model B Rev 1.4",profile="Raspberry Pi 4 Model B",profile_source="pidramble.com (J. Geerling): USB-C meter, idle vs stress --cpu 4",p_idle="2.7",p_max="6.4",v_max="",pipower_version="0.1.0",pipower_commit="1201d1e4…",interval_seconds="5"} 1
pipower_power_watts{backend="model"} 2.6362745098039215
pipower_cpu_utilization_ratio{backend="model"} 0.009803921568627416
pipower_arm_frequency_megahertz{backend="model"} 1500.0
pipower_core_volts{backend="model"} 0.85
pipower_soc_temperature_celsius{backend="model"} 48.2
pipower_throttled_flags{backend="model"} 0
pipower_sample_timestamp_seconds{backend="model"} 1797520925.269925
```

At the gateway and in EMS the same series gain `node`, `exporter`, `unit`, `quality` and, for estimates,
`method="pipower-model"`.

## 3. Constants for the Pi 4 and older

The model needs P_idle and P_max. Each node takes them from the first of these that has a value:

1. ConfigMap **`swch-energy-pipower`** (`nodes.yaml`), per node:
   ```yaml
   default: {}
   nodes:
     pi4-01: {p_idle: 2.6, p_max: 6.3, v_max: 0.9}   # from a USB-C meter or a smart plug, once
     pi4-02: {profile: pi4-rpiltd}                   # another published profile (pipower profiles)
     pi0-01: {p_idle: 0.7, p_max: 1.2}               # boards without a published profile need both
   ```
   Load it with `sudo PIPOWER_FILE=pipower-nodes.yaml bash deploy-energy.sh`, or edit it with
   `sudo k3s kubectl -n swch-energy edit configmap swch-energy-pipower`, then run
   `sudo k3s kubectl -n swch-energy rollout restart ds/pipower`.
2. The host's calibration file **`/etc/pipower/config.json`**. Write it on the Pi with
   `sudo PIPOWER_CONFIG=/etc/pipower/config.json pipower calibrate`. On a Pi 4 this sets V_max; on a Pi 5 it also
   sets P_idle and P_max.
3. pipower's **published profile** for the board (`pipower profiles`).

`pipower_info` shows which values were used and where they came from (`profile_source`).

## 4. Deploy

Run on the k3s server, after the gateway runs 0.6.0:

```bash
sudo bash deploy-energy.sh                                  # pipower on every Pi (default PIPOWER=on)
sudo PIPOWER_FILE=pipower-nodes.yaml bash deploy-energy.sh  # with per-node constants
sudo POWERJOULAR=on bash deploy-energy.sh                   # also PowerJoular on Pi 4 and older
sudo PIPOWER=off bash deploy-energy.sh                      # without pipower
```

Step 5 prints, per Pi, the board, the constants and the first sample. Step 7 prints one line per node, for example:

```
  ✓ pi5-01: measured (pmic, pipower = 4.812 W)
  ✓ pi4-01: estimated, pipower-model = 3.214 W (rpi)
```

On host B the collectors `energy-native` and `energy-estimates` forward the values to EMS
(`ENERGY_ESTIMATES=on bash upgrade-hostB.sh`).

## 5. Prerequisites on the Pi

| Need | Why | Check |
|---|---|---|
| 64-bit OS (Raspberry Pi OS 64-bit, DietPi arm64, Ubuntu arm64) | the images are linux/arm64 | `uname -m` → `aarch64` |
| k3s agent joined; memory cgroup enabled | DaemonSets; CPU usage | `grep memory /proc/cgroups` |
| host `vcgencmd` at `/usr/bin/vcgencmd` (`raspi-utils` / `libraspberrypi-bin`; Raspberry Pi OS and DietPi have it) | clock, voltage, temperature, throttling, PMIC | `vcgencmd measure_clock arm` |
| energy stack of 0.6.0 (`deploy-energy.sh`) | energy-probe labels, node-exporter textfile collector | `sudo sh energy-cluster.sh` |

If `vcgencmd` is somewhere else, set `HOST_VCGENCMD` in the DaemonSet. Without `vcgencmd` the model falls back to
u only, and the Pi 5 cannot be measured.

## 6. Check

```bash
# on the Pi
cat /var/lib/swch-energy/textfile/pipower.prom
# on the k3s server
sudo k3s kubectl -n swch-energy logs -l app.kubernetes.io/name=pipower --tail=5
sudo sh energy-cluster.sh
KEY=$(sudo k3s kubectl -n swarm-system get secret swch-metrics-gateway-auth -o jsonpath='{.data.API_KEY}' | base64 -d)
curl -s -H "X-API-Key: $KEY" "http://localhost/swch-metrics/energy/metrics?metric=pipower_" | python3 -m json.tool    # Pi 5
curl -s -H "X-API-Key: $KEY" "http://localhost/swch-metrics/energy/estimates" | python3 -m json.tool                 # Pi 4
```

## 7. Limits

- **Pi 4 and older: estimate.** The absolute error depends mostly on P_idle and P_max. Calibrate once per board
  with a meter or a smart plug (section 3). I/O, USB and network load enter the model only through CPU utilisation.
- **Pi 5: rails, not wall power.** The PMIC sum excludes USB devices and input-regulator losses, so it reads below
  a USB-C meter.
- **Throttling:** when `pipower_throttled_flags & 0xF` is not 0, the reading was taken during under-voltage or
  throttling.
- **Not yet run on a Pi in our cluster.** The container is tested in CI against pipower's fake `vcgencmd` and
  fixtures. The first run on a Pi 4 (DietPi) and a Pi 5 is still to be done.
- **Raspberry Pi outside k3s:** pipower can run there as a plain command or systemd service (see its README), but
  the gateway only collects from nodes of its own cluster.
