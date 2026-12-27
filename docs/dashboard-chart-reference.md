# Dashboard chart and panel reference

This guide helps an operator choose a view, check the readings and explain an unexpected result. See [Dashboard operator guide](dashboard-operator.md) for the Studio workflow and reproducible checks.

## Choose a panel by the question

| Operator question | Start here | Verify before using it |
| --- | --- | --- |
| What is the latest reading? | Value, Gauge, Latest values or Value grid | Source identity, quality, timestamp, unit, scale and offset |
| Did a process change after an intervention? | Time series with the previous period, then Ad Hoc Trend | Clock, window, signs, sample times and coverage in both intervals |
| How far is a reading from its target? | Deviation chart | Reference source or constant, units, quality, pairing tolerance and denominator |
| Which states were observed? | State timeline or Interval Gantt | Dots, missing intervals, quality and event cadence |
| How do readings vary together? | XY scatter or Operating envelope | Role assignments, pairing tolerance, axes and declared limits |
| Which directions and magnitudes occur most? | Polar distribution | Zero bearing, rotation, angle unit, magnitude edges and the denominator |
| Which positive contributors dominate? | Pareto chart, Treemap hierarchy or Sankey flow | Compatible units, selected hierarchy, missing sources and aggregation |
| What changed across periods? | Pivot table or Calendar heatmap | Profile time zone, repeated hours and the aggregation method |
| Is there a repeated oscillation? | Frequency spectrum | Contiguous raw waveform, sampling rate, actual window and amplitude units |
| Is a process behaving differently? | SPC control chart, then Capability distribution if suitable | Control limits, specification limits, sampling and process assumptions |
| Where was the observation made? | Spatial overlay or Offline geomap | Explicit positions on the same local drawing and source identity |
| Which records explain a gap? | Event & quality log, History table or Historian | The requested history mode, recording policy, access and timestamp precision |

## Confirm the source

Open the panel menu and inspect its source. Check the installation, complete asset path and signal key or model field. Two bindings can use the same signal and display different values if their unit label, scale or offset differs. Changing a unit label alone does not convert the values. When an Edge mirror has only the latest reading, check its replication policy before investigating missing history.

On a new dashboard, start with a Value panel and a Time series for the same numeric source. Set the same unit, scale and offset for both. A current value can legitimately differ from the last plotted bucket mean. Check the sample time and aggregation before reporting a mismatch.

## Read buckets and summaries

A bucket represents a time interval. Its mean is the value of the plotted point. The stored count is the number of underlying samples. For a summary over several buckets, each bucket mean contributes in proportion to that count.

For example, two readings of 10 and 20 have a mean of 15. Four readings of 30, 85, 95 and 90 have a mean of 75. Across the six readings the average is 55. The first reading is 10, the last is 90 and the change is +80. The overall minimum and maximum are 10 and 95. These are synthetic numbers.

- Distinguish sample count from the number of displayed rows. A summary over all numeric samples can differ from a summary restricted to GOOD readings.
- If endpoint metadata is missing, an empty First or Last cell is expected. A bucket mean cannot identify the endpoint.
- For a selection cutting through a bucket, reload the exact interval and check raw samples before using a count, extreme, average or change. A partial bucket cannot be subdivided from its average.
- For exact large integers, inspect Records. Numeric plots can be unavailable where the browser cannot represent every digit.
- For irregular sampling, an arithmetic average describes samples. Check the reporting definition before interpreting it as a time average.

## Compare a measurement with a reference

1. Add **Deviation chart**. Bind the measurement to **Actual**. Bind another numeric signal to **Reference** or leave that role empty and set **Constant reference**. A missing or failed reference source stops the comparison. Remove the binding explicitly to use a constant.
2. Verify matching engineering units and binding transformations. If both sources have no unit, the chart asks you to check them. For exact timestamps, use a pairing tolerance of zero. Each observation is paired at most once, before quality filtering. A failed observation leaves a gap even if another reading nearby is healthy.
3. Select a mode. **Absolute** plots the signed difference, actual minus reference. **Percent** divides the signed difference by the magnitude of the reference and multiplies by 100. **Ratio** divides the actual value by the signed reference. The neutral level is zero for the first two modes and one for Ratio.
4. Set threshold values in the displayed units. A percent threshold of 5 means 5%. A ratio threshold of 1.05 means 1.05 times the reference. Automatic bounds include the guides. If fixed Y limits hide a threshold, the panel notes explain why.
5. Enable **Show raw in tooltip** to inspect both input readings after their configured scale and offset. The tooltip gives the timestamp of the measurement and shows the matched reference time or identifies a constant. Disable the option to display only the derived result and measurement time.

A zero reference is valid for the signed difference. A percentage or ratio with a zero denominator is undefined and leaves a gap. Check the quality notes if a value is missing. The chart requires complete raw history and rejects aggregated rows, duplicate timestamps and incomplete responses. The line breaks at invalid measurements and gaps in coverage.

### Regression check

Use measurements 2, 1, 6, 8 with simultaneous references 1, 0, 2, 3. Set only the third measurement to BAD. In Percent mode the four positions should read 100%, a gap, a gap and approximately 166.67%. Set a guide at 120% and toggle the input values in the tooltip. Switch to a constant reference of zero. Percent should request another reference and Absolute should retain the three GOOD measurements.

## Check a frequency spectrum

1. Bind one numeric source to **Frequency spectrum**. For time-domain samples choose **Waveform** as Input kind and **Spectrum** as View. A set of previously computed amplitudes requires explicit frequency metadata. When the Historian cannot supply it, the panel explains why the spectrum is unavailable. Spectrogram is unavailable in the single-window view.
2. Select a range containing contiguous raw GOOD samples. A repeated timestamp, a gap or a change of cadence inside the analysis window invalidates it. A chart of compressed averages cannot be used as a waveform.
3. Choose a power of two for FFT size. Keep Max points large enough. The panel uses the most recent complete window. If there are fewer points than requested it can use a smaller power of two and shows the actual size **N** in the notes. Below 16 samples it shows a diagnostic.
4. Leave Sample rate blank to use the measured spacing or enter the acquisition rate in Hz. A conflicting rate triggers a diagnostic. The relevant clock is the source sampling clock. Dashboard refresh and network arrival time cannot establish the acquisition rate.
5. Check the notes for Fs, N and the Nyquist frequency. Bin spacing equals Fs divided by N. For Fs of 50 Hz and N of 128, spacing is 0.390625 Hz and the upper frequency is 25 Hz. The sixteenth nonzero bin is at 6.25 Hz. Increasing the sample count at a fixed rate reduces bin spacing.
6. Compare runs using the same window and amplitude scale. The panel removes the sample mean, applies the selected window and compensates its coherent gain. The plot omits the zero-frequency bin. The linear view shows one-sided amplitude. The logarithmic view uses decibels relative to one input unit with a lower display bound of −120 dB. A marker identifies a local peak. Check raw data before assigning an engineering cause.

## Resolve missing, stale or surprising results

| Observation | What to check next |
| --- | --- |
| No data in a selected range | Check the account time zone and timestamps. Confirm the recording policy, try a wider interval and inspect the source in Historian. |
| Missing history for a live value | Check the effective history mode and whether the source or mirror retains history. |
| A last known value remains on screen | Check source time, freshness, connection and quality. Reconnect and wait for a fresh reading. |
| Gaps, dots or dashed quality intervals | Inspect the quality and event log for the same range. A missing reading does not establish a stopped process or a zero value. |
| Truncated, partial or bucketed data | Shorten the window or raise Max points within allowed limits. Review raw records before comparing samples. |
| Two sources will not pair | Check the clocks and role assignments. Use a pairing tolerance consistent with the acquisition process. A larger tolerance can pair different events. |
| A previous-period line is missing | Confirm that the earlier period contains eligible values. Check the panel notes for progress, incomplete data or errors. |
| A marker is absent from a drawing | Verify the binding and its coordinates. Unpositioned sources remain in the list. Enter X and Y as percentages of the local drawing dimensions. |
| A panel failed to load | Save pending edits, confirm connectivity and retry. If the failure persists, record the time, view, panel type and error text for support. |
| A source cannot be resolved after import | Inspect the mapping by origin, asset, data type and unit. Choose the matching source explicitly and preview the draft before publishing. |

## Before sharing a dashboard

Test a fresh reading, an unavailable source and a range with gaps. Compare one displayed value with the underlying record, including its timestamp, quality and unit conversion. Resize the panel and check that labels and notes remain readable. Review permissions using the intended viewer role and check that a mirror is clearly identified. Keep an earlier published revision until the new view is accepted.
