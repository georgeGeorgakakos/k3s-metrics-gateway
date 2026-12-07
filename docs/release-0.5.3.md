# Release 0.5.3: swch-vm-power fix

Release 0.5.3 is release 0.5.2 ([release-0.5.2.md](release-0.5.2.md): native "since when" timestamps in the A1 / A3
records) plus one fix in the `swch-vm-power` image.

## What is fixed

The `swch-vm-power` image trains the Green Coding Cloud Energy model through `XGBRegressor`, xgboost's scikit-learn
API, which needs the `scikit-learn` package. The image did not install it, so on a node whose CPU is identified the
container stopped with `ImportError: sklearn needs to be installed in order to use this module` and wrote no
`cloud_energy_*` metrics. On a node whose CPU is not identified the container waits for the CPU to be configured
and never reaches the training, which is why earlier CI runs passed. The image now installs `scikit-learn==1.9.1`.

The gateway, the EMS sidecar and the `trust_raw` records are unchanged from 0.5.2.

## Deploy

1. **Your PC:** commit, push, wait for CI to pass, then tag `v0.5.3` and push the tag; wait for the Release workflow.
2. **Host B:**

   ```bash
   cd /opt/iccs/Scripts/SetupK3sMetric
   B=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.5.3
   for f in deploy/hosts/hostB/upgrade-hostB.sh deploy/hosts/hostB/hostB-ems-sidecar-patch.yaml \
            deploy/hosts/hostB/check-trust.sh deploy/onboard/kbtrust-query.sh; do
     sudo curl -fsSL $B/$f -o $(basename $f); done
   ENERGY_ESTIMATES=on bash upgrade-hostB.sh
   ```

3. **Host A:**

   ```bash
   cd /opt/iccs/Scripts/SetupK3sMetric
   sudo curl -fsSL https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.5.3/deploy/hosts/hostA/upgrade-hostA.sh -o upgrade-hostA.sh
   bash upgrade-hostA.sh
   ```

## Check

```bash
# host A: gateway image and, where swch-vm-power runs, its log
sudo k3s kubectl -n swarm-system get deploy swch-metrics-gateway -o jsonpath='{.spec.template.spec.containers[0].image}'; echo
sudo k3s kubectl -n swarm-system logs ds/swch-vm-power --tail=20 2>/dev/null
# host B, after a minute
bash kbtrust-query.sh
```
