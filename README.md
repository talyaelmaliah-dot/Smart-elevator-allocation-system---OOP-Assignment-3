# Smart Elevator System

A discrete-event simulator for OOP Assignment 3. It compares two elevator
allocation policies using passenger journey time, measured from request
submission until the doors open at the destination. It supports the lecturer’s
shared JSON and CSV contract and the earlier v1 scenarios.

## Setup

Use Python 3.11 or newer. The desktop interface requires Tkinter. From the
repository root, create a virtual environment and install the package and test
dependencies. These activation commands are for macOS and Linux.

```sh
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

## GUI demo with two elevators and 12 passengers

```sh
python -m smart_elevator examples/multi-elevator.config.json examples/multi-elevator.requests.csv --gui
```

Select **Play** to run the scenario or **Step** to advance one event timestamp
at a time. **Pause** stops playback and **Reset** replays the same requests and
seed. To load another workload, select **Load config + CSV** and choose its
JSON and CSV files in order.

The demo includes simultaneous and later requests, plus an express elevator
that skips some floors. With the default insertion policy, **Load (kg)** reaches
150/150 on E1 and 225/225 on E2. Each car makes room by dropping off passengers
before its next pickup. At the end, **Completed** shows 12 and both cars are
empty. The GUI shows times in milliseconds.

## Run the lecturer’s example in batch mode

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

For an earlier v1 scenario, pass its JSON path alone for the GUI or add `--headless` for JSON metrics.

## Generate a workload

```sh
python -m smart_elevator generate examples/lecturer.config.json \
  --profile morning_rush --count 20 --duration-ms 60000 --output requests.csv
python -m smart_elevator examples/lecturer.config.json requests.csv --allocator insertion
```

Available profiles are `random`, `morning_rush`, `evening_rush`, and `mixed`. The generator orders requests by timestamp and then ID, and every generated trip can be served by a single elevator. If no lobby is specified, it uses floor 0 when present or the lowest building floor. When the lobby has no serviceable trip, rush draws use the legal random pairs. Passing the same config and parameters reproduces the workload.

## Allocation comparison

The baseline picks the car with the earliest projected pickup when appending
the trip. Insertion considers placing the new pickup and drop-off among
planned stops and scores the effect on total passenger journey time. Both
policies check person count and projected weight at each stop.

The benchmark uses `examples/lecturer.config.json` (seed 42), with 20 requests
generated over a 60-second window per profile. Each row runs both policies on
the same generated CSV. Values are sums of `DROPOFF - ASSIGN` across all 20
passengers, in seconds. Insertion had the lower total in these four runs.

| Traffic profile | Baseline (s) | Insertion (s) |
| --- | ---: | ---: |
| Random | 3,883.07 | 2,675.82 |
| Morning rush | 3,381.72 | 1,729.29 |
| Evening rush | 3,117.68 | 1,894.97 |
| Mixed | 3,535.77 | 2,085.78 |

To reproduce a row, generate its workload using the command above with the
corresponding `--profile`, then run both policies on that file.

```sh
python -m smart_elevator examples/lecturer.config.json requests.csv --allocator baseline --output baseline.csv
python -m smart_elevator examples/lecturer.config.json requests.csv --allocator insertion --output insertion.csv
```

## Tests

```sh
python -m pytest
```

The suite covers traffic generation, input validation, event timing, both
allocation policies, weight limits, CSV replay, and the GUI controller.

## Use a shared-contract policy

The [lecturer’s JSON Schema](src/smart_elevator/elevator-contract.schema.json) defines `SimulationConfig`, `Request`, `Response`, and `ElevatorState`. In Python, load the config with `smart_elevator.lecturer.load_config`. An external policy implements `assign(request: Request, states: tuple[ElevatorState, ...]) -> Response` and is passed to the simulator through `smart_elevator.allocation.external.ExternalAllocator(config, policy)`. The caller can initialize its policy with the same config before the run. States include the last integer floor passed, the ordered stop floors, the person count, and simulated load when available. Returning an elevator ID commits the request to that elevator. The adapter appends its pickup and drop-off, while the built-in insertion policy chooses positions within the car’s internal route.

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

## Open questions for the lecturer

- **Passenger weight.** Where should a passenger’s weight come from when neither `Request` nor `requests.csv` includes it? The simulator uses the documented 75 kg assumption and reports simulated `load_kg`.
- **Failed pickup.** The simulator resubmits a capacity-rejected pickup as a new request. The failed attempt keeps its original `ASSIGN` row in the CSV and contributes no journey metrics. Confirm this CSV convention with the lecturer.
- **Random sequence.** Is byte-for-byte agreement between teams required, and which RNG, sampling order, and rounding should teams use? The current implementation uses Python’s seeded generator for demand and a seeded Gaussian draw per request ID with the assigned car’s distribution. It clamps the sample to the configured minimum and reuses it for exit. This defines repeatability within this implementation. Cross-team compatibility and the passenger-weight assumption are pending lecturer confirmation.

## Architecture

[Original v1 architecture](docs/architecture.md)

## Run dispatch on an ESP32-C6

Connect the ESP32 and computer to the same local Wi-Fi network. In Thonny,
save [esp32_dispatch.py](firmware/esp32_dispatch.py) to the MicroPython device
as `esp32_dispatch.py`. With Wi-Fi already connected on the device, start the
server in the Thonny Shell:

```python
import esp32_dispatch
esp32_dispatch.serve()
```

Leave the Shell running. From the project directory on the computer, use
the board's current IP address:

```sh
python -m smart_elevator examples/lecturer.config.json examples/lecturer.requests.csv --esp32-host 192.168.68.123
```

The board should print an assignment of R1 to E1, and the computer should
write the resulting events to `output.csv`. Add `--gui` to watch the same
scenario. Stop the board server with Ctrl+C in Thonny.

The computer checks which cars can append the trip without exceeding
capacity. The board estimates pickup time for those candidates from their
queued stops and chooses the earliest, breaking ties by elevator ID. This
is an append policy with estimated pickup times. The desktop insertion
policy remains available for the benchmarks above.

### Hardware validation

The simulator was run on a Mac with dispatch handled over Wi-Fi by a physical
Waveshare ESP32-C6-Zero running MicroPython. In the lecturer example, the board
selected E1 for request R1 from floor −2 to floor 12. The simulator recorded
assignment, pickup, and drop-off in the output CSV. In the two-elevator GUI
demo, the board assigned requests to both E1 and E2, and the simulator reported
12 completed trips.
