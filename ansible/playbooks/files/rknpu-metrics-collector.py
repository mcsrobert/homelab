#!/usr/bin/env python3
"""Export RK3588 NPU telemetry for node_exporter's textfile collector."""

from __future__ import annotations

import argparse
import os
import re
import signal
import sys
import threading
from pathlib import Path

DEFAULT_DEBUGFS_DIR = Path("/sys/kernel/debug/rknpu")
DEFAULT_DEVFREQ_DIR = Path("/sys/class/devfreq/fdab0000.npu")
DEFAULT_DEVICE_DIR = Path("/sys/devices/platform/fdab0000.npu")
DEFAULT_REGULATOR_CLASS_DIR = Path("/sys/class/regulator")
DEFAULT_OUTPUT = Path("/run/node_exporter/textfile_collector/rknpu.prom")

CORE_LOAD_RE = re.compile(r"Core(\d+):\s*(\d+)%")
SINGLE_LOAD_RE = re.compile(r"NPU load:\s*(\d+)%")
TRANS_ROW_RE = re.compile(r"^\*?\s*(\d+):(.*)$")
TRANS_TOTAL_RE = re.compile(r"^Total transition\s*:\s*(\d+)\s*$")
VERSION_RE = re.compile(r"v?([0-9][0-9A-Za-z._-]*)")


def read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def read_int(path: Path) -> int | None:
    text = read_text(path)
    if text is None:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def escape_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def format_float(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".") or "0"


def find_npu_regulator(device_dir: Path, regulator_class_dir: Path) -> Path | None:
    for entry in sorted(device_dir.glob("supplier:regulator:regulator.*")):
        supplier = entry / "supplier"
        if supplier.is_dir():
            return supplier
    if regulator_class_dir.is_dir():
        for entry in sorted(regulator_class_dir.glob("regulator.*")):
            name = read_text(entry / "name")
            if name and "npu" in name.lower():
                return entry
    return None


def parse_load(text: str) -> list[tuple[str, float]]:
    cores = [(core, int(pct) / 100.0) for core, pct in CORE_LOAD_RE.findall(text)]
    if cores:
        return cores
    match = SINGLE_LOAD_RE.search(text)
    if match:
        return [("0", int(match.group(1)) / 100.0)]
    return []


def parse_trans_stat(text: str) -> tuple[list[tuple[str, float]], int | None]:
    raw_rows: list[tuple[str, str]] = []
    header_time_offset: int | None = None
    total_transitions: int | None = None
    for line in text.splitlines():
        if ":" in line and "time(ms)" in line and header_time_offset is None:
            after_colon = line.split(":", 1)[1]
            prefix = after_colon.split("time(ms)", 1)[0].rstrip()
            if prefix:
                header_time_offset = len(prefix)
            continue
        row_match = TRANS_ROW_RE.match(line)
        if row_match:
            raw_rows.append((row_match.group(1), row_match.group(2)))
            continue
        total_match = TRANS_TOTAL_RE.match(line.strip())
        if total_match:
            total_transitions = int(total_match.group(1))

    # devfreq trans_stat prints N fixed-width (%10u) transition columns followed by %10llu time(ms);
    # once time(ms) reaches 10 digits (~11.6 days) there is no separating space before it.
    time_offset = header_time_offset if header_time_offset is not None else 10 * len(raw_rows)
    times: list[tuple[str, float]] = []
    for freq, after_colon in raw_rows:
        time_str = after_colon[time_offset:].strip()
        try:
            times.append((freq, int(time_str) / 1000.0))
        except ValueError:
            continue
    return times, total_transitions


def parse_driver_version(text: str) -> str:
    _, _, remainder = text.partition(":")
    candidate = remainder.strip() or text.strip()
    match = VERSION_RE.search(candidate)
    return match.group(1) if match else candidate


def collect_metrics(
    debugfs_dir: Path = DEFAULT_DEBUGFS_DIR,
    devfreq_dir: Path = DEFAULT_DEVFREQ_DIR,
    device_dir: Path = DEFAULT_DEVICE_DIR,
    regulator_class_dir: Path = DEFAULT_REGULATOR_CLASS_DIR,
) -> str:
    lines: list[str] = []

    def add_metric(
        name: str,
        metric_type: str,
        help_text: str,
        samples: list[tuple[dict[str, str], str]],
    ) -> None:
        if not samples:
            return
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {metric_type}")
        for labels, value in samples:
            if labels:
                rendered = ",".join(
                    f'{k}="{escape_label(v)}"' for k, v in labels.items()
                )
                lines.append(f"{name}{{{rendered}}} {value}")
            else:
                lines.append(f"{name} {value}")

    load_text = read_text(debugfs_dir / "load")
    if load_text is not None:
        add_metric(
            "node_rknpu_core_load_ratio",
            "gauge",
            "Current RK3588 NPU core utilization ratio (0 to 1).",
            [({"core": core}, format_float(ratio)) for core, ratio in parse_load(load_text)],
        )

    # Avoid falling back to debugfs/freq, which wakes the NPU via runtime PM.
    cur_freq = read_int(devfreq_dir / "cur_freq")
    if cur_freq is not None:
        add_metric(
            "node_rknpu_frequency_hertz",
            "gauge",
            "Current RK3588 NPU clock frequency in hertz.",
            [({}, str(cur_freq))],
        )

    min_freq = read_int(devfreq_dir / "min_freq")
    if min_freq is not None:
        add_metric(
            "node_rknpu_frequency_min_hertz",
            "gauge",
            "Minimum configured RK3588 NPU clock frequency in hertz.",
            [({}, str(min_freq))],
        )

    max_freq = read_int(devfreq_dir / "max_freq")
    if max_freq is not None:
        add_metric(
            "node_rknpu_frequency_max_hertz",
            "gauge",
            "Maximum configured RK3588 NPU clock frequency in hertz.",
            [({}, str(max_freq))],
        )

    target_freq = read_int(devfreq_dir / "target_freq")
    if target_freq is not None:
        add_metric(
            "node_rknpu_frequency_target_hertz",
            "gauge",
            "Target RK3588 NPU devfreq clock frequency in hertz.",
            [({}, str(target_freq))],
        )

    trans_stat_text = read_text(devfreq_dir / "trans_stat")
    if trans_stat_text is not None:
        freq_times, total_transitions = parse_trans_stat(trans_stat_text)
        if freq_times:
            add_metric(
                "node_rknpu_frequency_time_seconds_total",
                "counter",
                "Total time spent at each configured RK3588 NPU devfreq operating point in seconds, including runtime-suspended time.",
                [
                    ({"frequency_hertz": freq}, format_float(seconds))
                    for freq, seconds in freq_times
                ],
            )
        if total_transitions is not None:
            add_metric(
                "node_rknpu_frequency_transitions_total",
                "counter",
                "Total number of RK3588 NPU devfreq frequency transitions.",
                [({}, str(total_transitions))],
            )

    power_text = read_text(debugfs_dir / "power")
    if power_text is not None:
        power_state = power_text.lower()
        if power_state in {"on", "off"}:
            add_metric(
                "node_rknpu_power_on",
                "gauge",
                "Whether the RK3588 NPU power domain is currently enabled (1) or off (0).",
                [({}, "1" if power_state == "on" else "0")],
            )

    regulator_dir = find_npu_regulator(device_dir, regulator_class_dir)

    # Prefer regulator sysfs over debugfs/volt, which formats negative errors as unsigned.
    microvolts = read_int(regulator_dir / "microvolts") if regulator_dir is not None else None
    if microvolts is None:
        microvolts = read_int(debugfs_dir / "volt")
    if microvolts is not None:
        min_uv = read_int(regulator_dir / "min_microvolts") if regulator_dir is not None else None
        max_uv = read_int(regulator_dir / "max_microvolts") if regulator_dir is not None else None
        lower = min_uv if min_uv is not None and min_uv > 0 else 1
        upper = max_uv if max_uv is not None and max_uv > 0 else 5_000_000
        if lower <= microvolts <= upper:
            add_metric(
                "node_rknpu_voltage_volts",
                "gauge",
                "Current RK3588 NPU supply voltage in volts.",
                [({}, format_float(microvolts / 1_000_000.0))],
            )

    if regulator_dir is not None:
        reg_name = read_text(regulator_dir / "name")
        reg_state = read_text(regulator_dir / "state")
        if reg_name and reg_state in {"enabled", "disabled"}:
            add_metric(
                "node_rknpu_regulator_enabled",
                "gauge",
                "Whether the RK3588 NPU voltage regulator is enabled (1) or disabled (0).",
                [({"regulator": reg_name}, "1" if reg_state == "enabled" else "0")],
            )

    runtime_active_ms = read_int(device_dir / "power" / "runtime_active_time")
    if runtime_active_ms is not None:
        add_metric(
            "node_rknpu_runtime_active_seconds_total",
            "counter",
            "Total runtime PM active time of the RK3588 NPU device in seconds.",
            [({}, format_float(runtime_active_ms / 1000.0))],
        )

    runtime_suspended_ms = read_int(device_dir / "power" / "runtime_suspended_time")
    if runtime_suspended_ms is not None:
        add_metric(
            "node_rknpu_runtime_suspended_seconds_total",
            "counter",
            "Total runtime PM suspended time of the RK3588 NPU device in seconds.",
            [({}, format_float(runtime_suspended_ms / 1000.0))],
        )

    version_text = read_text(debugfs_dir / "version")
    governor_text = read_text(devfreq_dir / "governor")
    if version_text is not None or governor_text is not None:
        info_labels: dict[str, str] = {}
        if version_text is not None:
            info_labels["driver_version"] = parse_driver_version(version_text)
        if governor_text is not None:
            info_labels["governor"] = governor_text
        add_metric(
            "node_rknpu_info",
            "gauge",
            "Static metadata about the RK3588 NPU driver and devfreq governor.",
            [(info_labels, "1")],
        )

    return ("\n".join(lines) + "\n") if lines else ""


def write_atomic(output_path: Path, payload: str) -> None:
    tmp_path = output_path.with_name(f".{output_path.name}.tmp")
    fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, output_path)
    except BaseException:
        try:
            tmp_path.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Export RK3588 NPU metrics in Prometheus textfile format."
    )
    parser.add_argument(
        "--output",
        default=str(DEFAULT_OUTPUT),
        help="Destination .prom file path, or '-' for stdout.",
    )
    parser.add_argument(
        "--interval",
        type=float,
        default=15.0,
        help="Collection interval in seconds when running continuously.",
    )
    parser.add_argument(
        "--once",
        action="store_true",
        help="Collect and emit metrics once, then exit.",
    )
    parser.add_argument("--debugfs-dir", type=Path, default=DEFAULT_DEBUGFS_DIR)
    parser.add_argument("--devfreq-dir", type=Path, default=DEFAULT_DEVFREQ_DIR)
    parser.add_argument("--device-dir", type=Path, default=DEFAULT_DEVICE_DIR)
    parser.add_argument(
        "--regulator-class-dir",
        type=Path,
        default=DEFAULT_REGULATOR_CLASS_DIR,
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.interval <= 0:
        print("--interval must be positive", file=sys.stderr)
        return 2

    stop_event = threading.Event()

    def handle_signal(_signum: int, _frame: object) -> None:
        stop_event.set()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    while True:
        payload = collect_metrics(
            debugfs_dir=args.debugfs_dir,
            devfreq_dir=args.devfreq_dir,
            device_dir=args.device_dir,
            regulator_class_dir=args.regulator_class_dir,
        )
        if args.output == "-":
            sys.stdout.write(payload)
            sys.stdout.flush()
        else:
            write_atomic(Path(args.output), payload)

        if args.once or stop_event.wait(args.interval):
            return 0


if __name__ == "__main__":
    raise SystemExit(main())
