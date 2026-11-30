from collections.abc import Callable
from random import Random

from .contracts import GeneratedTraffic, TrafficProfile
from .domain import Building, PassengerRequest
from .lecturer import Request, SimulationConfig


class RequestGenerator:
    def generate(
        self, building: Building, spec: GeneratedTraffic
    ) -> tuple[PassengerRequest, ...]:
        profile = TrafficProfile(spec.profile)
        for field, minimum in (
            ("seed", 0), ("request_count", 0), ("duration_ms", 1)
        ):
            value = getattr(spec, field)
            if type(value) is not int or value < minimum:
                raise ValueError(f"{field} must be an integer >= {minimum}")

        floor_count = len(building.floors)
        if floor_count < 2:
            raise ValueError("generation requires at least two floors")

        lobby = building.lobby_floor

        def endpoints(rng: Random, direction: TrafficProfile) -> tuple[int, int]:
            if direction is TrafficProfile.RANDOM:
                origin = rng.randrange(floor_count)
                destination = rng.randrange(floor_count - 1)
                destination += destination >= origin
            else:
                other = rng.randrange(floor_count - 1)
                other += other >= lobby
                if direction is TrafficProfile.MORNING_RUSH:
                    origin, destination = lobby, other
                else:
                    origin, destination = other, lobby

            return origin, destination

        return self._generate(profile, spec.seed, spec.request_count, spec.duration_ms, endpoints)

    def generate_contract(
        self, config: SimulationConfig, profile: TrafficProfile,
        request_count: int, duration_ms: int,
    ) -> tuple[Request, ...]:
        profile = TrafficProfile(profile)
        if type(request_count) is not int or request_count < 0:
            raise ValueError("request_count must be an integer >= 0")
        if type(duration_ms) is not int or duration_ms < 1:
            raise ValueError("duration_ms must be an integer >= 1")
        if request_count == 0:
            return ()

        pairs = sorted({
            (src, dst)
            for car in config.elevators
            if car.motion is not None
            for src in car.motion.floors
            for dst in car.motion.floors
            if src != dst
        })
        if not pairs:
            raise ValueError("generation requires an elevator serving at least two floors")
        lobby = config.lobby_floor
        morning = [(src, dst) for src, dst in pairs if src == lobby]
        evening = [(src, dst) for src, dst in pairs if dst == lobby]
        # A disconnected lobby cannot generate lobby trips. Use legal random trips.
        candidates = {
            TrafficProfile.RANDOM: pairs,
            TrafficProfile.MORNING_RUSH: morning or pairs,
            TrafficProfile.EVENING_RUSH: evening or pairs,
        }

        def endpoints(rng: Random, direction: TrafficProfile) -> tuple[int, int]:
            return rng.choice(candidates[direction])

        return tuple(
            Request.from_passenger(request)
            for request in self._generate(
                profile, config.seed, request_count, duration_ms, endpoints
            )
        )

    @staticmethod
    def _generate(
        profile: TrafficProfile, seed: int, request_count: int, duration_ms: int,
        endpoints: Callable[[Random, TrafficProfile], tuple[int, int]],
    ) -> tuple[PassengerRequest, ...]:
        rng = Random(seed)
        profiles = (
            TrafficProfile.RANDOM,
            TrafficProfile.MORNING_RUSH,
            TrafficProfile.EVENING_RUSH,
        )
        requests = []
        for number in range(1, request_count + 1):
            timestamp = rng.randrange(duration_ms)
            direction = rng.choice(profiles) if profile is TrafficProfile.MIXED else profile
            origin, destination = endpoints(rng, direction)
            requests.append(PassengerRequest(f"R{number}", timestamp, origin, destination))

        return tuple(sorted(requests, key=lambda request: (request.requested_at_ms, request.id)))
