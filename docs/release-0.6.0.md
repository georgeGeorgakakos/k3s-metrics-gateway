# Release 0.6.0: pipower on every Raspberry Pi node

Release 0.6.0 adds **pipower**, from [PiEnergyMetrics_estimator](https://github.com/georgeGeorgakakos/PiEnergyMetrics_estimator),
to the energy stack. Every Raspberry Pi node of a k3s cluster now reports one power value in watts, from OS-level
commands only:

| Board | Value | Endpoint | Labels |
|---|---|---|---|
| Raspberry Pi 5 / 500 / CM5 | sum of the PMIC rails' V × I | `/energy/metrics` | `quality="measured"`, `backend="pmic"` |
| Raspberry Pi 4 / 400 / 3 | pipower's model on CPU load, clock and core voltage | `/energy/estimates` | `quality="estimated"`, `method="pipower-model"`, `backend="model"` |

Next to the watts come the CPU utilisation, ARM clock, core voltage, SoC temperature, throttle flags, the sample
timestamp, and `pipower_info`, which names the board, the constants and their source. All of them are copied
unchanged from pipower's JSON samples. Full description: [energy-pipower.md](energy-pipower.md).

PowerJoular stays available for the Pi 4 and older, but is no longer deployed by default (`POWERJOULAR=on`).
Everything else (gateway, sidecar, `trust_raw`, Cloud Energy) is as in 0.5.3.

## Deploy

1. **Your PC:** commit, push, wait for CI to pass, tag `v0.6.0` and push the tag. Then wait for the Release workflow,
   which now also builds `ghcr.io/georgegeorgakakos/pipower:0.6.0`.
2. **Host B:**

   ```bash
   cd /opt/iccs/Scripts/SetupK3sMetric
   B=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.6.0
   for f in deploy/hosts/hostB/upgrade-hostB.sh deploy/hosts/hostB/hostB-ems-sidecar-patch.yaml \
            deploy/hosts/hostB/check-trust.sh deploy/onboard/kbtrust-query.sh; do
     sudo curl -fsSL $B/$f -o $(basename $f); done
   ENERGY_ESTIMATES=on bash upgrade-hostB.sh
   ```

3. **Every k3s cluster that has Raspberry Pi nodes**, on its k3s server. The gateway goes first (host A:
   `upgrade-hostA.sh`), then the energy stack:

   ```bash
   cd /opt/iccs/Scripts/SetupK3sMetric
   R=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.6.0
   sudo curl -fsSL $R/deploy/hosts/hostA/upgrade-hostA.sh -o upgrade-hostA.sh && bash upgrade-hostA.sh
   sudo curl -fsSL $R/energy/scripts/deploy-energy.sh -o deploy-energy.sh && sudo bash deploy-energy.sh
   # optional: per-node constants for the Pi 4 and older
   #   sudo PIPOWER_FILE=pipower-nodes.yaml bash deploy-energy.sh
   ```

   A cluster without Raspberry Pi nodes only needs the gateway upgrade. Step 5 of `deploy-energy.sh` then reports
   "no node labelled energy-board=rpi or rpi5".

## Check

```bash
cat /var/lib/swch-energy/textfile/pipower.prom                                  # on the Pi
sudo k3s kubectl -n swch-energy logs -l app.kubernetes.io/name=pipower --tail=5  # on the k3s server
sudo sh energy-cluster.sh
```
