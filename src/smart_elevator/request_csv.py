from __future__ import annotations

import csv
import re
from collections.abc import Iterable, Iterator
from decimal import Decimal, InvalidOperation
from pathlib import Path

from .contracts import SimulationSnapshot
from .lecturer import Request, SimulationConfig, validate_request

REQUEST_HEADER = ("request_id", "time_s", "src", "dst")
OUTPUT_HEADER = (*REQUEST_HEADER, "elevator_id", "event", "floor")
DECIMAL_NUMBER = re.compile(r"[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?")
INTEGER = re.compile(r"[+-]?[0-9]+")


def _validate_rows(
    config: SimulationConfig, requests: Iterable[Request]
) -> Iterator[Request]:
    seen = set()
    for row, request in enumerate(requests, 2):
        try:
            validate_request(config, request)
            if request.request_id in seen:
                raise ValueError(f"duplicate request_id {request.request_id!r}")
        except ValueError as exc:
            raise ValueError(f"requests.csv row {row}: {exc}") from exc
        seen.add(request.request_id)
        yield request


def _parse_rows(reader: Iterator[list[str]]) -> Iterator[Request]:
    previous = None
    for number, row in enumerate(reader, 2):
        try:
            id_, time, src, dst = row
            if not DECIMAL_NUMBER.fullmatch(time):
                raise ValueError("invalid time_s")
            if not INTEGER.fullmatch(src) or not INTEGER.fullmatch(dst):
                raise ValueError("src and dst must be decimal integers")
            request = Request(id_, Decimal(time), int(src), int(dst))
            key = (request.time_s, request.request_id)
            if previous is not None and key < previous:
                raise ValueError("rows must be ordered by time_s and request_id")
        except (ValueError, InvalidOperation) as exc:
            raise ValueError(f"requests.csv row {number}: {exc}") from exc
        previous = key
        yield request


def read_requests(path: Path, config: SimulationConfig) -> tuple[Request, ...]:
    try:
        with path.open(encoding="utf-8", newline="") as stream:
            if stream.readline().rstrip("\r\n") != ",".join(REQUEST_HEADER):
                raise ValueError(f"expected CSV header {','.join(REQUEST_HEADER)}")
            return tuple(_validate_rows(config, _parse_rows(csv.reader(stream, strict=True))))
    except (UnicodeError, csv.Error) as exc:
        raise ValueError(f"{path}: {exc}") from exc


def write_requests(path: Path, config: SimulationConfig, requests: Iterable[Request]) -> None:
    ordered = sorted(
        _validate_rows(config, requests),
        key=lambda request: (Decimal(str(request.time_s)), request.request_id),
    )
    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\r\n")
        writer.writerow(REQUEST_HEADER)
        writer.writerows(
            (r.request_id, format(Decimal(str(r.time_s)), "f"), r.src, r.dst) for r in ordered
        )


def write_output(path: Path, snapshot: SimulationSnapshot) -> None:
    if not snapshot.finished:
        raise ValueError("output.csv requires a finished simulation")
    events = []
    for passenger in snapshot.passengers:
        request = Request.from_passenger(passenger.request)
        assert passenger.elevator_id is not None
        if passenger.pickup_failed:
            events.append((request.time_s, 0, request.request_id, request.src, request.dst,
                           passenger.elevator_id, "ASSIGN", request.src))
            continue
        assert passenger.picked_up_at_ms is not None and passenger.arrived_at_ms is not None
        for order, (time, event, floor) in enumerate((
            (request.time_s, "ASSIGN", request.src),
            (Decimal(passenger.picked_up_at_ms) / 1000, "PICKUP", request.src),
            (Decimal(passenger.arrived_at_ms) / 1000, "DROPOFF", request.dst),
        )):
            events.append((time, order, request.request_id, request.src, request.dst,
                           passenger.elevator_id, event, floor))

    with path.open("w", encoding="utf-8", newline="") as stream:
        writer = csv.writer(stream, lineterminator="\r\n")
        writer.writerow(OUTPUT_HEADER)
        for time, _, id_, src, dst, car, event, floor in sorted(events):
            seconds = format(time, "f")
            if "." in seconds:
                seconds = seconds.rstrip("0").rstrip(".")
            writer.writerow((id_, seconds, src, dst, car, event, floor))
