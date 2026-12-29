# Flux dashboards

We maintain both dashboards here so their queries match the metrics this cluster
collects. Flux Performance shows CPU cores because the controllers have no CPU
limits. Flux Control Plane scopes reconciliations to the selected namespace and
shows operations per minute using a five-minute rate. This gives each rate
several samples at our 30-second scrape interval.

[Upstream PR #70](https://github.com/fluxcd/flux2-monitoring-example/pull/70)
proposes related fixes but leaves some one-minute queries unchanged. Keeping
the JSON here lets us review query changes alongside the PodMonitor and load
the dashboards through Grafana's existing sidecar without startup patches or
downloads for these dashboards.

We accept larger diffs and manual updates so fixes can ship independently of
upstream releases. When adopting upstream changes, compare them against the
revisions below and preserve the local queries, units and legends.

Both files were modified for this cluster from the following sources.

- [Flux Control Plane](https://github.com/fluxcd/flux2-monitoring-example/blob/830b4b9478c6a7afab801a0bb42c4b86d16496dc/monitoring/configs/dashboards/control-plane.json)
  from the Flux authors, [Apache-2.0](../../../../../LICENSE).
- [Flux Performance](https://github.com/controlplaneio-fluxcd/flux-operator/blob/532dbb923b477738d214cf78cf4dae8638e624d1/config/monitoring/dashboards/flux-performance.json)
  from Flux Operator v0.65.0, [AGPL-3.0](resources/flux-performance-dashboard.LICENSE).
