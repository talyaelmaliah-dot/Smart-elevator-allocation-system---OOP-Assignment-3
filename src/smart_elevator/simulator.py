from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from enum import IntEnum
from heapq import heappop, heappush
from itertools import count
from random import Random

from .contracts import (
    AllocationContext,
    AllocationDecision,
    Allocator,
    PassengerProgress,
    Scenario,
    SimulationResult,
    SimulationSnapshot,
    Stop,
)
from .domain import Elevator, PassengerRequest
from .motion import Milliseconds


class _Event(IntEnum):
    ARRIVAL = 0
    DWELL_END = 1
    SUBMISSION = 2


class Simulator:
    """Advance a materialized workload one event timestamp at a time."""

    def __init__(
        self,
        scenario: Scenario,
        requests: tuple[PassengerRequest, ...],
        allocator: Allocator,
        *,
        measured_weights_kg: Mapping[str, int | float | Decimal] | None = None,
    ) -> None:
        self._scenario = scenario
        self._allocator = allocator
        self._now_ms = 0
        self._sequence = count()
        self._events: list[tuple[Milliseconds, _Event, str, int]] = []
        self._fleet = {
            spec.id: Elevator(spec.id, spec.start_floor, spec.capacity)
            for spec in sorted(scenario.elevators, key=lambda spec: spec.id)
        }
        self._motion = {spec.id: spec.motion for spec in scenario.elevators}
        for car_id, car in self._fleet.items():
            if self._motion[car_id] is not None:
                car.load_kg = Decimal(0)
        self._weights: dict[str, Decimal] = {}
        self._requests: dict[str, PassengerRequest] = {}
        self._passengers: dict[str, PassengerProgress] = {}
        self._waiting: dict[str, PassengerRequest] = {}
        self._active: dict[str, PassengerRequest] = {}
        self._completed = 0
        self._failed = 0
        self._retry_ids = count(1)
        measured = measured_weights_kg or {}
        self._has_measured_weights = bool(measured)
        self._measured_weights: dict[str, Decimal] = {}
        if measured.keys() - {request.id for request in requests}:
            raise ValueError("measured weight supplied for an unknown request")
        for request in requests:
            if not isinstance(request.id, str) or not request.id:
                raise ValueError("request ID must be a nonempty string")
            if request.id in self._requests:
                raise ValueError(f"duplicate request ID: {request.id!r}")
            timestamp = request.requested_at_ms
            valid = type(timestamp) is int or (
                scenario.seed is not None and isinstance(timestamp, Decimal)
                and timestamp.is_finite()
            )
            if not valid or timestamp < 0:
                raise ValueError(f"invalid request timestamp for {request.id!r}")
            scenario.building.floor(request.origin)
            scenario.building.floor(request.destination)
            if request.origin == request.destination:
                raise ValueError(f"request {request.id!r} has identical endpoints")
            weight = self._parse_weight(request.weight_kg, request.id)
            actual = self._parse_weight(measured.get(request.id, weight), request.id)
            self._measured_weights[request.id] = actual
            serving_motions = [
                motion for motion in self._motion.values()
                if motion is not None and {request.origin, request.destination} <= motion.floors
            ]
            if scenario.seed is not None and not serving_motions:
                raise ValueError(f"no elevator serves both endpoints of request {request.id!r}")
            if serving_motions and not any(motion.can_carry(max(weight, actual)) for motion in serving_motions):
                raise ValueError(f"no serving elevator can carry passenger {request.id!r}")
            self._weights[request.id] = weight
            self._requests[request.id] = request
            self._schedule(request.requested_at_ms, _Event.SUBMISSION, request.id)

    @staticmethod
    def _parse_weight(raw: int | float | Decimal, request_id: str) -> Decimal:
        if type(raw) in (int, float, Decimal):
            weight = Decimal(str(raw))
            if weight.is_finite() and weight > 0:
                return weight
        raise ValueError(f"invalid passenger weight for {request_id!r}")

    def _schedule(self, time_ms: Milliseconds, event: _Event, id_: str) -> None:
        heappush(self._events, (time_ms, event, id_, next(self._sequence)))

    def snapshot(self) -> SimulationSnapshot:
        return SimulationSnapshot(
            now_ms=self._now_ms,
            elevators=tuple(car.snapshot() for car in self._fleet.values()),
            passengers=tuple(self._passengers.values()),
            finished=not self._events and self._completed + self._failed == len(self._requests),
        )

    def step(self) -> SimulationSnapshot:
        if not self._events:
            return self._snapshot_after_step()

        self._now_ms = self._events[0][0]
        while True:
            while self._events and self._events[0][0] == self._now_ms:
                _, event, id_, _ = heappop(self._events)
                if event == _Event.ARRIVAL:
                    car = self._fleet[id_]
                    assert car.active_stop is not None
                    self._serve(car, car.active_stop)
                elif event == _Event.DWELL_END:
                    self._fleet[id_].available_at_ms = 0
                else:
                    request = self._requests[id_]
                    self._passengers[id_] = PassengerProgress(request, None, None, None)
                    self._waiting[id_] = request
                    self._active[id_] = request

            self._dispatch()
            changed = self._start_ready_cars()
            if not changed and (not self._events or self._events[0][0] != self._now_ms):
                return self._snapshot_after_step()

    def _snapshot_after_step(self) -> SimulationSnapshot:
        if not self._events and self._completed + self._failed != len(self._requests):
            raise RuntimeError("event queue exhausted with unfinished requests")
        return self.snapshot()

    def _dispatch(self) -> None:
        for request in tuple(self._waiting.values()):
            context = AllocationContext(
                self._now_ms,
                self._scenario.timing,
                tuple(car.snapshot() for car in self._fleet.values()),
                tuple(self._active.values()),
                self._scenario.elevators,
            )
            decision = self._allocator.allocate(request, context)
            if (
                decision is None and self._scenario.seed is not None
                and (not self._has_measured_weights or not self._events)
            ):
                raise ValueError(f"allocator must assign request {request.id!r} at submission")
            if decision is not None:
                car = self._validate_decision(request, decision)
                car.pending_stops = decision.pending_stops
                self._passengers[request.id] = replace(
                    self._passengers[request.id], elevator_id=car.id
                )
                del self._waiting[request.id]

    def _validate_decision(
        self, request: PassengerRequest, decision: AllocationDecision
    ) -> Elevator:
        car = self._fleet.get(decision.elevator_id)
        if car is None:
            raise ValueError(f"unknown elevator: {decision.elevator_id!r}")
        motion = self._motion[car.id]
        if motion is not None and not {request.origin, request.destination} <= motion.floors:
            raise ValueError(f"elevator {car.id!r} must serve both endpoints")
        route = decision.pending_stops
        if not isinstance(route, tuple) or len(route) != len(car.pending_stops) + 2:
            raise ValueError("allocation must insert exactly two stops")

        invalid_route = "allocation must preserve pending stops and insert pickup before drop-off"
        pickup = Stop(request.origin, (), (request.id,))
        dropoff = Stop(request.destination, (request.id,), ())
        added = iter((pickup, dropoff))
        next_added = next(added, None)
        original = iter(car.pending_stops)
        next_original = next(original, None)
        for stop in route:
            if next_original is not None and stop == next_original:
                next_original = next(original, None)
            elif next_added is not None and stop == next_added:
                next_added = next(added, None)
            else:
                raise ValueError(invalid_route)
        if next_original is not None or next_added is not None:
            raise ValueError(invalid_route)

        stops = route if car.active_stop is None else (car.active_stop,) + route
        load = len(car.onboard_ids)
        weight = car.load_kg
        for stop in stops:
            load += len(stop.pickup_ids) - len(stop.dropoff_ids)
            if load > car.capacity:
                raise ValueError(f"allocation exceeds capacity of elevator {car.id!r}")
            if motion is not None:
                assert weight is not None
                weight = self._weight_after_stop(weight, stop)
                if not motion.can_carry(weight):
                    raise ValueError(f"allocation exceeds weight capacity of elevator {car.id!r}")
        return car

    def _weight_after_stop(self, load: Decimal, stop: Stop) -> Decimal:
        return (
            load - sum(self._weights[id_] for id_ in stop.dropoff_ids)
            + sum(self._weights[id_] for id_ in stop.pickup_ids)
        )

    def _start_ready_cars(self) -> bool:
        passenger_state_changed = False
        for car in self._fleet.values():
            if (
                car.active_stop is not None
                or car.available_at_ms
                or not car.pending_stops
            ):
                continue
            stop, *remaining = car.pending_stops
            car.pending_stops = tuple(remaining)
            motion = self._motion[car.id]
            delay = (
                motion.service_delay_ms(car.last_floor, stop.floor) if motion is not None
                else abs(stop.floor - car.last_floor) * self._scenario.timing.travel_ms_per_floor
            )
            if delay == 0:
                self._serve(car, stop)
                if stop.pickup_ids or stop.dropoff_ids:
                    passenger_state_changed = True
            else:
                arrival = self._now_ms + delay
                car.active_stop = stop
                car.arrival_at_ms = arrival
                car.departed_at_ms = self._now_ms
                car.available_at_ms = arrival + self._dwell_ms(car, stop)
                self._schedule(arrival, _Event.ARRIVAL, car.id)
        return passenger_state_changed

    def _dwell_ms(self, car: Elevator, stop: Stop) -> Milliseconds:
        motion = self._motion[car.id]
        if motion is None:
            return self._scenario.timing.door_dwell_ms
        return motion.dwell_ms(stop.dropoff_ids + stop.pickup_ids, self._scenario.seed)

    def _serve(self, car: Elevator, stop: Stop) -> None:
        motion = self._motion[car.id]
        car.last_floor = stop.floor
        car.active_stop = None
        car.arrival_at_ms = None
        car.departed_at_ms = None
        for id_ in stop.dropoff_ids:
            car.onboard_ids.remove(id_)
            self._passengers[id_] = replace(
                self._passengers[id_], arrived_at_ms=self._now_ms
            )
            del self._active[id_]
            self._completed += 1
        if car.load_kg is not None:
            car.load_kg -= sum(self._measured_weights[id_] for id_ in stop.dropoff_ids)
        pickup_ids = list(stop.pickup_ids)
        if len(pickup_ids) > 1:
            Random(f"{self._scenario.seed}:{car.id}:{self._now_ms}").shuffle(pickup_ids)
        boarded = []
        failed = []
        for id_ in pickup_ids:
            next_weight = None
            if motion is not None:
                assert car.load_kg is not None
                next_weight = car.load_kg + self._measured_weights[id_]
            if len(car.onboard_ids) >= car.capacity or (
                motion is not None and next_weight is not None and not motion.can_carry(next_weight)
            ):
                failed.append(id_)
                continue
            car.load_kg = next_weight
            car.onboard_ids.add(id_)
            boarded.append(id_)
            self._weights[id_] = self._measured_weights[id_]
            self._active[id_] = replace(self._active[id_], weight_kg=self._weights[id_])
            self._passengers[id_] = replace(
                self._passengers[id_], picked_up_at_ms=self._now_ms
            )
        if failed:
            self._retry_failed_pickups(car, failed)
        dwell = self._dwell_ms(car, Stop(stop.floor, stop.dropoff_ids, tuple(boarded)))
        car.available_at_ms = self._now_ms + dwell if dwell else 0
        if dwell:
            self._schedule(car.available_at_ms, _Event.DWELL_END, car.id)

    def _retry_failed_pickups(self, car: Elevator, failed: list[str]) -> None:
        failed_ids = set(failed)
        remaining = []
        for stop in car.pending_stops:
            dropoffs = tuple(id_ for id_ in stop.dropoff_ids if id_ not in failed_ids)
            pickups = tuple(id_ for id_ in stop.pickup_ids if id_ not in failed_ids)
            if dropoffs or pickups or not (stop.dropoff_ids or stop.pickup_ids):
                remaining.append(Stop(stop.floor, dropoffs, pickups))
        car.pending_stops = tuple(remaining)
        for id_ in failed:
            self._passengers[id_] = replace(self._passengers[id_], pickup_failed=True)
            old_request = self._active.pop(id_)
            self._failed += 1
            retry_id = f"retry-{next(self._retry_ids)}"
            while retry_id in self._requests:
                retry_id = f"retry-{next(self._retry_ids)}"
            weight = self._measured_weights[id_]
            retry = replace(old_request, id=retry_id, requested_at_ms=self._now_ms, weight_kg=weight)
            self._requests[retry_id] = retry
            self._weights[retry_id] = weight
            self._measured_weights[retry_id] = weight
            self._schedule(self._now_ms, _Event.SUBMISSION, retry_id)

    def run(self) -> SimulationResult:
        snapshot = self.snapshot()
        while not snapshot.finished:
            snapshot = self.step()

        total_journey = total_wait = max_journey = 0
        for passenger in snapshot.passengers:
            if passenger.pickup_failed:
                continue
            requested = passenger.request.requested_at_ms
            assert passenger.arrived_at_ms is not None
            assert passenger.picked_up_at_ms is not None
            journey = passenger.arrived_at_ms - requested
            total_journey += journey
            total_wait += passenger.picked_up_at_ms - requested
            max_journey = max(max_journey, journey)
        count = self._completed
        return SimulationResult(
            snapshot,
            count,
            total_journey,
            float(total_journey / count) if count else 0.0,
            float(total_wait / count) if count else 0.0,
            max_journey,
        )
