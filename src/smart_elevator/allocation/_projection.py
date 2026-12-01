from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from ..contracts import AllocationContext, ElevatorSnapshot, Stop
from ..motion import Milliseconds


@dataclass
class RouteProjection:
    pickup_times: dict[str, Milliseconds]
    arrival_times: dict[str, Milliseconds]


def project_route(
    elevator: ElevatorSnapshot,
    context: AllocationContext,
    pending_stops: tuple[Stop, ...],
) -> RouteProjection | None:
    """Project service times without changing the elevator snapshot."""
    onboard = set(elevator.onboard_ids)
    pickups: dict[str, Milliseconds] = {}
    arrivals: dict[str, Milliseconds] = {}

    motion = context.motion_for(elevator.id)
    weights = {
        request.id: Decimal(str(request.weight_kg)) for request in context.active_requests
    } if motion is not None else {}

    def serve(stop: Stop, service_ms: Milliseconds) -> bool:
        for passenger_id in stop.dropoff_ids:
            if passenger_id not in onboard:
                return False
            onboard.remove(passenger_id)
            arrivals[passenger_id] = service_ms

        for passenger_id in stop.pickup_ids:
            if passenger_id in onboard or passenger_id in arrivals:
                return False
            onboard.add(passenger_id)
            pickups[passenger_id] = service_ms

        return len(onboard) <= elevator.capacity and (
            motion is None or motion.can_carry(sum((weights[id_] for id_ in onboard), Decimal(0)))
        )

    floor = elevator.last_floor
    ready_ms = max(context.now_ms, elevator.available_at_ms)
    if elevator.active_stop is not None:
        assert elevator.arrival_at_ms is not None
        if not serve(elevator.active_stop, elevator.arrival_at_ms):
            return None
        floor = elevator.active_stop.floor
        ready_ms = elevator.available_at_ms

    for stop in pending_stops:
        if motion is None:
            delay = abs(stop.floor - floor) * context.timing.travel_ms_per_floor
            dwell = context.timing.door_dwell_ms
        else:
            if stop.floor not in motion.floors:
                return None
            delay = motion.service_delay_ms(floor, stop.floor)
            dwell = motion.dwell_ms(stop.dropoff_ids + stop.pickup_ids, seed=None)
        service_ms = ready_ms + delay
        if not serve(stop, service_ms):
            return None
        floor = stop.floor
        ready_ms = service_ms + dwell

    return RouteProjection(pickups, arrivals)
