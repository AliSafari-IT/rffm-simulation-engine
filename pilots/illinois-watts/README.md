# Pilot: Illinois River, Siloam Springs to Watts

A first SFINCS model of a real river, made only from public data. It simulates the flood of 5 May 2022 on the 15 km of
river from Siloam Springs (Arkansas) past Watts (Oklahoma), and compares the levels with the USGS gauges at Lake Frances
and Watts. A second, smaller flood of 6 April 2025 checks what was learned from the first.

The measured flow at Siloam Springs goes in through `rffm-flood`'s own code, the way WetSpa flow will later. So this
tests the flood model and the link, not WetSpa.

## Run it

You need Docker, and about 5 minutes on one core.

```bash
pip install -e ".[pilots]"
cd pilots/illinois-watts
python fetch.py data
python pilot.py data runs/base
python plot.py data runs/base runs/base/result.png
```

Add `--flood 2025-04` to the last two commands for the second flood. `python pilot.py --help` lists what can be changed.
Every run needs a new folder and ends with `scores.json`.

## Result

Largest level as simulated minus measured in m, and in brackets the typical error over the whole flood (RMSE), with
20 m cells:

| Woods | Flood | Lake Frances | Watts |
|---|---|---|---|
| n = 0.16, the published value | May 2022 | +0.23 (0.43) | +0.53 (0.72) |
| n = 0.16, the published value | April 2025 | +0.24 (0.45) | +0.56 (0.80) |
| n = 0.10 | May 2022 | −0.22 (0.41) | +0.12 (0.47) |
| n = 0.10 | April 2025 | +0.04 (0.45) | +0.30 (0.54) |

- The flood of April 2025 is less than a third as large: 784 m³/s at Siloam Springs, against 2625. Nothing was changed
  between the floods. The value 0.10 was found on the flood of May 2022, so April 2025 is the fairer test of it.
- The peaks come ½ to 1¼ hours late. The largest flow at Watts is 2 to 6 % too high.
- The default stays at 0.16, the published value. Use `--trees 0.10` for the better one.
- Cells of 10 m change little (with n = 0.16: +0.36 and +0.50 m in May 2022, +0.28 and +0.53 m in April 2025), but take
  several times as long. That is why 20 m is the default.

## Detail inside the cells

SFINCS can take the ground and the roughness inside its cells into account (its "subgrid" tables, made here with
HydroMT-SFINCS from the 2 m maps). The first version of this pilot had one height per cell, and Watts was much too high.

The river bed was suspected first, but it is not the main cause. USGS measured the wet area of the river at the bridge
of Watts many times, and the area in the model is only a little smaller at the same level (for example 281 m² against
291 to 345 m² at about 277 m).

The cause was the resistance of the cells. At the end of the flood of 2022 the simulated slope of the water should drive
about 1.6 times the flow of the model with 10 m cells, and 1.9 times with 20 m cells, by Manning's formula with the same
bed and roughness. A winding river 50 m wide has edges of cells across its way, and these hold the water back. With the
detail inside 20 m cells the factor is 1.3, so a part of the problem is left.

`--one-height` turns the detail off. With it and n = 0.16, 10 m cells gave +0.64 and +0.68 m in May 2022, and +0.52 and
+0.81 m in April 2025. With n = 0.10 they gave +0.17 and +0.23 m, and +0.34 and +0.58 m.

## What the peaks depend on

These runs of the flood of May 2022 were made with one height per cell. They show which choices matter, not the best
levels.

Simulated minus measured in m:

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

The roughness of the woods matters most.

## What went in

- Ground: USGS 1 m elevation maps, averaged to 2 m. Most is from the flight of March 2018, the Arkansas end from 2015.
- River bed: no survey was found. The maps show the water surface, and the bed is put 0.9 m below it. That is the median
  depth that USGS measured at Siloam Springs at the flow of the days of the flight.
- Roughness (Manning's n): channel 0.035, open land 0.05, woods 0.16, from the HEC-RAS model that FEMA published for
  this river. Where the woods are comes from ESA WorldCover 2021.
- Flow and levels: USGS 07195430 (Siloam Springs), 07195495 (Lake Frances) and 07195500 (Watts).

## From rainfall to a flood map

`wetspa_model.py` makes the same model without a flow in it, for the common interface of the solvers. WetSpa then gives
the flow, from the [Illinois River example](https://rffm-wetspa.readthedocs.io/en/latest/_generated/example-basin.html):

```bash
python wetspa_model.py --help
```

This was tried on the flood of April 2004, the largest in the record of the example. The same flood was also run with
the measured flow at Siloam Springs, to see what the error of WetSpa does to the map:

| Flow at Siloam Springs | Peak there, m³/s | Flooded area, km² | Deepest water, m | Level at Lake Frances, m | Level at Watts, m |
|---|---|---|---|---|---|
| WetSpa | 686 | 6.94 | 6.9 | 280.05 | 278.84 |
| Measured | 1464 | 8.93 | 8.4 | 281.35 | 280.08 |

- The chain works, but WetSpa's peak is 53 % too low here. The map then shows 22 % less flooded area, and levels that
  are 1.2 to 1.3 m lower. So these maps are not forecasts, and they err to the unsafe side.
- The total water is only 5 % less with WetSpa. The error is in the height of the peak.
- With the measured flow, SFINCS gives a peak of 1312 m³/s at Watts. The hourly record there says 981. The reason is not
  known, and levels were not measured in the tables of the example. So this flood does not test SFINCS itself.
- The ground is from 2015 and 2018, not from 2004. The area includes the river itself.

## Three solvers compared

`lisflood.py` and `hecras.py` make the same reach for LISFLOOD-FP (2D) and HEC-RAS (1D), and judge them like SFINCS.
[Which flood solver for what](../../docs/adr/0001-flood-solvers.md) has the results and what follows from them.

1. Get LISFLOOD-FP 8.3 from [Zenodo](https://zenodo.org/records/13121119), unpack it and build it:

   ```bash
   sudo apt install cmake g++ libnuma-dev libnetcdf-dev
   cmake -S LISFLOOD-FP-8.3/source -B build-lisflood
   cmake --build build-lisflood -j
   ```

2. Read the [terms of HEC-RAS](https://www.hec.usace.army.mil/software/terms_and_conditions.aspx). The option
   `--accept-hecras-terms` says that you accept them. Without it, HEC-RAS is left out. Its two containers need 10 GB.
3. Run everything, about 40 minutes on 4 cores:

   ```bash
   python compare.py data runs/compare --lisflood build-lisflood/lisflood --accept-hecras-terms
   ```

## Limits

- Two floods, one short stretch. Both floods were used to judge the woods, so a final test needs a third.
- Bridges are not in the model. Rain and side streams are left out, except in the run that adds them.
- The depth of the old lake behind the remains of Lake Frances dam is unknown. At low flow the simulated level there is
  up to 0.7 m too low, probably because the bed is also lowered at the remains of the dam, which hold the water up.
- Do not judge the model by the level at Siloam Springs. It lies close to the inflow, and the mapped water there is some
  tenths of a metre higher than the gauge gives for a similar flow. The reason is not known.
- The flow of a peak like this is uncertain in itself, because it comes from the measured level.
