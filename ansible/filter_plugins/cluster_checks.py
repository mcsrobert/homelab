import ipaddress
import json
import re

UUID_RE = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z")
RK1_FAN_PENDING_KEYS = frozenset({"attempt", "boot_id", "cooling_levels", "temp_trips"})


def _is_strict_int(value):
    return type(value) is int


def _has_conditions(conditions, required_types):
    found = {
        c.get("type")
        for c in (conditions or [])
        if isinstance(c, dict) and c.get("status") == "True"
    }
    return all(t in found for t in required_types)


def k8s_node_ready(node_or_nodes):
    if isinstance(node_or_nodes, (list, tuple)):
        if not node_or_nodes:
            return False
        node = node_or_nodes[0]
    else:
        node = node_or_nodes
    if not isinstance(node, dict):
        return False
    conditions = (node.get("status") or {}).get("conditions")
    return _has_conditions(conditions, ("Ready",))


def k8s_unready_nodes(nodes):
    return [
        (node.get("metadata") or {}).get("name", "")
        for node in (nodes or [])
        if isinstance(node, dict) and not k8s_node_ready(node)
    ]


def k8s_evictable_pods(pods):
    if not isinstance(pods, list):
        raise ValueError("expected a list of Kubernetes Pod objects")
    remaining = []
    for pod in pods:
        if not isinstance(pod, dict):
            raise ValueError("expected each Kubernetes Pod entry to be a mapping")
        metadata = pod.get("metadata") or {}
        owners = {
            ref.get("kind")
            for ref in (metadata.get("ownerReferences") or [])
            if isinstance(ref, dict)
        }
        annotations = metadata.get("annotations") or {}
        phase = (pod.get("status") or {}).get("phase") or ""
        if (
            "DaemonSet" not in owners
            and "kubernetes.io/config.mirror" not in annotations
            and phase not in ("Succeeded", "Failed")
        ):
            remaining.append(f"{metadata.get('namespace', '')}/{metadata.get('name', '')}")
    return remaining


def _longhorn_ready_disk_ids(node):
    name = (node.get("metadata") or {}).get("name") or ""
    disk_status = (node.get("status") or {}).get("diskStatus") or {}
    if not isinstance(name, str) or not name or not isinstance(disk_status, dict):
        return []
    ready = []
    for disk in disk_status.values():
        if not isinstance(disk, dict):
            continue
        disk_uuid = disk.get("diskUUID")
        if (
            isinstance(disk_uuid, str)
            and disk_uuid
            and _has_conditions(disk.get("conditions"), ("Ready", "Schedulable"))
        ):
            ready.append(f"{name}/{disk_uuid}")
    return ready


def longhorn_node_ready(node_or_nodes):
    if isinstance(node_or_nodes, (list, tuple)):
        if not node_or_nodes:
            return False
        node = node_or_nodes[0]
    else:
        node = node_or_nodes
    if not isinstance(node, dict):
        return False
    status = node.get("status") or {}
    if not _has_conditions(status.get("conditions"), ("Ready", "Schedulable")):
        return False
    disk_status = status.get("diskStatus") or {}
    return len(disk_status) > 0 and len(_longhorn_ready_disk_ids(node)) == len(disk_status)


def longhorn_eviction_problems(
    kubectl_result,
    target_node,
    storage_nodes,
    require_off_node=True,
    node_drained=False,
):
    if not isinstance(kubectl_result, dict) or kubectl_result.get("rc", 1) != 0:
        stderr = (kubectl_result or {}).get("stderr") or "" if isinstance(kubectl_result, dict) else ""
        return [f"kubectl failed: {stderr}"]

    try:
        items = json.loads(kubectl_result.get("stdout") or "{}").get("items") or []
    except (ValueError, AttributeError) as exc:
        return [f"invalid kubectl JSON output: {exc}"]

    problems = []
    others = [node for node in storage_nodes if node != target_node]
    healthy_storage_names = []
    healthy_storage_disks = set()

    volumes = []
    replicas_by_volume = {}
    engines_by_volume = {}
    all_replicas = []
    all_engines = []

    for item in items:
        if not isinstance(item, dict):
            continue
        kind = item.get("kind")
        if kind == "Node":
            name = (item.get("metadata") or {}).get("name")
            if name not in others:
                continue
            status = item.get("status") or {}
            spec = item.get("spec") or {}
            spec_disks = spec.get("disks") or {}
            disk_status = status.get("diskStatus") or {}
            ready_disks = _longhorn_ready_disk_ids(item)
            if (
                _has_conditions(status.get("conditions"), ("Ready", "Schedulable"))
                and spec.get("allowScheduling")
                and not spec.get("evictionRequested")
                and len(spec_disks) > 0
                and set(spec_disks.keys()) == set(disk_status.keys())
                and len(ready_disks) == len(spec_disks)
                and all(
                    isinstance(d, dict)
                    and d.get("allowScheduling")
                    and not d.get("evictionRequested")
                    for d in spec_disks.values()
                )
            ):
                healthy_storage_names.append(name)
                healthy_storage_disks.update(ready_disks)
        elif kind == "Volume":
            volumes.append(item)
        elif kind == "Replica":
            all_replicas.append(item)
            vol = (item.get("spec") or {}).get("volumeName")
            if vol:
                replicas_by_volume.setdefault(vol, []).append(item)
        elif kind == "Engine":
            all_engines.append(item)
            vol = (item.get("spec") or {}).get("volumeName")
            if vol:
                engines_by_volume.setdefault(vol, []).append(item)

    if len(healthy_storage_names) != len(others):
        problems.append(
            f"the healthy storage nodes besides {target_node} are "
            f"[{', '.join(sorted(healthy_storage_names))}], not [{', '.join(sorted(others))}]"
        )

    volume_names = set()
    for volume in volumes:
        vol_name = (volume.get("metadata") or {}).get("name") or ""
        volume_names.add(vol_name)
        spec = volume.get("spec") or {}
        status = volume.get("status") or {}
        claim = status.get("kubernetesStatus") or {}
        label = f"{vol_name} ({claim.get('namespace') or ''}/{claim.get('pvcName') or ''})"

        replicas = replicas_by_volume.get(vol_name, [])
        on_node = any((r.get("spec") or {}).get("nodeID") == target_node for r in replicas)
        state = status.get("state") or ""
        attached = state == "attached"
        robustness = status.get("robustness") or ""

        active_engines = [
            e for e in engines_by_volume.get(vol_name, []) if (e.get("spec") or {}).get("active")
        ]
        modes = {}
        if len(active_engines) == 1:
            engine_status = active_engines[0].get("status") or {}
            if engine_status.get("currentState") == "running":
                modes = engine_status.get("replicaModeMap") or {}

        usable_nodes = set()
        for replica in replicas:
            r_meta = replica.get("metadata") or {}
            r_spec = replica.get("spec") or {}
            r_status = replica.get("status") or {}
            r_node_id = r_spec.get("nodeID")
            r_disk_id = r_spec.get("diskID")
            disk_key = (
                f"{r_node_id}/{r_disk_id}"
                if isinstance(r_node_id, str)
                and r_node_id
                and isinstance(r_disk_id, str)
                and r_disk_id
                else None
            )
            last_failed = r_spec.get("lastFailedAt") or ""
            last_healthy = r_spec.get("lastHealthyAt") or ""
            if (
                disk_key in healthy_storage_disks
                and r_spec.get("active")
                and not r_spec.get("evictionRequested")
                and bool(r_spec.get("healthyAt"))
                and not r_spec.get("failedAt")
                and (not last_failed or last_failed < last_healthy)
                and r_meta.get("deletionTimestamp") is None
                and (
                    not attached
                    or (
                        modes.get(r_meta.get("name")) == "RW"
                        and r_status.get("currentState") == "running"
                    )
                )
            ):
                usable_nodes.add(r_spec.get("nodeID"))

        required_replicas = max(
            min(int(spec.get("numberOfReplicas") or 0), len(healthy_storage_names)),
            1,
        )
        allowed_robustness = ("healthy", "degraded") if node_drained else ("healthy",)

        if robustness == "faulted":
            problems.append(f"{label} is faulted")
        elif on_node and (spec.get("dataLocality") or "") == "strict-local":
            problems.append(f"{label} is strict-local with its replica on {target_node}")
        elif on_node and state not in ("attached", "detached"):
            problems.append(f"{label} is {state or 'in an unknown state'}")
        elif on_node and require_off_node and len(usable_nodes) < required_replicas:
            problems.append(f"{label} has usable replicas on {len(usable_nodes)} other nodes")
        elif on_node and require_off_node and attached and robustness not in allowed_robustness:
            problems.append(f"{label} is {robustness or 'unknown'}")

    for replica in all_replicas:
        r_spec = replica.get("spec") or {}
        if r_spec.get("nodeID") == target_node and (r_spec.get("volumeName") or "") not in volume_names:
            r_name = (replica.get("metadata") or {}).get("name") or ""
            problems.append(f"replica {r_name} on {target_node} has no volume")

    if node_drained:
        for engine in all_engines:
            if (engine.get("spec") or {}).get("nodeID") == target_node:
                e_name = (engine.get("metadata") or {}).get("name") or ""
                problems.append(f"engine {e_name} is on {target_node}")

    return problems


def etcd_member_problems(response, expected_peer_urls):
    if not isinstance(response, dict) or response.get("status") != 200:
        msg = response.get("msg") or "" if isinstance(response, dict) else ""
        return [f"the member list failed: {msg}"]

    body = response.get("json")
    if not isinstance(body, dict) or not isinstance(body.get("members"), list):
        return ["the member list response is malformed"]

    members = body["members"]
    if not all(
        isinstance(m, dict)
        and isinstance(m.get("peerURLs"), list)
        and all(isinstance(url, str) and url for url in m["peerURLs"])
        for m in members
    ):
        return ["the member list contains a malformed member entry"]

    found = [",".join(m["peerURLs"]) for m in members]
    problems = []
    if sorted(found) != sorted(expected_peer_urls):
        problems.append(
            f"the members are {' '.join(sorted(found))}, not {' '.join(sorted(expected_peer_urls))}"
        )
    for member in members:
        if member.get("isLearner"):
            problems.append(f"{','.join(member['peerURLs'])} is a learner")
    return problems


def etcd_missing_peer_metrics(metrics_content, members, local_peer_url, remote_peer_urls):
    id_by_url = {}
    for member in members or []:
        if not isinstance(member, dict) or "ID" not in member:
            continue
        hex_id = f"{int(member['ID']):x}"
        for url in member.get("peerURLs") or []:
            id_by_url[url] = hex_id

    local_id = id_by_url.get(local_peer_url, "")
    lines = set((metrics_content or "").splitlines())
    missing = []
    for remote_url in remote_peer_urls or []:
        remote_id = id_by_url.get(remote_url, "")
        metric = f'etcd_network_active_peers{{Local="{local_id}",Remote="{remote_id}"}} 1'
        if metric not in lines:
            missing.append(metric)
    return missing


def rk1_fan_parse_pending(raw_text):
    if not isinstance(raw_text, str):
        return None
    try:
        record = json.loads(raw_text)
    except ValueError:
        return None
    if not isinstance(record, dict) or set(record.keys()) != RK1_FAN_PENDING_KEYS:
        return None
    attempt = record["attempt"]
    boot_id = record["boot_id"]
    cooling_levels = record["cooling_levels"]
    temp_trips = record["temp_trips"]
    if not (_is_strict_int(attempt) and attempt in (1, 2)):
        return None
    if not (isinstance(boot_id, str) and UUID_RE.match(boot_id)):
        return None
    if not (isinstance(cooling_levels, list) and isinstance(temp_trips, list)):
        return None
    if not all(_is_strict_int(v) for v in cooling_levels + temp_trips):
        return None
    return record


def k3s_interface_state(raw_ip_json, ipv4, ipv6, prefixlen=64):
    """Find the interface carrying ipv4 and report whether ipv6/prefixlen is permanent and ready."""
    try:
        target_v4 = ipaddress.IPv4Address(str(ipv4))
        target_v6 = ipaddress.IPv6Address(str(ipv6))
        prefix = int(prefixlen)
    except ValueError as err:
        return {
            "interface": "",
            "has_permanent_ipv6": False,
            "dadfailed": False,
            "error": f"invalid address or prefixlen: {err}",
        }
    try:
        interfaces = json.loads(raw_ip_json) if isinstance(raw_ip_json, str) else raw_ip_json
    except ValueError as err:
        return {
            "interface": "",
            "has_permanent_ipv6": False,
            "dadfailed": False,
            "error": f"failed to parse ip -j addr show output: {err}",
        }
    if not isinstance(interfaces, list):
        return {
            "interface": "",
            "has_permanent_ipv6": False,
            "dadfailed": False,
            "error": "ip -j addr show output was not a JSON list",
        }

    matched = []
    for iface in interfaces:
        if not isinstance(iface, dict) or iface.get("ifname") == "lo":
            continue
        for info in iface.get("addr_info") or []:
            if not isinstance(info, dict) or info.get("family") != "inet" or not info.get("local"):
                continue
            try:
                if ipaddress.IPv4Address(info["local"]) == target_v4:
                    matched.append(iface)
                    break
            except ValueError:
                continue

    if len(matched) != 1:
        return {
            "interface": "",
            "has_permanent_ipv6": False,
            "dadfailed": False,
            "error": f"expected 1 interface with {target_v4}, found {len(matched)}",
        }

    iface = matched[0]
    ifname = iface.get("ifname", "")
    has_permanent = False
    dadfailed = False
    for info in iface.get("addr_info") or []:
        if not isinstance(info, dict) or info.get("family") != "inet6" or not info.get("local"):
            continue
        try:
            addr = ipaddress.IPv6Address(info["local"])
        except ValueError:
            continue
        if addr != target_v6 or info.get("prefixlen") != prefix:
            continue
        if info.get("dadfailed"):
            dadfailed = True
            continue
        if (
            info.get("scope") == "global"
            and not info.get("dynamic", False)
            and not info.get("tentative", False)
            and not info.get("deprecated", False)
            and not info.get("temporary", False)
            and not info.get("optimistic", False)
            and info.get("valid_life_time", 1) != 0
        ):
            has_permanent = True
            break

    return {
        "interface": ifname,
        "has_permanent_ipv6": has_permanent,
        "dadfailed": dadfailed,
        "error": f"{target_v6}/{prefix} on {ifname} failed duplicate address detection" if dadfailed else "",
    }


def nmcli_has_static_ipv6(method_stdout, addresses_stdout, ipv6, prefixlen=64):
    """Return whether NetworkManager keeps SLAAC (auto) and pins exactly ipv6/prefixlen."""
    if not isinstance(method_stdout, str) or method_stdout.strip() != "auto":
        return False
    if not isinstance(addresses_stdout, str):
        return False
    try:
        expected = ipaddress.IPv6Interface(f"{ipv6}/{int(prefixlen)}")
    except ValueError:
        return False
    # Handle nmcli terse escaping defensively even when -e no is passed.
    unescaped = addresses_stdout.replace(r"\:", ":").replace(r"\\", "\\")
    tokens = [tok for tok in re.split(r"[,\s|]+", unescaped.strip()) if tok]
    if len(tokens) != 1:
        return False
    try:
        return ipaddress.IPv6Interface(tokens[0]) == expected
    except ValueError:
        return False


class FilterModule:
    def filters(self):
        return {
            "k8s_node_ready": k8s_node_ready,
            "k8s_unready_nodes": k8s_unready_nodes,
            "k8s_evictable_pods": k8s_evictable_pods,
            "longhorn_node_ready": longhorn_node_ready,
            "longhorn_eviction_problems": longhorn_eviction_problems,
            "etcd_member_problems": etcd_member_problems,
            "etcd_missing_peer_metrics": etcd_missing_peer_metrics,
            "rk1_fan_parse_pending": rk1_fan_parse_pending,
            "k3s_interface_state": k3s_interface_state,
            "nmcli_has_static_ipv6": nmcli_has_static_ipv6,
        }
