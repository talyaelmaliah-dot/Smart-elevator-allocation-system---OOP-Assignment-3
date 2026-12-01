from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from math import floor, sqrt
from random import Random
from typing import TypeAlias

Milliseconds: TypeAlias = int | Decimal


def seconds_to_ms(seconds: float) -> Decimal:
    # Physical durations are computed to nanosecond precision.
    rounded = round(seconds, 9)
    return Decimal(str(rounded or seconds)) * 1000


@dataclass(frozen=True)
class BoardingTime:
    mean: float
    std: float
    min: float

    def sample(self, seed: int, request_id: str) -> float:
        # The same passenger gets the same draw regardless of service order.
        rng = Random(f"{seed}:{request_id}")
        return max(self.min, rng.gauss(self.mean, self.std))


@dataclass(frozen=True)
class CarMotion:
    floors: frozenset[int]
    max_weight_kg: float
    door_open_s: float
    door_close_s: float
    max_speed_floors_per_s: float
    acceleration_floors_per_s2: float
    boarding_time_s: BoardingTime

    def can_carry(self, load_kg: Decimal) -> bool:
        return load_kg <= Decimal(str(self.max_weight_kg))

    def _travel_phases(self, distance: int) -> tuple[float, float]:
        acceleration = self.acceleration_floors_per_s2
        ramp = min(self.max_speed_floors_per_s / acceleration, sqrt(distance / acceleration))
        cruise = max(0.0, distance / (acceleration * ramp) - ramp) if ramp else 0.0
        return ramp, cruise

    def service_delay_ms(self, start: int, end: int) -> Decimal:
        ramp, cruise = self._travel_phases(abs(end - start))
        return seconds_to_ms(2 * ramp + cruise + self.door_open_s)

    def floor_at(self, start: int, end: int, elapsed_ms: Milliseconds) -> int:
        distance = abs(end - start)
        ramp, cruise = self._travel_phases(distance)
        elapsed = float(elapsed_ms) / 1000
        acceleration = self.acceleration_floors_per_s2
        if elapsed <= ramp:
            moved = acceleration * elapsed**2 / 2
        elif elapsed < ramp + cruise:
            moved = acceleration * ramp * (elapsed - ramp / 2)
        else:
            remaining = max(0.0, 2 * ramp + cruise - elapsed)
            moved = distance - acceleration * remaining**2 / 2
        passed = min(distance, floor(moved + 1e-10))
        return start + passed if end >= start else start - passed

    def dwell_ms(self, passenger_ids: tuple[str, ...], seed: int | None) -> Decimal:
        boarding = self.boarding_time_s
        handling = (
            len(passenger_ids) * boarding.mean if seed is None
            else sum(boarding.sample(seed, id_) for id_ in passenger_ids)
        )
        return seconds_to_ms(handling + self.door_close_s)
