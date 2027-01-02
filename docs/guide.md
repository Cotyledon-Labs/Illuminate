# Illuminate guide

This guide covers the dashboard tabs, install, configuration, the container's permissions and development. The [README](../README.md) has the short version.

Illuminate is a stats and history dashboard for LLM inference servers. It reads your servers and your host hardware, stores the readings in SQLite, and shows them in a web page. It runs in Docker, beside the servers it reads.

It has no dependencies beyond Python 3.9 or later (standard library only) and a browser. The web page uses plain ES modules, with no build step.

## Features

**Servers**

- Reads Radiance, llama.cpp, Ollama, Strata and Basalt. You can list one server or several.
- With two or more servers, a menu in the top bar picks the one to show. The first server in `servers.json` is the default.
- Every server gets the same dashboard and the same history tables. A tab shows when the server reports readings that fill it.
- Illuminate polls each server. It works out rates from the change of the server's counters between two polls. When a server lists no finished requests, it sees a request end when its slot turns idle.

**Dashboard**

- Eight tabs: Overview, Tokens, Requests, Performance, Memory, Hardware, Analysis and Settings.
- A live card that shows each running and queued request as a bar: cached prompt, new prompt and output tokens, with wait, prefill and decode timers.
- Charts for decode and prefill speed, queue depth, memory and KV cache use, with mean, minimum and maximum for each time bucket.
- Throughput by number of running requests, by engine version and by workload.
- Filters for time range, engine version, engine start, concurrency, workload, model and any logged setting.
- A table of finished requests with a CSV download.
- Several resident Radiance models, each with its own history.

**Hardware**

- CPU package and core power from RAPL counters.
- Power, temperature, clocks, voltage, fan, load and VRAM for each AMD, Intel and NVIDIA GPU.
- Board sensors from the BMC through `ipmitool`.
- An estimate of wall power, with energy totals and cost. You set the electricity price.
- Measured wall power from a smart plug or another meter on your network, in place of the estimate. See [Power meter on the network](#power-meter-on-the-network).

**Settings log**

- Records each change to the settings that can affect speed or power. These are the engine version, command line, environment variables, Docker container and image, configuration file, chat templates, GPU power caps and CPU governor.
- Works for every server that runs on the same host as Illuminate. What each server type gives is in [Settings log by server type](#settings-log-by-server-type).
- Shows each version of the configuration file as a line-by-line difference.
- Compares speed, working and idle power, and tokens per joule for each value of one setting. The list offers only the settings that had two or more values in the selected time range.
- Lets you hide noisy settings, such as `cpu.c2_disabled`, from the Analysis tab's "Settings changes" list. Use the **hide** button on a row. To see the hidden rows again, press **show hidden**. Each hidden row has an **unhide** button. The log still records them, and the filter and comparison still use them. The list is saved on the server (setting `hidden_setting_keys`).
- Lets you add a change of your own, for example a new harness or an edit to `agents.md`. Press **add change**, set the time, type or choose a key, type what changed and press **save**. The source of such a row is `user`. A key that you saved shows as a suggestion the next time. Your keys work in the settings filter and in the comparison, like any other key. A row of yours has an **edit** button instead of **hide**. In the edit you can change the time, the key and the value. A key name that you have not used yet renames all your rows under the old name. The name of another of your keys moves only that row. The trash button deletes the row after you confirm it. You cannot use a key that Illuminate logs itself, and you cannot edit the rows that Illuminate logged.
- Stores a short hash (`[sha256:...]`) in place of each secret-looking value, so a change shows but the value does not.

**History**

- Keeps one row per second for 30 days, one per 5 seconds for 90 days, and one per minute, 10 minutes and hour with no limit. Keeps the power estimate with no limit, and its component breakdown for 30 days. Charts read the coarsest table that still gives about 700 points, so long ranges load in milliseconds.
- Throughput percentiles stay within 0.5% on ranges of any length.

## Dashboard tabs

The top bar holds the tabs, the time range button, **Filters**, the server menu and the status. The server menu shows with two or more servers. In a narrow window, the tabs move to their own line and can scroll sideways. A small status shows only its dot. Point at the dot to read the text.

The images show parts of each tab, from one host with a Radiance server and two GPUs. The Tokens and Analysis images cover 30 days, and the others cover one hour. Each section links to an image of the full page.

### Overview

The tiles show the latest values. The totals below them count new input, cached input and output tokens for requests that finished in the selected range. Cached input is the part of the prompts that the server reused, so it did not compute it again. Input without cache data shows as unclassified. Each running request has a bar for its cached prompt, new prompt and output tokens.

![Overview tab: tiles, token totals and the bars of four running requests](images/overview.png)

The "System power" card splits the wall power by component. Here a smart plug measures the wall power. Without a meter, the card shows an estimate. It also shows the energy used and its cost.

![System power card: 444 W measured at the wall, split into CPU, two GPUs and everything else](images/power.png)

[Full Overview page](screenshots/Illuminate%20-%20Overview%20-%201h.png)

### Tokens

Open **Time range** in the top bar to pick a preset or enter local dates and times. In some window widths, the button shows only the selected range. Leave **To** blank to keep the end at the current time. Leave **From** blank to use the preset duration, or one hour if no preset applies.

Every history tab shares the same selection. You can choose **All time** or a custom range longer than 31 days on any of them. Settings keeps your selection when you return. For **All time**, the token averages start on the first day with matching requests.

To see everything from one engine version, choose **All time** and set **Filters → Engine version**.

When a server has several models, the top bar has a **Model** menu. **All models (average)** is the default: the charts average the readings of every model. Select a model to see only its tiles, charts and requests.

Overview and Tokens count all models unless you select one in the **Model** menu. The totals follow engine version, engine start and setting filters. They include every recorded request that finished in the range.

The charts use your browser's local time. Choose **Day**, **Week** or **Month** to group output tokens by request finish time. Weeks start on Monday. The arrows on **Daily output** move three months at a time. Hover over a square for the date and count.

The average and the busiest figure above the bars follow the same choice. For example, **Week** shows **Weekly average** and **Busiest week**, with the date of its Monday. The average divides the total by the number of bars. A week or month that is only partly in the range counts as a full bar.

**Peak hour** and **Peak weekday** show which hour of the day and day of the week had the most output across the range.

To estimate API cost, open **Set prices** under the model. Enter US dollars per million tokens for new input, cached input and output. Select **Save prices**. Illuminate uses these rates for the model's entire history across servers. It leaves unpriced models out of the estimate.

The tiles split the input into new and cached tokens. A "≈" marks a split that includes estimates. If no request has cache data, one tile shows all input.

**Cache reuse** compares cached and new input where Illuminate can tell them apart. Expand the coverage line to see how much input has measurements or estimates. For older Radiance requests, Illuminate first estimates reuse from prefill speed and time. Otherwise it uses the model's cumulative hit rate from the minute the request finished, when available.

API estimates use these cache estimates and charge unclassified tokens at the new input price. If a request lacks an input or output count, the totals include only the reported tokens.

![Tokens tab: token and cost tiles, output charts, cache reuse and the table by model](images/tokens.png)

[Full Tokens page](screenshots/Illuminate%20-%20Tokens%20-%2030d.png)

### Requests

This tab shows decode speed by context length, time to first token, and statistics for the finished requests. The table of finished requests and its CSV download are further down the page.

![Requests tab: scatter chart, first-token histogram and statistics table](images/requests.png)

[Full Requests page](screenshots/Illuminate%20-%20Requests%20-%201h.png)

### Performance

The line in each chart is the mean, and the band is the minimum to maximum. The first two charts also show the number of running requests on the right axis.

A dashed vertical line in a chart marks an engine start. Orange is an upgrade, cyan is a config change, and purple is a restart or the first start seen. Point at a line to see its name and time. The tooltip also shows the version, the old and new version for an upgrade, and the changed settings.

![Performance tab: decode, prefill, scheduled prefill and decode step charts](images/performance.png)

"Throughput by running requests" shows the engine's total speed at each number of running requests. The small line under a value is the speed for each request. The Overview and Analysis tabs show this table too.

![Throughput by running requests: mean, P95 and peak speed for 1 to 6 running requests](images/throughput.png)

[Full Performance page](screenshots/Illuminate%20-%20Performance%20-%201h.png)

### Memory

This tab charts KV cache use. For a mixture-of-experts model, it also shows how much of each layer is resident and a map of the experts by tier.

![Memory tab: expert residency by layer and the expert tier map](images/memory.png)

[Full Memory page](screenshots/Illuminate%20-%20Memory%20-%201h.png)

### Hardware

Each GPU sensor has a chart with one line per card. The interconnect rates, CPU power and board sensors are further down the page.

![Hardware tab: board power and three temperature charts for two GPUs](images/hardware.png)

[Full Hardware page](screenshots/Illuminate%20-%20Hardware%20-%201h.png)

### Analysis

This tab compares speed by engine version and by the values of one setting. It also holds the engine history, the settings log and the versions of the configuration file.

"Compare one setting" has one row for each value that the setting held in the range. Wall power has one column for the time when the engine worked and one for idle time. Tokens per joule counts only the working time. Time from before you chose a power meter uses the estimate, and a "≈" marks those values when the table holds both. The estimate can be some watts off, so compare a marked value with a measured one carefully. Different loads still affect it, because several requests at once usually use energy better than one. To compare at equal load, set the concurrency filter and compare speed and working power. Tokens per joule is then empty, because one request can run at several levels.

![Analysis tab: the Compare one setting table for four engine starts](images/compare.png)

"Settings changes" lists each logged change, newest first.

![Analysis tab: the Settings changes table](images/settings-log.png)

[Full Analysis page](screenshots/Illuminate%20-%20Analysis%20-%2030d.png)

### Settings

This tab shows the state of each collector and holds the power and chart settings.

![Settings tab: collector status, engine, system power from a smart plug and chart ranges](images/settings.png)

[Full Settings page](screenshots/Illuminate%20-%20Settings.png)

## Resource use

This is one `docker stats` reading of the Illuminate container. The host has an AMD Ryzen 9 5900X CPU (12 cores, 24 threads) and ran one Radiance server and two GPUs.

![docker stats output for the illuminate container](screenshots/Illuminate%20-%20Docker%20Stats%20-%207d.png)

| Measure | Reading |
| --- | --- |
| CPU | 1.47% |
| Memory | 50.02 MiB |
| Block I/O since the container started | 11.1 MB read, 27.4 MB written |
| Processes and threads | 9 |

Docker counts 100% as one CPU thread, so 1.47% is about 0.06% of this CPU. Network I/O shows 0 B because the container uses the host's network, which Docker does not count per container. The reading is a single moment, not an average. Use changes with the number of servers and with open dashboards.

## Quick start

You need Git and Docker with the Compose plugin on the Linux host that runs your inference servers. You also need the address of each server and its API key, if it has one. The servers can be off during the install.

1. On the host, run this command as your normal user. It clones the project into a new folder, `Illuminate`:

   ```sh
   git clone https://github.com/Cotyledon-Labs/Illuminate.git && Illuminate/setup.sh
   ```

2. On the first run, answer the questions: the type, URL and name of each server, and its key if it needs one.
3. Open the address that the script prints. It is the address of the host on your network, with port 8001.

The script does these steps:

1. It creates `.env` from `.env.example`. Only its owner can read `.env`.
2. It creates the data folder (`~/illuminate-data` by default). If the folder has no `servers.json`, it writes one from your answers.
3. It checks which optional hardware the host has and writes `compose.override.yaml` for it, in the data folder.
4. It runs `docker compose up -d --build` and waits until the container is healthy.

The script asks for `sudo` only when your user cannot reach Docker or cannot create the data folder. After you change `.env` or the hardware, run `./setup.sh` again. With `--no-start`, it writes the configuration but does not start the container.

To do it by hand, copy `.env.example` to `.env`, write `servers.json` in the data folder, put each key in `.env`, and run `docker compose up -d --build`.

**The dashboard has no login by default** (see [Login](#login)). By default it listens on all interfaces but answers only the host and computers on a private network: 10.x, 172.16 to 172.31, 192.168.x, link-local and IPv6 fc00::/7. Any other address gets HTTP 403. Tailscale addresses (100.64.x) count as outside.

To open the dashboard to any address, set `LAN_ONLY=0` in `.env`, and only behind a firewall. To limit it to the host, set `BIND=127.0.0.1`.

### Update

In the project folder (the one with `setup.sh`), run:

```sh
git pull && ./setup.sh
```

The `main` branch holds the newest version. If you cloned a tag, `git pull` does not work. Choose the new tag instead, for example `v1.1.0`:

```sh
git fetch --tags && git checkout v1.1.0 && ./setup.sh
```

To follow the newest version from then on, run `git checkout main && git pull`, then `./setup.sh`.

Your history, `servers.json` and keys are in `~/illuminate-data` by default, outside the project folder. If they are in `data/` inside it, `git pull` does not touch them. Move `data/` out before you delete or replace the folder.

The first start of a version that tracks GPUs by their unique ID moves the older GPU history from the PCI address to the card that is in that slot. An older version does not show the moved history, so copy the data folder first if you may go back. See [internals.md](internals.md#gpus).

## HTTPS

The dashboard serves plain HTTP by default.

To turn on HTTPS with a self-signed certificate:

1. Set `HTTPS=1` in `.env`.
2. Run `./setup.sh`.
3. Open the dashboard. The browser warns that the connection is not private. Choose to continue.

Illuminate makes the certificate once and keeps it in `tls/` in the data folder.

To use a certificate that your browsers trust instead:

1. Put the certificate and key PEM files in the data folder, for example in `tls/`. The container can read only that folder.
2. Set `TLS_CERT=tls/cert.pem` and `TLS_KEY=tls/key.pem` in `.env`.
3. Run `./setup.sh`.

With HTTPS on, the same port redirects plain HTTP requests to HTTPS. The certificate is read at start. After you renew it, run `docker restart illuminate`.

## Login

The login is off by default. Set `AUTH_USER` and `AUTH_PASSWORD` in `.env`, then run `./setup.sh`. The browser then asks for both.

Three wrong passwords in a row lock that IP address out for 5 minutes. A restart clears the lock.

Without HTTPS, the password crosses the network as plain text, so anyone who captures the traffic can read it.

**This login is no more secure than a locked screen door.** It only keeps out honest people and the mildly curious. Do not rely on it to put the dashboard on the internet.

## API

The page gets all its data over HTTP, and scripts can use the same routes.

| Route                                      | Returns                |
| ------------------------------------------ | ---------------------- |
| `GET /api/servers`                         | The configured servers |
| `GET /api/now`                             | The latest live values |
| `GET /api/dashboard?tab=Overview&hours=24` | The data of one tab    |
| `GET /api/requests`                        | Finished requests      |
| `GET /api/raw`                             | Raw samples            |
| `GET /export`                              | Requests as CSV        |

Add `server=<id>` to choose a server other than the first one. Add `model=<id>` to choose a model. Without it, `/api/live`, `/api/experts` and `/api/kv` cover every loaded model, and the stored data comes from the model that finished a request last.

With a login set, send the password as a token:

```sh
curl -H "Authorization: Bearer $AUTH_PASSWORD" http://host:8001/api/now
```

With a self-signed certificate, use `https://` and add `-k`. A wrong token counts as a wrong password.

## Configure

### servers.json

`servers.json` in the data folder lists the servers to read. [servers.example.json](../servers.example.json) has one entry for each type. Its ports are examples: use the port that each server listens on. Each entry has these fields:

| Field         | Meaning                                                                                                                                                                                                                                                                                                                                                                                                                  |
| ------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `id`          | Name of the server: lower-case letters, digits and `-`. Its readings go to `<id>.db` in the data folder.                                                                                                                                                                                                                                                                                                                 |
| `type`        | `radiance`, `llamacpp`, `ollama`, `strata` or `basalt`.                                                                                                                                                                                                                                                                                                                                                                  |
| `url`         | Base URL. The container shares the host network, so `http://127.0.0.1:<port>` reaches a server on the host.                                                                                                                                                                                                                                                                                                              |
| `api_key_env` | Optional. The name of the variable in `.env` that holds the key, for example `RADIANCE_API_KEY`. Keys never go in `servers.json`.                                                                                                                                                                                                                                                                                        |
| `local`       | Optional, default `true`. Set `false` for a server on another machine. It then has no Hardware tab.                                                                                                                                                                                                                                                                                                                      |
| `options`     | Optional. `interval_s` is the poll interval in seconds, from 0.05 to 10 (default 0.5, 2 for Ollama and 0.2 for Radiance). Each poll reads only what changes fast. The version, settings and model list are read every 5 seconds. `model` picks the model of every Basalt request. `config_file` is the host path of the server's configuration file, for when the automatic search fails. |

Illuminate does not start without `servers.json`. At most one entry can have the type `radiance`. A mistake in the file stops Illuminate at start with a message that names the entry.

llama.cpp needs the `--metrics` option for the rate charts. Its slot table shows unless it started with `--no-slots`.

### Names on your network

The `url` of a server and the address of a power meter can hold a name, such as `http://gpubox.local:8000` or `http://gpubox.lan:8000`. Illuminate looks up the name from its own host, not from your browser.

- **`name.local`**: Illuminate asks the network with multicast DNS (mDNS). Without an answer, it asks the host's DNS server.
- **Any other name**, such as `gpubox.lan` or `gpu.corp.local`: the host's DNS server must know it.

For mDNS, the container must use the host's network, as in `compose.yaml`. If the host and the device are on different VLANs, your router must pass mDNS between them. If the host has a firewall, it must accept UDP replies from port 5353.

### .env

| Variable                     | Default             | Meaning                                                                                                                                                                                                                                           |
| ---------------------------- | ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `<ID>_API_KEY`               | none                | The key of one server. The `api_key_env` field names it.                                                                                                                                                                                          |
| `ILLUMINATE_DATA`            | `~/illuminate-data` | Host folder for the databases and `servers.json`. The container sees it as `/var/lib/illuminate`.                                                                                                                                                 |
| `SETTINGS_LOG_DIR`           | none                | Optional host folder with configuration files, for the case that Illuminate cannot find them by itself (see [Settings log by server type](#settings-log-by-server-type)). A parent folder works. `setup.sh` mounts it read-only at the same path. |
| `BIND`, `PORT`               | `0.0.0.0`, `8001`   | Address of the dashboard.                                                                                                                                                                                                                         |
| `LAN_ONLY`                   | `1`                 | `1`: answer only the host and private networks. `0`: answer any address.                                                                                                                                                                          |
| `HTTPS`                      | off                 | `1`: serve HTTPS. See [HTTPS](#https).                                                                                                                                                                                                            |
| `TLS_CERT`, `TLS_KEY`        | empty               | Your own certificate and key (PEM). With both set, HTTPS is on unless `HTTPS=0`.                                                                                                                                                                  |
| `AUTH_USER`, `AUTH_PASSWORD` | empty               | A login. The password is also the API token. See [Login](#login).                                                                                                                                                                                 |

`setup.sh` takes `ILLUMINATE_DATA` from the shell, else from `.env`. Without either, it uses `./data` if that folder already holds an install, else `~/illuminate-data`. It writes the path to `.env`.

It keeps a copy of `.env` in the data folder. In a new copy of the project folder, it restores each value that `.env` does not set. To remove a value, remove it from both files.

The container reads both files, and the copy in the data folder wins. After you edit `.env`, run `./setup.sh` again.

It also writes `compose.override.yaml` (the host's hardware) to the data folder, and `compose.yaml` includes it. Run `./setup.sh --no-start` once before the first `docker compose up`.

The Settings tab holds the rest: the wall power source, power estimate inputs, electricity price, chart ranges and version labels. One Save button at the bottom right saves only the fields that you changed. The wall power source is the estimate, or a sensor that measures the whole system. With a sensor, "Everything else" is its reading less the CPU and GPU power.

### Power meter on the network

A smart plug that feeds the whole computer can give the wall power. Illuminate asks it every second. You need the plug's address on your network, and its password if you set one.

1. Open the **Settings** tab. Under **System power**, set **Wall power source** to **Meter on the network (smart plug)**.
2. Select the kind of meter. For a Shelly plug of generation 2 or later (Gen4 too), enter only its IP address or its name, such as `plug.local`. For another meter, enter the full URL that returns its readings as JSON.
3. Select the login. A Shelly plug with a password uses **User and password (digest)** with the user `admin`.
4. Select **Test connection**. The page shows the reply of the meter and lists each number in it.
5. Select the field and the unit of the current power. For a Shelly plug these are already `apower` and W.
6. Optional: select the field and the unit of the total energy. For a Shelly plug these are already `aenergy › total` and Wh.
7. Select **Save**.

A meter name follows the same rules as a server name. See [Names on your network](#names-on-your-network). If the name does not work, enter the IP address and reserve it in your router.

From then on the meter's reading is the wall power. If the meter does not answer, the wall power is empty for that time. Illuminate does not fill the gap with the estimate. While a meter is selected, Illuminate makes no estimate, and the Settings tab hides its inputs.

With a total energy field, the System power card shows two figures for the selected range: the meter's own counter and the sum of its readings. Both cover the same seconds, so a difference shows that Illuminate misses readings. The comparison starts when you add the meter. It never changes older history. It skips the time when Illuminate or the meter was off, and it starts again when the counter resets.

Illuminate stores the password or token without encryption in `history.db`. It never sends it to the page, and it does not reuse it for another address. Anyone who can open the dashboard can make Illuminate request a URL with **Test connection** and read a JSON reply. Set a [login](#login) if you do not trust everyone on the network.

### Settings log by server type

The GPU and CPU settings come from the host, so every server has them. Illuminate finds the process of a server by its command line. If you run several servers of one type, it takes the one whose `--port` matches the `url`. The rest comes from the server's process and files:

| Type       | Process it looks for                          | Configuration file                                                               | Environment variables it logs |
| ---------- | --------------------------------------------- | -------------------------------------------------------------------------------- | ----------------------------- |
| `radiance` | a command line with `--config` and "radiance" | the YAML file of `--config`, and the chat templates it names                     | none                          |
| `llamacpp` | `llama-server`                                | the INI file of `--models-preset`, if you use it                                 | `LLAMA_*`, `GGML_*`           |
| `ollama`   | `ollama serve`                                | none                                                                             | `OLLAMA_*`                    |
| `strata`   | `server.py --engine strata`                   | the JSON file of `--config`, and `strata-<model>.shared-settings.json` beside it | `STRATA_*`                    |
| `basalt`   | `basalt serve`                                | the JSON file of `--config`                                                      | `BASALT_*`                    |

Every type also logs the command line and the Docker container, and the variables `CUDA_VISIBLE_DEVICES` and `HIP_VISIBLE_DEVICES` (except Radiance). Illuminate stores a short hash (`[sha256:...]`) in place of the value of a secret-looking name or key. Nobody can work back from the hash to a strong API key, but someone can test guesses against it for a weak password.

For llama.cpp, Ollama, Strata and Basalt, Illuminate finds the configuration file by itself. It reads the file through the server process's own view of the file system (`/proc/<pid>/root`). That needs no mount and no path, for a server in Docker or outside it. This needs the `pid: host` and `SYS_PTRACE` settings that `compose.yaml` already has. If Illuminate cannot open a file, the Settings tab shows a message under Collector status. Then set `options.config_file` to the host path of the file and put its folder under `SETTINGS_LOG_DIR`.

Radiance works the same way. Illuminate reads its configuration file and chat templates through the process's file system. It reads the Docker image and the compose file name from Docker's record of the container, `/var/lib/docker/containers/<id>/config.v2.json`, through the host's file system at `/proc/1/root`. If you mount the compose folder with `SETTINGS_LOG_DIR`, Illuminate reads the image from the compose file instead.

A server on another machine (`local: false`) has no host settings.

### What the container reads

`compose.yaml` shares the host's network and process list, because Illuminate measures the host. `setup.sh` turns on the optional rows when it finds the hardware or the setting.

| Data                                                                      | What it needs                                                                               | Compose setting                        |
| ------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------- | -------------------------------------- |
| Server readings                                                           | Each server at its `url`                                                                    | `network_mode: host`                   |
| CPU power (RAPL)                                                          | Root, and Docker's mask on `/sys/devices/virtual/powercap` removed                          | `user: root`, `systempaths=unconfined` |
| AMD and Intel GPU data                                                    | `/sys`, which Docker mounts read-only                                                       | none                                   |
| Command line, container and environment of each server (settings log)     | The host's process list, and permission to read the server process's mounts and environment | `pid: host`, `SYS_PTRACE`              |
| Configuration file of llama.cpp, Ollama, Strata and Basalt (settings log) | The server process's file system, through `/proc`                                           | `pid: host`, `SYS_PTRACE`              |
| Radiance image and compose file (settings log)                            | Docker's container record, in the host's `/var/lib/docker`, through `/proc/1/root`          | `pid: host`, `SYS_PTRACE`              |
| A file that those routes cannot reach                                     | `SETTINGS_LOG_DIR` in `.env`                                                                | a `volumes` entry                      |
| Board sensors (IPMI)                                                      | `/dev/ipmi0` on the host                                                                    | a `devices` entry                      |
| NVIDIA GPU data                                                           | `nvidia-smi` from the NVIDIA Container Toolkit                                              | `gpus: all`                            |

Docker Desktop on macOS or Windows runs Linux in a virtual machine, so it reads the virtual machine, not your host. Do not expect CPU, GPU or BMC data there.

### CPU power permission

Since Linux 5.10, only root can read the RAPL `energy_uj` files. If Illuminate cannot read them, the dashboard has no CPU power and no wall estimate. The Settings tab then shows "Permission denied" under Collector status.

`compose.yaml` runs the container as root and sets `systempaths=unconfined`. On a host with AppArmor, Docker's default profile can still block the read. It also blocks the settings log from reading the files of the servers (`/proc/<pid>/root`, the environment). `setup.sh` then adds `security_opt: apparmor=unconfined` to `compose.override.yaml` in the data folder, also on a host without RAPL counters. If you start Compose by hand on such a host, add that line yourself.

Readable energy counters expose a power side channel (CVE-2020-8694). Do not remove these limits on a host that runs untrusted containers.

## Development

Run from source with Python 3.9 or later. Illuminate reads `servers.json` from the folder of the database, so make a scratch folder with both files:

```sh
mkdir scratch && cp servers.example.json scratch/servers.json
DB=scratch/history.db python3 -m illuminate
```

Edit `scratch/servers.json` first so that it lists only servers you run. The dashboard is at `http://127.0.0.1:8001`.

Run the tests:

```sh
python3 -m unittest discover -s tests
npm test        # browser code, needs Node 22 or later
```

Check coverage. Each file must reach 90% of lines and branches:

```sh
pip install 'coverage[toml]'
python3 -m coverage run -m unittest discover -s tests
python3 -m coverage json -o coverage.json && python3 scripts/coverage_gate.py coverage.json
npm run coverage
```

[internals.md](internals.md) explains the storage tiers, the engine poll and the dashboard code. [illuminate/adapters/README.md](../illuminate/adapters/README.md) explains how to add a server type. [illuminate/meters/README.md](../illuminate/meters/README.md) explains how to add a kind of power meter.

## Known limits

- Illuminate ran live only with Radiance, on one Linux host with two AMD GPUs. The other server types, Intel and NVIDIA GPUs, and servers on another machine are untested on real systems. Support for the other server types follows their source code, and support for the other GPUs follows driver documentation.
- Illuminate is built to run on the same host as its servers. A server on another machine gives only the readings that come over HTTP.
- What a tab shows depends on what the server reports. For example, llama.cpp needs `--metrics` for rates and queue depth, and only Radiance and Basalt report KV cache use. Ollama reports only its models and the memory each holds, so most of its tabs stay hidden.
- Rates for the servers other than Radiance are averages between two polls (0.5 seconds by default). A finished request that Illuminate sees from a slot has a time to first token only if a poll caught the first token. Its speed counts only the tokens after that poll, and a request seen once has no speed.
- The wall power estimate models the motherboard, RAM, NVMe, network and fans. Without a power meter, Illuminate measures only CPU and GPU power. The default watts come from one server with a wall meter, so another computer can differ. Change them in the Settings tab. New defaults apply to new samples only.
- Support for Shelly plugs follows Shelly's API documentation. It is not tested on a real plug yet.
- With **All models (average)**, the tiles show total running requests, waiting requests and KV cache use. They average the hit rates, and the speeds of the models that are working. The expert residency and link counters show one model. Wall power and CPU power are host totals.
