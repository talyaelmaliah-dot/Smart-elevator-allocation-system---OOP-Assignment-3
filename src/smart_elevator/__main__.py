from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from .allocation import BaselineAllocator, InsertionAllocator
from .allocation.esp32 import ESP32Allocator
from .contracts import GeneratedTraffic, Scenario, TrafficProfile
from .generator import RequestGenerator
from .lecturer import load_config
from .request_csv import read_requests, write_output, write_requests
from .scenario import load_scenario
from .simulator import Simulator

ALLOCATORS = {"insertion": InsertionAllocator, "baseline": BaselineAllocator}


def prepare_scenario(
    path: Path, allocator: str, requests_path: Path | None = None,
    *, esp32_host: str | None = None,
) -> tuple[Scenario, Callable[[], Simulator]]:
    if requests_path is None:
        if esp32_host is not None:
            raise ValueError("ESP32 mode requires a config JSON and requests CSV")
        scenario = load_scenario(path)
        traffic = scenario.traffic
        requests = (
            RequestGenerator().generate(scenario.building, traffic)
            if isinstance(traffic, GeneratedTraffic)
            else traffic
        )
    else:
        config = load_config(path)
        requests = tuple(request.to_passenger() for request in read_requests(requests_path, config))
        scenario = config.scenario(requests)
    if esp32_host is not None:
        return scenario, lambda: Simulator(scenario, requests, ESP32Allocator(config, esp32_host))
    allocator_factory = ALLOCATORS[allocator]

    def create_simulator() -> Simulator:
        return Simulator(scenario, requests, allocator_factory())

    return scenario, create_simulator


def _generate(argv: Sequence[str]) -> int:
    parser = argparse.ArgumentParser(prog="python -m smart_elevator generate")
    parser.add_argument("config", type=Path)
    parser.add_argument("--profile", choices=list(TrafficProfile), default=TrafficProfile.MIXED)
    parser.add_argument("--count", required=True, type=int)
    parser.add_argument("--duration-ms", required=True, type=int)
    parser.add_argument("--output", type=Path, default=Path("requests.csv"))
    args = parser.parse_args(argv)
    try:
        if args.output.resolve() == args.config.resolve():
            raise ValueError("output path must differ from the config path")
        config = load_config(args.config)
        requests = RequestGenerator().generate_contract(
            config, TrafficProfile(args.profile), args.count, args.duration_ms
        )
        write_requests(args.output, config, requests)
    except (OSError, ValueError, ArithmeticError) as exc:
        parser.exit(1, f"{parser.prog}: {exc}\n")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if argv and argv[0] == "generate":
        return _generate(argv[1:])

    parser = argparse.ArgumentParser(
        description="Run the smart elevator simulation.",
        epilog="Use 'generate --help' for the shared-contract request generator.",
    )
    parser.add_argument("scenario", nargs="?", type=Path, help="v1 scenario or shared config JSON")
    parser.add_argument("requests", nargs="?", type=Path, help="shared requests CSV")
    parser.add_argument("--output", type=Path, help="shared event CSV (default: output.csv)")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--headless", action="store_true", help="run without Tkinter")
    mode.add_argument("--gui", action="store_true", help="open the desktop interface")
    parser.add_argument("--allocator", choices=ALLOCATORS, default="insertion")
    parser.add_argument("--esp32-host", help="run dispatch on a Wi-Fi-connected ESP32")
    args = parser.parse_args(argv)

    if args.esp32_host is not None and args.requests is None:
        parser.error("--esp32-host requires a config JSON and requests CSV")

    headless = args.headless or (args.requests is not None and not args.gui)
    if args.output is not None and (args.requests is None or not headless):
        parser.error("--output requires a headless run with a config JSON and requests CSV")

    if headless:
        if args.scenario is None:
            parser.error("--headless requires a scenario path")
        try:
            _, create_simulator = prepare_scenario(args.scenario, args.allocator, args.requests, esp32_host=args.esp32_host)
            result = create_simulator().run()
            if args.requests is not None:
                output = args.output or Path("output.csv")
                if output.resolve() in {args.scenario.resolve(), args.requests.resolve()}:
                    raise ValueError("output path must differ from both input paths")
                write_output(output, result.snapshot)
                return 0
        except (OSError, ValueError, RuntimeError, ArithmeticError) as exc:
            parser.exit(1, f"{parser.prog}: {exc}\n")
        print(json.dumps({
            "completed_count": result.completed_count,
            "total_journey_ms": result.total_journey_ms,
            "mean_journey_ms": result.mean_journey_ms,
            "mean_wait_ms": result.mean_wait_ms,
            "max_journey_ms": result.max_journey_ms,
        }))
        return 0

    try:
        from tkinter import TclError, Tk
    except ImportError as exc:
        parser.exit(1, f"{parser.prog}: Tkinter is unavailable ({exc})\n")

    from .gui.controller import Controller
    from .gui.view import ElevatorWindow

    try:
        root = Tk()
    except TclError as exc:
        parser.exit(1, f"{parser.prog}: could not open the GUI ({exc})\n")
    controller = Controller(
        lambda path: prepare_scenario(path, args.allocator, esp32_host=args.esp32_host),
        lambda path, requests: prepare_scenario(path, args.allocator, requests, esp32_host=args.esp32_host),
    )
    window = ElevatorWindow(root, controller, "esp32" if args.esp32_host else args.allocator)
    if args.scenario is not None:
        window.load(args.scenario, args.requests)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
