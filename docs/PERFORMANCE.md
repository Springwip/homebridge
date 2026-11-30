# Performance and large installations

How the bridge behaves with 50, 100, 150 and 200 lights, measured two ways:

* **`tests/test_scale.py`** (part of the test suite): Home Assistant's test harness, simulated
  time, reproducible to the command. `pytest tests/test_scale.py -s` prints the figures.
* **`tests/e2e/run_scale.sh`**: a real Home Assistant 2026.11.3 process with real `LightEntity`
  objects answering in 25–75 ms (10 of them in 3 s), Adaptive Brightness every 10 s, and every
  light put back to 20 % every 30 s so that each round needs one command per light. It reports
  CPU, memory, event loop lag and, per round, the lights served and the time until the last one.

A HomeKit bridge exposes at most 149 accessories, so 150 and 200 lights use two bridges
(100 + 50, 100 + 100). Both benchmarks use the shortest evaluation interval the options allow
(10 s), the hardest case for the scheduler.

## Results (1.0.0)

### Real Home Assistant (`run_scale.sh`, 100 s per run)

| Lights | Lights served per round | Last light served after | Repeated commands | Commands running at once per light | CPU (whole HA) | Event loop lag p99 | HA memory (RSS) |
|---|---|---|---|---|---|---|---|
| 50 | 50 / 50 | 7.2 s | 0 | 1 | 0.8 % | 2.2 ms | 298 MB |
| 100 | 100 / 100 | 7.5 s | 0 | 1 | 1.1 % | 2.2 ms | 305 MB |
| 150 | 150 / 150 | 7.4 s | 0 | 1 | 1.5 % | 2.2 ms | 316 MB |
| 200 | 200 / 200 | 7.7 s | 0 | 1 | 1.9 % | 2.6 ms | 322 MB |

"Last light served after" is measured from the moment the lights were reset; the first round of
each run also waits for the next 10 s cycle (up to 16 s in total). Home Assistant starts the
bridges in about 4 s in every case. The cycle target (every light
served in under 10 s) is met with a margin: commands go out in batches every 0.25 s and the
whole queue is served within 8 s.

The largest event loop pauses seen (up to about 300 ms, once in a while) are Python's full
garbage collections of the Home Assistant process: the benchmark times them, and the same pauses
occur during Home Assistant's own start-up, with or without this integration's activity.

### Test harness (`test_scale.py`, three 10 s cycles)

| Lights | Commands | Lights served | Entity state writes | CPU | Timers pending (peak) | Cycle with nothing to do: writes / CPU | Simultaneous change of every light: writes / CPU |
|---|---|---|---|---|---|---|---|
| 50 | 50 | 50 | 566 | 105 ms | 3 | 303 / 46 ms | 207 / 35 ms |
| 100 | 100 | 100 | 1 066 | 169 ms | 3 | 603 / 71 ms | 407 / 99 ms |
| 150 | 150 | 150 | 1 632 | 230 ms | 6 | 906 / 84 ms | 614 / 106 ms |
| 200 | 200 | 200 | 2 132 | 283 ms | 6 | 1 206 / 122 ms | 814 / 105 ms |

Every size also checks that profiles are resolved once (cached between cycles), that memory does
not grow over twenty more cycles, that no timer is left after the bridges are unloaded, and that
a light whose commands hang never has more than one running.

## Before and after the final audit

The same benchmarks on the code before the audit:

| | Before | After |
|---|---|---|
| Lights served per round, real HA (50 / 100 / 150 / 200 lights) | 40 / 40 / 80 / 80 | 50 / 100 / 150 / 200 |
| Lights served, test harness | 41 / 41 / 81 / 82 | 50 / 100 / 150 / 200 |
| Timers pending at once (200 lights) | 202 | 6 |
| Entity writes, cycle with nothing to do (200 lights) | 2 442 | 1 206 |
| CPU, cycle with nothing to do (200 lights) | 1 886 ms | 122 ms |
| Entity writes, every light changing at once (200 lights) | 4 014 | 814 |
| Commands running at once on a slow light | up to 8 | 1 |

Before, each cycle cancelled the commands the previous one had not sent yet (one every 0.25 s),
so with a 10 s interval only the first 40 lights of each bridge were ever adjusted. Now the
lights away from their target are queued once and served in order; a new cycle never cancels
the queue.

## How the work is bounded

* **One timer per bridge** for Adaptive Brightness, plus one serving the queue; a light needing
  nothing gets no timer and no command.
* **Batches**: one command every 0.25 s for a few lights; for many, batches every 0.25 s sized
  to serve the whole queue within 8 s, at most 5 per batch (20 commands a second per bridge).
* **One automatic command at a time per light**; the next one is recomputed when it completes.
* **Caches**: profiles and rooms (invalidated on option and registry changes), hardware
  identification, sun conditions (30 s).
* **Entity refreshes**: a cycle refreshes only the entities whose value depends on the time
  (targets, sun, synchronisation); a light's entities are refreshed once per change; global and
  room entities once a second at most.
* **Start-up**: restored lights are started progressively (groups every 0.5 s, 15 s at most).
* **Light sensors**: one state read per target; the lights using each indoor sensor are cached
  with the profiles. With 200 lights and one indoor sensor per bridge (100 lights each, the worst
  case), a cycle with nothing to do takes 132 ms instead of 122 ms in the test harness.

## Reproducing

```bash
pytest tests/test_scale.py -s
tests/e2e/run_scale.sh <python with homeassistant> [integration dir] [seconds] [lights]
```
