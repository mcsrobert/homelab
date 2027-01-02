# Homelab

My GitOps-driven homelab running ~20 self-hosted applications on a low-power ARM
Kubernetes cluster. Infrastructure and application configuration are fully
declarative and managed through [FluxCD](https://fluxcd.io),
[Ansible](https://docs.ansible.com), [GitHub
Actions](https://docs.github.com/en/actions) and
[Renovate](https://docs.renovatebot.com), covering everything from initial
OS image builds to automated dependency updates.

## Repository

This repository currently consists of 4 main directories:

- [Armbian](./armbian/): builds a custom image for the RK1 compute modules,
  based on the 6.1 BSP kernel for NPU support. Also pre-configures various
  settings such as disabling swap.

- [Ansible](./ansible/): playbooks to configure hosts, install/upgrade packages,
  k3s, GPU/NPU drivers, kube-vip and more.

- [Containers](./containers/): custom container images, built and tested in
  pull requests and published to GHCR from `main` by GitHub Actions.

- [Kubernetes](./kubernetes/): cluster bootstrap and manifests for FluxCD.
  Manifests follow this structure:
  `apps/<namespace>/<app>/<kustomization>/<name>.yaml`, where each
  app has one or more FluxCD Kustomizations, which can depend on each other.
  For example: `apps/default/immich/cnpg/database.yaml`.

## Hardware

My homelab consists of a small k3s cluster and a NAS.

### Nodes

| Device | Role | SoC | CPU | RAM | Storage | OS |
| ------ | ---- | --- | --- | --- | ------- | -- |
| [Turing Pi RK1](https://turingpi.com/product/turing-rk1/) | k3s server | RK3588 | 4x Cortex-A76 + 4x Cortex-A55 | 32GB LPDDR4 | 512GB NVMe | Armbian |
| [Turing Pi RK1](https://turingpi.com/product/turing-rk1/) | k3s server | RK3588 | 4x Cortex-A76 + 4x Cortex-A55 | 16GB LPDDR4 | 512GB NVMe | Armbian |
| [Turing Pi RK1](https://turingpi.com/product/turing-rk1/) | k3s server | RK3588 | 4x Cortex-A76 + 4x Cortex-A55 | 16GB LPDDR4 | 512GB NVMe | Armbian |
| [Raspberry Pi 4B](https://www.raspberrypi.com/products/raspberry-pi-4-model-b/) | k3s agent | BCM2711 | 4x Cortex-A72 | 8GB LPDDR4 | 128GB USB | Raspberry Pi OS |
| Synology DS923+ | NAS | Ryzen R1600 | 2x Zen | 4GB DDR4 ECC | 4x 4TB HDD (RAID5) | DSM |

### Peripherals

- [Turing Pi 2.5](https://turingpi.com/product/turing-pi-2-5/): carrier board
  for the three RK1s, with the BMC, power and network switch.
- [ConBee II](https://phoscon.de/en/conbee2): USB Zigbee coordinator, plugged
  into the Raspberry Pi 4B.
- [CyberPower
  CP1600EPFCLCD](https://www.cyberpower.com/eu/en/product/sku/cp1600epfclcd):
  UPS (1600 VA / 1000 W, pure sine), connected to the NAS over USB.

## Software

Quick overview of the core components of my stack and why they were picked
(over other options). Due to the limited hardware, I often prefer lightweight
options, as long as they offer enough features.

### Kubernetes

- [k3s](https://k3s.io) - Resource-optimized Kubernetes distribution that works
  well on ARM. Easier to play with the NPU than Talos.
- [kube-vip](https://kube-vip.io) - Provides a virtual IP for the control plane.
- [FluxCD](https://fluxcd.io) - GitOps for Kubernetes with native
  [SOPS](https://getsops.io) support.
- [flux-operator](https://fluxoperator.dev) - Manages FluxCD deployments
  declaratively.

### Storage

- [Longhorn](https://longhorn.io) - Kubernetes-native block storage. Lighter
  alternative to Rook-Ceph.
- [Garage](https://garagehq.deuxfleurs.fr) - Lightweight S3 object storage. Used
  for [CNPG](https://cloudnative-pg.io) backups via the
  [Barman Cloud Plugin](https://cloudnative-pg.io/plugin-barman-cloud/docs/usage/)
  ([Barman](https://pgbarman.org),
  [Barman Cloud](https://docs.pgbarman.org/release/3.12.1/user_guide/barman_cloud.html))
  and daily Habitica MongoDB `mongodump` archives.
- [NFS](https://en.wikipedia.org/wiki/Network_File_System) - Mounts large data
  sets that are not latency-sensitive directly from the NAS (e.g. Immich
  library, Garage data). Longhorn volumes are backed up via NFS too.
- [Hyper Backup](https://www.synology.com/en-global/dsm/feature/hyper_backup) -
  Sends encrypted, versioned backups of the NAS off-site for disaster recovery.
  Used in combination with immutable snapshots to protect against ransomware.

### Databases

- [CloudNativePG](https://cloudnative-pg.io) - Postgres operator with continuous
  WAL archiving and scheduled backups to Garage.
- [Dragonfly](https://www.dragonflydb.io) - Lightweight Redis-compatible cache.
- [MongoDB](https://www.mongodb.com/docs/kubernetes/current/) - Managed via the
  MongoDB Kubernetes Operator for apps that require it (Habitica).

### Network

- [Flannel](https://github.com/flannel-io/flannel) - CNI provided by k3s.
  Considering Cilium for more features.
- [MetalLB](https://metallb.io) - Bare-metal load balancer using Layer 2.
  Replaces ServiceLB offered by k3s, as it only works on host IPs.
- [Traefik](https://traefik.io) - Application proxy. Replaced the one bundled
  with k3s for more control and migrated from Ingress to the
  [Gateway API](https://gateway-api.sigs.k8s.io). Considering switching to
  Envoy.
- [Blocky](https://0xerr0r.github.io/blocky/) - DNS proxy and ad-blocker for the
  local network.

### Observability

- [Victoria Metrics](https://victoriametrics.com/products/open-source/) -
  Scrapes and stores metrics. Lighter alternative to Prometheus.
- [Victoria Logs](https://victoriametrics.com/products/victorialogs/) - Collects
  and stores logs. Lighter alternative to Loki.
- [Grafana](https://grafana.com) - Explores metrics, logs and dashboards.
- [Alertmanager](https://prometheus.io/docs/alerting/latest/alertmanager/) -
  Groups, inhibits and silences alerts. Sends notifications to
  [ntfy](https://ntfy.sh).

### Security

- [cert-manager](https://cert-manager.io) - Automates X.509 certificate
  management.
- [OpenBao](https://openbao.org) - Manages, stores and distributes sensitive
  data including secrets, certificates and keys.
- [External Secrets](https://external-secrets.io) - Syncs secrets from OpenBao
  into Kubernetes, avoiding hardcoded credentials.
- [Kyverno](https://kyverno.io) - Enforces Kubernetes-native policies for
  security and automation.
- [Falco](https://falco.org) - Provides runtime security across hosts,
  containers and Kubernetes.

### AuthN / AuthZ

- [Authelia](https://www.authelia.com) - Provides OIDC and acts as a ForwardAuth
  proxy. Lighter alternative to Authentik or Keycloak. Tried Pocket ID, but it
  doesn't offer ForwardAuth.
- [LLDAP](https://github.com/lldap/lldap) - Lightweight LDAP backend for
  Authelia, with a UI for user management.

## Applications

- **Personal:** Immich, Vaultwarden, Mealie, Habitica, Homepage.
- **Home automation:** Home Assistant, Zigbee2MQTT, Mosquitto, Ring-MQTT,
  iSponsorBlockTV.
- **Media:** Jellyfin, Sonarr, Radarr, Prowlarr, Bazarr, qBittorrent.
- **Development:** T3 Code, Renovate Operator, Actions Runner Controller.

## Cloud Dependencies

Even though it's a homelab, I still rely on several cloud services. I pay for
the critical ones and use free tiers for the rest. In the future I might
self-host some of these. I have recently started to prefer EU-based cloud
services.

| Service | Use | Cost |
| ------- | --- | ---- |
| [Cloudflare](https://www.cloudflare.com/products/registrar/) | Domain | ~€17/yr |
| [Hetzner Storage Box](https://www.hetzner.com/storage/storage-box/bx21/) | Remote backup (10TB) | ~€25/mo |
| [Let's Encrypt](https://letsencrypt.org/) | Certificates | Free |
| [Tailscale](https://tailscale.com/) | VPN for remote access | Free |
| [GitHub](https://github.com/) | Hosting of this repository + CI | Free |
| [Simple Mail Service](https://simplemailservice.eu) | SMTP | Free |
| [ntfy.sh](https://ntfy.sh) | Notifications | Free |
| [healthchecks.io](https://healthchecks.io) | Heartbeat monitor | Free |

## Operations

### Change pipeline

Every change reaches `main` through a pull request, opened by me, a coding
agent or Renovate. Renovate PRs go through a six-day soak first. Minor, patch and
digest updates then merge themselves during a merge window, weekdays between
09:00 and 18:00, when I'm around to notice breakage. Major and high-risk updates
(such as k3s, Kubernetes and Longhorn) wait for review. Updates of my own images
skip the soak and the merge window. Most CI checks also run locally as git
hooks. Host changes under `ansible/` pass the same checks but are applied by
hand through mise, which runs `ansible-playbook`.

```mermaid
flowchart TD
  pr["Pull Request"]
  diff["Rendered diff<br/>posted on the PR"]
  ci["CI: lint, render, schema validation,<br/>workflow and secret scanning"]
  soak["Soak: 6 days<br/>(my own images skip it)"]
  review["Review and merge"]
  autoMerge["Auto-merge<br/>in merge window"]
  merge["main"]
  flux["Flux reconcile"]
  kyverno["Kyverno admission"]
  workloads["Workloads rolled out"]
  falco["Falco runtime detection"]
  alert["Alert"]
  image["Custom image<br/>pushed to registry"]

  pr -.-> diff
  pr --> ci
  ci -- "Renovate PR" --> soak
  soak --> autoMerge --> merge
  soak -- "major or high-risk" --> review
  ci --> review --> merge
  merge --> flux --> kyverno --> workloads
  flux -. "failed reconcile" .-> alert
  workloads -. "unhealthy" .-> alert
  workloads -. "syscalls" .-> falco -. "detections" .-> alert
  alert -. "fix or exception" .-> pr
  merge -- "containers/ changed" --> image
  image -. "Renovate scan" .-> pr
```

### Failure domains

| Failure | Impact | Recovery |
| ------- | ------ | -------- |
| Raspberry Pi 4B | Zigbee, as the ConBee II stick is plugged in there | Move the stick to an RK1 |
| One RK1 node | Single-replica apps restart elsewhere | Automatic |
| Two RK1 nodes | etcd quorum lost; running pods keep running | Bring a node back, or `k3s server --cluster-reset` |
| Turing Pi board | Control plane and nearly all workloads | Replace the board |
| NAS | NFS apps, Garage and backups | Repair, or restore from Hetzner; RAID5 covers one disk |
| Internet | Remote access, Flux syncs and alerts; healthchecks.io notices | Wait; the LAN keeps working |
| Power cut | Everything | UPS [planned](https://github.com/mcsrobert/homelab/issues/1404) |
| Losing the house | Everything | Rebuild from GitHub and Hetzner; keys in Vaultwarden, with a copy on my phone; printed copies [planned](https://github.com/mcsrobert/homelab/issues/1693) |

### Backups

| Data | Method | Every | Kept | Last restore |
| ---- | ------ | ----- | ---- | ------------ |
| Longhorn volumes | Snapshots | 15 minutes | 24 | - |
| Longhorn volumes | Backup to the NAS | 24 hours | 14 | December 2026 |
| Postgres | Barman to Garage | WAL continuously, base backup 24 hours | 30 days | December 2026 |
| MongoDB | `mongodump` to Garage | 24 hours | 30 | - |
| NAS | Hyper Backup to Hetzner, encrypted | 24 hours | 36 versions, Smart Recycle | December 2026, NAS-staged `cluster` task. Desktop restore untested |
| Hyper Backup copy | Hetzner Storage Box snapshots | 7 days | 12 | - |
| etcd | k3s snapshots, local | 12 hours | 5 | Never; rebuild from Git |

## Acknowledgements

I have been inspired by many other homelab repositories along the way that I've
found with [kubesearch.dev](https://kubesearch.dev). If your repo has helped me,
I'll have starred it, thanks!
