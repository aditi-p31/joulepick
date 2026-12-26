# How much energy fell inside a phase or request?

Use `joulepick windows` (JoulePick 0.4.0 or later) to match a saved meter log to request times. It runs offline, requires no model or power meter, and writes one JSON report to standard output. Only the selected meter channels are in scope. The readings include idle draw and unrelated activity on those channels.

For energy per solved task and model selection, use [own-tasks](own-tasks.md). This audit leaves that report and the paper's calculations unchanged.

## Try it without installing anything

In a trusted source checkout, from the repository root, run this with Python 3.9 or newer in a POSIX shell.

```sh
PYTHONPATH=src python3 -BS -m joulepick windows examples/windows/power.jsonl examples/windows/phases.jsonl --meter power --max-gap-ms 110
```

The synthetic trace should give 36 J in total and an estimate for each of the two phases. With JoulePick 0.4.0 or later installed, you can run the same example from the repository root with `joulepick windows examples/windows/power.jsonl examples/windows/phases.jsonl --meter power --max-gap-ms 110`.

## Try two synthetic traces

From a source checkout with its matching CLI installed, run these commands in [examples/windows](../examples/windows/).

```sh
joulepick windows power.jsonl phases.jsonl --meter power --max-gap-ms 110
```

A constant 36 W over one second gives 36 J. The 370 ms prefill gets 13.32 J and the following decode gets 22.68 J. Counting a full 100 ms interval on one side of the boundary would put the prefill at 10.8 or 14.4 J depending on the sampling clock.

If the device changes power during the crossing interval, its mean alone cannot recover the split. The prefill's `boundary_range_j` runs from 10.8 to 14.4 J. Its low end counts only complete intervals. Its high end adds all the energy in intervals touching the edges. This is an allocation range for nonnegative power under the recorded readings. It does not cover sensor error, timing error or uncertainty about other work.

```sh
joulepick windows counter.jsonl requests.jsonl --meter counter --max-gap-ms 1000
```

Requests A and B overlap for one second. Each separate window contains 250 J, but adding those numbers counts the shared 150 J twice. The report gives `union_j` of 350 J, `with_estimate` of 0 out of 2 windows and a null estimate for each request. Exit status 1 is expected here. Run the requests separately if you need individual estimates.

## When a short phase has too little support

A timestamp inside a phase does not imply a complete measurement interval. For example, if readings arrive at 0, 100 and 200 ms, the phase from 80 to 135 ms contains one timestamp and no complete interval. Both readings used in the estimate would span the phase boundary.

Use `--min-whole-intervals 1` to withhold individual estimates based entirely on interpolation. A larger integer requires more complete intervals. To try it on the synthetic trace, require four intervals.

```sh
joulepick windows power.jsonl phases.jsonl --meter power --max-gap-ms 110 --min-whole-intervals 4
```

The 370 ms phase contains three complete intervals. Its `energy_j` is null with `reason` set to `insufficient_intervals`. Its counts and allocation range are still available. The decode estimate remains 22.68 J. The total `union_j` stays 36 J and the command exits 1. The rule applies **only to individual rows**. The union has the same interpolation assumptions as before, even for a single short window. A threshold of zero is the default. No interval count alone guarantees an accurate phase split.

## Use your own data

Use one meter and one shared clock in seconds. Record one JSON object per line, with the meter running before and after the windows. Choose the maximum acceptable gap in milliseconds based on the meter and the resolution you need. A larger permitted gap allows more interpolation.

| `--meter` | Input row | Meaning |
| --- | --- | --- |
| `power` | `{"t":1.2,"w":36}` | Mean watts from the preceding timestamp until `t`. Instantaneous power readings do not have this meaning. |
| `point` | `{"t":1.2,"w":36}` | Power in watts at the instant `t`. The estimate follows straight lines between successive points. |
| `counter` | `{"t":1.2,"e_mj":92000}` | Monotonic cumulative integer millijoules, such as a JoulePick NVML log. |
| `macmon` | Raw `macmon pipe` JSON with offset-aware `timestamp`, `cpu_power`, `gpu_power`, `ram_power` | CPU, GPU and memory estimates. Excludes the Neural Engine. Uses consecutive publication times as approximate interval boundaries. |

For `power`, `macmon` and `counter`, the first sample establishes a time or counter origin. For later samples, the estimate assumes uniform power within each interval and uses only the fraction intersecting the window. Meters with slower internal counter updates can shift energy between intervals even if the polling clock is regular.

### Point samples and interval means

Check what your meter reports before choosing a mode. For example,
[NVIDIA documents separate instantaneous and average power fields](https://docs.nvidia.com/deploy/nvidia-smi/index.html).
Polling a rolling average every 100 ms does not make it the mean of that 100 ms interval.
If the sensor timing or averaging window is unknown, verify it before estimating short phases.

For `--meter point`, include samples on both sides of the request. JoulePick interpolates
power at the request boundaries and integrates the clipped line segments. It never extrapolates.
For example, consider these two lines in `readings.jsonl`.

```json
{"t":0,"w":0}
{"t":1,"w":40}
```

Put `{"task_id":"first","start_s":0,"end_s":0.25}` in `first.jsonl`.

```sh
joulepick windows readings.jsonl first.jsonl --meter point --max-gap-ms 1000
```

Under the linear assumption, the first quarter second uses 1.25 J.
If the second value is instead a mean of 40 W over the whole preceding second,
`--meter power` estimates 10 J for the same window. With point samples,
`boundary_range_j` is null because the readings give no measured interval totals.
A spike between readings can be missed entirely. A phase with zero whole intervals
can still get an estimate unless you require `--min-whole-intervals 1`.

### Window records

Give each window a unique, non-sensitive `task_id` and two endpoints.

```json
{"task_id":"prefill","start_s":0.0,"end_s":0.37}
{"task_id":"decode","start_s":0.37,"end_s":1.0}
```

You may instead supply one JoulePick metrics file with `task_id`, `ts` (the end), and `wall_s` (duration). Keep the original absolute clock when combining metrics with a macmon log. Do not mix epoch and monotonic timestamps. A rounded duration can produce a small apparent overlap. Treat that as a prompt to check the original times. The audit uses supplied times as written.

The report includes task IDs. It omits unrelated fields, raw meter samples, prompts and paths. Review the IDs before sharing.

## Read the report

- `windows` counts requests or phases. `with_estimate` counts those that have a number. Keep a missing `energy_j` as null. Never average only reported values without also reporting coverage.
- `union_j` counts all requested periods once and excludes gaps between them. An unmeasured period can make this total unavailable even when some individual windows are usable.
- `whole_intervals` and `partial_intervals` show how much support a window has. A short phase with no whole interval depends entirely on the interpolation assumption.
- `zero_throughout` lists macmon rails with no positive observation after the initial timestamp. An idle rail and an unavailable counter can look alike. Confirm readings under a known load on your platform before comparing results. See [macmon's power source notes](https://github.com/vladkens/macmon/blob/v0.12.3/readme.md#power-sources-and-macos-27).

| Exit | Meaning |
| --- | --- |
| 0 | Every supplied window has an estimate. This alone does not validate the measurement. |
| 1 | At least one estimate was withheld. Check `reason` for `overlap`, `outside_log`, `sampling_gap`, `counter_unchanged` or `insufficient_intervals`. |
| 2 | The input or command was invalid. Fix the indicated issue before retrying. |

An absent sample may leave a long gap. A malformed row, a missing required rail, duplicate keys or timestamps, a decreasing counter, or a log with all three macmon channels zero throughout stops the audit. A valid zero in an interval-power log remains zero. An unchanged cumulative counter can mean the update has not arrived yet, so the window is withheld.
