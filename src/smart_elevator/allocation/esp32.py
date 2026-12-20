"""Send the current dispatch snapshot to a MicroPython board over Wi-Fi."""

from __future__ import annotations

import json
import socket
from collections.abc import Sequence

from ..contracts import AllocationContext, AllocationDecision, Stop
from ..domain import PassengerRequest
from ..lecturer import Request, Response, SimulationConfig, validate_response
from ._projection import project_route


class ESP32Allocator:
    """Let the board choose among elevators whose appended trip is feasible."""

    def __init__(self, config: SimulationConfig, host: str) -> None:
        self.config = config
        self.host = host

    def allocate(
        self, request: PassengerRequest, context: AllocationContext
    ) -> AllocationDecision | None:
        routes: dict[str, tuple[Stop, ...]] = {}
        cars = []
        for car in context.elevators:
            motion = context.motion_for(car.id)
            if motion is None or not {request.origin, request.destination} <= motion.floors:
                continue
            route = (
                *car.pending_stops,
                Stop(request.origin, (), (request.id,)),
                Stop(request.destination, (request.id,), ()),
            )
            if project_route(car, context, route) is None:
                continue
            routes[car.id] = route
            queue: Sequence[Stop] = car.pending_stops
            if car.active_stop is not None:
                queue = (car.active_stop, *queue)
            cars.append({
                "id": car.id,
                "floor": car.last_floor,
                "queue": [stop.floor for stop in queue],
                "floors": sorted(motion.floors),
                "speed": motion.max_speed_floors_per_s,
                "acceleration": motion.acceleration_floors_per_s2,
                "door_open_s": motion.door_open_s,
                "stop_seconds": motion.door_open_s + motion.door_close_s + motion.boarding_time_s.mean,
                "max_weight_kg": motion.max_weight_kg,
            })
        if not cars:
            return None

        message = Request.from_passenger(request)
        payload = json.dumps({
            "request": {"request_id": message.request_id, "time_s": float(message.time_s),
                        "src": message.src, "dst": message.dst, "weight_kg": float(request.weight_kg)},
            "cars": cars,
        }).encode() + b"\n"
        try:
            with socket.create_connection((self.host, 8765), timeout=5) as connection:
                connection.sendall(payload)
                with connection.makefile("rb") as stream:
                    reply = json.loads(stream.readline(4096))
        except (OSError, ValueError) as error:
            raise ValueError(f"ESP32 at {self.host}: {error}") from error
        if not isinstance(reply, dict):
            raise ValueError("ESP32 returned an invalid dispatch response")
        if "error" in reply:
            raise ValueError(f"ESP32: {reply['error']}")
        if not isinstance(reply.get("request_id"), str) or not isinstance(reply.get("elevator_id"), str):
            raise ValueError("ESP32 returned an invalid request or elevator ID")
        response = Response(reply["request_id"], reply["elevator_id"])
        validate_response(self.config, message, response)
        if response.elevator_id not in routes:
            raise ValueError("ESP32 selected an elevator without a feasible route")
        return AllocationDecision(response.elevator_id, routes[response.elevator_id])
