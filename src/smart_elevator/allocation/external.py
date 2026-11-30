from __future__ import annotations

from ..contracts import AllocationContext, AllocationDecision, Stop
from ..domain import PassengerRequest
from ..lecturer import (
    DispatchPolicy,
    ElevatorState,
    Request,
    SimulationConfig,
    validate_response,
)


class ExternalAllocator:
    """Adapt a shared-contract policy to the simulator's private route interface."""

    def __init__(self, config: SimulationConfig, policy: DispatchPolicy) -> None:
        self._config = config
        self._policy = policy

    def allocate(
        self, request: PassengerRequest, context: AllocationContext
    ) -> AllocationDecision:
        message = Request.from_passenger(request)
        states = tuple(
            ElevatorState.from_snapshot(car, context.now_ms, context.motion_for(car.id))
            for car in context.elevators
        )
        response = self._policy.assign(message, states)
        validate_response(self._config, message, response)
        selected = next(car for car in context.elevators if car.id == response.elevator_id)
        # Appending a complete trip preserves the selected car's existing commitments.
        return AllocationDecision(selected.id, (
            *selected.pending_stops,
            Stop(request.origin, (), (request.id,)),
            Stop(request.destination, (request.id,), ()),
        ))
