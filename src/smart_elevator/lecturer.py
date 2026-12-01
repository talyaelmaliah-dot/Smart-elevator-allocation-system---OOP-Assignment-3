"""Configuration and message types for the lecturer's shared contract."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal
from functools import lru_cache
from importlib.resources import files
from math import isfinite
from pathlib import Path
from typing import Any, Protocol

from jsonschema import Draft202012Validator

from .contracts import ElevatorSnapshot, ElevatorSpec, Scenario
from .domain import Building, Floor, PassengerRequest, Timing
from .motion import BoardingTime, CarMotion, Milliseconds


@dataclass(frozen=True)
class BuildingMetadata:
    building_type: str | None = None
    lobby_floor: int | None = None
    occupants: int | None = None
    timezone: str | None = None
    notes: str | None = None


@dataclass(frozen=True)
class SimulationConfig:
    seed: int
    name: str
    floors: tuple[int, ...]
    elevators: tuple[ElevatorSpec, ...]
    address: str | None = None
    metadata: BuildingMetadata = BuildingMetadata()

    def serves(self, src: int, dst: int, elevator_id: str | None = None) -> bool:
        return any(
            (elevator_id is None or car.id == elevator_id)
            and car.motion is not None
            and src in car.motion.floors
            and dst in car.motion.floors
            for car in self.elevators
        )

    @property
    def lobby_floor(self) -> int:
        if self.metadata.lobby_floor is not None:
            return self.metadata.lobby_floor
        return 0 if 0 in self.floors else self.floors[0]

    def scenario(self, requests: tuple[PassengerRequest, ...]) -> Scenario:
        building = Building(
            tuple(Floor(index) for index in self.floors),
            self.lobby_floor,
            allow_sparse_floors=True,
        )
        return Scenario(building, Timing(0, 0), self.elevators, requests, self.seed)


@dataclass(frozen=True)
class Request:
    request_id: str
    time_s: Decimal
    src: int
    dst: int

    def to_passenger(self) -> PassengerRequest:
        return PassengerRequest(self.request_id, Decimal(str(self.time_s)) * 1000, self.src, self.dst)

    @classmethod
    def from_passenger(cls, request: PassengerRequest) -> Request:
        return cls(
            request.id, Decimal(request.requested_at_ms) / 1000,
            request.origin, request.destination,
        )


@dataclass(frozen=True)
class Response:
    request_id: str
    elevator_id: str


@dataclass(frozen=True)
class ElevatorState:
    elevator_id: str
    time_s: Decimal
    floor: int
    queue: tuple[int, ...]
    persons: int | None = None
    load_kg: float | None = None

    @classmethod
    def from_snapshot(
        cls, car: ElevatorSnapshot, now_ms: Milliseconds, motion: CarMotion | None
    ) -> ElevatorState:
        queue = tuple(stop.floor for stop in car.pending_stops)
        floor = car.last_floor
        if car.active_stop is not None:
            queue = (car.active_stop.floor, *queue)
            if motion is not None and car.departed_at_ms is not None:
                floor = motion.floor_at(floor, car.active_stop.floor, now_ms - car.departed_at_ms)
        load_kg = float(car.load_kg) if car.load_kg is not None else None
        return cls(car.id, Decimal(now_ms) / 1000, floor, queue, len(car.onboard_ids), load_kg)


class DispatchPolicy(Protocol):
    """External policy interface. The simulator owns the actual stop sequence."""

    def assign(
        self, request: Request, states: tuple[ElevatorState, ...]
    ) -> Response: ...


@lru_cache
def _schema_validator() -> Draft202012Validator:
    schema = json.loads(
        files(__package__).joinpath("elevator-contract.schema.json").read_text(encoding="utf-8")
    )
    return Draft202012Validator(schema)


def _reject_nonfinite(data: Any, path: str = "$") -> None:
    if isinstance(data, dict):
        for key, value in data.items():
            _reject_nonfinite(value, f"{path}.{key}")
    elif isinstance(data, list):
        for index, value in enumerate(data):
            _reject_nonfinite(value, f"{path}[{index}]")
    elif isinstance(data, float) and not isfinite(data):
        raise ValueError(f"{path}: expected a finite number")


def _floors(data: dict[str, int] | list[int], path: str) -> tuple[int, ...]:
    if isinstance(data, list):
        return tuple(sorted(map(int, data)))
    low, high = int(data["min"]), int(data["max"])
    if high < low:
        raise ValueError(f"{path}.max: must be at least min")
    return tuple(range(low, high + 1))


def load_config(path: Path) -> SimulationConfig:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"$: {exc}") from exc
    _reject_nonfinite(data)
    error = next(_schema_validator().iter_errors(data), None)
    if error is not None:
        raise ValueError(f"{error.json_path}: {error.message}")

    building = data["building"]
    floors = _floors(building["floors"], "$.building.floors")
    building_floors = frozenset(floors)
    metadata = dict(building.get("metadata", {}))
    if "lobby_floor" in metadata:
        lobby = int(metadata["lobby_floor"])
        if lobby not in building_floors:
            raise ValueError("$.building.metadata.lobby_floor: must be a building floor")
        metadata["lobby_floor"] = lobby
    if "occupants" in metadata:
        metadata["occupants"] = int(metadata["occupants"])

    elevators = []
    ids = set()
    for index, car in enumerate(building["elevators"]):
        field = f"$.building.elevators[{index}]"
        id_ = car["id"]
        if id_ in ids:
            raise ValueError(f"{field}.id: duplicate elevator ID {id_!r}")
        ids.add(id_)
        served = frozenset(_floors(car["floors"], f"{field}.floors"))
        if not served <= building_floors:
            raise ValueError(f"{field}.floors: must be a subset of building floors")
        if car["initial_floor"] not in served:
            raise ValueError(f"{field}.initial_floor: must be a service floor")
        boarding = BoardingTime(**car["boarding_time_s"])
        if boarding.min > boarding.mean:
            raise ValueError(f"{field}.boarding_time_s.min: must not exceed mean")
        motion = CarMotion(
            served, car["max_weight_kg"], car["door_open_s"], car["door_close_s"],
            car["max_speed_floors_per_s"], car["acceleration_floors_per_s2"], boarding,
        )
        elevators.append(ElevatorSpec(id_, int(car["initial_floor"]), int(car["max_persons"]), motion))
    return SimulationConfig(
        int(data["seed"]), building["name"], floors, tuple(elevators),
        building.get("address"), BuildingMetadata(**metadata),
    )


def validate_request(config: SimulationConfig, request: Request) -> None:
    if not isinstance(request.request_id, str) or not request.request_id:
        raise ValueError("request_id: expected a nonempty string")
    try:
        time = Decimal(str(request.time_s))
    except ArithmeticError as exc:
        raise ValueError("time_s: expected a nonnegative finite number") from exc
    if not time.is_finite() or time < 0:
        raise ValueError("time_s: expected a nonnegative finite number")
    if type(request.src) is not int or type(request.dst) is not int:
        raise ValueError("src and dst must be integers")
    if request.src == request.dst:
        raise ValueError("dst must differ from src")
    if not config.serves(request.src, request.dst):
        raise ValueError("no elevator serves both src and dst")


def validate_response(config: SimulationConfig, request: Request, response: Response) -> None:
    if not isinstance(response, Response) or response.request_id != request.request_id:
        raise ValueError("Response.request_id must match Request.request_id")
    if not isinstance(response.elevator_id, str) or not config.serves(
        request.src, request.dst, response.elevator_id
    ):
        raise ValueError("Response.elevator_id must serve both src and dst")
