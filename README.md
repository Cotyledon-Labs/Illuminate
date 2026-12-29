# Illuminate

Illuminate is a stats and history dashboard for LLM inference servers. It polls your servers and your host hardware, stores the readings in SQLite, and shows them in a web page. It runs in Docker, beside the servers it reads.

It reads Radiance (confirmed), llama.cpp, Ollama, Strata and Basalt (untested, should work).

**Know what changed, and what it did to your speed.** Illuminate logs the engine version, the models and every setting that can affect speed or power. Examples are the command line, the configuration file, GPU power caps and the CPU governor. Pick any one and compare speed, wall power and tokens per joule for each value it held.

![Overview tab: tiles for decode, prefill, running requests, KV cache, wall power and uptime, above the token totals and the bars of four running requests](docs/images/overview.png)

## Features

- **Every server, one dashboard.** List one server or several. A menu in the top bar picks the one to show.
- **Live requests.** Each running request shows as a bar: cached prompt, new prompt and output tokens, with wait, prefill and decode timers.
- **[Tokens](docs/guide.md#tokens).** See input and output by model for a preset, custom range or all time. Enter API prices to estimate what the same usage would cost.
- **History.** One row per second for 30 days, one per 5 seconds for 90 days, and coarser rows with no limit. Long ranges load in milliseconds.
- **Performance.** Decode and prefill speed, queue depth and draft acceptance. Throughput by number of running requests.
- **Requests.** Time to first token, speed and context for each finished request, with a CSV download.
- **Memory.** KV cache use and, for mixture-of-experts models, expert residency.
- **Hardware.** CPU power, and power, temperature, clocks and load for each AMD, Intel and NVIDIA GPU. Board sensors from the BMC.
- **Power and cost.** A wall power estimate, energy totals and cost at your electricity price.
- **Engine versions.** Records the engine version, its Docker image and each engine restart. You can name each version, filter the charts to one version or one engine start.
- **Models.** Records the models that each server holds, with their state, path and context limit. With several resident models, each has its own history, and a filter picks the model to show.
- **Settings log.** Records every change to the settings that can affect speed or power, for each server that runs on the host. That covers the command line, environment variables, configuration file, chat templates, GPU power caps and performance levels, and the CPU governor and power limits. Each version of the configuration file shows as a line-by-line difference. Illuminate never stores a secret-looking value. It keeps a short hash, so you see that a key changed but not what it is.
- **Compare any setting.** Pick one logged setting and see speed (mean and P95), wall power and tokens per joule for each value it held. You can also filter the charts to the times when up to 8 settings held values that you choose.

## Screenshots

These come from one host with a Radiance server and two Radeon AI PRO R9700 cards. Most cover one hour. "Compare one setting" and "Settings log" cover 30 days. The guide shows [every tab](docs/guide.md#dashboard-tabs).

**Compare one setting:** speed, wall power and tokens per joule for each value. Here the setting is the start time of the engine, so each row is one run of it. Tokens per joule counts only the time when the engine worked. A "≈" marks a value that uses the power estimate, from the time before this host had a power meter.

![Analysis tab: the Compare one setting table for four engine starts, with working time, speed, working and idle power, output tokens and tokens per joule](docs/images/compare.png)

**Performance:** speed over time, with the number of running requests.

![Performance tab: charts of decode throughput, prefill throughput, scheduled prefill and decode step time](docs/images/performance.png)

**Throughput by running requests:** what each added request costs.

![Table of mean, P95 and peak decode and prefill speed for 1 to 6 running requests](docs/images/throughput.png)

**Requests:** speed by context length and time to first token.

![Requests tab: scatter chart of decode speed by context length, histogram of time to first token, and a table of statistics](docs/images/requests.png)

**Hardware:** the sensors of each GPU.

![Hardware tab: charts of board power and of edge, junction and memory temperature for two GPUs](docs/images/hardware.png)

**Settings log:** each change, with its time and value.

![Analysis tab: the Settings changes table, with the time, source, key and value of each change](docs/images/settings-log.png)

## Resource use

One `docker stats` reading on a host with an AMD Ryzen 9 5900X showed 1.47% CPU and 50 MiB of memory. Docker counts 100% as one CPU thread, and this CPU has 24. The [guide](docs/guide.md#resource-use) has the full reading.

## Quick install

You need Linux, Git, Docker with the Compose plugin, and the address of each server. Add its API key if it has one. The servers can be off during the install.

1. On the host that runs your servers, run this command as your normal user. It clones the project into a new folder, `Illuminate`, and sets it up:

   ```sh
   git clone https://github.com/Cotyledon-Labs/Illuminate.git && Illuminate/setup.sh
   ```

2. Answer the questions: the type, URL and name of each server, and its key if it needs one.
3. Open the address that the script prints. It is the address of the host on your network, with port 8001.

This installs the newest version. To stay on one version, clone its tag, for example `v1.1.0`:

```sh
git clone --branch v1.1.0 https://github.com/Cotyledon-Labs/Illuminate.git && Illuminate/setup.sh
```

The [releases page](https://github.com/Cotyledon-Labs/Illuminate/releases) lists the versions and what changed in each.

The dashboard has no login by default. An [optional one](docs/guide.md#login) is not real security. By default it answers only computers on your local network (private addresses) and the host itself. To limit it to the host, set `BIND=127.0.0.1` in `.env`.

To update, run this in the `Illuminate` folder:

```sh
git pull && ./setup.sh
```

Your history, `servers.json` and keys stay in `~/illuminate-data`. If you cloned a tag, see [Update](docs/guide.md#update).

## More

- [docs/guide.md](docs/guide.md): a tour of the tabs, all settings, the `servers.json` fields, the container's permissions and the known limits.
- [docs/internals.md](docs/internals.md): how the storage and the dashboard work.
- [docs/releasing.md](docs/releasing.md): the checks on GitHub, and how to make a release.

## License

Copyright © 2026 Northern Strategic, LLC. Illuminate is a project of Cotyledon Labs, a division of Northern Strategic, LLC.

Illuminate is available under the MIT License. See [LICENSE](LICENSE).
