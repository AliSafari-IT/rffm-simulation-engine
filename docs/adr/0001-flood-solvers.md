# Which flood solver for what

Decision record 1, 31 December 2026. Status: proposed. It answers
[issue 1](https://github.com/AliSafari-IT/rffm-simulation-engine/issues/1).

## Decision

| Use | Solver | Why |
|---|---|---|
| Flood maps in RFFM, from WetSpa's river flow or a measured one | **SFINCS** (2D) | It already runs through the common interface, it can use the detail of a 2 m map inside 20 m cells, and its levels are as good as those of the others. |
| A study of river levels by an engineer, or a quick check of a 2D result | **HEC-RAS** (1D), outside RFFM | It needs 2 seconds where the 2D models need minutes. But it gives no flood map on Linux, and its files for a run can only be made with its Windows program. |
| A second opinion on a 2D map, or a replacement if SFINCS cannot be used | **LISFLOOD-FP** (2D), as a script for now | Fully open source, one program, and simple text files. It gives nothing that SFINCS does not give for RFFM today. |

So RFFM keeps one flood solver. Adapters for LISFLOOD-FP and HEC-RAS
([issue 3](https://github.com/AliSafari-IT/rffm-simulation-engine/issues/3)) are not worth their upkeep now. The section
[When to look again](#when-to-look-again) says what would change that.

## The test

All three simulated the [pilot reach](../../pilots/illinois-watts/README.md) on the Illinois River, 15 km from Siloam
Springs past Watts, for the floods of May 2022 (peak 2625 m³/s) and April 2025 (784 m³/s). They got the same ground, river
bed, roughness, inflow and slope at the downstream edge. The same code compared them with the USGS gauges.

Versions: SFINCS 2.5.0, LISFLOOD-FP 8.3 (its "acceleration" solver on the processor, double precision) and HEC-RAS 7.0.1
(unsteady flow, 72 cross sections). SFINCS and LISFLOOD-FP used 35 314 cells of 20 m.

Largest level as simulated minus measured in m, and in brackets the typical error over the whole flood (RMSE):

| Woods | Flood | Solver | Lake Frances | Watts | Seconds |
|---|---|---|---|---|---|
| n = 0.16 | May 2022 | SFINCS | +0.23 (0.43) | +0.53 (0.72) | 203 |
| | | SFINCS, one height per cell | +0.67 (0.54) | +0.89 (1.33) | 161 |
| | | LISFLOOD-FP | −0.29 (0.49) | +0.48 (0.59) | 170 |
| | | HEC-RAS | −0.41 (0.55) | +0.37 (0.51) | 2 |
| | April 2025 | SFINCS | +0.24 (0.45) | +0.56 (0.80) | 136 |
| | | SFINCS, one height per cell | +0.59 (0.55) | +1.07 (1.55) | 110 |
| | | LISFLOOD-FP | −0.11 (0.47) | +0.42 (0.68) | 132 |
| | | HEC-RAS | −0.33 (0.30) | +0.07 (0.43) | 2 |
| n = 0.10 | May 2022 | SFINCS | −0.22 (0.41) | +0.12 (0.47) | 165 |
| | | SFINCS, one height per cell | +0.18 (0.34) | +0.45 (1.08) | 141 |
| | | LISFLOOD-FP | −0.64 (0.57) | +0.23 (0.46) | 159 |
| | | HEC-RAS | −0.75 (0.66) | +0.19 (0.45) | 2 |
| | April 2025 | SFINCS | +0.04 (0.45) | +0.30 (0.54) | 112 |
| | | SFINCS, one height per cell | +0.37 (0.43) | +0.83 (1.31) | 103 |
| | | LISFLOOD-FP | −0.25 (0.47) | +0.29 (0.55) | 109 |
| | | HEC-RAS | −0.50 (0.32) | −0.12 (0.30) | 2 |

The time is of the solver alone, on 4 threads of a cloud machine, one run at a time. The preparation of a run is not in
it. For HEC-RAS that takes about 20 seconds more, for its Windows program.

What this shows:

- **No solver is clearly the most accurate.** With the published roughness of the woods, 0.16, HEC-RAS has the smallest
  errors at Watts. With 0.10, SFINCS has the smallest errors of the peaks on average. The roughness changes the peaks
  by 0.1 to 0.5 m, about as much as the choice of the solver does.
- **The peaks come ½ to 1½ hours late at Watts in all three.** So the cause is probably in what they share, such as the
  roughness or the missing side streams, and not in a solver.
- **On the same simple cells, LISFLOOD-FP is better than SFINCS at Watts.** SFINCS catches up with the detail inside its
  cells. The LISFLOOD-FP model here does not have that. Its own way to do it, a channel narrower than a cell, does not
  fit a river 50 m wide in cells of 20 m.
- **The two 2D maps agree well for the large flood**, and less for the smaller one. Of the area that either of them
  floods, both flood 96 to 97 % in May 2022 (10.0 against 9.7 km² with n = 0.16) and 89 to 90 % in April 2025 (7.6
  against 6.8 km²). Both have one height per cell here.
- **The two 2D solvers are about equally fast** on an ordinary processor.

## Licences

| | Licence | What it means for RFFM |
|---|---|---|
| SFINCS | Source: GPL-3.0. The ready Docker image has [a licence of its own](https://download.deltares.nl/sfincs) | The owner of the computer turns it on. RFFM does not pass it on. |
| LISFLOOD-FP | GPL. The file in version 8.3 says version 3, [its Zenodo page](https://zenodo.org/records/13121119) says version 2 only | It may be used, changed and passed on with its source. Ask the authors which version holds before passing it on. |
| HEC-RAS | Free, not open source. [Terms of use](https://www.hec.usace.army.mil/software/terms_and_conditions.aspx) | It may be copied and passed on to people who accept the terms, but not changed or taken apart. There is no warranty, and the user indemnifies the makers. Everyone who runs it has to accept them. |

This is a summary by the developers, not legal advice.

## Running without a screen

| | SFINCS | LISFLOOD-FP | HEC-RAS |
|---|---|---|---|
| Linux | Docker image | Built from source with CMake, needs `libnuma` and `libnetcdf` | Solver only. The files for a run come from the Windows program, on Windows or under Wine |
| Input | `sfincs.inp` (text), binary grids, text series | `.par` (text), ESRI ASCII grids, `.bci` and `.bdy` for flows, `.stage` and `.gauge` for places | Text project: `.prj`, `.g01` geometry, `.u01` flow, `.p01` plan. From these the Windows program makes `.p01.tmp.hdf`, `.b01` and `.x01` |
| Output | NetCDF: `sfincs_map.nc`, `sfincs_his.nc` | ASCII grids (`.max`, `.wd`), text tables (`.stage`, `.discharge`, `.mass`) | HDF5: the results are added to the plan file |
| Automation | [HydroMT-SFINCS](https://github.com/Deltares/hydromt_sfincs), or write the files | Write the files | [ras-commander](https://github.com/gpt-cmdr/ras-commander), or the HEC-RAS Controller on Windows |
| Flood map | Yes | Yes | Not from the Linux solver. RAS Mapper makes it on Windows |
| Graphics card | Yes, NVIDIA, not tested here | Yes, NVIDIA, not tested here | Not tested here |

## Limits and risks

- One reach and two floods. The river bed is estimated, and bridges are left out, which HEC-RAS could model best.
- The cross sections of HEC-RAS were drawn by a script. An engineer would draw them with more care, so its real quality
  can be better than shown. The published roughness also comes from a HEC-RAS model of this river, which may help it.
- HEC-RAS was unstable at the old dam of Lake Frances, where the bed falls 3.4 m, with its usual method ("Finite
  Difference"). More cross sections and shorter time steps made it worse. Its "Finite Volume" method was stable, and
  gave the results above. So a new HEC-RAS model needs somebody to look at it.
- Only unsteady flow was run in HEC-RAS. A steady run gives the level of one flow and cannot show when the peak comes.
  2D flow in HEC-RAS was not tested.
- The two HEC-RAS containers are made by [the author of ras-commander](https://hub.docker.com/u/rascommander), not by
  HEC. The scripts pin their exact versions, but they could disappear.
- No ready package or official image of LISFLOOD-FP was found. We would have to build it and keep it up to date.
- RFFM depends on one flood solver, and on the image of Deltares. `lisflood.py` shows that the same model can be moved to
  LISFLOOD-FP, which limits that risk.

## When to look again

- RFFM has to pass a flood solver on to others, and the licence of the SFINCS image does not allow it.
- Engineers want to bring their own HEC-RAS models to RFFM.
- Bridges or weirs decide the levels at a place that matters.
- A computer with a graphics card runs the floods, and SFINCS turns out slower on it.

## Do it again

[The pilot](../../pilots/illinois-watts/README.md#three-solvers-compared) has the scripts and the steps.
