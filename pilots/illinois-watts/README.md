# Pilot: Illinois River, Siloam Springs to Watts

A first SFINCS model of a real river, made only from public data. It simulates the flood of 5 May 2022 on the 15 km of
river from Siloam Springs (Arkansas) past Watts (Oklahoma), and compares the levels with the USGS gauges at Lake Frances
and Watts. A second, smaller flood of 6 April 2025 checks what was learned from the first.

The measured flow at Siloam Springs goes in through `rffm-flood`'s own code, the way WetSpa flow will later. So this
tests the flood model and the link, not WetSpa.

## Run it

You need Docker, and about 20 minutes on 4 cores for 10 m cells (about 7 minutes on one core for 20 m cells).

```bash
pip install -e ".[pilots]"
cd pilots/illinois-watts
python fetch.py data
python pilot.py data runs/base
python plot.py data runs/base runs/base/result.png
```

Add `--flood 2025-04` to the last two commands for the second flood. `python pilot.py --help` lists what can be changed.
Every run needs a new folder and ends with `scores.json`.

## Result, May 2022

Largest level of the flood, in m above NAVD88, with 10 m cells and nothing tuned:

| Place | Measured | Simulated | Difference | Time |
|---|---|---|---|---|
| Lake Frances | 282.66 | 283.30 | +0.64 | 1 h late |
| Watts | 280.88 | 281.56 | +0.68 | 1¼ h late |
| Watts, flow in m³/s | 2384 | 2417 | +1 % | 1 h late |

After the peak the water also falls too slowly, most of all at Watts (up to 1.5 m too high).

What the peaks depend on, as simulated minus measured in m:

| Run | Cells | Lake Frances | Watts |
|---|---|---|---|
| Base | 10 m | +0.64 | +0.68 |
| Woods smoother, n = 0.10 instead of 0.16 | 10 m | +0.17 | +0.23 |
| Base | 20 m | +0.67 | +0.89 |
| Woods smoother, n = 0.10 | 20 m | +0.18 | +0.45 |
| Open land smoother, n = 0.035 instead of 0.05 | 20 m | +0.53 | +0.64 |
| Channel smoother, n = 0.030 instead of 0.035 | 20 m | +0.64 | +0.85 |
| River bed at the mapped water surface | 20 m | +0.80 | +1.01 |
| River bed 2 m below it instead of 0.9 m | 20 m | +0.50 | +0.76 |
| 11 % more water from side streams | 20 m | +0.95 | +1.15 |
| Steeper downstream edge, 0.0012 instead of 0.0008 | 20 m | +0.66 | +0.88 |

The roughness of the woods matters most. The value 0.10 fits this flood better, but it was tried on this same flood, so
it is no proof. That is why the second flood was run.

## Check with a second flood, April 2025

This flood is less than a third as large: 784 m³/s at Siloam Springs, against 2625. Nothing was changed between the two
floods. Largest level as simulated minus measured in m, and in brackets the typical error over the whole flood (RMSE),
with 10 m cells:

| Woods | Flood | Lake Frances | Watts |
|---|---|---|---|
| n = 0.16 | May 2022 | +0.64 (0.52) | +0.68 (1.01) |
| n = 0.16 | April 2025 | +0.52 (0.49) | +0.81 (1.15) |
| n = 0.10 | May 2022 | +0.17 (0.34) | +0.23 (0.74) |
| n = 0.10 | April 2025 | +0.34 (0.41) | +0.58 (0.90) |

- The value 0.10 is better in both floods and at both gauges, so the gain was not an accident of the first flood.
- It does not solve everything. At Watts the level is still too high, and it falls too slowly after the peak in both
  floods, while the flow there is about right. When the water is mostly in the channel, the woods cannot be the reason.
  The likely one is that the real channel carries more water than the one in the model, whose depth is a guess.
- The default stays at 0.16, the published value. Use `--trees 0.10` for the better one.

## What went in

- Ground: USGS 1 m elevation maps, averaged to 2 m. Most is from the flight of March 2018, the Arkansas end from 2015.
- River bed: no survey was found. The maps show the water surface, and the bed is put 0.9 m below it. That is the median
  depth that USGS measured at Siloam Springs at the flow of the days of the flight.
- Roughness (Manning's n): channel 0.035, open land 0.05, woods 0.16, from the HEC-RAS model that FEMA published for
  this river. Where the woods are comes from ESA WorldCover 2021.
- Flow and levels: USGS 07195430 (Siloam Springs), 07195495 (Lake Frances) and 07195500 (Watts).

## Limits

- Two floods, one short stretch. Both floods were used to judge the woods, so a final test needs a third.
- Bridges are not in the model. Rain and side streams are left out, except in the run that adds them.
- The depth of the old lake behind the remains of Lake Frances dam is unknown.
- Do not judge the model by the level at Siloam Springs. It lies close to the inflow, and the mapped water there is some
  tenths of a metre higher than the gauge gives for a similar flow. The reason is not known.
- The flow of a peak like this is uncertain in itself, because it comes from the measured level.
