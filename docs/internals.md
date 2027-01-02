# How Illuminate works inside

For contributors. Install and configuration are in the [guide](guide.md).

## Repository map

| Path | Contents |
|---|---|
| `illuminate/__main__.py` | Starts the collector threads and the HTTP server. |
| `illuminate/adapter.py`, `illuminate/adapters/` | The adapter interface and registry, and one module per server type (see its `README.md`). Adapters exist for Radiance, llama.cpp, Ollama, Strata and Basalt. |
| `illuminate/servers.py`, `illuminate/polling.py` | `servers.json` loading, and the poll loop that stores a server other than Radiance in its own database. |
| `illuminate/adapters/radiance/` | What is particular to Radiance: the `/history` collector (`collector.py`), the settings loop (`host_settings.py`) and the engine process and configuration reader (`host.py`). |
| `illuminate/settings_log.py` | Settings log and configuration file versions: storage, difference and the host readers that all servers use. |
| `illuminate/host/` | Host-side readers for any server process: command line (`process.py`), files through `/proc` and mounts (`files.py`), configuration file (`configs.py`), secret redaction (`redact.py`) and the YAML reader (`miniyaml.py`). |
| `illuminate/readings.py` | CPU power, the power estimate with its GPUs and components, and the BMC sensors, one column per value. `components` rows expire after 30 days. |
| `illuminate/power.py` | Hardware collector loop, the power model and the BMC loop. |
| `illuminate/meters/` | Power meters on the network: one class per kind, the HTTP client with its logins, the loop that asks the meter each second and the check of its energy counter (see its `README.md`). |
| `illuminate/hardware/` | Readers for GPUs, hwmon, RAPL, IPMI, component activity, and GPU and CPU power settings (`tuning.py`). |
| `illuminate/sensors.py` | The GPU sensor sampler: one reading per second of each amdgpu card (`hardware/gpusensors.py`). |
| `illuminate/tiers.py` | Engine sample storage at 1 s to 1 h resolution, hardware power per minute, 10 minutes and hour. |
| `illuminate/query/` | Reads for the dashboard and the data routes: request parameters (`params.py`), time and model selection (`scope.py`), samples, power, requests and comparison, one builder per tab (`tabs.py`) and the plain data routes (`raw.py`). |
| `illuminate/server.py`, `settings.py` | HTTP routes (with the LAN check) and settings validation. |
| `illuminate/config.py`, `state.py` | Environment settings, and the state that collectors share with the HTTP server (see "Servers other than Radiance"). |
| `illuminate/db.py` | Schema, connections and stored settings. Request ids and engine start keys are stored as numbers when they read as numbers; the API reports them as text. |
| `illuminate/gpu_history.py` | The one-time move of older GPU history from PCI addresses to GPU IDs. |
| `illuminate/mdns.py` | The lookup of `.local` names with multicast DNS, for the requests to servers and power meters. |
| `illuminate/keepalive.py` | The HTTP connection that the Radiance poll keeps open. |
| `illuminate/web/` | Dashboard page: `index.html`, `css/`, and ES modules in `js/` (in `js/tabs/`, one file per tab, and `changes.js` for the Settings changes card). `combo.js` is the search box for setting names. `live.js` times the running requests and `livetable.js` draws them. |
| `tests/` | Python tests (`test_*.py`) and browser-code tests (`js/*.test.mjs`). |
| `Dockerfile`, `compose.yaml`, `.env.example`, `setup.sh` | The container image, the Compose service, the settings template and the install script (see the [guide](guide.md#quick-start)). |
| `docs/` | The [guide](guide.md), [releasing.md](releasing.md) and this file. `screenshots/` holds the full-page captures, and `images/` holds the crops of them that the README and the guide show. |
| `scripts/` | `coverage_gate.py` (the coverage check), `check_adapters_against_source.py` (see the adapters `README.md`), `release.py` (reads and changes the version) and `smoke_test.sh` (installs a copy in Docker). |
| `.github/` | The workflows and the branch rules (see [releasing.md](releasing.md)). |

## How the dashboard works

Each tab loads one request, `GET /api/dashboard?tab=...`. The server loads only the data that the tab shows. Chart series come back as about 700 time buckets. Each bucket holds the mean, minimum and maximum.

The server sends an event on `/api/stream` at most once per second while engine data comes in. On each event, the page updates the live tiles from `GET /api/now`. It reloads the charts only when a new bucket can exist: at most every 5 seconds and at least every 60 seconds.

The running-requests card has its own event stream, `/api/live-stream`. Each event holds the newest engine snapshot of each model as JSON: the running and queued requests and the engine time of the snapshot. It also holds the poll interval. A snapshot that the page already has counts once.

The page holds both streams only while its tab shows (`web/js/streams.js`). A browser allows six connections to one host, so hidden tabs would block new ones.

The engine takes a snapshot about every 0.2 s. The page shows the requests one snapshot behind real time: one poll interval, and at least 0.2 s (the default). On each display frame, it interpolates between the two events around the shown time, so values move smoothly. When the next event is late, bars go on at their last speed for up to 0.1 s. If that was too fast, they wait until the engine's value catches up:

- Each request has one bar. Its full width is the prompt plus the output limit (`max`), or the model's context limit (`max_model_len` from `/v1/models`, read every 5 s) when that is smaller. From the left, it shows the cached prompt tokens (amber), the new prompt tokens (blue) and the output tokens (green).
- During prefill, the blue part grows. During decode, the green part grows. A queued request (engine state `waiting` or `preempted`) has a dim, dashed bar.
- More than 0.1 s past the newest event, values hold. The time counters count on for 1 more second.
- A finished request turns green and fades out over 1.5 seconds. Request IDs can repeat, for example after an engine restart. An ID that runs again after it ended gets a new row.

The card is a table in the style of the other tables on the page. The bar legend is on the title line. The columns are Slot, Request, State, Tokens (the bar), Tok/s (decode speed) and four time counters. `Total` is the time since the request arrived, queue included. A divider marks the three counters before it, which split that time into phases in the colors of the bar:

- `Wait`: time in the queue. It shows only while the request waits or when the wait was 0.05 s or longer.
- `Prefill`: time from admission to the first token.
- `Decode`: time from the first token.

Each column has a fixed width, so a hidden counter keeps its place. A counter shows seconds with one decimal up to `59.9 s`, then minutes and seconds (`1:20`). It stops at `99:59`.

A pointer over the phase counters shows the time to first token as wait plus prefill.

The counters do not interpolate between snapshots. The page fixes the arrival at the first snapshot (snapshot time minus `age_s`). After the first token, `ttft_s` and `prefill_s` give the admission and the first token exactly. Before the first token, the admission is the first snapshot out of the queue. Each counter is the shown time minus one of these fixed times, so it starts at 0 when the request appears and counts up.

Two cases do not have a known admission before the first token:

- The page first sees the request after it left the queue, for example when the page opens during a prefill. Then the split between wait and prefill is unknown, so neither counter shows until the first token.
- The request leaves the queue between two engine snapshots. Then the page knows the admission only to one snapshot (about 0.2 s). Playback runs 0.2 s behind, so with a prefill shorter than that, the exact value usually arrives first. With a longer prefill, the frozen `wait` can drop by up to 0.2 s at the first token, and `Prefill` grows by the same amount.

The engine reports its slot count in `max_num_seqs`. When all models together have 10 slots or less, the table has one line per slot, so it always shows.

- A free slot shows its number and "free", without a bar. With several models, the slot cell also names the model.
- A request sits in the line of its engine slot (the `slot` field of each running request). Without a slot index, a request keeps the line that it got first.
- A new request fades in over 0.3 s. A finished request fades out over 1.5 s in its line. A new request takes that line only when no other line is free.
- When a slot line goes from one request to another, its bar flashes off-white once, for 0.4 s. A request that fills a free line does not flash.
- Queued requests list below the slot lines, with an empty slot cell. With more than 10 slots, the table lists the requests only.
- A fading request fades its cells, so the table's row lines and stripes stay in place.

The slot lines keep their place, so requests that come and go do not move the page. The page draws frames only while requests run.

The page keeps the last 24 dashboard responses in memory. For ranges up to 31 days, it fetches the other tabs in the background, one at a time. It skips this step for All time. A tab switch draws the stored response while the new data loads. The page never stores the Settings tab.

The server compresses responses of 2 kB or more with gzip when the browser accepts it.

### Averages

- "Active only" (the default) leaves out zero values of throughput metrics such as decode and prefill. The means then show speed while the engine works. Queue, memory and hardware metrics always include every sample.
- "All samples" includes the zeros.
- "Trimmed" works like "Active only" and also drops the top and bottom 5% before it calculates statistics.

### Engine poll

One collector thread polls `GET /history?model=<model>&since=<time>` every `interval_s` (0.2 s by default). With an interval of 0.2 s or less, it times each poll to come about 0.03 s after the engine's next reading is due, so that a reading is new when it arrives. If the reading is not there yet, it asks again after 0.04 s. `since` is the engine time of the newest sample that the collector has. The engine returns the samples after that time, the requests that finished after it, and its latest live state.

While a client reads its history, the engine takes a sample about every 0.2 s. It stores the sample, the requests that finished at that sample and the live state in one step (engine `History::model_sample`). As a result:

- A response with a new sample has a new live state, and the sample's time is the time of that state. The collector sends the state to `/api/live-stream` with that time.
- A response without a new sample has nothing new. The collector does nothing with it.
- No overlap is necessary. A finished request has the time of the sample that recorded it, so the next poll cannot miss it.

The collector writes to the database as data comes in:

- Engine samples stay in memory (`tiers.Held`) and go to `engine_1s` and the coarser tables every 60 seconds (`tiers.WRITE_S`), once their second is complete. Each write also rebuilds the coarser rows and the histograms, so one write for many seconds saves CPU time.
- Before the server answers a chart request, it calls `state.save`, which writes the complete seconds that the collectors of that server still hold. The charts thus always include the newest complete second.
- A histogram rebuild reads the whole hour, so `state.save` leaves it to the next regular write. The charts read the current hour from the 1 s rows. When an hour is complete, the next write of any kind rebuilds its histograms. The first write after a start also rebuilds the last hour, in case a crash left it behind.
- When the process gets SIGTERM (`docker stop`) or Ctrl+C, `state.finish` writes everything that is still in memory.
- Finished requests, request starts and queue waits go in at the poll that brings them.
- Every 5 seconds, it stores the version and step counters, the engine settings keys and the configuration, and deletes old rows.

The collector also writes the samples that it holds when the engine has been down for 2 seconds, when the engine restarts and when a model unloads. After a crash, the next start fetches the samples that were only in memory from the engine again.

Each poll thread keeps one HTTP connection (`keepalive.py`) and one database connection (`db.Kept`) open. When the engine closes the HTTP connection, the next poll opens a new one. A proxy setting in the environment turns the kept HTTP connection off. After a database error, the next write opens a new database connection.

On start-up, the first poll asks for the 10 seconds before the newest stored second, or the last hour on an empty database. This poll waits up to 15 s for the response. Later polls wait up to 2 s.

When a poll fails:

- Collector status shows the error, and the log gets each new error once.
- The collector moves `since` forward only after it stores a response. After a failed request or database write, the next poll asks for the same data again. Rows that are already stored are not added twice.
- The next poll waits up to 15 s, because it can bring a long gap.
- The time between polls doubles after each failure in a row, up to 2 s. One good poll sets it back to `interval_s`.
- When the last good poll is 2 s old, the collector sends an empty list of running requests. The rows on the page then fade out.

A response without a live state still has samples and finished requests. The collector stores them under the `started_at` of the last live state.

When `started_at` in the live state changes, the engine restarted. Its clock can then be behind `since`, so the collector stores the samples that it holds and asks again with `since=0`.

### Several models

The engine can keep more than one model resident. Each model has its own `/history`, and the models share the GPUs and power.

- **Polling.** Every 5 s the collector reads `/v1/models` and polls each model with the state `resident`. No model is special, and servers.json names none. `/v1/models` also lists each alias as a model, so the collector leaves out the aliases that the engine's own `/history` names. Each model has its own thread and its own `since` value, so a slow model does not delay the others.
  A model that is no longer resident stops polling, and its rows leave the running-requests card.
- **Errors and restarts.** Collector status lists each model's error in `model_errors`. The server shows as unavailable only when no model answers for 2 s. With no model loaded, the status follows `/v1/models`. If a model comes back before its old thread ends, the collector waits for that thread.
- **Tiles.** With no model chosen, the tiles add up the load of every polled model. They average the hit rates, and the speeds of the working models. For the other figures, they take the first model, by name, that reports one.
- **Storage.** The first model that the collector ever registers keeps the plain tables (`engine_1s` and the others). Each other model gets the same tables with a suffix, for example `engine_1s_m2`. The `models` table maps each model to its suffix. The suffix affects only storage. Every 5 s the collector removes the expired samples of every stored model, loaded or not.
- **Engine starts.** Engine starts of other models get the key `<started_at>@<model>`, because two engines can start in the same second and each numbers its requests from 1.
- **Dashboard.** With more than one model that has data, the top bar has a "Model" menu. Without a choice, `tiers.merge_models` makes temporary views over the models' tables, so each chart bucket averages the readings of every model. One engine start then shows as one event.
- **Shared time.** A row counts as shared when another model has working readings in it. The filter panel shows the shared share of the range. The GPU figures on the Hardware tab leave out shared rows, because the cards serve both models. In rows of a minute or longer, one working reading marks the whole row as shared.
- **Live card.** Each row shows its model, for example `#12 · flashnext`. The title counts per model, for example "flashnext 2 of 6 · other 1 of 4".

### Engine sample storage

The engine reports about 5 readings per second. A chart bucket is never shorter than 1 second, so the collector stores one row per second. It also keeps four coarser copies:

| Table | One row per | Kept |
|---|---|---|
| `engine_1s` | second | 30 days |
| `engine_5s` | 5 seconds | 90 days |
| `engine_1m` | minute | forever |
| `engine_10m` | 10 minutes | forever |
| `engine_1h` | hour | forever |

Each engine field is a number column. A row holds the field's mean and its peak (`<field>__max`). Throughput fields also hold the mean and count of working readings (`<field>__on`, `<field>__non`), for "Active only" averages. `n` counts the readings in a row. Each time the collector writes a second, it updates the coarser rows, each table from the one below it. As a result, all five tables stay current.

The `mix_1s` to `mix_1h` tables hold decode and prefill throughput per row, per whole running count and per workload (pure decode, pure prefill or mixed). Each reading counts at its own running count. The concurrency tables on the Overview, Performance and Analysis tabs read these rows. They show mean, P95 and peak for each running count from 1 to the highest count in the range. Each value is the engine's total throughput. A second line divides it by the running count, for the rate of each request.

Readings at 0 running requests are left out. In them, the engine had already counted a request out.

The Requests tab shows the engine workload while each finished request ran. The start of a request comes from its age in the live state. The poll stores that start (`observations`) the first time it sees the request, as the snapshot's engine time minus `age_s`.

The engine's `ttft` counts from the request's arrival, so it includes the wait in the queue. The Requests tab also shows the stored queue wait (`request_waits`, joined at query time) and `ttft_run` = `ttft - wait`, the time from admission to the first token. The scatter colors and the histogram use `ttft_run`. A request that no poll saw running after its first token has no wait: it shows uncolored in the scatter and is not in the histogram.

The request's age counts from its arrival, so it includes time in the queue. After the first token, the engine also sends `ttft_s` (arrival to first token) and `prefill_s` (admission to first token). Their difference is the queue wait. The poll stores the wait in `request_waits`, and the admission is the start plus the wait. Both values come from the engine's clock, so the admission never falls before the start.

The workload columns cover admission to finish. Requests without a wait use their arrival, and their queue time counts as running.

Concurrency mean is the average number of running requests over that span, this request included. The engine counts running requests once a second, and a count at either edge can miss this request. As a result, each count is at least 1, and a request that ran alone reads 1.

Mixed % is the share of the request's lifetime in which two or more requests ran and the engine both prefilled and decoded. A second with one running request is never mixed: that request's own prefill and decode can share a second, but they run in turn. The engine reports in whole seconds, so a second in which prefill ended and decode started counts as mixed when another request ran.

A chart uses the coarsest table that still gives about 700 points. For example, a 1-hour chart uses 5 s rows, a 24-hour chart uses 1 min rows, a 7-day chart uses 10 min rows and a 30-day chart uses 1 h rows. No range reads more than a few thousand rows per table. A version, engine-start, concurrency, workload or setting filter uses the finest table that still has the data.

What stays exact and what does not:

- Means and peaks are exact in every table.
- The counts of running and waiting requests are whole numbers. Their charts show the peak of each row, and their statistics show the median instead of the mean.
- Throughput percentiles (decode, prefill, step and acceptance charts, and the concurrency tables) count single 1 s readings, not row means. See [Throughput percentiles](#throughput-percentiles).
- Other percentiles, for example queue and memory, come from row means. On rows wider than 1 second, the chart marks them with "≈".
- The lower edge of a chart band is the lowest row mean.
- The concurrency filter keeps the rows whose peak running count equals the selected count.

On one real hour from the engine (12,141 readings), the 1-hour tabs took 7–29 ms instead of 108–236 ms. That hour took 3.2 MB in the 1 s, 5 s and 1 min tables instead of 16.2 MB of JSON.

### Throughput percentiles

A row mean hides the spread inside the row, so a P95 of 10-minute means is lower than the P95 of the readings. For throughput fields, the collector also keeps histograms of the 1 s values:

| Table | One histogram per | Kept |
|---|---|---|
| `hist_1h` | field and hour | 90 days |
| `hist_1d` | field and day | forever |

Each field has two histograms: all values and working values only (`<field>__on`). The concurrency tables have one per running count, workload and metric (`mix:<running>:<workload>:<metric>`). A bin is 1% wide on a log scale. Zero has its own bin.

For a range of 6 hours or less, the server reads the 1 s rows and the percentiles are exact. For a longer range, it adds whole days and whole hours from the histograms and reads exact 1 s values for the partial hours at each end. Then a percentile from a bin is within 0.5% of the true value. Means and peaks stay exact. "Trimmed" statistics on these ranges still show "≈".

The collector deletes 1 s rows after 30 days. Ranges older than that use the histograms only.

On one real hour, the hour histograms took 27.6 KB. At that rate, 90 days of hour histograms take about 60 MB, and the day histograms add about 6 to 10 MB per year (estimate from the synthetic 7-day database).

### Hardware power per minute

The hardware sampler writes a reading every 5 seconds. Charts that use 1 min, 10 min or 1 h engine rows read the `hw_1m`, `hw_10m` or `hw_1h` table instead. These tables hold one row per series and time slot for the power estimate, and the CPU package and core power. A row holds the reading count, sum, lowest value, peak, energy in joules and the seconds the energy covers. The sampler updates the current and previous minute, and the 10-minute and hour rows around them, after each reading.

On these rows, percentiles come from row means and show "≈". Energy totals always add up `hw_1m` rows, so the first and last minute can reach up to 59 seconds outside the range.

### Speed

These numbers come from a synthetic 7-day database. It has one engine row per second and about 2,900 requests per day. It has a power estimate and a CPU power reading every 5 seconds, but no power sensor readings. Times are server time per tab on the development Mac, measured with the throughput histograms in place:

| Range | Overview | Performance | Memory | Hardware | Analysis | Requests |
|---|---|---|---|---|---|---|
| 6 hours | 50 ms | 65 ms | | | | |
| 24 hours | 43 ms | 65 ms | | | | |
| 7 days | 51 ms | 77 ms | 25 ms | 31 ms | 48 ms | 12 ms |
| 30 days | 34 ms | 49 ms | | | | |

Empty cells were not measured. Most of the time goes to histogram decoding. The synthetic data has more distinct values per hour than real engine data. Before the histograms, the 7-day Performance tab took 32 ms.

In Chrome, a switch to a tab that the page already stored drew in 2–19 ms. The fresh data replaced it 25–90 ms after the click. These browser times come from before the histograms.

Other choices that keep requests short:

- A finished request has one row in `requests`. Its key is `epoch`, `id` and `at`. The number columns are `ttft`, `tps`, `pf`, `ctx`, `out`, `prompt` and `cached`. The optional `model` column holds the model name when a polling adapter can identify it. Radiance uses the model from the epoch. Older rows keep nulls in both new columns.
- `query/requests.py` groups token counts by model and output by minute of completion. The minute keys count minutes since the Unix epoch. `web/js/tabs/tokenActivity.js` groups these minutes by local date and hour in the browser. A repeated hour at the end of daylight saving time contributes both sets of counts.
- For Radiance, `token_usage` keeps measured cache counts even when the count is zero. For missing counts it estimates new input as `round(pf × (ttft − wait_s))`. It matches the wait by engine start, request ID and time since the previous finish with that ID. If timing cannot supply the split, the fallback uses the model's mean cumulative prefix hit rate (`engine_1m.hit`) in that minute. Neither method changes stored requests.
- If a polling server has no model name, the group uses the server ID. The dashboard sends one model's rates per save. `db.save_settings` merges them into `token_prices` in a write transaction.
- The Requests tab runs context queries only for the current page (10, 25, 50 or 100 rows, default 10). The query parameters are `rq_page`, `rq_size`, `rq_sort`, `rq_dir` and `rq_id`. The context columns cannot sort.
- The plots and statistics use the newest `request_plot_max` requests (500 to 20,000, default 5,000). Without a version or engine start filter, they use the current engine version. The "in range" count covers the full range. The response includes `request_points` (context, speed and first-token time), `request_ttft_counts` and `request_plot`.
- A query over 100,000 requests took about 40 ms on a laptop with synthetic data and SQLite on SSD.
- The server keeps the first and last time of each engine epoch in memory. Each request reads only the `engine_meta` and `requests` rows added since the previous request.
- Chart points keep 4 significant digits of the series peak.

### GPUs

Only PCI devices bound to the `amdgpu`, `nvidia`, `i915` or `xe` driver count as GPUs, so the list leaves out a BMC display adapter. An Intel device without a `hwmon` directory counts as integrated graphics. It does not count as a GPU, because the CPU package power already includes it.

A GPU name is the board maker and the marketing name, for example "ASRock Radeon AI PRO R9700". The maker comes from the PCI subsystem vendor ID. The marketing name comes from the bracketed part of the `lspci` device name, then `rocm-smi`, then sysfs. The dashboard never uses a hex device ID or an `lspci` "Device XXXX" placeholder as a name. A card whose ID is missing from the PCI database shows its PCI address, so the Docker image replaces Debian's old `pci.ids` with the current one at build time (`Dockerfile`); rebuild the image to pick up new cards. When two cards have the same name, the power legend adds the start of the GPU ID, for example "· b767692a". A pointer over a GPU name in the legend shows the unique ID, PCI address, other IDs, driver and VBIOS version.

Illuminate stores a card's history under the card's own ID (`gpu_id`, `hardware/gpus.py`), so the history follows the card to another slot. PCI addresses can also change when another device is added.

| Driver | Source of the ID |
|---|---|
| `amdgpu` | sysfs `unique_id`, on GFX9 and newer cards whose driver reports it |
| `nvidia` | `nvidia-smi --query-gpu=pci.bus_id,uuid` |
| `i915`, `xe` | sysfs `serial_number` (the PCIe serial number), on Linux 6.18 or later, if the card has one. Not checked on a real Intel card. |

The ID is stored as its 16 or 32 hex digits. A card without an ID, or with the same ID as another card, keeps its PCI address as `gpu_id`. A card that is no longer in the host keeps its history, but its charts show "GPU" and the start of the ID, because names are not stored.

Older versions stored the history under the PCI address. At the first start that finds a card, `gpu_history.py` renames the sensor columns, the power estimate's GPUs, the `gpu.` keys of each settings log and the hidden setting keys. It takes the card that is in a slot at that moment as the one that was always there. It runs once and stores the mapping in the setting `_gpu_ids`. An older version of Illuminate does not show the renamed history.

Board power comes from these sources:

| Driver | Source |
|---|---|
| `amdgpu` | hwmon `power1_average` or `power1_input` (label `PPT`) |
| `i915`, `xe` | hwmon `energy1_input`. Watts are the change between two readings, so the first reading has no value. |
| `nvidia` | `nvidia-smi --query-gpu=pci.bus_id,power.draw`, run only when the `nvidia` driver is loaded |

The estimate adds the CPU package power and every GPU that reports power. For each card found on the PCI bus without a reading, the Overview shows a warning with the card name. With a power meter chosen, there is no warning because the meter includes the card.

The Hardware tab charts the card sensors below with one chart per sensor and a line per card (named with the card's name and the start of its ID), up to four cards per chart. A host with more than four cards gets a further set of charts for each four cards. It does not chart the engine's own per-GPU fields. Its Interconnect section still charts the engine's link rates (`lkUp`, `lkDn`, `lkAr`), which are totals over all cards. The engine reports them as bytes per second, shown as MB/s. The engine does not document these fields; the host-to-GPU, GPU-to-host and GPU-to-GPU meanings are inferred from the engine's `link` counters (`h2d_bytes`, `d2h_bytes`, `ar_bytes`), whose ratios match the charts.

### GPU sensors

A sampler thread (`sensors.py`) reads every AMD, Intel and NVIDIA card once per second, just after each whole second. AMD (`amdgpu`) and Intel (`i915`, `xe`) cards come from sysfs. NVIDIA cards come from one `nvidia-smi` call, which runs only on a host with the NVIDIA driver. The sampler does not depend on the engine. The metrics are:

- board power (W)
- edge, junction and memory temperature (°C)
- core and memory clock (MHz)
- core voltage (mV) and fan (RPM, or % for NVIDIA)
- GPU and memory busy (%) and VRAM used (MiB)

The sampler searches sysfs for the cards and their files once, at its first reading, because this search costs more than the readings. It searches again when a file is gone, for example after a driver reload. While it finds no card, it searches once a minute.

A value that a driver lacks leaves its metric out. Intel power comes from the energy counter, so it starts with the second read. A failed `nvidia-smi` shows in `status.sensors_error`.

The sampler writes its readings every 60 seconds, before each chart request and when the process ends. A crash loses the readings since the last write. When a write fails, the sampler keeps up to 10 minutes of readings and tries again.

The rows go into the engine tier tables with the suffix `_gpu` (`engine_1s_gpu` to `engine_1h_gpu`), with the same tiers and retention as engine samples. A column is `<metric>_<GPU ID>`, for example `power_b767692a3e2d8901`, or `power_0000_2f_00_0` for a card without an ID. There are no mix or histogram tables. The Hardware tab shows one group of charts per card, titled "<card name> · <start of the ID> · sensors", above the engine's own per-GPU charts. These charts ignore the version, concurrency and workload filters. A second that the sampler missed has no row, and the chart breaks its line after a gap of 15 s.

Measured on the Mac with fixture rows (two cards, 22 columns): 1.7 ms per second to write all five tiers after one day of history, and 9 MB per day of 1 s rows. Not measured on the server.

The System power card shows energy and cost for the selected range and for all stored history. The all-time total adds up the `hw_1h` rows, so it shows after the hardware tables are built.

### Settings log

The `settings_log` table records settings that can change engine speed or power. It has one row each time a value changes: `ts`, `source`, `key` and `value`. The collector stores the first value of each key, then only changes. The value is JSON. NULL means that the source stopped reporting the key.

A source that the collector cannot read at all logs nothing.

| Source | Keys | Read from | How often |
|---|---|---|---|
| `engine` | `engine.version`, `engine.started_at` | `/history` live state | 5 s |
| `models` | `engine.models.<id>.state`, `.root`, `.max_model_len` | engine `/v1/models` | 30 s |
| `build` | `engine.cmdline`, `engine.container` (12-character container ID) | `/proc/<pid>/cmdline` and `/proc/<pid>/cgroup` of the engine process | 30 s |
| `config` | `config.file`, `config.sha256`, `config.<dotted YAML key>`, `config.<...>.override-chat-template_sha256`, `config.<...>.chat-template-kwargs_sha256`, `engine.compose_file`, `engine.image` | the engine's YAML configuration file on the host, the template files it names, and the compose file beside it | 30 s |
| `gpu` | `gpu.<ID>.power_cap_w`, `.power_cap_default_w`, `.perf_level`, `.power_profile`, `.od.<section>[.<index>]` | amdgpu hwmon `power1_cap`, `power_dpm_force_performance_level`, `pp_power_profile_mode`, `pp_od_clk_voltage` | 30 s |
| `cpu` | `cpu.rapl.<zone>.<constraint>_w`, `cpu.governor`, `cpu.driver`, `cpu.epp`, `cpu.boost`, `cpu.pstate_status`, `cpu.c2_disabled` | powercap constraints, cpufreq policies, `amd_pstate` or `intel_pstate`, cpuidle state 2 | 30 s |

Notes:

- `<ID>` is the GPU ID (see [GPUs](#gpus)). For a card without one, it is the PCI bus and device, for example `2f:00`, with the domain if that is not `0000`.
- The engine process is the process with the lowest PID whose command line has a `--config` option and contains "radiance". An init wrapper such as `docker-init` also matches, because its command line ends with the engine's. The collector skips it. The collector replaces the value of each option with a secret-looking name (see below), for example `--api-key`, with a hash.
- When the CPUs do not agree on a cpufreq value, the value lists each value with its count, for example `performance: 30, powersave: 2`.
- `pp_od_clk_voltage` has a different layout on each GPU generation. The collector stores each section and line as it is and skips `OD_RANGE`, which holds limits, not settings.
- The Settings tab shows the collector state under "Settings log" in Collector status. Permission errors on GPU files show there too.

`GET /api/settings-log?start=&end=` returns the values in effect at `start` (`in_effect`) and the changes from `start` to `end` (`rows`), with the same `limit` and `offset` paging as `/api/raw`. The Analysis tab lists the newest 200 changes in the range under "Settings changes".

`POST /api/settings-log?server=` adds one change that a user typed: `{"ts", "key", "value"}`, where `value` is text of up to 4,000 characters and `key` up to 200. With `old` (`{"ts", "key"}`) it replaces that row, and `{"delete": {"ts", "key"}}` deletes one. These rows have the source `user`; only they can change. A key that has a row from any other source is refused (`settings_log.add_change`). If a collector starts to log a key that the user has rows under, those rows stay and the collector's values follow. For the filters and the comparison, the value holds until the next row of the same key, from any source.

#### Settings filters and comparison

A setting value holds from its row in `settings_log` to the next row of the same key. Before the first row of a key, its value is unknown, so no filter selects that time.

The filter panel has a setting choice below the other filters. To add a filter, pick a key and a value, then select "Add setting".

- You can add up to 8 settings, and all of them must hold.
- The filter keeps only the engine rows, finished requests and scheduler counts from the time when the chosen values held. It combines with the engine version and engine start filters.
- Wall power and CPU power charts ignore it, the same as the other filters.
- The `settings` parameter of `/api/dashboard` is a JSON object that maps each key to its value as stored (JSON text).

On the Analysis tab, "Compare one setting" lists each value that the chosen key had in the range. The `compare` parameter of `/api/dashboard` names the key. The box offers only the keys that had two or more values in the range (`compare_keys`). "Not reported" counts as a value. The other filters do not shorten this list, and the filter panel still offers every logged key.

- Each row shows the time covered, the working time, the decode and prefill mean and P95, the mean wall power while the engine worked and while it was idle, the generated tokens and the tokens per joule. The other filters limit each row.
- Wall power is `estimate.ac_w`: the reading of the power meter, or the estimate for the time when no meter was chosen. A row keeps its estimate after you choose a meter. `power_source` is `meter`, `estimate` or `mixed`. In a mixed table, a "≈" marks each value that uses any estimate.
- With a meter chosen, the sampler stores its reading as the wall power (`estimate.ac_w`) and the reading less CPU and GPU power as `other_w`. It leaves `board_w` empty, which tells this comparison that the sample was measured. Version 1.0.1 and older also wrote the reading to a table `power_readings`. Nothing reads that table now, and a database that has it keeps it.
- A network meter is asked every second in its own thread (`meters/reader.py`). Each 5-second sample stores the mean of the readings since the sample before it. The GPU power in a sample is the mean of the 1-second sensor readings over the same time, or one reading when there are none.
- A meter follows a change of load a few seconds late. When it reads less than the CPU and GPUs together, the sample has no "Everything else". The Overview warns only after this lasts for 60 seconds.
- An engine row is working when a reading in it was active (`n_active`), and idle when it has only idle readings. Each power reading stands for the time since the one before it, at most 30 seconds, and counts for the engine row it falls in. Power is read about every 5 seconds, so very short bursts are approximate. On rows of a minute or longer (ranges that start more than 90 days ago), one active reading makes the whole row working.
- Tokens per joule is the `out` sum of the requests that finished in that time, divided by the wall energy of the working time. Idle energy does not count.
- The concurrency and workload filters limit speed, working time and working power. They leave tokens per joule empty, because one request can run through several levels and workloads. Idle power ignores them.
- The comparison reads 1 s rows, and 5 s rows for ranges longer than 3 days or older than 30 days. It lists at most 20 values. Only the Analysis tab's own load computes it, not the background loads of the other tabs.
- With other models, a column shows the share of each row's working time in which another model worked. Wall power is the whole host's, so that time lowers tokens per joule. Idle power leaves out the time in which another model worked.

A filter or a comparison row can hold at most 300 separate time spans (spans that touch count as one). With more, for example a setting that changes every minute over a week, the dashboard answers with an error that asks for a shorter range. The filter choices list the 50 values of each key seen last.

#### Engine configuration and templates

The engine runs in Docker and reads its configuration at the path after `--config`, for example `/etc/radiance/radiance.yaml`. That path is a bind mount of a host file. The collector finds the host file in these steps:

1. It reads the engine process's `/proc/<pid>/mountinfo`. The mount at the `--config` path names a device and a path inside that device's file system.
2. It finds the same device in its own `/proc/self/mountinfo` and joins the two paths into a host path.

The collector does not expect a file name, so a change to another compose setup (tp1, tp3 or a fork) shows up as a new `config.file`. Set `options.config_file` of the radiance entry to a host path to skip this search.

- The collector keeps the full text of each version of the file in the `config_files` table (`path`, `ts`, `sha256`, `text`). Before it stores the text, it replaces each value under a secret-looking key with a hash (`host.redact.hidden`: `[sha256:` and the first 12 hex digits of the SHA-256, then `]`). That covers the rest of the key's line, the deeper lines of its block, and the list items under it. `config.sha256` is the hash of this text.
- A name is secret-looking when it contains `apikey`, `password`, `secret`, `credential`, `cookie`, `bearer` or `auth`. A name that ends in `key`, `keys`, `token` or `pass`, or is `tokens`, is secret-looking too. Case, `-` and `_` do not count, so `api-key`, `api_keys` and `apiKey` all match. Settings that end in `tokens`, for example `max-num-batched-tokens`, are counts and stay readable. The same rule applies to settings keys, values inside lists, and engine command line options.
- A small reader turns the YAML into dotted keys, for example `config.models.flashnext.max-num-seqs`. It reads mappings, lists and plain values. It refuses anything else, for example block text (`|`), anchors and tags. The collector then keeps only the text, changes no setting, and shows a warning in Collector status. A half-saved file thus does not mark every setting as gone.
- For each `override-chat-template` setting, and each `chat-template-kwargs` setting that names a file (`@/path`), the collector finds the host file through the same mounts. It logs a 16-character SHA-256 of the file and keeps its text. An edit inside a template file then shows up although the setting stays the same.
- The image comes from the compose file in the same folder that mounts the configuration file (its `configs:` entry). For `${RADIANCE_IMAGE:-default}`, the collector reads only the `RADIANCE_IMAGE=` line of `.env` in that folder, else it uses the default. It cannot see a variable set in the shell that ran `docker compose`.
- The Analysis tab shows each kept version of each file as a line-by-line difference against the previous version, or against a version you choose. `GET /api/config-diff?path=&after=[&before=]` returns the same difference. Two versions with more than 20,000 lines together are not compared.

The collector tries the host path first, when `SETTINGS_LOG_DIR` makes it readable. Otherwise it opens the file through `/proc/<pid>/root`, the engine's own file system, and logs the path that the engine knows. The same applies to the template files. Without the compose folder, `host.process.container_image` reads the image and the compose file name from Docker's record of the container (`/var/lib/docker/containers/<id>/config.v2.json`) through `/proc/1/root`, the host's file system. That path exists only when the container shares the host's PIDs.

The container runs as root, so it can read these files.

## Servers other than Radiance

Each server has its own database file. Radiance's tables are in `history.db` with the host tables (`settings`, `powercap`, `estimate`, `hw_*` and the others in `db.HOST_SCHEMA`). Every other server has `<id>.db` with the tables of `db.SERVER_SCHEMA` and the engine tier tables. Both kinds of file hold the same tables, so the query layer is the same.

`server._scoped` runs each request inside `db.use(server_id, path)`. It takes the server from the `server=` parameter, or uses the first server of `servers.json`. For a server with its own file, `db.connect()` attaches `history.db` as `host`. SQLite looks for a table that the server's file lacks in `host`. A query for `settings` or `hw_1m` then reads the host tables, and a query for `requests` or `engine_1s` reads the server's. The server's file must never hold a host table.

Collectors share state with the HTTP server in `state.view(server_id)`. It holds the newest live response (the tiles), each model's live response, the collector status and the stream of running requests.

`polling.Collector` polls an adapter and stores one reading per poll under Radiance's column names:

| Reading | From |
|---|---|
| `decode`, `prefillRate`, `accept` | The change of the counters between two polls, divided by the change of their seconds (`make_reading`). A rate is left out when its counters did not move. |
| `running`, `waiting` | The queue, or the number of busy slots when the server reports no queue. |
| `kvTokUsed`, `kvTokCap` | The KV cache. |
| `power<i>`, `temp<i>`, `busy<i>` | The cards that the server reports, by their `index`. |

A poll reads only what changes fast. An adapter reads the version, the settings and the model list through `Adapter.slow`, which asks the server at most every 5 seconds (`SLOW_S`). Each adapter sets its default poll interval in `interval_s`: 0.5 s, and 2 s for Ollama.

The collector keeps readings in memory and writes them at the same times as Radiance's collector. A crash or a power cut loses up to about 60 seconds of these readings, because these servers keep no history to fetch again. When a server has been down for 10 seconds, the collector writes the readings that it holds. Every 5 seconds it also stores `engine_meta` (the epoch is the server's start time), the settings (`settings_log`, source `server`) and the retention.

`Slots` follows the request in each busy slot. It gives the running requests in Radiance's live format, so the running-requests card works. When the server lists no finished requests, `Slots` reports a request as finished when its slot turns idle or starts over. When the server lists finished requests (Basalt, Strata), the collector stores that list instead.

### Settings log of other servers

`polling.Collector.read_host` calls `settings_log.collect_server` every 30 s (`settings_log.INTERVAL_S`) for each server with `local: true`. It runs inside `db.use` of the server, so the rows go to the server's own `settings_log` and `config_files`. The source names are the same as Radiance's: `build`, `config`, `gpu` and `cpu`, and `env` for environment variables. Keys keep Radiance's names (`engine.cmdline`, `config.<key>`), so the filters and the comparison work as they do for Radiance.

- `host.process.find_process` takes the first process, by PID, that `Adapter.match_process` accepts. It skips an init wrapper the way the Radiance `find_engine` does. If several processes match, it prefers the one whose `--port` equals the port of the server's `url`.
- `host.process.env_values` reads `/proc/<pid>/environ` for the names that start with `Adapter.env_prefixes`.
- `host.configs.server_config` reads the file that `Adapter.config_option` names on the command line, or `options.config_file`. It counts a relative path from `/proc/<pid>/cwd`, then opens the file through `/proc/<pid>/root`, the process's own file system. That needs no mount. If that fails, it maps the path through the process's mounts, as for Radiance, or uses the path as it is. The log shows the path that the server knows, not the `/proc` path. `Adapter.config_kind` is `json` or `ini`.
- The text in `config_files` has secret-looking values replaced. The collector writes JSON in indented form, so a difference between two versions is line by line. `Adapter.companions` lists JSON files beside the file (Strata's `shared-settings.json`), stored under `config.shared.<key>`.
- A file that does not parse (perhaps half saved) gives a warning and no values. Then no key shows as gone.

## Access

The server listens on `BIND` (all interfaces by default). Unless `LAN_ONLY=0`, `Handler._refused` answers 403 to a client whose address `server.is_lan` does not accept. The only other access control is the optional login.

The server speaks HTTP/1.1 and reuses connections. Event streams and error replies close theirs.

With HTTPS on, `server.Server.finish_request` reads the first byte of each connection. A TLS handshake is wrapped in that request's thread. A plain request gets a 307 redirect, except `/healthz`, which the container's health check uses. `tls.self_signed` makes the certificate with `openssl` when none is set. `auth.Guard` checks the optional login and holds the lockouts in memory. `tests/test_https.py` and `tests/test_login.py` cover these.

`web/index.html` holds the tab and range buttons that `main.js` draws again, so the page below them does not move. `web/js/morph.js` compares new markup with the page and writes only what differs. Live updates and reloads both use it, so scroll positions, open sections and choices stay. The charts are the exception: each reload draws them again, because their time axis moves. A tab switch and the Settings tab draw the whole view.

An element with the `data-live` attribute is filled by scripts, and a reload leaves it alone. The running-requests card and the setting filters have it. A reload also leaves alone the field that has the focus, and an element with `data-hold` while the focus is inside it (the search boxes). Everything else keeps updating. Give a part that can come and go an `id`, `data-id` or `data-key`, so that `morph.js` can tell it from its neighbors.
