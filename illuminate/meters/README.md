# Power meters

A meter kind reads the power of the whole computer from a device on the network. Sensors in the computer itself (`hwmon`, such as a smart PSU) are not here: `hardware/hwmon.py` finds them.

| File | Contents |
|---|---|
| `__init__.py` | The list of kinds (`KINDS`), and the checks of the settings that the page sends. |
| `base.py` | `Meter`, the class that each kind extends, with `Reading` and `MeterError`. |
| `http.py` | A meter with a JSON API. The user picks the fields. Logins: basic, digest and bearer token. |
| `shelly.py` | The address path, login and fields of Shelly plugs, on top of `http.py`. |
| `reader.py` | The loop that asks the chosen meter each second, and `EnergyCheck`. |

## Add a kind

For a device with a JSON API:

1. Create a file with a subclass of `HttpMeter`. Set `type`, `label`, `default_path` and `defaults`, as `shelly.py` does.
2. Add the class to `KINDS` in `__init__.py`. The Settings form then lists it.
3. Add tests to `tests/test_meters.py` with a fake device. Do not call a real one.

For another connection, such as USB, subclass `Meter` and implement `read()`. The Settings form, `clean()` and the connection test (`fetch()`, called in `server.py`) assume a device with an address, so they need a change too.

## Energy check

`EnergyCheck` adds up three amounts over the same seconds: the change of the meter's counter, the energy of its readings and the energy of the modeled estimate. It keeps one row per minute in `meter_checks`. It adds nothing across a gap over 30 seconds, a counter that goes down or a change of meter. It never changes the stored readings.
