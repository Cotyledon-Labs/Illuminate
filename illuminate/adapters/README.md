# Server adapters

An adapter connects Illuminate to one kind of LLM server. It reads the server at its configured address and says which readings it can serve. The dashboard shows only the readings that its adapter serves.

## How Illuminate finds adapters

Each module or package in this folder defines one or more subclasses of `Adapter` (see [adapter.py](../adapter.py)). `adapter.available()` scans the folder and builds the list from the `type` of each class. Two classes with the same `type` are an error. `adapter.create(type, cfg)` returns the adapter for one configured server.

There is no list to edit. A new server type needs one new file here.

## What an adapter does

An adapter sets `type` to a short name and implements three methods:

- `probe()` connects to the server once and returns the set of capabilities that it serves. It raises `OSError` when the server is unreachable and `ValueError` when another kind of server answers.
- `poll()` reads the server once and returns a snapshot in the common shape. The shape is in the docstring of [adapter.py](../adapter.py). A snapshot never holds prompt or answer text.
- `start()` starts the collector threads. Only an adapter with `keeps_history = True` has it: it has its own collector and keeps its readings in `history.db`. Radiance is the only one. For every other adapter, `polling.start_collector` calls `poll()` and stores the readings in the tier tables of `<id>.db` (see [docs/internals.md](../../docs/internals.md#servers-other-than-radiance)).

To log the settings of a server on the host, an adapter can also set these:

- `match_process(args)`: true for the server's command line.
- `config_option` and `config_kind`: the option that names its configuration file, and `json` or `ini`.
- `env_prefixes` and `companions(path)`.

To take more from its `servers.json` entry, an adapter can override `check_options(options)` and `build(entry, cfg)`.

See [the guide](../../docs/guide.md#settings-log-by-server-type) for what each adapter sets, and [internals](../../docs/internals.md#settings-log-of-other-servers) for how it works.

`READS` maps each route to the field names that the adapter reads. `scripts/check_adapters_against_source.py` uses it to confirm that a server's source defines them.

`adapter.CAPABILITIES` holds the fixed capability names:

| Capability | Meaning |
|---|---|
| `models` | The models that the server lists, with state and context limit. |
| `requests` | Finished requests with token counts and speeds. |
| `live_slots` | Running and queued requests right now. |
| `samples` | A time series of engine counters (rates, queue, memory). |
| `kv` | KV cache use. |
| `experts` | Mixture-of-experts load. |
| `link` | Traffic between GPUs. |
| `cards` | GPU readings that the server itself reports. |
| `queue` | Running and waiting request counts. |
| `speculation` | Draft tokens offered and accepted. |
| `config_log` | The server's settings and configuration files, logged when they change. |

Host hardware (CPU power, GPU sensors, BMC) is not an adapter's job. One collector reads it for the whole host.

## New adapter

1. Create `<name>.py` in this folder, or a `<name>/` package with the class in `__init__.py`.
2. Subclass `Adapter`. Set `type`.
3. Implement `probe()` and `poll()`. Set `interval_s` if the server needs a poll interval other than 0.5 s. For values that rarely change, such as the version, call `self.slow(name, read)`. It asks the server at most every 5 seconds.
4. Add tests in `tests/`. Fake the server's replies. Do not call a real server.
5. Add a row to the table below.

## Adapters in this folder

| Type | File | Server | Reads | Status |
|---|---|---|---|---|
| `radiance` | [radiance/](radiance/__init__.py) | Radiance inference engine | `/history` and `/v1/models`. With `config_log`, the engine's process and configuration file on the host. | Runs the production collectors. `probe()` is tested with fake replies only. |
| `llamacpp` | [llamacpp.py](llamacpp.py) | llama.cpp `llama-server` | `/health`, `/props`, `/v1/models`, `/slots`, `/metrics` (needs `--metrics`) | `probe()` and `poll()`. Tested with fake replies. |
| `ollama` | [ollama.py](ollama.py) | Ollama | `/api/version`, `/api/tags`, `/api/ps` | `probe()` and `poll()`. Models only. |
| `strata` | [strata.py](strata.py) | Strata | `/health`, `/v1/telemetry`, `/metrics?requests=all`, `/v1/status` | `probe()` and `poll()`. Works with a telemetry-only key. |
| `basalt` | [basalt.py](basalt.py) | Basalt | `/health`, `/metrics`, `/slots`, `/v1/status`, Prometheus `/metrics` | `probe()` and `poll()`. Option `model` picks a model. |

`scripts/check_adapters_against_source.py` checks the routes and fields of every adapter against the source of its server. Nobody ran a server, so no adapter has read a real reply.

## Limits today

- The Radiance collectors are in [radiance/](radiance/__init__.py). Their readings stay in `history.db`.
- `probe()` runs in the background for every server, and `/api/servers` reports the result. The dashboard shows the tabs that the capabilities can fill.
- `servers.json` lists the servers (see [servers.py](../servers.py)). Each server other than Radiance keeps its readings in `<id>.db`.
