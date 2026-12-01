from __future__ import annotations

import csv
import json
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest

from smart_elevator.allocation import BaselineAllocator, InsertionAllocator

from smart_elevator.__main__ import main, prepare_scenario
from smart_elevator.allocation.external import ExternalAllocator
from smart_elevator.contracts import Allocator, TrafficProfile
from smart_elevator.domain import PassengerRequest
from smart_elevator.generator import RequestGenerator
from smart_elevator.gui.controller import Controller
from smart_elevator.lecturer import ElevatorState, Request, Response, load_config
from smart_elevator.request_csv import OUTPUT_HEADER, read_requests, write_output, write_requests
from smart_elevator.simulator import Simulator

EXAMPLES = Path(__file__).resolve().parents[2] / "examples"
CONFIG = EXAMPLES / "lecturer.config.json"
REQUESTS = EXAMPLES / "lecturer.requests.csv"


def _config(tmp_path: Path) -> Path:
    data = {
        "seed": -4,
        "building": {
            "name": "Sparse building",
            "floors": [-2, 0, 2, 6],
            "metadata": {"lobby_floor": 0},
            "elevators": [{
                "id": "E1",
                "floors": [-2, 0, 6],
                "initial_floor": 0,
                "max_weight_kg": 100,
                "max_persons": 1,
                "door_open_s": 0.5,
                "door_close_s": 0.25,
                "max_speed_floors_per_s": 2,
                "acceleration_floors_per_s2": 2,
                "boarding_time_s": {"mean": 1, "std": 0, "min": 0.5},
            }],
        },
    }
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    return path


@pytest.mark.parametrize("allocator", ["baseline", "insertion"])
def test_lecturer_example_cli_and_byte_identical_replay(tmp_path: Path, allocator: str) -> None:
    args = [sys.executable, "-m", "smart_elevator", str(CONFIG), str(REQUESTS),
            "--allocator", allocator]
    subprocess.run(args, cwd=tmp_path, check=True, capture_output=True)
    output = tmp_path / "output.csv"
    first = output.read_bytes()
    subprocess.run(args, cwd=tmp_path, check=True, capture_output=True)
    assert output.read_bytes() == first
    rows = list(csv.reader(first.decode("utf-8").splitlines()))
    assert rows[0] == list(OUTPUT_HEADER)
    assert [row[2:] for row in rows[1:]] == [
        ["-2", "12", "E1", "ASSIGN", "-2"],
        ["-2", "12", "E1", "PICKUP", "-2"],
        ["-2", "12", "E1", "DROPOFF", "12"],
    ]
    assert Decimal(rows[1][1]) < Decimal(rows[2][1])


@pytest.mark.parametrize("allocator", ["baseline", "insertion"])
def test_exact_times_with_zero_variance(tmp_path: Path, allocator: str) -> None:
    config = _config(tmp_path)
    requests = tmp_path / "requests.csv"
    requests.write_text("request_id,time_s,src,dst\nR1,0.12525,-2,6\n", encoding="utf-8")
    output = tmp_path / "events.csv"
    assert main([str(config), str(requests), "--allocator", allocator,
                 "--output", str(output)]) == 0
    # Pickup: 2 s triangular travel + 0.5 s opening.
    # Destination: 1 s boarding + 0.25 s closing + 5 s trapezoidal travel + 0.5 s opening.
    assert output.read_text(encoding="utf-8").splitlines() == [
        ",".join(OUTPUT_HEADER),
        "R1,0.12525,-2,6,E1,ASSIGN,-2",
        "R1,2.62525,-2,6,E1,PICKUP,-2",
        "R1,9.37525,-2,6,E1,DROPOFF,6",
    ]
    _, create_simulator = prepare_scenario(config, allocator, requests)
    result = create_simulator().run()
    # The destination passenger event precedes the final exit and door closing.
    assert result.snapshot.now_ms == Decimal("10625.25")


@pytest.mark.parametrize(("field", "value", "message"), [
    ("floors", {"min": 2, "max": -2}, "max"),
    ("floors", [-2, 0, 100], "subset"),
    ("floors", [-2, -2, 0], "floors"),
    ("initial_floor", 2, "initial_floor"),
    ("boarding_time_s", {"mean": 1, "std": 0, "min": 2}, "must not exceed"),
    ("boarding_time_s", {"mean": 1, "std": 0, "min": 0, "x": 0}, "Additional"),
    ("max_persons", True, "max_persons"),
    ("max_weight_kg", float("nan"), "finite"),
    ("door_close_s", -1, "door_close_s"),
])
def test_invalid_car_config(tmp_path: Path, field: str, value: object, message: str) -> None:
    path = _config(tmp_path)
    data = json.loads(path.read_text())
    data["building"]["elevators"][0][field] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match=message):
        load_config(path)


def test_duplicate_elevators_and_invalid_lobby(tmp_path: Path) -> None:
    path = _config(tmp_path)
    data = json.loads(path.read_text())
    building = data["building"]
    building["metadata"]["lobby_floor"] = -1
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="lobby_floor"):
        load_config(path)
    building["metadata"]["lobby_floor"] = 0
    building["elevators"] *= 2
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="duplicate elevator"):
        load_config(path)


@pytest.mark.parametrize(("data", "message"), [
    ("request_id,time_s,dst,src\n", "header"),
    ('"request_id",time_s,src,dst\n', "header"),
    ("request_id,time_s,src,dst\nR1,-1,-2,6\n", "time_s"),
    ("request_id,time_s,src,dst\nR1,NaN,-2,6\n", "time_s"),
    ("request_id,time_s,src,dst\nR1,0,2,6\n", "no elevator"),
    ("request_id,time_s,src,dst\nR1,0,6,6\n", "differ"),
    ("request_id,time_s,src,dst\nR1,0,-2,6\nR1,1,0,6\n", "duplicate"),
    ("request_id,time_s,src,dst\nR2,0,-2,6\nR1,0,0,6\n", "ordered"),
    ("request_id,time_s,src,dst\nR1,0,-2,6,extra\n", "row 2"),
])
def test_invalid_csv(tmp_path: Path, data: str, message: str) -> None:
    config = load_config(_config(tmp_path))
    path = tmp_path / "requests.csv"
    path.write_text(data)
    with pytest.raises(ValueError, match=message):
        read_requests(path, config)


@pytest.mark.parametrize("profile", list(TrafficProfile))
def test_generate_all_profiles_and_round_trip(tmp_path: Path, profile: TrafficProfile) -> None:
    config = load_config(_config(tmp_path))
    generator = RequestGenerator()
    requests = generator.generate_contract(config, profile, 50, 100)
    assert requests == generator.generate_contract(config, profile, 50, 100)
    assert len(requests) == 50 and len({r.request_id for r in requests}) == 50
    assert all(config.serves(r.src, r.dst) and r.src != r.dst for r in requests)
    assert all(0 <= r.time_s < Decimal("0.1") for r in requests)
    if profile == TrafficProfile.MORNING_RUSH:
        assert all(r.src == 0 for r in requests)
    if profile == TrafficProfile.EVENING_RUSH:
        assert all(r.dst == 0 for r in requests)
    path = tmp_path / "requests.csv"
    write_requests(path, config, reversed(requests))
    assert read_requests(path, config) == requests


def test_generator_cli(tmp_path: Path) -> None:
    config = _config(tmp_path)
    path = tmp_path / "generated.csv"
    assert main(["generate", str(config), "--profile", "mixed", "--count", "12",
                 "--duration-ms", "1000", "--output", str(path)]) == 0
    assert len(read_requests(path, load_config(config))) == 12


def test_contract_scenario_resets_through_gui_controller() -> None:
    controller = Controller(
        lambda path: prepare_scenario(path, "insertion"),
        lambda config, requests: prepare_scenario(config, "insertion", requests),
    )
    controller.load(CONFIG, REQUESTS)
    initial = controller.snapshot
    controller.step()
    assert controller.snapshot.passengers[0].elevator_id == "E1"
    controller.reset()
    assert controller.snapshot == initial


def test_external_policy_sees_motion_and_capacity_and_validates_response(tmp_path: Path) -> None:
    config = load_config(_config(tmp_path))
    requests = (
        Request("R1", Decimal("0"), 0, 6).to_passenger(),
        Request("R2", Decimal("4"), -2, 6).to_passenger(),
    )
    scenario = config.scenario(requests)

    class Policy:
        def __init__(self, elevator_id: str) -> None:
            self.elevator_id = elevator_id
            self.messages: list[tuple[Request, ElevatorState]] = []

        def assign(self, request: Request, states: tuple[ElevatorState, ...]) -> Response:
            self.messages.append((request, states[0]))
            return Response(request.request_id, self.elevator_id)

    policy = Policy("E1")
    result = Simulator(scenario, requests, ExternalAllocator(config, policy)).run()
    assert policy.messages[1] == (
        Request("R2", Decimal("4"), -2, 6),
        ElevatorState("E1", Decimal("4"), 3, (6,), persons=1, load_kg=75),
    )
    first, second = result.snapshot.passengers
    assert first.arrived_at_ms < second.picked_up_at_ms
    with pytest.raises(ValueError, match="Response.elevator_id"):
        Simulator(scenario, requests, ExternalAllocator(config, Policy("E2"))).run()


def test_external_policy_cannot_select_existing_nonserving_car() -> None:
    config = load_config(CONFIG)
    requests = tuple(r.to_passenger() for r in read_requests(REQUESTS, config))

    class Policy:
        def assign(self, request: Request, states: tuple[ElevatorState, ...]) -> Response:
            return Response(request.request_id, "E2")

    with pytest.raises(ValueError, match="must serve both"):
        Simulator(config.scenario(requests), requests, ExternalAllocator(config, Policy())).run()


@pytest.mark.parametrize("allocator", ["baseline", "insertion"])
def test_allocators_choose_using_car_specific_kinematics(tmp_path: Path, allocator: str) -> None:
    path = _config(tmp_path)
    data = json.loads(path.read_text())
    slow = data["building"]["elevators"][0]
    fast = dict(slow, id="E2", acceleration_floors_per_s2=8,
                max_speed_floors_per_s=8, door_open_s=0)
    data["building"]["elevators"].append(fast)
    path.write_text(json.dumps(data))
    demand = tmp_path / "requests.csv"
    demand.write_text("request_id,time_s,src,dst\nR1,0,-2,6\n")
    _, create_simulator = prepare_scenario(path, allocator, demand)
    assert create_simulator().run().snapshot.passengers[0].elevator_id == "E2"


@pytest.mark.parametrize("allocator", ["baseline", "insertion"])
def test_single_person_car_cannot_pick_up_two_requests_at_once(
    tmp_path: Path, allocator: str
) -> None:
    config = _config(tmp_path)
    requests = tmp_path / "requests.csv"
    requests.write_text("request_id,time_s,src,dst\nR1,0,0,6\nR2,0,0,6\n")
    _, create_simulator = prepare_scenario(config, allocator, requests)
    first, second = sorted(
        create_simulator().run().snapshot.passengers, key=lambda p: p.picked_up_at_ms
    )
    assert first.arrived_at_ms < second.picked_up_at_ms


def test_sample_is_clamped_and_reused_for_exit(tmp_path: Path) -> None:
    path = _config(tmp_path)
    data = json.loads(path.read_text())
    car = data["building"]["elevators"][0]
    car["boarding_time_s"] = {"mean": 1, "std": 20, "min": 0.9}
    path.write_text(json.dumps(data))
    config = load_config(path)
    motion = config.elevators[0].motion
    # The negative Gaussian draw for this fixed seed and ID clamps to 0.9 s.
    request = Request("R5", Decimal("0"), 0, 6)
    assert motion.boarding_time_s.sample(config.seed, request.request_id) == 0.9
    demand = tmp_path / "requests.csv"
    write_requests(demand, config, (request,))
    _, create_simulator = prepare_scenario(path, "baseline", demand)
    result = create_simulator().run()
    passenger = result.snapshot.passengers[0]
    assert passenger.picked_up_at_ms == 500
    assert passenger.arrived_at_ms == 6150  # 0.5 + 0.9 + 0.25 + 4 + 0.5
    assert result.snapshot.now_ms == 7300  # Exit takes the same 0.9 s.


@pytest.mark.parametrize("allocator", [BaselineAllocator(), InsertionAllocator()])
def test_full_elevator_unloads_before_traveling_to_another_pickup(allocator: Allocator) -> None:
    config = load_config(EXAMPLES / "weight-limit.config.json")
    requests = (
        PassengerRequest("R1", 0, 0, 3, weight_kg=75),
        PassengerRequest("R2", 1500, 1, 2, weight_kg=60),
    )
    simulator = Simulator(config.scenario(requests), requests, allocator)
    seen_full = False
    seen_second_stop = False
    while not simulator.snapshot().finished:
        snapshot = simulator.step()
        car = snapshot.elevators[0]
        assert car.load_kg is not None and 0 <= car.load_kg <= 75
        if car.load_kg == 75:
            seen_full = True
            assert car.active_stop is None or car.active_stop.floor == 3
        if car.active_stop is not None and car.active_stop.floor == 1:
            seen_second_stop = True
            assert car.load_kg == 0
    assert seen_full and seen_second_stop
    first, second = snapshot.passengers
    assert first.arrived_at_ms < second.picked_up_at_ms
    assert snapshot.elevators[0].load_kg == 0


def test_measured_overload_retries_with_independent_request(tmp_path: Path) -> None:
    data = json.loads((EXAMPLES / "weight-limit.config.json").read_text())
    data["building"]["elevators"][0]["max_weight_kg"] = 150
    path = tmp_path / "config.json"
    path.write_text(json.dumps(data))
    config = load_config(path)
    requests = (
        PassengerRequest("R1", 0, 0, 3),
        PassengerRequest("R2", 0, 0, 3),
        PassengerRequest("retry-1", 50000, 3, 0),
    )
    simulation = Simulator(
        config.scenario(requests), requests, InsertionAllocator(),
        measured_weights_kg={"R1": 100, "R2": 100},
    )
    snapshot = simulation.snapshot()
    while not snapshot.finished:
        snapshot = simulation.step()
        assert 0 <= snapshot.elevators[0].load_kg <= 150
    result = simulation.run()

    assert result.completed_count == 3
    failed, = (p for p in snapshot.passengers if p.pickup_failed)
    retry, = (p for p in snapshot.passengers if p.request.id == "retry-2")
    assert failed.picked_up_at_ms is None
    assert failed.arrived_at_ms is None
    assert retry.request.requested_at_ms > failed.request.requested_at_ms
    assert retry.request.weight_kg == 100
    assert (retry.request.origin, retry.request.destination) == (0, 3)
    assert retry.picked_up_at_ms > retry.request.requested_at_ms
    assert result.total_journey_ms == sum(
        p.arrived_at_ms - p.request.requested_at_ms
        for p in snapshot.passengers if not p.pickup_failed
    )

    output = tmp_path / "output.csv"
    write_output(output, snapshot)
    with output.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    assert [row["event"] for row in rows if row["request_id"] == failed.request.id] == [
        "ASSIGN",
    ]
    assert [row["event"] for row in rows if row["request_id"] == "retry-2"] == [
        "ASSIGN", "PICKUP", "DROPOFF",
    ]
