from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from .motion import Milliseconds
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .contracts import ElevatorSnapshot, Stop


@dataclass(frozen=True)
class Floor:
    index: int


@dataclass(frozen=True)
class Building:
    floors: tuple[Floor, ...]
    lobby_floor: int
    allow_sparse_floors: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        indices = tuple(floor.index for floor in self.floors)
        if self.allow_sparse_floors and tuple(sorted(set(indices))) != indices:
            raise ValueError("floors must be sorted and unique")
        if not self.allow_sparse_floors and indices != tuple(range(len(indices))):
            raise ValueError("floors must be contiguous from zero")
        self.floor(self.lobby_floor)

    def floor(self, index: int) -> Floor:
        if type(index) is int:
            if self.allow_sparse_floors:
                for floor in self.floors:
                    if floor.index == index:
                        return floor
            elif 0 <= index < len(self.floors):
                return self.floors[index]
        raise ValueError(f"invalid floor index: {index!r}")


@dataclass(frozen=True)
class PassengerRequest:
    id: str
    requested_at_ms: Milliseconds
    origin: int
    destination: int
    weight_kg: int | float | Decimal = 75


@dataclass(frozen=True)
class Timing:
    travel_ms_per_floor: int
    door_dwell_ms: int


class Elevator:
    def __init__(self, id: str, start_floor: int, capacity: int) -> None:
        self.id = id
        self.capacity = capacity
        self.last_floor = start_floor
        self.onboard_ids: set[str] = set()
        self.load_kg: Decimal | None = None
        self.active_stop: Stop | None = None
        self.arrival_at_ms: Milliseconds | None = None
        self.departed_at_ms: Milliseconds | None = None
        self.available_at_ms: Milliseconds = 0
        self.pending_stops: tuple[Stop, ...] = ()

    def snapshot(self) -> ElevatorSnapshot:
        from .contracts import ElevatorSnapshot

        return ElevatorSnapshot(
            id=self.id,
            capacity=self.capacity,
            last_floor=self.last_floor,
            onboard_ids=tuple(sorted(self.onboard_ids)),
            active_stop=self.active_stop,
            arrival_at_ms=self.arrival_at_ms,
            available_at_ms=self.available_at_ms,
            pending_stops=self.pending_stops,
            departed_at_ms=self.departed_at_ms,
            load_kg=self.load_kg,
        )
