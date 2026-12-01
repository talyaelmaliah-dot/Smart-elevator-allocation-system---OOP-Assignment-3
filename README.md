# Smart Elevator System

The simulator minimizes passenger journey time from request submission to arrival. It supports the lecturer’s shared JSON and CSV contract and the earlier v1 scenarios. Use Python 3.11 or newer. The desktop interface also requires Tkinter.

```sh
python -m pip install -e '.[dev]'
python -m pytest
```

## Run the lecturer’s example

[The full example configuration](examples/lecturer.config.json) describes Ariel Tower. E1 serves floors −2 to 20, and E2 serves only the floors listed in its configuration. The [request file](examples/lecturer.requests.csv) contains one trip from −2 to 12.

```csv
request_id,time_s,src,dst
R1,0,-2,12
```

```sh
python -m smart_elevator examples/lecturer.config.json examples/lecturer.requests.csv
cat output.csv
```

```csv
request_id,time_s,src,dst,elevator_id,event,floor
R1,0,-2,12,E1,ASSIGN,-2
R1,7.163977795,-2,12,E1,PICKUP,-2
R1,32.564507766,-2,12,E1,DROPOFF,12
```

With both input paths, the command writes `output.csv` by default. Use `--output PATH` to choose the destination and `--allocator baseline` to use the baseline policy. The default is `insertion`. `--headless` also selects batch mode explicitly.

```sh
python -m smart_elevator examples/lecturer.config.json examples/lecturer.requests.csv --gui
```

Use **Load config + CSV** in the GUI to switch inputs. **Reset** replays the same workload and simulator seed. For an earlier v1 scenario, pass its JSON path alone for the GUI or add `--headless` for JSON metrics.

## Generate a workload

```sh
python -m smart_elevator generate examples/lecturer.config.json \
  --profile morning_rush --count 20 --duration-ms 60000 --output requests.csv
python -m smart_elevator examples/lecturer.config.json requests.csv --allocator insertion
```

Available profiles are `random`, `morning_rush`, `evening_rush`, and `mixed`. The generator orders requests by timestamp and then ID, and every generated trip can be served by a single elevator. If no lobby is specified, it uses floor 0 when present or the lowest building floor. When the lobby has no serviceable trip, rush draws use the legal random pairs. Passing the same config and parameters reproduces the workload.

## Use a shared-contract policy

The [lecturer’s JSON Schema](src/smart_elevator/elevator-contract.schema.json) defines `SimulationConfig`, `Request`, `Response`, and `ElevatorState`. In Python, load the config with `smart_elevator.lecturer.load_config`. An external policy implements `assign(request: Request, states: tuple[ElevatorState, ...]) -> Response` and is passed to the simulator through `smart_elevator.allocation.external.ExternalAllocator(config, policy)`. The caller can initialize its policy with the same config before the run. States include the last integer floor passed, the ordered stop floors, and the person count. Returning an elevator ID commits the request to that elevator. The adapter appends its pickup and drop-off, while the built-in insertion policy chooses positions within the car’s internal route.

`ASSIGN` uses the request timestamp. `PICKUP` and `DROPOFF` use the time when the doors are fully open. Wait is pickup minus assignment, ride is drop-off minus pickup, and journey is drop-off minus assignment. Travel and door times are modeled per elevator. Physical durations are normally rounded to nanosecond precision, and fractional request timestamps are carried through in decimal milliseconds.

## Weight limit demo

Passengers loaded from the lecturer CSV have a simulated weight of 75 kg.
Python callers can set `PassengerRequest.weight_kg` for individual passengers.
Both policies check person count and predicted load at each stop. When a car
is full, an additional pickup must follow a drop-off that leaves enough room.

```bash
python -m smart_elevator examples/weight-limit.config.json examples/weight-limit.requests.csv --gui
```

Use **Step** and watch **Load (kg)**. Four passengers request a trip from floor
0 to floor 3. Although E1 has room for four people by count, its 75 kg limit
lets it carry one simulated passenger per trip. The load returns to 0 at each
drop-off before E1 heads back to the next pickup.

## Two-elevator traffic demo

```bash
python -m smart_elevator examples/multi-elevator.config.json examples/multi-elevator.requests.csv --gui
```

This scenario has 12 passengers, simultaneous requests, later arrivals, and
an express elevator that skips some floors. With the default insertion policy,
watch **Load (kg)** reach 150/150 for E1 and 225/225 for E2 while other requests
wait. A completed run shows 12 arrivals.

## Open questions for the lecturer

- **Passenger weight.** Where should a passenger’s weight come from when neither `Request` nor `requests.csv` includes it? The simulator uses the documented 75 kg assumption and reports simulated `load_kg`.
- **Failed pickup.** Should a failed pickup be represented in `output.csv`, and if so, how? Both built-in policies plan within person and weight capacity. The simulator currently rejects a capacity violation as an error. The CSV uses the three defined event names and requires a completed run.
- **Random sequence.** Is byte-for-byte agreement between teams required, and which RNG, sampling order, and rounding should teams use? The current implementation uses Python’s seeded generator for demand and a seeded Gaussian draw per request ID with the assigned car’s distribution. It clamps the sample to the configured minimum and reuses it for exit. This defines repeatability within this implementation. Cross-team compatibility, passenger weight, and failed-pickup behavior are pending lecturer confirmation.

[Original v1 architecture](docs/architecture.md)
