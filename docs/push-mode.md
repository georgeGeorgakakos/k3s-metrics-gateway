# Push mode: k3s hosts that EMS cannot reach (edge devices behind NAT)

Normally EMS reads each cluster by opening its gateway: the sidecar on host B calls
`http://<host>/swch-metrics/...`. That needs an address host B can reach. Host A (193.225.250.240) has one.
An edge device on a LAN does not: for example a Raspberry Pi at 192.168.1.82 behind a router with one public IP,
where only SSH ports are forwarded.

In **push mode** (release 0.7.0) the device's gateway **connects out** to the EMS sidecar and keeps that one
connection open. The sidecar sends its collectors' requests over this connection, and the gateway answers on it.
Nothing connects into the device: no port forwarding, no VPN, no inbound rule. The connection goes in the same
direction as the registration, to the same address, with the same token.

```
pull (host A):   EMS sidecar ──── HTTP ────► gateway  http://193.225.250.240/swch-metrics
push (edge Pi):  EMS sidecar ◄─── WebSocket opened by the Pi ─── gateway  (192.168.1.82, behind NAT)
                        requests ──►  over that connection  ──► answers
```

Everything that works in pull mode works the same in push mode: topology, the `trust_raw` A1/A3 records,
energy (pipower, PMIC, …), the EMS topics, OptimusDB and the UI. The collectors do not know the difference.

## How it works

| Step | Edge device (gateway, `CONNECT_MODE=push`) | EMS sidecar (host B, ≥ 0.7.0) |
|---|---|---|
| 1 | registers at `POST …/api/register` with `url: relay://<cluster>` | adds gateway `<cluster>` with that URL |
| 2 | opens `ws://…/swch-metrics-ui/api/relay?name=<cluster>` with `Authorization: Bearer <registration token>` | checks the token and keeps the connection under `<cluster>` |
| 3 | — | a collector calls the gateway → the request goes over the connection |
| 4 | runs the request against itself (`http://127.0.0.1:8000`, API key included) and sends back the answer | gets the answer, as if it had called the gateway directly |
| 5 | reconnects within seconds when the connection drops (pings every 20 s) | waits up to 8 s for a reconnecting gateway before a request fails |

The gateway's own API key still applies to every request. The registration token is the only shared secret, as
in pull mode.

## Set up an edge device

On the device (k3s installed, Traefik as in k3s's default):

```bash
R=https://raw.githubusercontent.com/georgeGeorgakakos/k3s-metrics-gateway/v0.7.0
curl -fsSL $R/deploy/onboard/onboard-k3s-host.sh -o onboard-k3s-host.sh
sudo REGISTER_URL=http://193.225.251.34/swch-metrics-ui/api/register \
     REGISTER_TOKEN=<registration token of the EMS sidecar> \
     CLUSTER_NAME=<device id, e.g. raspberrypi5-3> SWARM_ID=swarm-01 \
     bash onboard-k3s-host.sh
```

`MODE=auto` (the default) chooses push when the host's address is private (10/8, 172.16/12, 192.168/16,
100.64/10) and no `PUBLIC_URL` is given. `MODE=push` or `MODE=pull` forces one. Step 6 ends with:

```
  ✓ registered with EMS: "action":"registered" as "id":"raspberrypi5-3"
  ✓ push connection to EMS open (EMS reads this cluster over it)
```

Then the energy stack, unchanged: `sudo bash deploy-energy.sh`.

A device registered earlier in pull mode, with an address EMS cannot reach, switches by running the onboarding
again. The same cluster (UID) is updated, not duplicated.

## Requirements

- **EMS sidecar 0.7.0 or later** on host B (`upgrade-hostB.sh`). Older sidecars refuse `relay://` registrations.
- The device reaches `http://193.225.251.34/swch-metrics-ui/` (port 80), exactly as for the registration.
- WebSocket upgrades pass the route in front of the sidecar. k3s's Traefik passes them by default. Traefik v3
  may close long-lived connections after its entry point's read timeout (60 s by default). The gateway reconnects
  within about a second, and a request made during those seconds waits for the connection.

## Check

```bash
# on the device
KEY=$(sudo k3s kubectl -n swarm-system get secret swch-metrics-gateway-auth -o jsonpath='{.data.API_KEY}' | base64 -d)
curl -s -H "X-API-Key: $KEY" http://localhost/swch-metrics/registration | python3 -m json.tool   # "mode": "push", "push": {"state": "connected"}
sudo k3s kubectl -n swarm-system logs deploy/swch-metrics-gateway | grep "push mode"
# on host B
curl -s -u admin:$PW http://localhost/swch-metrics-ui/api/relays | python3 -m json.tool          # connected, requests
```

In the EMS UI, under Gateways, the device shows `registered` `push` and "connected out".

## Environment (gateway)

| Variable | Default | Meaning |
|---|---|---|
| `CONNECT_MODE` | `pull` | `push`: register as `relay://<cluster>` and connect out (set by `onboard-k3s-host.sh` in the identity ConfigMap) |
| `RELAY_URL` | from `REGISTER_URL` (`/api/register` → `/api/relay`, `http` → `ws`) | the sidecar's push endpoint |
| `REGISTER_TOKEN` | — | sent as the bearer token |

Sidecar side: `RELAY_CONNECT_WAIT` (8 s), the time a request waits for a reconnecting gateway, and
`RELAY_REQUEST_TIMEOUT` (60 s).
