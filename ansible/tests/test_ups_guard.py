import contextlib
import copy
import importlib.util
import io
import itertools
import json
import pathlib
import random
import subprocess
import sys
import tempfile
import unittest
import unittest.mock

SCRIPT = pathlib.Path(__file__).resolve().parents[1] / "playbooks/files/ups-guard.py"
spec = importlib.util.spec_from_file_location("ups_guard", SCRIPT)
ups_guard = importlib.util.module_from_spec(spec)
sys.modules["ups_guard"] = ups_guard
spec.loader.exec_module(ups_guard)

# Days of polling would otherwise wait for the disk most of the time.
setUpModule = unittest.mock.patch.object(ups_guard.os, "fsync", lambda file: None).start
tearDownModule = unittest.mock.patch.stopall

MINUTE = 60
HOUR = 60 * MINUTE
ANNOTATION = ups_guard.CORDON_ANNOTATION
THRESHOLDS = ups_guard.Thresholds(
    evict_after=8 * MINUTE,
    reboot_after=10 * MINUTE,
    min_charge=20,
    contact_lost_after=30,
    resume_after=2 * MINUTE,
    fallback_after=6 * HOUR,
)

MAINS = ("OL", 100)
BATTERY = ("OB DISCHRG", 80)
SILENT = None
LOW = (("OB DISCHRG LB", 35), ("FSD OB", 60), ("OB DISCHRG", 20), ("OB LB", None))


def upsc_output(status, charge):
    lines = ["battery.runtime: 3600", f"ups.status: {status}"]
    if charge is not None:
        lines.insert(0, f"battery.charge: {charge}")
    return "\n".join(lines) + "\n"


def pod(name, namespace="default", claim=None, owner="ReplicaSet"):
    volumes = [{"name": "config", "configMap": {"name": "config"}}]
    if claim:
        volumes.append({"name": "data", "persistentVolumeClaim": {"claimName": claim}})
    return {
        "metadata": {
            "name": name,
            "namespace": namespace,
            "uid": f"uid-{name}",
            "ownerReferences": [{"kind": owner}],
        },
        "spec": {"nodeName": "pi", "volumes": volumes},
    }


def volume(claim, namespace="default", driver="driver.longhorn.io", phase="Bound"):
    return {
        "spec": {"csi": {"driver": driver}, "claimRef": {"namespace": namespace, "name": claim}},
        "status": {"phase": phase},
    }


class Cluster:
    """The parts of the Kubernetes API that ups-guard uses."""

    def __init__(self):
        self.version = 1
        self.node = {"metadata": {"name": "pi", "resourceVersion": "1"}, "spec": {}}
        self.pods = [
            pod("mealie", claim="mealie-data"),
            pod("maddy-1", claim="state-maddy-1", owner="StatefulSet"),
            pod("zigbee2mqtt", namespace="home-automation", claim="zigbee2mqtt-data"),
            pod("blocky", namespace="network"),
            pod("local", claim="local-data"),
            pod("moved-to-local", claim="moved-data"),
            pod("collector", claim="collector-data", owner="DaemonSet"),
            pod("instance-manager", namespace="longhorn-system", claim="odd-data", owner="InstanceManager"),
        ]
        self.volumes = [
            volume("mealie-data"),
            volume("state-maddy-1"),
            volume("zigbee2mqtt-data", namespace="home-automation"),
            volume("collector-data"),
            volume("odd-data", namespace="longhorn-system"),
            volume("local-data", driver="other.example"),
            volume("moved-data", phase="Released"),
            volume("moved-data", driver="other.example"),
            {"spec": {"csi": {"driver": "driver.longhorn.io"}}, "status": {"phase": "Available"}},
            {
                "spec": {"local": {"path": "/"}, "claimRef": {"namespace": "default", "name": "local-data"}},
                "status": {"phase": "Bound"},
            },
        ]
        self.deleted = []
        self.writes = 0
        self.up = True

    def cordon_by_hand(self):
        self.node["spec"]["unschedulable"] = True

    @property
    def cordoned(self):
        return self.node["spec"].get("unschedulable", False)

    @property
    def annotated(self):
        return ANNOTATION in self.node["metadata"].get("annotations", {})

    def request(self, verb, path, body):
        if not self.up:
            raise RuntimeError("connection refused")
        if verb == "get":
            if path == "/api/v1/nodes/pi":
                return copy.deepcopy(self.node)
            if path == "/api/v1/pods?fieldSelector=spec.nodeName=pi":
                return {"items": copy.deepcopy(self.pods)}
            if path == "/api/v1/persistentvolumes":
                return {"items": copy.deepcopy(self.volumes)}
        self.writes += 1
        if verb == "replace" and path == "/api/v1/nodes/pi":
            if body["metadata"]["resourceVersion"] != self.node["metadata"]["resourceVersion"]:
                raise RuntimeError("the object has been modified")
            self.version += 1
            self.node = copy.deepcopy(body)
            self.node["metadata"]["resourceVersion"] = str(self.version)
            return self.node
        if verb == "delete":
            for item in self.pods:
                metadata = item["metadata"]
                if path == f"/api/v1/namespaces/{metadata['namespace']}/pods/{metadata['name']}":
                    if body["preconditions"]["uid"] != metadata["uid"]:
                        raise RuntimeError("the UID does not match")
                    self.pods.remove(item)
                    self.deleted.append(metadata["name"])
                    return {}
            raise RuntimeError("not found")
        raise AssertionError(f"unexpected request: {verb} {path}")


class Killed(BaseException):
    """The service dies in the middle of a command."""


class Node:
    """One RK1 with a scripted UPS, systemd as far as ups-guard uses it, and a disk."""

    def __init__(self, directory, cluster=None, active=True, now=1000.0):
        self.now = now
        self.directory = pathlib.Path(directory)
        self.marker = self.directory / "hold"
        self.cluster = cluster or Cluster()
        self.active = active
        self.ups = MAINS
        self.upsc_hangs = False
        self.boots = 1
        self.reboots = 0
        self.rebooted_at = None
        self.cordoned_at_reboot = None
        self.reboot_works = True
        self.reboot_hangs = False
        self.k3s = "active"
        self.k3s_starts = 0
        self.api_hangs = False
        self.api_seconds = 0
        self.events = []
        self.fail_on = lambda argv: False
        self.output = io.StringIO()
        self.start_service()

    @property
    def state(self):
        return self.directory / ("active.json" if self.active else "log-only.json")

    @property
    def files(self):
        return sorted(file.name for file in self.directory.iterdir() if file.suffix != ".json")

    def start_service(self):
        self.host = ups_guard.Host(
            ups="ups@nas",
            agent_node="pi",
            marker_path=self.marker,
            state_path=self.state,
            active=self.active,
            boot_id=f"boot-{self.boots}",
            run=self.run,
            clock=lambda: self.now,
        )
        self.guard = ups_guard.start_guard(THRESHOLDS, self.host)
        self.due = ups_guard.next_tick(self.guard.state.contact_at, self.now)

    def restart_service(self, downtime=5):
        self.now += downtime
        self.start_service()

    def boot(self):
        self.boots += 1
        for state in self.directory.glob("*.json"):
            state.unlink()
        self.start_k3s()
        self.start_service()

    def start_k3s(self):
        """Also what systemd does when k3s crashes."""
        self.k3s = "skipped" if self.marker.exists() else "active"

    def run(self, argv, timeout, stdin=None):
        if self.fail_on(argv):
            raise RuntimeError("scripted failure")
        if argv == ["upsc", "ups@nas"]:
            ups = self.ups(self.now) if callable(self.ups) else self.ups
            if ups is SILENT:
                if self.upsc_hangs:
                    self.now += timeout
                raise subprocess.TimeoutExpired(argv, timeout)
            return upsc_output(*ups)
        if argv[:2] == ["k3s", "kubectl"] and argv[3] == "--raw":
            if self.api_hangs:
                self.now += timeout
                raise subprocess.TimeoutExpired(argv, timeout)
            self.now += min(self.api_seconds, timeout)
            if self.api_seconds > timeout:
                raise subprocess.TimeoutExpired(argv, timeout)
            body = json.loads(stdin) if argv[5:] == ["-f", "-"] else None
            return json.dumps(self.cluster.request(argv[2], argv[4], body))
        if argv == ["systemctl", "start", "--no-block", "k3s.service"]:
            self.k3s_starts += 1
            self.start_k3s()
            self.events.append((self.now, "k3s started"))
            return ""
        if argv == ["systemctl", "reboot"]:
            if not self.reboot_works:
                raise RuntimeError("Access denied due to active block inhibitor")
            if self.reboot_hangs:
                self.now += timeout
                raise subprocess.TimeoutExpired(argv, timeout)
            self.accept_reboot()
            return ""
        raise AssertionError(f"unexpected command: {argv}")

    def accept_reboot(self):
        self.reboots += 1
        self.rebooted_at = self.now
        self.cordoned_at_reboot = self.cluster.cordoned
        self.events.append((self.now, "rebooted"))

    def tick(self):
        self.now = max(self.now, self.due)
        with contextlib.redirect_stdout(self.output):
            ups_guard.tick(self.guard, self.host, self.due)
        self.due = ups_guard.next_tick(self.due, self.now)

    def run_for(self, seconds, ups="unchanged"):
        if ups != "unchanged":
            self.ups = ups
        end = self.now + seconds
        while self.due <= end:
            self.tick()
        self.now = max(self.now, end)

    def run_until_reboot(self, limit):
        start, before = self.now, self.reboots
        while self.reboots == before:
            if self.due - start > limit:
                raise AssertionError(f"no reboot within {limit} s")
            self.tick()
        return self.rebooted_at - start

    @property
    def log(self):
        return self.output.getvalue()


class UpsGuardTestCase(unittest.TestCase):
    active = True

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.node = Node(self.directory, active=self.active)
        self.cluster = self.node.cluster
        self.node.run_for(MINUTE)

    def assert_untouched(self):
        self.assertEqual(self.node.reboots, 0)
        self.assertFalse(self.node.marker.exists())
        self.assertFalse(self.cluster.cordoned)
        self.assertEqual(self.cluster.writes, 0)

    def hold(self):
        """Go through a full outage up to the wait after the reboot."""
        self.node.run_for(0, BATTERY)
        self.node.run_until_reboot(11 * MINUTE)
        self.node.boot()
        self.node.tick()

    def kill_at(self, word):
        """Let the service die in the first command of this kind."""

        def die(argv):
            if word in argv[:3]:
                raise Killed
            return False

        self.node.fail_on = die
        with self.assertRaises(Killed):
            self.node.run_for(HOUR)
        self.node.fail_on = lambda argv: False


class ParseReadingTest(unittest.TestCase):
    def test_mains_and_battery(self):
        self.assertTrue(ups_guard.parse_reading(upsc_output("OL CHRG", 90)).mains)
        self.assertFalse(ups_guard.parse_reading(upsc_output("FSD OB LB", 9)).mains)

    def test_unclear_status_is_no_reading(self):
        for status in ("", "OFF", "WAIT", "OL OB", "FSD", "BYPASS"):
            self.assertIsNone(ups_guard.parse_reading(upsc_output(status, 100)), status)
        self.assertIsNone(ups_guard.parse_reading("battery.charge: 100\n"))
        self.assertIsNone(ups_guard.parse_reading(""))

    def test_missing_or_bad_charge_is_unknown(self):
        self.assertIsNone(ups_guard.parse_reading(upsc_output("OB", None)).charge)
        self.assertIsNone(ups_guard.parse_reading(upsc_output("OB", "n/a")).charge)
        for charge in ("-1", "101", "nan", "-inf"):
            self.assertIsNone(ups_guard.parse_reading(upsc_output("OB", charge)).charge, charge)
        for charge in (0, 19.5, 100):
            self.assertEqual(ups_guard.parse_reading(upsc_output("OB", charge)).charge, charge)


class ShutdownTest(UpsGuardTestCase):
    def test_short_cut_does_nothing(self):
        self.node.run_for(30, BATTERY)
        self.node.run_for(HOUR, MAINS)
        self.assert_untouched()

    def test_cordon_and_evict_at_eight_minutes(self):
        self.node.run_for(8 * MINUTE - 5, BATTERY)
        self.assert_untouched()
        self.node.run_for(15)
        self.assertTrue(self.cluster.cordoned)
        self.assertTrue(self.cluster.annotated)
        self.assertEqual(self.cluster.deleted, ["mealie", "maddy-1", "zigbee2mqtt"])
        self.assertEqual(self.cluster.writes, 4)
        self.assertEqual(self.node.reboots, 0)

    def test_mains_back_at_nine_minutes(self):
        for _ in range(2):
            self.node.run_for(9 * MINUTE, BATTERY)
            self.assertTrue(self.cluster.cordoned)
            self.node.run_for(110, MAINS)
            self.assertTrue(self.cluster.cordoned)
            self.node.run_for(HOUR)
            self.assertFalse(self.cluster.cordoned)
            self.assertFalse(self.cluster.annotated)
        self.assertEqual(self.node.reboots, 0)
        self.assertFalse(self.node.marker.exists())

    def test_reboot_at_ten_minutes_with_the_marker_written_first(self):
        self.node.run_for(0, BATTERY)
        marker_at_reboot = []

        def spy(argv):
            if argv == ["systemctl", "reboot"]:
                marker_at_reboot.append(self.node.marker.read_text())
            return False

        self.node.fail_on = spy
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)
        self.assertEqual(marker_at_reboot, ["boot-1\n"])

    def test_one_reboot_request_while_the_kubelet_delays_it(self):
        self.node.run_for(0, BATTERY)
        self.node.run_until_reboot(11 * MINUTE)
        self.node.run_for(3 * MINUTE)
        self.assertEqual(self.node.reboots, 1)

    def test_mains_back_while_the_reboot_is_under_way(self):
        self.node.run_for(0, BATTERY)
        self.node.run_until_reboot(11 * MINUTE)
        self.node.run_for(MINUTE, MAINS)
        self.assertTrue(self.node.marker.exists())
        self.assertTrue(self.cluster.cordoned)
        self.node.boot()
        self.assertEqual(self.node.k3s, "skipped")
        self.node.run_for(3 * MINUTE)
        self.assertEqual((self.node.k3s, self.node.reboots), ("active", 1))
        self.assertFalse(self.cluster.cordoned)

    def test_reboot_is_retried_when_it_never_happens(self):
        self.node.run_for(0, BATTERY)
        self.node.run_until_reboot(11 * MINUTE)
        self.node.run_for(6 * MINUTE)
        self.assertEqual(self.node.reboots, 2)

    def test_refused_reboot_is_retried(self):
        self.node.reboot_works = False
        self.node.run_for(11 * MINUTE, BATTERY)
        self.assertEqual(self.node.reboots, 0)
        self.node.reboot_works = True
        self.node.run_for(10)
        self.assertEqual(self.node.reboots, 1)

    def test_reboot_request_with_an_unknown_outcome(self):
        """The node may be going down, so the marker has to stay until it cannot be any more."""

        def times_out():
            self.node.reboot_hangs = True
            self.node.run_for(20)
            self.node.reboot_hangs = False

        def service_dies():
            self.kill_at("reboot")
            self.node.restart_service()

        for request in (times_out, service_dies):
            with self.subTest(request=request.__name__):
                self.node.run_for(10 * MINUTE - 10, BATTERY)
                request()
                self.node.run_for(4 * MINUTE, MAINS)
                self.assertTrue(self.node.marker.exists())
                self.node.run_for(90)
                self.assertEqual((self.node.files, self.node.reboots), ([], 0))
                self.assertFalse(self.cluster.cordoned)

    def test_reboot_request_with_an_unknown_outcome_is_repeated(self):
        self.node.ups = BATTERY
        self.kill_at("reboot")
        self.node.restart_service()
        self.assertAlmostEqual(self.node.run_until_reboot(6 * MINUTE), 5 * MINUTE, delta=10)

    def test_service_killed_in_an_overdue_eviction_still_reboots(self):
        self.node.run_for(7 * MINUTE, BATTERY)
        self.node.now += 4 * MINUTE
        self.node.due = self.node.now
        self.kill_at("get")
        self.node.restart_service()
        self.assertLessEqual(self.node.run_until_reboot(HOUR), 15)

    def test_marker_removed_by_hand_after_a_refused_reboot(self):
        for ups, attempts in itertools.product((BATTERY, ("OB LB", 10)), (1, 20)):
            with self.subTest(ups=ups, attempts=attempts), tempfile.TemporaryDirectory() as directory:
                node = Node(directory)
                node.reboot_works = False
                node.ups = ups
                while node.log.count("reboot failed") < attempts:
                    node.tick()
                node.start_k3s()
                node.reboot_works = True
                node.marker.unlink()
                node.tick()
                self.assertEqual((node.files, node.k3s), ([], "active"))
                self.assertAlmostEqual(node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)
                self.assertTrue(node.cordoned_at_reboot)

    def test_both_files_removed_by_hand_after_a_refused_reboot(self):
        self.node.reboot_works = False
        self.node.run_for(11 * MINUTE, BATTERY)
        self.node.reboot_works = True
        for name in self.node.files:
            (self.node.directory / name).unlink()
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)

    def test_refused_reboot_then_mains_leaves_k3s_running(self):
        self.node.reboot_works = False
        self.node.run_for(11 * MINUTE, BATTERY)
        self.assertTrue(self.node.marker.exists())
        self.node.run_for(3 * MINUTE, MAINS)
        self.assertFalse(self.node.marker.exists())
        self.assertFalse(self.cluster.cordoned)
        self.assertEqual((self.node.reboots, self.node.k3s), (0, "active"))

    def test_k3s_that_crashed_while_the_reboot_was_refused_starts_again(self):
        self.node.reboot_works = False
        for remove_by_hand in (False, True):
            self.node.run_for(11 * MINUTE, BATTERY)
            self.node.start_k3s()
            self.assertEqual(self.node.k3s, "skipped")
            self.node.run_for(MINUTE, MAINS)
            if remove_by_hand:
                self.node.marker.unlink()
            self.node.run_for(MINUTE + 10)
            self.assertEqual(self.node.k3s, "active")

    def test_k3s_stopped_by_hand_stays_stopped(self):
        self.node.k3s = "stopped"
        self.node.run_for(9 * MINUTE, BATTERY)
        self.node.run_for(HOUR, MAINS)
        self.assertEqual(self.node.k3s, "stopped")

    def test_no_reboot_when_the_marker_cannot_be_written(self):
        self.node.k3s = "stopped"
        blocker = self.node.marker.with_suffix(".tmp")
        blocker.mkdir()
        self.node.run_for(12 * MINUTE, BATTERY)
        self.assertEqual((self.node.reboots, self.node.k3s_starts), (0, 0))
        blocker.rmdir()
        self.assertLessEqual(self.node.run_until_reboot(MINUTE), 10)

    def test_pending_k3s_start_survives_a_marker_that_cannot_be_written(self):
        self.hold()
        self.node.fail_on = lambda argv: argv[:2] == ["systemctl", "start"]
        self.node.run_for(3 * MINUTE, MAINS)
        blocker = self.node.marker.with_suffix(".tmp")
        blocker.mkdir()
        self.node.run_for(11 * MINUTE, BATTERY)
        self.node.fail_on = lambda argv: False
        self.node.run_for(3 * MINUTE, MAINS)
        self.assertEqual((self.node.reboots, self.node.k3s), (1, "active"))

    def test_two_cuts_in_a_row_share_the_ten_minutes(self):
        self.node.run_for(9 * MINUTE, BATTERY)
        self.node.run_for(100, MAINS)
        self.node.run_for(0, BATTERY)
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), MINUTE, delta=10)
        self.assertTrue(self.node.cordoned_at_reboot)

    def test_two_minutes_of_mains_start_the_ten_minutes_again(self):
        for _ in range(20):
            self.node.run_for(7 * MINUTE, BATTERY)
            self.node.run_for(2 * MINUTE + 10, MAINS)
        self.assert_untouched()

    def test_pi_uncordoned_after_eight_minutes_is_cordoned_again(self):
        self.node.run_for(9 * MINUTE, BATTERY)
        self.cluster.node = {"metadata": {"name": "pi", "resourceVersion": "9"}, "spec": {}}
        self.node.run_until_reboot(2 * MINUTE)
        self.assertTrue(self.node.cordoned_at_reboot)
        self.assertTrue(self.cluster.annotated)

    def test_mains_back_for_minutes_while_the_reboot_is_under_way(self):
        self.node.run_for(0, BATTERY)
        self.node.run_until_reboot(11 * MINUTE)
        self.node.run_for(150, MAINS)
        self.assertTrue(self.node.marker.exists())
        self.node.ups = BATTERY
        self.node.boot()
        self.node.run_for(HOUR)
        self.assertEqual((self.node.k3s, self.node.reboots), ("skipped", 1))

    def test_accepted_reboot_that_never_happens_ends_with_mains(self):
        self.node.run_for(0, BATTERY)
        self.node.run_until_reboot(11 * MINUTE)
        self.node.run_for(6 * MINUTE, MAINS)
        self.assertFalse(self.node.marker.exists())
        self.assertFalse(self.cluster.cordoned)
        self.assertEqual((self.node.k3s, self.node.reboots), ("active", 1))

    def test_low_battery_cordons_the_pi_and_reboots(self):
        for ups in LOW:
            with self.subTest(ups=ups), tempfile.TemporaryDirectory() as directory:
                node = Node(directory)
                node.run_for(MINUTE)
                node.run_for(0, ups)
                self.assertLessEqual(node.run_until_reboot(MINUTE), 25)
                self.assertTrue(node.cordoned_at_reboot)
                self.assertEqual(len(node.cluster.deleted), 3)

    def test_low_battery_reboots_when_cordoning_fails(self):
        for ups in LOW:
            for api in ("refuses", "hangs"):
                with self.subTest(ups=ups, api=api), tempfile.TemporaryDirectory() as directory:
                    node = Node(directory)
                    node.run_for(MINUTE)
                    node.cluster.up = api != "refuses"
                    node.api_hangs = api == "hangs"
                    node.run_for(0, ups)
                    self.assertLessEqual(node.run_until_reboot(MINUTE), 25)
                    self.assertFalse(node.cordoned_at_reboot)

    def test_low_battery_retries_a_lost_race_before_the_reboot(self):
        refused = []

        def refuse_first_cordon(argv):
            if argv[2:] and argv[2] == "replace" and not refused:
                refused.append(argv)
                return True
            return False

        self.node.fail_on = refuse_first_cordon
        self.node.run_for(0, ("OB LB", 15))
        self.assertLessEqual(self.node.run_until_reboot(MINUTE), 25)
        self.assertTrue(self.node.cordoned_at_reboot)
        self.assertEqual(len(self.cluster.deleted), 3)

    def test_low_battery_counts_until_the_outage_is_over(self):
        for ups, then in itertools.product(LOW, (BATTERY, ("OB DISCHRG", 21), ("OB DISCHRG", None))):
            for mains in (0, 100):
                with self.subTest(ups=ups, then=then, mains=mains), tempfile.TemporaryDirectory() as directory:
                    node = Node(directory)
                    node.run_for(MINUTE)
                    node.run_for(10, ups)
                    node.run_for(mains, MAINS)
                    node.run_for(0, then)
                    self.assertLessEqual(node.run_until_reboot(11 * MINUTE), 20)

    def test_charge_around_the_threshold(self):
        start = self.node.now
        charges = {20: 20, 25: 21, 30: None, 35: 20}
        self.node.ups = lambda now: ("OB DISCHRG", charges.get((now - start) // 5 * 5, 22))
        self.assertLessEqual(self.node.run_until_reboot(11 * MINUTE), 45)

    def test_low_battery_is_forgotten_after_the_outage(self):
        self.node.run_for(10, ("OB LB", 15))
        self.node.run_for(130, MAINS)
        self.node.run_for(0, BATTERY)
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)

    def test_low_battery_reboots_although_the_contact_is_lost(self):
        self.node.run_for(MINUTE, BATTERY)
        self.node.run_for(5, ("OB LB", 15))
        self.node.ups = SILENT
        self.assertLessEqual(self.node.run_until_reboot(2 * MINUTE), 20)
        self.assertTrue(self.node.cordoned_at_reboot)

    def test_low_battery_during_an_eviction_that_hangs(self):
        self.node.api_hangs = True
        start = self.node.now
        self.node.ups = lambda now: BATTERY if now < start + 8 * MINUTE + 10 else ("OB LB", 15)
        self.assertLessEqual(self.node.run_until_reboot(HOUR), 8 * MINUTE + 45)

    def test_low_battery_is_no_reason_to_reboot_on_a_short_cut(self):
        self.node.run_for(5, ("OB LB", 15))
        self.node.run_for(MINUTE, MAINS)
        self.node.run_for(5, ("OB LB", 15))
        self.node.run_for(HOUR, MAINS)
        self.assertEqual(self.node.reboots, 0)

    def test_mains_right_after_a_low_battery_prevents_the_reboot(self):
        self.node.run_for(5, ("OB LB", 10))
        self.node.run_for(HOUR, MAINS)
        self.assertEqual(self.node.reboots, 0)
        self.assertFalse(self.cluster.cordoned)

    def test_low_battery_on_mains_does_nothing(self):
        for ups in (("OL CHRG LB", 5), ("FSD OL", 100), ("OL CHRG", 3)):
            self.node.run_for(HOUR, ups)
            self.assert_untouched()

    def test_missing_charge_uses_the_timers(self):
        self.node.run_for(0, ("OB DISCHRG", None))
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)

    def test_contact_lost_on_battery(self):
        self.node.run_for(2 * MINUTE, BATTERY)
        self.node.run_for(25, SILENT)
        self.assert_untouched()
        self.assertLessEqual(self.node.run_until_reboot(MINUTE), 30)
        self.assertTrue(self.node.cordoned_at_reboot)

    def test_contact_lost_on_battery_with_an_unreachable_api(self):
        self.node.run_for(2 * MINUTE, BATTERY)
        self.node.upsc_hangs = True
        self.node.api_hangs = True
        self.node.run_for(0, SILENT)
        self.assertLessEqual(self.node.run_until_reboot(2 * MINUTE), 55)

    def test_contact_lost_during_an_eviction_that_hangs(self):
        self.node.run_for(8 * MINUTE - 20, BATTERY)
        self.node.upsc_hangs = True
        self.node.api_hangs = True
        self.node.ups = SILENT
        self.assertLessEqual(self.node.run_until_reboot(HOUR), 55)

    def test_mains_back_after_a_lost_contact_trigger(self):
        self.node.run_for(2 * MINUTE, BATTERY)
        self.node.run_for(40, SILENT)
        self.assertTrue(self.cluster.cordoned)
        self.node.run_for(HOUR, MAINS)
        self.assertEqual(self.node.reboots, 0)
        self.assertFalse(self.cluster.cordoned)

    def test_short_contact_loss_on_battery_keeps_the_timer(self):
        self.node.run_for(5 * MINUTE, BATTERY)
        self.node.run_for(40, SILENT)
        self.node.run_for(0, BATTERY)
        self.assertAlmostEqual(self.node.run_until_reboot(6 * MINUTE), 5 * MINUTE - 40, delta=10)

    def test_ten_minutes_pass_during_a_short_contact_loss(self):
        self.node.run_for(10 * MINUTE - 20, BATTERY)
        self.node.ups = SILENT
        self.assertLessEqual(self.node.run_until_reboot(MINUTE), 30)

    def test_unclear_status_on_battery_counts_as_lost_contact(self):
        self.node.run_for(2 * MINUTE, BATTERY)
        self.node.run_for(25, ("OFF", 80))
        self.assertEqual(self.node.reboots, 0)
        self.node.run_until_reboot(MINUTE)

    def test_contact_lost_after_a_short_return_of_mains(self):
        self.node.run_for(2 * MINUTE, BATTERY)
        self.node.run_for(110, MAINS)
        self.node.ups = SILENT
        self.assertLessEqual(self.node.run_until_reboot(HOUR), 55)
        self.assertTrue(self.node.cordoned_at_reboot)

    def test_contact_lost_after_stable_mains_does_nothing(self):
        self.node.run_for(9 * MINUTE, BATTERY)
        self.node.run_for(2 * MINUTE + 5, MAINS)
        self.node.run_for(7 * HOUR, SILENT)
        self.assertEqual(self.node.reboots, 0)

    def test_contact_lost_on_mains_does_nothing(self):
        self.node.run_for(7 * HOUR, SILENT)
        self.assert_untouched()

    def test_contact_never_made_does_nothing(self):
        with tempfile.TemporaryDirectory() as directory:
            node = Node(directory)
            node.run_for(7 * HOUR, SILENT)
            self.assertEqual((node.reboots, node.cluster.writes), (0, 0))

    def test_unreachable_api_does_not_stop_the_reboot(self):
        self.cluster.up = False
        self.node.run_for(0, BATTERY)
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)

    def test_hanging_api_does_not_delay_the_reboot(self):
        self.node.api_hangs = True
        self.node.run_for(0, BATTERY)
        self.assertLessEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE + 5)

    def test_eviction_is_retried_until_ten_minutes(self):
        self.cluster.up = False
        self.node.run_for(9 * MINUTE, BATTERY)
        self.cluster.up = True
        self.node.run_for(10)
        self.assertTrue(self.cluster.cordoned)
        self.assertEqual(len(self.cluster.deleted), 3)

    def test_one_failed_delete_does_not_stop_the_others(self):
        self.node.fail_on = lambda argv: argv[2:] and argv[2] == "delete" and "mealie" in argv[4]
        self.node.run_for(8 * MINUTE + 10, BATTERY)
        self.assertEqual(self.cluster.deleted, ["maddy-1", "zigbee2mqtt"])
        self.node.fail_on = lambda argv: False
        self.node.run_for(10)
        self.assertEqual(self.cluster.deleted, ["maddy-1", "zigbee2mqtt", "mealie"])

    def test_terminating_pods_are_left_alone(self):
        self.cluster.pods[0]["metadata"]["deletionTimestamp"] = "2026-01-01T00:00:00Z"
        self.node.run_for(9 * MINUTE, BATTERY)
        self.assertEqual(self.cluster.deleted, ["maddy-1", "zigbee2mqtt"])

    def test_pi_cordoned_by_someone_else(self):
        self.cluster.cordon_by_hand()
        self.node.run_for(9 * MINUTE, BATTERY)
        self.assertFalse(self.cluster.annotated)
        self.assertEqual(len(self.cluster.deleted), 3)
        self.node.run_for(HOUR, MAINS)
        self.assertTrue(self.cluster.cordoned)
        self.assertNotIn("failed", self.node.log)

    def test_a_long_stall_still_cordons_before_the_reboot(self):
        self.node.run_for(7 * MINUTE, BATTERY)
        self.node.now += 4 * MINUTE
        self.node.due = self.node.now
        self.assertLessEqual(self.node.run_until_reboot(MINUTE), 10)
        self.assertTrue(self.node.cordoned_at_reboot)

    def test_service_restart_after_the_marker_was_written(self):
        self.node.reboot_works = False
        self.node.run_for(10 * MINUTE + 10, BATTERY)
        self.node.reboot_works = True
        self.node.restart_service()
        self.assertLessEqual(self.node.run_until_reboot(11 * MINUTE), 10)

    def test_service_restart_keeps_the_timer(self):
        self.node.run_for(5 * MINUTE, BATTERY)
        self.node.restart_service(50)
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 5 * MINUTE - 50, delta=10)

    def test_service_restart_after_contact_was_lost_on_battery(self):
        self.node.run_for(5 * MINUTE, BATTERY)
        self.node.run_for(30, SILENT)
        self.node.restart_service(10)
        self.assertLessEqual(self.node.run_until_reboot(11 * MINUTE), 50)

    def test_service_restart_after_mains_came_back(self):
        self.node.run_for(9 * MINUTE, BATTERY)
        self.node.ups = MAINS
        self.node.restart_service(10)
        self.node.run_for(HOUR)
        self.assertEqual(self.node.reboots, 0)
        self.assertFalse(self.cluster.cordoned)

    def test_long_service_stop_forgets_the_outage(self):
        self.node.run_for(9 * MINUTE, BATTERY)
        self.node.restart_service(HOUR)
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)

    def test_service_restart_keeps_a_low_battery(self):
        self.node.run_for(10, ("OB LB", 15))
        self.node.restart_service()
        self.assertLessEqual(self.node.run_until_reboot(MINUTE), 15)

    def test_service_restart_at_the_deadline_does_not_wait_for_the_api_again(self):
        self.node.api_hangs = True
        self.node.run_for(10 * MINUTE - 5, BATTERY)
        self.node.restart_service()
        self.assertLessEqual(self.node.run_until_reboot(MINUTE), 10)

    def test_service_killed_in_the_first_api_call_before_contact_is_lost(self):
        self.node.ups = ("OB LB", 15)
        self.kill_at("get")
        self.node.ups = SILENT
        self.node.restart_service()
        self.assertLessEqual(self.node.run_until_reboot(HOUR), 25)
        self.assertTrue(self.node.cordoned_at_reboot)

    def test_service_killed_while_uncordoning_before_contact_is_lost(self):
        self.node.run_for(9 * MINUTE, BATTERY)
        self.node.ups = MAINS
        self.kill_at("get")
        self.node.ups = SILENT
        self.node.restart_service()
        self.node.run_for(HOUR)
        self.assertEqual(self.node.reboots, 0)

    def test_damaged_state_file_is_ignored(self):
        self.node.run_for(30, ("OB LB", 15))
        text = self.node.state.read_text()
        saved = json.loads(text)
        self.assertIsNotNone(self.node.host.load_state())
        damaged = [text[:length] for length in range(len(text))]
        damaged += [json.dumps({name: value for name, value in saved.items() if name != key}) for key in saved]
        damaged += [
            json.dumps(saved | change)
            for change in (
                {"unknown": 1},
                {"battery_since": "1"},
                {"battery_since": saved["contact_at"] + 1},
                {"low_since": saved["battery_since"] - 1},
                {"contact_at": saved["saved_at"] + 1},
                {"evicted_at": saved["saved_at"] + 1},
                {"saved_at": self.node.now + 1},
                {"contact_at": None},
                {"battery_since": True},
                {"mains_since": False},
                {"held_at": 1},
                {"low_ignored_at": False},
                {"saved_at": True},
            )
        ]
        for text in (*damaged, "[]", "1"):
            self.node.state.write_text(text)
            self.assertIsNone(self.node.host.load_state(), text)

    def test_state_from_right_after_the_boot_is_loaded(self):
        self.node.now = 0.5
        state = ups_guard.State(contact_at=0.2, held_at=0.2, low_ignored_at=0.2)
        self.node.host.save_state(state)
        self.assertEqual(self.node.host.load_state(), state)
        saved = json.loads(self.node.state.read_text())
        self.node.now = 2.5
        for name in ("contact_at", "mains_since", "battery_since", "saved_at"):
            self.node.state.write_text(json.dumps(saved | {"saved_at": 2.0} | {name: True}))
            self.assertIsNone(self.node.host.load_state(), name)

    def test_service_restart_after_the_reboot_request(self):
        self.node.run_for(0, BATTERY)
        self.node.run_until_reboot(HOUR)
        self.node.restart_service()
        self.node.run_for(4 * MINUTE)
        self.assertEqual(self.node.reboots, 1)

    def test_service_killed_before_the_marker_was_written(self):
        self.node.run_for(0, BATTERY)
        with unittest.mock.patch.object(ups_guard.Host, "reboot", side_effect=Killed), self.assertRaises(Killed):
            self.node.run_for(HOUR)
        self.assertEqual(self.node.files, [])
        self.node.restart_service()
        self.assertLessEqual(self.node.run_until_reboot(HOUR), 10)

    def test_state_that_cannot_be_saved_does_not_stop_the_reboot(self):
        self.node.state.with_suffix(".tmp").mkdir()
        self.node.run_for(0, BATTERY)
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)


class HoldTest(UpsGuardTestCase):
    def setUp(self):
        super().setUp()
        self.hold()

    def test_no_second_reboot_whatever_the_ups_reports(self):
        for ups in (BATTERY, ("OB LB", 5), ("FSD OB LB", 1), SILENT, ("OFF", 0), BATTERY):
            self.node.run_for(HOUR, ups)
        self.assertEqual(self.node.reboots, 1)
        self.assertEqual(self.node.k3s, "skipped")
        self.assertTrue(self.node.marker.exists())

    def test_another_boot_on_battery_keeps_holding(self):
        self.node.run_for(20 * MINUTE)
        self.node.boot()
        self.node.run_for(20 * MINUTE)
        self.assertEqual(self.node.reboots, 1)
        self.assertEqual(self.node.k3s, "skipped")

    def test_resumes_after_two_minutes_of_mains(self):
        self.node.run_for(2 * MINUTE - 5, MAINS)
        self.assertEqual(self.node.k3s, "skipped")
        self.assertTrue(self.cluster.cordoned)
        self.node.run_for(MINUTE)
        self.assertEqual((self.node.k3s, self.node.k3s_starts), ("active", 1))
        self.assertFalse(self.node.marker.exists())
        self.assertFalse(self.cluster.cordoned)
        self.assertFalse(self.cluster.annotated)

    def test_resumes_without_a_minimum_charge(self):
        self.node.run_for(3 * MINUTE, ("OL CHRG LB", 2))
        self.assertEqual(self.node.k3s, "active")

    def test_resumes_when_fsd_stays_set(self):
        self.node.run_for(3 * MINUTE, ("FSD OL CHRG", 15))
        self.assertEqual((self.node.k3s, self.node.reboots), ("active", 1))

    def test_a_cut_restarts_the_two_minutes(self):
        self.node.run_for(110, MAINS)
        self.node.run_for(10, BATTERY)
        self.node.run_for(110, MAINS)
        self.assertEqual(self.node.k3s, "skipped")
        self.node.run_for(MINUTE)
        self.assertEqual(self.node.k3s, "active")

    def test_lost_contact_restarts_the_two_minutes(self):
        self.node.run_for(110, MAINS)
        self.node.run_for(2 * MINUTE, SILENT)
        self.node.run_for(110, MAINS)
        self.assertEqual(self.node.k3s, "skipped")
        self.node.run_for(MINUTE)
        self.assertEqual(self.node.k3s, "active")

    def test_one_missed_poll_does_not_restart_the_two_minutes(self):
        self.node.run_for(MINUTE, MAINS)
        self.node.run_for(5, SILENT)
        self.node.run_for(70, MAINS)
        self.assertEqual(self.node.k3s, "active")

    def test_a_few_readings_are_not_two_minutes_of_mains(self):
        start = self.node.due
        self.node.ups = lambda now: MAINS if now - start in (0, 55, 110, 120, 125) else SILENT
        self.node.run_for(5 * MINUTE)
        self.assertEqual(self.node.k3s, "skipped")
        self.assertTrue(self.node.marker.exists())

    def test_low_battery_in_the_poll_after_resuming(self):
        self.node.ups = MAINS
        while self.node.marker.exists():
            self.node.tick()
        self.node.run_for(0, ("OB LB", 10))
        self.assertLessEqual(self.node.run_until_reboot(11 * MINUTE), 25)

    def test_service_restarts_do_not_reset_the_fallback(self):
        for _ in range(7):
            self.node.run_for(HOUR, SILENT)
            self.node.restart_service()
        self.assertEqual(self.node.k3s, "active")

    def test_service_restart_does_not_reset_the_two_minutes(self):
        self.node.run_for(MINUTE, MAINS)
        self.node.restart_service()
        self.node.run_for(70)
        self.assertEqual(self.node.k3s, "active")

    def test_does_not_resume_on_a_missed_poll(self):
        self.node.run_for(115, MAINS)
        self.node.run_for(50, SILENT)
        self.assertEqual(self.node.k3s, "skipped")

    def test_second_cut_after_resuming(self):
        self.node.run_for(3 * MINUTE, MAINS)
        self.node.run_for(0, BATTERY)
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)
        self.node.boot()
        self.node.run_for(HOUR)
        self.assertEqual((self.node.reboots, self.node.k3s), (2, "skipped"))

    def test_fallback_after_six_hours_without_contact(self):
        self.node.run_for(5 * HOUR + 55 * MINUTE, SILENT)
        self.assertEqual(self.node.k3s, "skipped")
        self.node.run_for(10 * MINUTE)
        self.assertEqual(self.node.k3s, "active")
        self.assertFalse(self.cluster.cordoned)
        self.node.run_for(7 * HOUR)
        self.assertEqual(self.node.reboots, 1)

    def test_contact_resets_the_fallback(self):
        self.node.run_for(5 * HOUR, SILENT)
        self.node.run_for(5, BATTERY)
        self.node.run_for(5 * HOUR, SILENT)
        self.assertEqual(self.node.k3s, "skipped")
        self.node.run_for(2 * HOUR)
        self.assertEqual(self.node.k3s, "active")

    def test_unclear_status_reaches_the_fallback(self):
        self.node.run_for(7 * HOUR, ("OFF", 100))
        self.assertEqual(self.node.k3s, "active")

    def test_service_dies_between_removing_the_marker_and_starting_k3s(self):
        for downtime in (5, HOUR):
            with self.subTest(downtime=downtime):
                self.node.ups = MAINS
                self.kill_at("start")
                self.assertEqual((self.node.marker.exists(), self.node.k3s), (False, "skipped"))
                self.node.restart_service(downtime)
                self.node.tick()
                self.assertEqual((self.node.files, self.node.k3s), ([], "active"))
                self.hold()

    def test_node_dies_between_removing_the_marker_and_starting_k3s(self):
        self.node.ups = MAINS
        self.kill_at("start")
        self.node.boot()
        self.node.run_for(3 * MINUTE)
        self.assertEqual((self.node.files, self.node.k3s), ([], "active"))
        self.assertFalse(self.cluster.cordoned)

    def test_failing_start_is_retried(self):
        self.node.fail_on = lambda argv: argv[:2] == ["systemctl", "start"]
        self.node.run_for(3 * MINUTE, MAINS)
        self.assertEqual(self.node.k3s, "skipped")
        self.node.fail_on = lambda argv: False
        self.node.tick()
        self.assertEqual((self.node.files, self.node.k3s), ([], "active"))

    def test_start_that_keeps_failing_does_not_stop_the_next_reboot(self):
        self.node.fail_on = lambda argv: argv[:2] == ["systemctl", "start"]
        self.node.run_for(3 * MINUTE, MAINS)
        self.node.run_for(0, BATTERY)
        self.assertAlmostEqual(self.node.run_until_reboot(11 * MINUTE), 10 * MINUTE, delta=10)
        self.assertTrue(self.node.marker.exists())

    def test_marker_removed_by_hand_right_after_the_release_failed(self):
        self.node.ups = MAINS
        with unittest.mock.patch.object(ups_guard.Path, "unlink", side_effect=OSError):
            while "release failed" not in self.node.log:
                self.node.tick()
        self.assertEqual(self.node.k3s, "skipped")
        self.node.marker.unlink()
        self.node.run_for(MINUTE)
        self.assertEqual((self.node.files, self.node.k3s), ([], "active"))

    def test_marker_removed_by_hand_while_the_service_is_down(self):
        self.node.marker.unlink()
        self.node.restart_service(HOUR)
        self.node.tick()
        self.assertEqual((self.node.files, self.node.k3s, self.node.reboots), ([], "active", 1))

    def test_k3s_started_by_hand_with_the_service_stopped(self):
        """The procedure in ansible/README.md."""
        self.node.marker.unlink()
        self.node.start_k3s()
        self.node.ups = MAINS
        self.node.restart_service(HOUR)
        self.node.run_for(3 * MINUTE)
        self.assertEqual((self.node.files, self.node.k3s, self.node.reboots), ([], "active", 1))
        self.assertFalse(self.cluster.cordoned)

    def test_uncordon_waits_for_the_api(self):
        self.cluster.up = False
        self.node.run_for(10 * MINUTE, MAINS)
        self.assertTrue(self.cluster.cordoned)
        self.cluster.up = True
        self.node.run_for(40)
        self.assertFalse(self.cluster.cordoned)

    def test_uncordon_waits_for_contact(self):
        self.cluster.up = False
        self.node.run_for(3 * MINUTE, MAINS)
        self.node.run_for(MINUTE, SILENT)
        self.cluster.up = True
        self.node.run_for(HOUR)
        self.assertTrue(self.cluster.cordoned)
        self.node.run_for(3 * MINUTE, MAINS)
        self.assertFalse(self.cluster.cordoned)

    def test_uncordon_leaves_the_api_alone_once_it_is_done(self):
        requests = []
        self.node.fail_on = lambda argv: argv[0] == "k3s" and requests.append(self.cluster.up)
        self.cluster.up = False
        self.node.run_for(12 * MINUTE, MAINS)
        self.assertLessEqual(len(requests), 20)
        self.cluster.up = True
        self.node.run_for(HOUR)
        self.assertEqual(requests.count(True), 2)

    def test_uncordon_after_a_service_restart(self):
        self.cluster.up = False
        self.node.run_for(10 * MINUTE, MAINS)
        self.node.start_service()
        self.cluster.up = True
        self.node.run_for(10)
        self.assertFalse(self.cluster.cordoned)

    def test_marker_removed_by_hand_on_battery(self):
        self.node.run_for(HOUR, ("OB DISCHRG LB", 15))
        self.node.marker.unlink()
        self.node.run_for(9 * MINUTE)
        self.assertEqual((self.node.k3s, self.node.reboots), ("active", 1))
        self.assertAlmostEqual(self.node.run_until_reboot(2 * MINUTE), MINUTE, delta=20)

    def test_battery_runs_low_after_the_marker_was_removed_by_hand(self):
        self.node.run_for(HOUR)
        self.node.marker.unlink()
        self.node.run_for(3 * MINUTE)
        self.assertEqual(self.node.reboots, 1)
        self.node.run_for(0, ("OB DISCHRG LB", 20))
        self.assertLess(self.node.run_until_reboot(MINUTE), 30)

    def test_marker_removed_by_hand_before_the_low_battery_was_known(self):
        self.node.run_for(HOUR, SILENT)
        self.node.marker.unlink()
        self.node.run_for(HOUR)
        self.node.run_for(0, ("OB LB", 10))
        self.assertLessEqual(self.node.run_until_reboot(11 * MINUTE), 25)

    def test_known_low_battery_counts_again_after_a_break(self):
        for ups, seconds in ((SILENT, 20), (MAINS, 5)):
            with self.subTest(ups=ups):
                self.node.run_for(HOUR, ("OB LB", 10))
                self.node.marker.unlink()
                self.node.run_for(MINUTE)
                self.node.run_for(seconds, ups)
                self.node.run_for(0, ("OB LB", 10))
                self.assertLessEqual(self.node.run_until_reboot(11 * MINUTE), 25)
                self.node.boot()
                self.node.tick()

    def test_another_outage_after_the_marker_was_removed_by_hand(self):
        self.node.run_for(HOUR, ("OB LB", 20))
        self.node.marker.unlink()
        self.node.run_for(MINUTE)
        self.node.run_for(3 * MINUTE, MAINS)
        self.node.run_for(0, ("OB LB", 20))
        self.assertLessEqual(self.node.run_until_reboot(11 * MINUTE), 25)

    def test_marker_removed_by_hand_without_contact(self):
        self.node.run_for(HOUR, SILENT)
        self.node.marker.unlink()
        self.node.run_for(7 * HOUR)
        self.assertEqual((self.node.k3s, self.node.reboots), ("active", 1))

    def test_unreadable_marker_holds_and_resumes(self):
        self.node.marker.write_bytes(b"\xff\xfe")
        self.node.run_for(HOUR)
        self.assertEqual(self.node.reboots, 1)
        self.node.run_for(3 * MINUTE, MAINS)
        self.assertEqual(self.node.k3s, "active")


class SeveralNodesTest(unittest.TestCase):
    def test_three_nodes_share_one_cluster(self):
        with contextlib.ExitStack() as stack:
            cluster = Cluster()
            nodes = [Node(stack.enter_context(tempfile.TemporaryDirectory()), cluster) for _ in range(3)]
            for ups, seconds in ((MAINS, MINUTE), (BATTERY, 9 * MINUTE)):
                for _ in range(seconds // ups_guard.POLL_INTERVAL):
                    for node in nodes:
                        node.run_for(5, ups)
            self.assertEqual(cluster.deleted, ["mealie", "maddy-1", "zigbee2mqtt"])
            self.assertTrue(cluster.cordoned)
            for _ in range(30):
                for node in nodes:
                    node.run_for(5, MAINS)
            self.assertFalse(cluster.cordoned)
            self.assertFalse(cluster.annotated)
            self.assertEqual(cluster.writes, 5)

    def reboot_together(self, ups, before=lambda nodes: None):
        """Return when three nodes reboot that poll at different moments."""
        with contextlib.ExitStack() as stack:
            cluster = Cluster()
            nodes = [Node(stack.enter_context(tempfile.TemporaryDirectory()), cluster) for _ in range(3)]
            for node, phase in zip(nodes, (0, 1.7, 4.9)):
                node.now += phase
                node.start_service()
                node.ups = ups
            before(nodes)
            while waiting := [node for node in nodes if not node.reboots]:
                node = min(waiting, key=lambda node: node.now)
                self.assertLess(node.now, 1000 + 20 * MINUTE)
                node.tick()
            self.assertTrue(all(node.cordoned_at_reboot for node in nodes))
            return [node.rebooted_at for node in nodes]

    def assert_together(self, times):
        self.assertLessEqual(max(times) - min(times), 10, times)

    def test_nodes_reboot_together(self):
        def api_differs(nodes):
            nodes[0].api_seconds = 0.1
            nodes[1].api_seconds = 3
            nodes[2].api_hangs = True

        def api_differs_without_contact(nodes):
            api_differs(nodes)
            nodes[1].upsc_hangs = True

        cut = 1000 + 2 * MINUTE

        def becomes(then):
            return lambda now: MAINS if now < cut else BATTERY if now < cut + MINUTE else then

        for then in (*LOW, BATTERY, SILENT):
            for before in (lambda nodes: None, api_differs, api_differs_without_contact):
                with self.subTest(then=then, before=before.__name__):
                    self.assert_together(self.reboot_together(becomes(then), before=before))

    def test_contact_lost_when_only_some_saw_the_low_battery(self):
        """The nodes cannot reboot together, but each one still reboots in time."""
        low, lost = 1000 + 3 * MINUTE - 2, 1000 + 3 * MINUTE + 1

        def ups(now):
            if now < 1000 + 2 * MINUTE:
                return MAINS
            return SILENT if now >= lost else ("OB LB", 10) if now >= low else BATTERY

        times = self.reboot_together(ups)
        self.assertLessEqual(min(times), low + 25)
        self.assertLessEqual(max(times), lost + 55)

    def test_nodes_reboot_together_when_contact_is_lost_on_a_low_battery(self):
        low = 1000 + MINUTE

        def ups(now):
            return BATTERY if now < low else ("OB LB", 30) if now < low + 21 else SILENT

        self.assert_together(self.reboot_together(ups))

    def test_nodes_reboot_together_when_one_missed_the_tenth_minute(self):
        def miss_polls(nodes):
            nodes[0].ups = lambda now: SILENT if 1596 <= now < 1640 else BATTERY

        self.assert_together(self.reboot_together(BATTERY, before=miss_polls))

    def test_nodes_reboot_together_when_only_one_saw_a_short_return_of_mains(self):
        for since_cut in (30, 5 * MINUTE, 9 * MINUTE, 10 * MINUTE - 25):
            for silence in (0, 43, HOUR):
                blip = 1000 + since_cut

                def ups(now):
                    if blip <= now < blip + 1:
                        return MAINS
                    return SILENT if blip + 1 <= now < blip + 1 + silence else BATTERY

                with self.subTest(since_cut=since_cut, silence=silence):
                    self.assert_together(self.reboot_together(ups))

    def test_nodes_reboot_together_after_one_service_restarted(self):
        cut = 1000 + 2 * MINUTE

        def restart_one(nodes):
            while nodes[1].now < cut + 5 * MINUTE:
                nodes[1].tick()
            nodes[1].restart_service(10)

        self.assert_together(
            self.reboot_together(lambda now: MAINS if now < cut else BATTERY, before=restart_one)
        )

    def test_losing_a_race_for_the_cordon(self):
        with tempfile.TemporaryDirectory() as directory:
            node = Node(directory)
            cluster = node.cluster
            node.run_for(MINUTE)

            def cordoned_in_between(argv):
                if argv[2:] and argv[2] == "replace" and not cluster.cordoned:
                    cluster.cordon_by_hand()
                    cluster.node["metadata"]["resourceVersion"] = "changed"
                return False

            node.fail_on = cordoned_in_between
            node.run_for(9 * MINUTE, BATTERY)
            self.assertFalse(cluster.annotated)
            self.assertEqual(len(cluster.deleted), 3)
            node.run_for(HOUR, MAINS)
            self.assertTrue(cluster.cordoned)


class RandomOutageTest(unittest.TestCase):
    """Three RK1s share a UPS and a Pi, but poll, stall and restart on their own."""

    def test_random_outages(self):
        for seed in range(60):
            with self.subTest(seed=seed), tempfile.TemporaryDirectory() as directory:
                RandomOutage(self, random.Random(seed), pathlib.Path(directory)).check()


class RandomOutage:
    def __init__(self, test, rng, directory):
        self.test = test
        self.rng = rng
        self.cluster = Cluster()
        self.missed_polls = rng.choice((0, 0, 0.05, 0.2))
        self.restarts = rng.choice((0, 0, 1, 3))
        self.removals = rng.choice((0, 0, 0.02, 0.2))
        self.script_ups()
        self.nodes = [self.add_node(directory / str(number)) for number in range(3)]

    def report(self, ups, shortest, longest):
        self.changes.append((self.end, ups))
        self.end += self.rng.uniform(shortest, longest)

    def script_ups(self):
        """Choose what the UPS reports from when on."""
        rng = self.rng
        self.changes = [(0, MAINS)]
        self.end = 1000 + rng.uniform(60, 120)
        if rng.random() < 0.2:
            self.report(SILENT, 1, 120)
        for _ in range(rng.choice((1, 1, 2, 3))):
            self.report(BATTERY, 1, rng.choice((5, 12)) * MINUTE)
            if rng.random() < 0.4:
                self.report(rng.choice(LOW), 1, 40)
                self.report(rng.choice((BATTERY, ("OB DISCHRG", None), ("OB DISCHRG", 21))), 1, 40)
            if rng.random() < 0.4:
                self.report(SILENT, 1, 150)
            self.report(MAINS, *rng.choice(((0.5, 5), (5, 110), (110, 130), (130, 400))))
            if rng.random() < 0.3:
                self.report(SILENT, 1, 150)
        self.report(MAINS, 2 * MINUTE, 2 * MINUTE)
        self.calm_from = self.end
        self.end += 10 * MINUTE

    def ups(self, now):
        return next(reading for since, reading in reversed(self.changes) if since <= now)

    def add_node(self, directory):
        directory.mkdir()
        rng = self.rng
        node = Node(directory, self.cluster, now=1000 + rng.uniform(0, 5))
        node.kills = []
        node.down_at = None
        node.api_hangs = rng.random() < 0.1
        node.api_seconds = rng.uniform(0, 2)
        node.upsc_hangs = rng.random() < 0.5
        node.refuses_until = rng.uniform(1000, self.calm_from) if rng.random() < 0.1 else 0
        node.delayed = node.marker_seen = False
        node.reboot_trouble = rng.choice((None, None, None, None, "times out", "kills the service"))
        node.kill_at = sorted(rng.uniform(1000, self.calm_from) for _ in range(self.restarts))
        node.commands_to_kill = rng.randrange(12)

        def ups(now):
            reading = self.ups(now)
            seen = max((moment for moment, event in node.events if isinstance(event, tuple)), default=now)
            missed = now < min(self.calm_from, seen + 20) and rng.random() < self.missed_polls
            if reading is SILENT or missed:
                return SILENT
            node.events.append((node.due, reading))
            return reading

        def interfere(argv):
            if argv == ["systemctl", "reboot"]:
                if node.now < node.refuses_until or node.down_at is not None:
                    node.delayed = True
                    return True
                trouble, node.reboot_trouble = node.reboot_trouble, None
                if trouble and rng.random() < 0.5:
                    node.accept_reboot()
                elif trouble:
                    node.delayed = True
                    node.events.append((node.now, "requested"))
                if trouble == "kills the service":
                    raise Killed
                if trouble == "times out":
                    raise subprocess.TimeoutExpired(argv, 0)
            elif node.kill_at and node.kill_at[0] <= node.now < self.calm_from:
                if node.commands_to_kill == 0:
                    node.kill_at.pop(0)
                    node.commands_to_kill = rng.randrange(12)
                    raise Killed
                node.commands_to_kill -= 1
            return False

        node.ups = ups
        node.fail_on = interfere
        return node

    def advance(self, node):
        if node.down_at is not None and node.due >= node.down_at:
            node.now = node.down_at + MINUTE
            node.down_at = None
            node.delayed = False
            node.boot()
            node.events.append((node.now, "forgotten"))
            self.test.assertEqual(node.k3s, "skipped")
            return
        # A service that died before it saw its own marker cannot tell that someone removed it.
        removable = node.marker_seen and node.marker.exists() and node.down_at is None
        if removable and self.rng.random() < self.removals:
            node.marker.unlink()
            node.events.append((node.now, "removed by hand"))
        reboots, held = node.reboots, node.marker.exists()
        try:
            node.tick()
            node.marker_seen = node.marker.exists()
        except Killed:
            downtime = self.rng.uniform(*self.rng.choice(((1, 10), (61, 180))))
            node.kills.append((node.now, downtime))
            if downtime > ups_guard.STATE_MAX_AGE:
                node.events.append((node.now, "forgotten"))
            node.restart_service(downtime)
        if node.reboots > reboots:
            self.check_reboot(node)
            node.down_at = node.rebooted_at + self.rng.uniform(30, 160)
        if held and not node.marker.exists():
            self.check_mains(node)

    def check_reboot(self, node):
        self.test.assertEqual(node.k3s, "active")
        killed_while_cordoning = any(node.rebooted_at - moment < 30 + downtime for moment, downtime in node.kills)
        # During a delay, a node that already saw two minutes of mains can uncordon the Pi.
        excused = node.api_hangs or node.delayed or killed_while_cordoning
        self.test.assertTrue(node.cordoned_at_reboot or excused)

    def check_mains(self, node):
        """The marker only goes after two minutes in which the node saw nothing but mains."""
        readings = [(moment, event) for moment, event in node.events if isinstance(event, tuple)]
        until = since = readings[-1][0]
        for moment, event in reversed(readings):
            if event != MAINS or since - moment > 15:
                break
            since = moment
        self.test.assertGreaterEqual(until - since, 2 * MINUTE)

    def check_timing(self, node):
        """Work out from what the node saw when it had to reboot, and that it did so only then."""
        contact = cut = low = mains = None
        held = low_is_known = False
        busy_until = resumed = 0
        for (moment, event), (end, then) in itertools.pairwise([*node.events, (self.end, "the end")]):
            if event == "forgotten":
                cut = low = mains = None
                low_is_known = False
                busy_until = 0
            elif event == "removed by hand":
                low_is_known = low_is_known or low is not None
                cut = low = None
            elif event == "requested":
                busy_until = moment + 5 * MINUTE
            elif event == "rebooted":
                held = True
            elif event == "k3s started":
                held = False
            else:
                if mains and moment - contact <= 15:
                    cut = cut and cut + moment - contact
                    low = low and low + moment - contact
                elif mains:
                    mains, resumed = None, contact + 15
                low_is_known = low_is_known and event != MAINS and moment - contact <= 15
                contact = moment
                if event == MAINS:
                    mains = mains or moment
                    if moment - mains >= 2 * MINUTE:
                        cut = low = None
                else:
                    if mains:
                        mains, resumed = None, moment
                    cut = cut or moment
                    if event in LOW and not low_is_known:
                        low = low or moment

            due = float("inf")
            if cut is not None and not held:
                due = min(cut + 10 * MINUTE, contact + 50, low + 20 if low else due)
                due = max(due, contact + 15 if mains else resumed, busy_until, node.refuses_until)
            # A poll, an upsc that hangs, a last try to cordon the Pi, and what service restarts add.
            late = 5 + 4 + 5 + sum(downtime + 10 for kill, downtime in node.kills if moment <= kill <= end)
            self.test.assertLessEqual(end, due + late)
            if then == "rebooted":
                self.test.assertGreaterEqual(end, due)

    def check(self):
        while (node := min(self.nodes, key=lambda node: max(node.now, node.due))).now < self.end:
            self.advance(node)
        for node in self.nodes:
            self.check_timing(node)
            self.test.assertEqual((node.k3s, node.files), ("active", []))
        self.test.assertFalse(self.cluster.cordoned)
        self.test.assertFalse(self.cluster.annotated)


class LogOnlyTest(UpsGuardTestCase):
    active = False

    def test_changes_nothing_and_logs_everything(self):
        self.node.run_for(HOUR, BATTERY)
        self.node.run_for(HOUR, MAINS)
        self.assert_untouched()
        self.assertEqual(self.node.k3s_starts, 0)
        evict = [
            "log-only, would now: cordon pi",
            "log-only, would now: delete pod default/mealie",
            "log-only, would now: delete pod default/maddy-1",
            "log-only, would now: delete pod home-automation/zigbee2mqtt",
        ]
        self.assertEqual(
            [line for line in self.node.log.splitlines() if line.startswith("log-only")],
            [
                *evict,
                *evict,
                "log-only, would now: write the hold marker and reboot",
                "log-only, would now: remove the hold marker and start k3s",
                "log-only, would now: uncordon pi",
            ],
        )

    def test_goes_on_as_after_a_reboot(self):
        self.node.run_for(0, BATTERY)
        while not self.node.host.pretend_hold:
            self.node.tick()
        self.node.run_for(3 * MINUTE, MAINS)
        self.assertIn("would now: uncordon pi", self.node.log)

    def test_switching_to_active_forgets_the_pretended_reboot(self):
        self.node.run_for(0, BATTERY)
        while not self.node.host.pretend_hold:
            self.node.tick()
        self.node.run_for(130, MAINS)
        self.node.active = True
        self.node.restart_service()
        self.node.reboot_works = False
        self.node.run_for(30, ("OB LB", 5))
        self.node.reboot_works = True
        self.assertLessEqual(self.node.run_until_reboot(HOUR), 10)

    def test_switching_to_active_forgets_the_pretended_eviction(self):
        self.node.run_for(10 * MINUTE - 10, BATTERY)
        self.node.active = True
        self.node.restart_service()
        self.node.run_until_reboot(HOUR)
        self.assertTrue(self.node.cordoned_at_reboot)

    def test_service_restart_during_a_pretended_hold(self):
        self.node.run_for(MINUTE, ("OB LB", 5))
        self.assertTrue(self.node.host.pretend_hold)
        self.node.restart_service()
        self.node.run_for(MINUTE)
        self.assertEqual(self.node.k3s_starts, 0)

    def test_low_battery_changes_nothing(self):
        self.node.run_for(HOUR, ("OB LB", 5))
        self.node.run_for(HOUR, SILENT)
        self.assert_untouched()

    def test_switching_to_log_only_during_a_hold_still_resumes(self):
        self.node.active = True
        self.node.start_service()
        self.hold()
        self.node.active = False
        self.node.start_service()
        self.node.run_for(3 * MINUTE, MAINS)
        self.assertEqual(self.node.k3s, "active")
        self.assertFalse(self.node.marker.exists())
        self.assertFalse(self.cluster.cordoned)

    def test_switching_to_log_only_after_a_refused_reboot_still_resumes(self):
        self.node.active = True
        self.node.start_service()
        self.node.reboot_works = False
        self.node.run_for(11 * MINUTE, BATTERY)
        self.node.start_k3s()
        self.node.active = False
        self.node.restart_service()
        self.node.run_for(MINUTE)
        self.assertEqual((self.node.k3s, self.node.marker.exists()), ("skipped", True))
        self.node.run_for(3 * MINUTE, MAINS)
        self.assertEqual((self.node.k3s, self.node.marker.exists()), ("active", False))
        self.assertFalse(self.cluster.cordoned)


if __name__ == "__main__":
    unittest.main()
