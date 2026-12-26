#!/usr/bin/env python3
"""Shut an RK1 down cleanly on UPS battery and start k3s again once mains is back."""

from __future__ import annotations

import argparse
import enum
import json
import math
import os
import subprocess
import time
from dataclasses import asdict, dataclass, fields
from pathlib import Path

POLL_INTERVAL = 5
UPSC_TIMEOUT = 4
COMMAND_TIMEOUT = 10
EVICT_TIMEOUT = 15
MIN_EVICT_TIMEOUT = 5
# Cordon the Pi this long before every reboot. Fixed, so the servers reboot together
# however long that takes on each of them.
REBOOT_NOTICE = 20
# Longest silence that does not interrupt mains.
MAINS_GAP = 15
STATE_MAX_AGE = 60
UNCORDON_RETRY = 30
# logind waits up to 160 s for the kubelet, so after this long the reboot is not coming.
REBOOT_RETRY = 300

CORDON_ANNOTATION = "ups-guard.home.arpa/cordoned"
LONGHORN_DRIVER = "driver.longhorn.io"
LONGHORN_NAMESPACE = "longhorn-system"


def log(message: str) -> None:
    print(message, flush=True)


@dataclass(frozen=True)
class Reading:
    mains: bool
    flags: frozenset[str]
    charge: float | None


def parse_reading(output: str) -> Reading | None:
    """Return None unless the UPS is clearly on mains or clearly on battery."""
    values = dict(line.split(": ", 1) for line in output.splitlines() if ": " in line)
    flags = frozenset(values.get("ups.status", "").split())
    if ("OL" in flags) == ("OB" in flags):
        return None
    try:
        charge = float(values["battery.charge"])
    except (KeyError, ValueError):
        charge = None
    return Reading(mains="OL" in flags, flags=flags, charge=charge)


@dataclass
class State:
    """What a restarted service needs to go on as if nothing happened."""

    contact_at: float  # Last usable reading, or the start of the service.
    mains_since: float | None = None  # Cleared by a cut and by silence.
    battery_since: float | None = None  # Moved forward by the time spent on mains.
    low_since: float | None = None
    evict_tried_at: float | None = None
    evicted_at: float | None = None
    reboot_requested_at: float | None = None
    held: bool = False  # The marker was there, so k3s may need a start.
    ignore_low: bool = False


class Marker(enum.Enum):
    ABSENT = enum.auto()
    REBOOTING = enum.auto()  # Written since the last boot.
    HOLDING = enum.auto()  # Survived a reboot, so k3s is being held back.
    PRETENDED = enum.auto()  # Log-only mode would be holding k3s back.


class Action(enum.Enum):
    """Each value is the name of the Host method that carries it out."""

    EVICT = "evict"
    REBOOT = "reboot"
    RELEASE = "release"
    START_K3S = "start_k3s"
    UNCORDON = "uncordon"


@dataclass(frozen=True)
class Thresholds:
    evict_after: float
    reboot_after: float
    min_charge: float
    contact_lost_after: float
    resume_after: float
    fallback_after: float


class Guard:
    """Decides what to do. Only sees what it is passed and causes no side effects."""

    def __init__(self, thresholds: Thresholds, state: State) -> None:
        self.thresholds = thresholds
        self.state = state
        self.uncordon_checked = False
        self.uncordon_at = 0.0

    def _observe(self, now: float, reading: Reading) -> None:
        state = self.state
        gap = now - state.contact_at
        state.contact_at = now
        if state.mains_since is not None:
            # Pause the countdowns instead of ending them, because the other servers may
            # have missed a short return of mains.
            if state.battery_since is not None:
                state.battery_since += gap
            if state.low_since is not None:
                state.low_since += gap

        if reading.mains:
            state.ignore_low = False
            if state.mains_since is None:
                state.mains_since = now
            return
        state.mains_since = None
        self.uncordon_checked = False
        if state.battery_since is None:
            state.battery_since = now
        if reading.flags.isdisjoint({"LB", "FSD"}) and (
            reading.charge is None or reading.charge > self.thresholds.min_charge
        ):
            state.low_since = None
        elif state.low_since is None and not state.ignore_low:
            state.low_since = now

    def _mains_is_back(self, now: float) -> bool:
        state, limits = self.state, self.thresholds
        # The battery cannot last this long, so a node that is still up has mains.
        if now - state.contact_at >= limits.fallback_after:
            return True
        return state.mains_since is not None and state.contact_at - state.mains_since >= limits.resume_after

    def step(self, now: float, reading: Reading | None, marker: Marker) -> list[tuple]:
        """Return the actions to take, each followed by its arguments."""
        state = self.state
        if now - state.contact_at > MAINS_GAP:
            # An outage that has not ended yet then goes on as if on battery.
            state.mains_since = None
            state.ignore_low = False
        if reading is not None:
            self._observe(now, reading)
        mains_is_back = self._mains_is_back(now)
        if mains_is_back:
            state.battery_since = state.low_since = None

        if marker in (Marker.REBOOTING, Marker.HOLDING):
            state.held = True
        if marker is Marker.HOLDING and state.low_since is not None:
            # Whoever removes the marker by hand knows about a battery that is already low.
            state.ignore_low = True
        if marker in (Marker.HOLDING, Marker.PRETENDED):
            state.battery_since = state.low_since = None
        elif state.reboot_requested_at is not None and now < state.reboot_requested_at + REBOOT_RETRY:
            return []

        steps = []
        if state.battery_since is not None and state.mains_since is None:
            steps += self._on_battery(now)
        if marker is Marker.ABSENT:
            if state.held:
                steps.append((Action.START_K3S,))
            if mains_is_back and not self.uncordon_checked and now >= self.uncordon_at:
                steps.append((Action.UNCORDON,))
        elif mains_is_back:
            steps.append((Action.RELEASE,))
        return steps

    def _on_battery(self, now: float) -> list[tuple]:
        """Count down from the last known state, so a missed poll changes nothing."""
        state, limits = self.state, self.thresholds
        deadlines = [
            state.battery_since + limits.reboot_after,
            state.contact_at + limits.contact_lost_after + REBOOT_NOTICE,
        ]
        if state.low_since is not None:
            deadlines.append(state.low_since + REBOOT_NOTICE)
        reboot_at = min(deadlines)

        evict_at, evict_until = state.battery_since + limits.evict_after, reboot_at - REBOOT_NOTICE
        final = now >= evict_until
        if final:
            evict_at, evict_until = evict_until, reboot_at - POLL_INTERVAL
        timeout = min(EVICT_TIMEOUT, evict_until - now)
        if final and (state.evict_tried_at is None or state.evict_tried_at < evict_at):
            timeout = max(timeout, MIN_EVICT_TIMEOUT)
        evicted = state.evicted_at is not None and state.evicted_at >= evict_at

        steps = []
        if now >= evict_at and not evicted and timeout >= MIN_EVICT_TIMEOUT:
            state.evict_tried_at = now
            steps.append((Action.EVICT, timeout))
        if now >= reboot_at:
            steps.append((Action.REBOOT,))
        return steps

    def record(self, action: Action, now: float, ok: bool) -> None:
        if action is Action.EVICT and ok:
            self.state.evicted_at = now
        elif action is Action.REBOOT and ok:
            self.state.reboot_requested_at = now
        elif action is Action.START_K3S and ok:
            self.state.held = False
        elif action is Action.UNCORDON:
            self.uncordon_checked = ok
            self.uncordon_at = now + UNCORDON_RETRY


def longhorn_pods(pods: list[dict], volumes: list[dict]) -> list[dict]:
    claims = {
        (volume["spec"]["claimRef"]["namespace"], volume["spec"]["claimRef"]["name"])
        for volume in volumes
        if volume["status"]["phase"] == "Bound"
        and volume["spec"].get("csi", {}).get("driver") == LONGHORN_DRIVER
    }

    def uses_longhorn(pod: dict) -> bool:
        metadata = pod["metadata"]
        return (
            metadata["namespace"] != LONGHORN_NAMESPACE
            and "deletionTimestamp" not in metadata
            and all(owner["kind"] != "DaemonSet" for owner in metadata.get("ownerReferences", []))
            and any(
                (metadata["namespace"], volume["persistentVolumeClaim"]["claimName"]) in claims
                for volume in pod["spec"].get("volumes", [])
                if "persistentVolumeClaim" in volume
            )
        )

    return [pod for pod in pods if uses_longhorn(pod)]


def run_command(argv: list[str], timeout: float, stdin: str | None = None) -> str:
    result = subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout, check=False)
    if result.returncode != 0:
        reason = (result.stderr.strip() or "no error output").splitlines()[-1]
        raise RuntimeError(f"{argv[0]} exited with {result.returncode}: {reason}")
    return result.stdout


def write_file(path: Path, text: str) -> None:
    """Replace the file as a whole and make sure it survives a power loss."""
    temporary = path.with_suffix(".tmp")
    with temporary.open("w", encoding="utf-8") as file:
        file.write(text)
        file.flush()
        os.fsync(file.fileno())
    temporary.replace(path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


class Host:
    """Carries out actions. Log-only mode skips what shuts things down, but still undoes it."""

    def __init__(self, ups: str, agent_node: str, marker_path: Path, state_path: Path, active: bool,
                 boot_id: str, run=run_command, clock=time.monotonic) -> None:
        self.ups = ups
        self.agent_node = agent_node
        self.marker_path = marker_path
        self.state_path = state_path
        self.active = active
        self.boot_id = boot_id
        self.run = run
        self.clock = clock
        self.ups_state = ""
        self.pretend_hold = False
        self.pretend_cordon = False

    def _allowed(self, what: str) -> bool:
        log(what if self.active else f"log-only, would now: {what}")
        return self.active

    def read_ups(self) -> Reading | None:
        reading = None
        try:
            output = self.run(["upsc", self.ups], UPSC_TIMEOUT)
            reading = parse_reading(output)
            state = " ".join(sorted(reading.flags)) if reading else "no usable ups.status"
        except (OSError, RuntimeError, UnicodeDecodeError, subprocess.TimeoutExpired) as error:
            state = f"no contact, {error}"
        if state != self.ups_state:
            charge = "unknown" if reading is None or reading.charge is None else f"{reading.charge:g}%"
            log(f"UPS: {state}, charge {charge}")
            self.ups_state = state
        return reading

    def load_state(self) -> State | None:
        """Pick up where a service that was still watching just now left off."""
        now = self.clock()
        types = {"float": (float,), "float | None": (float, type(None)), "bool": (bool,)}
        expected = {field.name: types[field.type] for field in fields(State)} | {"saved_at": (float,)}
        try:
            saved = json.loads(self.state_path.read_text(encoding="utf-8"))
            if any(type(saved[name]) not in allowed for name, allowed in expected.items()):
                return None
            saved_at = saved.pop("saved_at")
            state = State(**saved)
            countdowns = [since for since in (state.battery_since, state.low_since) if since is not None]
            times = [*countdowns, state.contact_at, saved_at, now]
            past = [moment for moment in saved.values() if type(moment) is float]
            in_order = times == sorted(times) and all(moment <= saved_at for moment in past)
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
        return state if in_order and now - saved_at < STATE_MAX_AGE else None

    def save_state(self, state: State) -> None:
        try:
            write_file(self.state_path, json.dumps(asdict(state) | {"saved_at": self.clock()}))
        except OSError as error:
            log(f"could not save the state: {error}")

    def marker(self) -> Marker:
        if self.pretend_hold:
            return Marker.PRETENDED
        try:
            written_by = self.marker_path.read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            return Marker.ABSENT
        except (OSError, UnicodeDecodeError):
            return Marker.HOLDING
        return Marker.REBOOTING if written_by == self.boot_id else Marker.HOLDING

    def _api(self, verb: str, path: str, deadline: float, body: dict | None = None) -> dict:
        argv = ["k3s", "kubectl", verb, "--raw", path]
        stdin = None
        if body is not None:
            argv += ["-f", "-"]
            stdin = json.dumps(body)
        remaining = deadline - self.clock()
        if remaining <= 0:
            raise RuntimeError("out of time for the Kubernetes API")
        return json.loads(self.run(argv, remaining, stdin))

    def evict(self, timeout: float) -> bool:
        deadline = self.clock() + timeout
        node_path = f"/api/v1/nodes/{self.agent_node}"
        node = self._api("get", node_path, deadline)
        if node["spec"].get("unschedulable"):
            log(f"{self.agent_node} is already cordoned")
        elif self._allowed(f"cordon {self.agent_node}"):
            node["spec"]["unschedulable"] = True
            node["metadata"].setdefault("annotations", {})[CORDON_ANNOTATION] = "true"
            self._api("replace", node_path, deadline, node)
        else:
            self.pretend_cordon = True

        pods = self._api("get", f"/api/v1/pods?fieldSelector=spec.nodeName={self.agent_node}", deadline)
        volumes = self._api("get", "/api/v1/persistentvolumes", deadline)
        ok = True
        for pod in longhorn_pods(pods["items"], volumes["items"]):
            metadata = pod["metadata"]
            namespace, name = metadata["namespace"], metadata["name"]
            if not self._allowed(f"delete pod {namespace}/{name}"):
                continue
            options = {
                "apiVersion": "v1",
                "kind": "DeleteOptions",
                "preconditions": {"uid": metadata["uid"]},
            }
            try:
                self._api("delete", f"/api/v1/namespaces/{namespace}/pods/{name}", deadline, options)
            except (RuntimeError, subprocess.TimeoutExpired) as error:
                log(f"could not delete pod {namespace}/{name}: {error}")
                ok = False
        return ok

    def reboot(self) -> bool:
        if not self._allowed("write the hold marker and reboot"):
            self.pretend_hold = True
            return False
        write_file(self.marker_path, f"{self.boot_id}\n")
        self.run(["systemctl", "reboot"], COMMAND_TIMEOUT)
        return True

    def release(self) -> bool:
        if self.pretend_hold:
            log("log-only, would now: remove the hold marker and start k3s")
            self.pretend_hold = False
            return True
        log("remove the hold marker")
        self.marker_path.unlink(missing_ok=True)
        return True

    def start_k3s(self) -> bool:
        log("start k3s")
        self.run(["systemctl", "start", "--no-block", "k3s.service"], COMMAND_TIMEOUT)
        return True

    def uncordon(self) -> bool:
        if self.pretend_cordon:
            log(f"log-only, would now: uncordon {self.agent_node}")
            self.pretend_cordon = False
        deadline = self.clock() + COMMAND_TIMEOUT
        node_path = f"/api/v1/nodes/{self.agent_node}"
        node = self._api("get", node_path, deadline)
        if CORDON_ANNOTATION not in node["metadata"].get("annotations", {}):
            return True
        log(f"uncordon {self.agent_node}")
        del node["metadata"]["annotations"][CORDON_ANNOTATION]
        node["spec"].pop("unschedulable", None)
        self._api("replace", node_path, deadline, node)
        return True


def tick(guard: Guard, host: Host, now: float) -> None:
    reading = host.read_ups()
    steps = guard.step(now, reading, host.marker())
    # Also before the actions, because the service can die during a slow one.
    host.save_state(guard.state)
    for action, *arguments in steps:
        try:
            ok = getattr(host, action.value)(*arguments)
        except Exception as error:  # Nothing may stop the loop: k3s could stay down for good.
            log(f"{action.value} failed: {error}")
            ok = False
        guard.record(action, host.clock(), ok)
        host.save_state(guard.state)


def next_tick(previous: float, now: float) -> float:
    """Keep a fixed rhythm, so a slow tick does not push this server behind the others."""
    return previous + POLL_INTERVAL * max(1, math.ceil((now - previous) / POLL_INTERVAL))


def start_guard(thresholds: Thresholds, host: Host) -> Guard:
    state = host.load_state() or State(contact_at=host.clock())
    return Guard(thresholds, state)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ups", required=True, help="UPS to poll, as <name>@<address>")
    parser.add_argument("--agent-node", required=True, help="node that stays up without Longhorn")
    parser.add_argument("--marker", required=True, type=Path, help="file that holds k3s back")
    parser.add_argument("--state", required=True, type=Path, help="file that survives a service restart")
    parser.add_argument("--evict-after", required=True, type=float, help="seconds on battery")
    parser.add_argument("--reboot-after", required=True, type=float, help="seconds on battery")
    parser.add_argument("--min-charge", required=True, type=float, help="percent")
    parser.add_argument("--contact-lost-after", required=True, type=float, help="seconds")
    parser.add_argument("--resume-after", required=True, type=float, help="seconds on mains")
    parser.add_argument("--fallback-after", required=True, type=float, help="seconds without contact")
    parser.add_argument("--active", action="store_true", help="act instead of only logging")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    host = Host(
        ups=args.ups,
        agent_node=args.agent_node,
        marker_path=args.marker,
        state_path=args.state,
        active=args.active,
        boot_id=Path("/proc/sys/kernel/random/boot_id").read_text(encoding="utf-8").strip(),
    )
    thresholds = Thresholds(
        evict_after=args.evict_after,
        reboot_after=args.reboot_after,
        min_charge=args.min_charge,
        contact_lost_after=args.contact_lost_after,
        resume_after=args.resume_after,
        fallback_after=args.fallback_after,
    )
    guard = start_guard(thresholds, host)
    log(f"watching {args.ups}, {'active' if args.active else 'log-only'}")
    due = guard.state.contact_at
    while True:
        due = next_tick(due, host.clock())
        time.sleep(max(0, due - host.clock()))
        tick(guard, host, due)


if __name__ == "__main__":
    main()
