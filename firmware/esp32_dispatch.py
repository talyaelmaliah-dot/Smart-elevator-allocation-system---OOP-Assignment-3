"""MicroPython dispatch server. Run after connecting the board to Wi-Fi."""

import json
import math
import socket


def travel_seconds(start, end, car):
    distance = abs(end - start)
    speed = car["speed"]
    acceleration = car["acceleration"]
    if distance <= speed * speed / acceleration:
        return 2 * math.sqrt(distance / acceleration)
    return distance / speed + speed / acceleration


def assign(message):
    request = message["request"]
    best = None
    for car in message["cars"]:
        if request["src"] not in car["floors"] or request["dst"] not in car["floors"]:
            continue
        if request["weight_kg"] > car["max_weight_kg"]:
            continue
        floor = car["floor"]
        elapsed = 0
        for stop in car["queue"]:
            elapsed += travel_seconds(floor, stop, car) + car["stop_seconds"]
            floor = stop
        elapsed += travel_seconds(floor, request["src"], car)
        candidate = (elapsed + car["door_open_s"], car["id"])
        if best is None or candidate < best:
            best = candidate
    if best is None:
        raise ValueError("no eligible elevator")
    return {"request_id": request["request_id"], "elevator_id": best[1]}


def serve():
    server = socket.socket()
    server.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        server.bind(("0.0.0.0", 8765))
        server.listen(2)
        print("ESP32 dispatch listening on port 8765")
        while True:
            client, _ = server.accept()
            try:
                client.settimeout(3)
                payload = bytearray()
                while len(payload) <= 16384:
                    chunk = client.recv(512)
                    if not chunk:
                        raise ValueError("incomplete request")
                    payload.extend(chunk)
                    if b"\n" in chunk:
                        break
                if len(payload) > 16384:
                    raise ValueError("request too large")
                reply = assign(json.loads(bytes(payload).decode()))
                print(reply)
                client.sendall((json.dumps(reply) + "\n").encode())
            except (ValueError, KeyError, TypeError, OSError) as error:
                try:
                    client.sendall((json.dumps({"error": str(error)}) + "\n").encode())
                except OSError:
                    pass
            finally:
                client.close()
    finally:
        server.close()


if __name__ == "__main__":
    serve()
