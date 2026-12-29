# Dashboard operator guide

Use Dashboard Studio for visualization. A chart classification describes the selected data and settings. Check plant procedures and the control system before acting on it.

For panel selection, reading bucket summaries, interpreting FFT and diagnosing missing data, see the [chart and panel reference](dashboard-chart-reference.md).

## Read the data behind a chart

- Confirm the installation, resource, signal or model field and engineering unit before comparing values. Review binding scale and offset in Studio.
- Check the time window, quality badges and chart notes. A recent heartbeat alone cannot establish that all signals are fresh or history is complete.
- **History limited** reports restrictions across history requests. A panel can still show fresh live values. Press Tab to reach the indicator and Enter to open it. Open **Chart notes** on the relevant chart to check each affected series. Press Escape to close the dialog.
- Use the panel menu to inspect the source data or open Ad Hoc Trend. The first chart on a dashboard of cards and tables may need to load its rendering code. If loading fails, close the message, check connectivity and save any draft before refreshing.
- For exact-sample analysis, shorten the time range or increase Max points when the source is truncated or bucketed. Operating envelope, SPC, frequency spectrum, capability distribution, polar distribution, state timeline and interval Gantt request raw history.

## Compare two signals with an operating envelope

1. Add **Operating envelope** and bind numeric X and Y roles. Enter the allowed pairing tolerance in milliseconds. Use zero for samples that must share a timestamp.
2. In **Data**, choose Rectangle or Polygon. Open **Thresholds** and add a region. Enter X and Y minima and maxima for a rectangle. For a polygon, enter one X, Y pair per line in perimeter order. The last vertex connects to the first. Use 3 to 100 vertices. Keep polygon axes linear. Logarithmic axes support rectangles with positive coordinates on the logarithmic axis.
3. Select inclusive or exclusive boundaries. Inspect the preview, apply the region, save the draft and publish when the comparison is correct.
4. Inspect the count in the chart notes. A point inside multiple regions counts once. Without regions, the chart shows unclassified points. Enter your engineering limits explicitly. The widget never estimates a safe operating range from observed sample extrema.

Only complete raw responses with distinct timestamps qualify. The widget matches nearest timestamps first, using each numeric sample once. It excludes pairs with a non-GOOD quality or an invalid logarithmic coordinate. Notes report omitted source samples. A trajectory breaks at skipped samples, changes in time order or unusually large sample intervals. For unbucketed history the interval check uses three times the median spacing separately for each input. Review irregularly sampled sources in Historian.

### Regression check

Use a test dataset with simultaneous X and Y samples at (1,1), (4,4), (0,1), (1,9) in that order. Set a triangular region with vertices (0,0), (5,0), (0,5). The result should be **2 of 4** inclusive or **1 of 4** exclusive. Remove the region and confirm that no classification remains. These coordinates are synthetic regression data.

## Compare contributions

1. Choose Pareto chart to rank sources, Treemap hierarchy to explore the share of each resource or Sankey flow to see how the included total divides between resources and signals. For a circular hierarchy, select Sunburst in Treemap. One level shows resources and two or more show signals within them.
2. Bind comparable quantities in one engineering unit. An explicit unit override changes the label. Verify that any required numerical conversion is also configured. Avoid binding both a parent meter and its submeters to the same total. **Sum** adds sample values. Use an energy counter or a validated calculation to measure energy consumption.
3. Check the chart notes before using any total. Only positive readings with GOOD quality and complete responses contribute. The notes identify exclusions. In Treemap, select **Zero values → List** to identify zero readings. They have no area. Sankey bands show membership by resource. No pipe paths or mass balance are available. Without a resource assignment a reading belongs to Unassigned.
4. Pareto ranks all eligible readings before applying **Max categories**. Group uses the final slot for the combined tail. Show omitted keeps the top readings and identifies how many are hidden. The denominator always includes the entire eligible set.
5. A radar profile can include zero and negative readings. Check each axis in the notes. Range uses observed extrema and zero on each axis when history permits. If the selected reduction or available history cannot support such ranges, the chart identifies its shared scale. An unavailable axis prevents classification of the entire profile.

### Regression check

With simultaneous synthetic readings 0, unavailable, −4, 3 and 6 kW, verify an included total of **9 kW** in Sankey and Treemap. Confirm the excluded entries in the notes and the missing-axis message in Radar. For Pareto enter 1, 2 and 10 kW in that order and limit categories to two. Group should display 10 and 3 with cumulative share ending at 100%. Show omitted should display 10 and 2, ending at approximately 92.31%.

## Place a sensor on a local diagram

1. Add **Spatial overlay**, **Offline geomap** or **Node topology**. In Node topology choose **Manual** to set your own positions. In layered or force layout the edges show recorded resource membership. Two sensors without an assigned resource remain unconnected.
2. Open a source under **Data sources**. Enter **Local position** X and Y and select **Apply position**. X increases to the right, Y down from the top left of the inner plot. Enter values from 0 to 100 percent. These coordinates belong to the dashboard panel. They carry no geographic reference.
3. Spatial overlay also accepts pixel offsets from 0 to 8192. Choose the coordinate mode before entering positions. Changing units leaves the saved coordinates intact. Re-enter both values or switch back. Review the chart notes for readings outside the available plot after a resize. Percentages adapt to different screen sizes.
4. Offline geomap can fit the view around the selected markers. Switch off **Fit bounds** to compare positions against the full 0–100% plot. A cluster displays the number of markers. Select it for the individual readings and original X/Y positions.
5. Save and publish. Check the notes for unplaced sensors and quality issues. Use **Clear** on an individual source to remove its position. If all positions are absent the panel lists readings. Gray crosses identify unavailable measurements. Spatial colors require comparable units. The interpolation setting currently displays a notice and only measured markers.
6. A marker position belongs to a dashboard binding. If a variable selects a different resource, confirm the same panel location applies. Export to a server with support for binding positions. Older versions using strict validation can reject documents containing the new field.

### Regression check

Set a source at X 121, Y 45 in pixel mode. Move the source down in the binding list, save, publish, export, import and verify those coordinates. Clear the position, save the draft and restore the published revision. Reduce the inner plot below 121 pixels wide. Verify that the marker appears in the notes as outside the panel and reappears at its saved position after expansion.

## Read time windows and period summaries

The profile time zone applies to dashboard clocks, time input, axis labels, calendar cells and pivot periods. Open the time picker to confirm the zone. Detailed timestamps include a UTC offset so repeated wall-clock hours can be distinguished. The picker rejects ambiguous or missing wall times when a clock changes. Select an unambiguous boundary or open a shared absolute link with explicit UTC instants. Relative ranges retain their elapsed durations.

- **Calendar heatmap** groups the selected history into local days or hours. Day mode supports columns for weeks or months. Hour mode uses one column per day. A repeated hour has its own row and offset. The range limit trims calendar days from the start. Missing readings leave empty cells.
- **Pivot table** groups readings per source and local period. The latest twelve periods are visible. A row summary applies the selected calculation to the entire range. A column summary combines contributing readings from the visible sources in that period. Check units before comparison. Mixed units disable column summaries and the shared heat scale. A displayed **0*** is an empty-cell placeholder and contributes no measurement.
- Both displays require complete history responses and omit invalid or non-GOOD samples. Counts and averages include the samples represented by each historian bucket. A bucket spanning multiple local periods cannot be assigned safely. Shorten the range or increase Max points to retrieve finer history.

### Regression check

With profile zone America/New_York, use meter readings of 1, 3, 10 and 30 at 05:00, 05:01, 05:02 and 06:01 UTC on 1 November 2026, respectively. The two local 01:00 groups have UTC offsets −04:00 and −05:00. Their averages are 14/3 and 30. The average of all four readings is **11**. In the profile time picker, 01:30 on this date requires disambiguation. In a Vietnam profile the instant 2026-12-27T17:00:00.025Z should appear as 2026-12-28 00:00:00.025 UTC+07:00.

## Start a new dashboard

1. On an empty grid choose **Read a value**, **Plot a trend** or **Check run and stop times**. To browse all widgets, search by task, equipment or chart name. The search recognizes terms such as *áp suất*, *nhiệt độ* and *FFT*. Use **Reset** to remove category and text filters.
2. Check the required source count, data types and history availability. In **Data**, select a signal or model field to preview. Press Enter or double-click to add it. For paired measurements, check the highlighted role before adding. An assigned role with no space left requires removing or editing its existing source first.
3. **Browse source catalog** opens a larger picker. One choice returns to the correct source tab for a preview. Where the panel accepts multiple sources without roles, a group is added together. Undo reverses that group.
4. The signal preview identifies a catalog snapshot while it waits for a live update. Model previews load a single snapshot and offer Refresh. A read-only Edge mirror displays its last synchronized catalog sample. On a connection failure, keep the draft open, reconnect and retry. If the history window is empty, try a longer range and check recording for the source.
5. For a process canvas, choose **Symbols**. If filters hide the item, select **Clear filters and show all** or a suggested query. The symbol library has its own Retry action.
6. Inspect **Preview**, save the draft, validate and publish when ready. Preserve the previous published revision until the changes have been reviewed.

### Read a process drawing

On an empty Process Canvas at least 840 × 420, choose **Differential pressure**, **Water transfer** or **Condensate return**. Each sketch starts without data bindings. Turn on **Symbol ports** to show equipment ports alongside the 16 bounding-box anchors. Connect two endpoints to create a **Connection**. Use **Annotation line** or **Annotation arrow** for visual notes. In the inspector, **Routing** changes the path and **Stroke color (#RRGGBB)** changes its color. Studio has no manual width picker.

In the three new sketches, the two pressure taps to PDT-101 use solid strokes of width 1. The eight process lines use solid strokes of width 4. These are canvas units. Check the widths in **Preview** because selecting a connection adds one unit to its displayed stroke. Saved labels and styles are preserved. A nonempty dynamic title takes precedence over the saved label. If both are empty, the symbol uses the current library name. Built-in equipment uses the current library artwork, including when you reopen a published drawing. Check existing connections in Preview after a library update.

In **Water transfer**, the pump discharge turns up to the existing top port. In **Condensate return**, the diagonally divided circle represents a steam trap. The circle in a rectangular frame represents an in-line sight glass. The hinged diagonal inside a rectangle represents a swing check valve. Check the equipment label and live data when interpreting the diagram. The drawing alone does not indicate valve position or flow.

A flow effect displays moving dashes over the saved style. A flow rule or a first binding with a latest value of true or a positive number can trigger it. Reduced motion suppresses this effect. Check the source value, quality and timestamp before interpreting the animation.

### If another editor changed the draft

Choose **Keep editing** to preserve local edits while comparing the latest draft in another tab. **Reload latest** discards unsaved changes. **Overwrite with mine** replaces the other editor’s draft, so agree on which changes to keep first. If saving was interrupted, verify what the server received before retrying. Saving a draft and publishing it are separate actions.

**Save** starts a new undo step. If you type again while a save is pending, **Undo** takes you back to the text you submitted. A rejected save leaves those edits unsaved.

### Regression check

Begin with both side panels collapsed. Pick **Plot a trend** and verify that Data and the inspector open. Browse the catalog with a model field while the current tab shows Data Collector. Confirm that the field preview shows the intended model. Change the search to hide the field and verify that its old action is hidden. Check that an unavailable catalog offers Retry without losing the draft.

## Inspect a reading with Ad Hoc Trend

1. Open **Ad Hoc Trend** on a panel with numeric history. Choose a time span. Source buttons show which readings are included. Different bindings for the same source retain their own unit, scale and offset.
2. Select **Review raw samples** for a fixed end time. This reads operational history at raw resolution. When a range returns too many samples, shorten it or remove sources that cannot return a complete result. Use **Resume live** to follow current data again.
3. Select **First → A** and **Last → B**, or choose a cursor and move the sample slider with the keyboard. On a chart point you can also use Shift-click for B. The slider includes timestamps with at least one eligible reading. A dash means there is no exact GOOD sample for this series at the selected instant. No value is interpolated into gaps.
4. With both cursors present, Min, Max and Avg apply between A and B, inclusive. **Last** always covers the full window. A cursor outside the selected interval is excluded until you place it again or reopen its original range. Use **Clear A/B** to remove shared pins.
5. Export CSV when the fixed raw response is complete and each selected series has distinct timestamps and at least one GOOD reading. The file covers the full interval in UTC. Values use the binding transforms. Quality columns follow the value columns and identify readings excluded from plots and summaries. For a missing or failed source, choose **Retry failed sources**. A failed response never silently reuses the original panel's history.

In Ad Hoc Trend, dashed lines and open circles identify numeric model snapshots with no recorded quality. Freshness describes the current values. It cannot confirm the quality of older snapshots. **Last**, the other statistics and A/B use GOOD readings only. BAD and UNCERTAIN readings interrupt both traces. The CSV marks missing quality as UNKNOWN.

### Regression check

Bind a synthetic series with scale 2 and offset 1. Supply raw values 3 and 5 at distinct timestamps with GOOD quality. The chart and A/B should show 7 and 11, with an average of 9 and a difference of +4. Change the span while the response is pending. Verify that the chart reports loading and does not show samples from the old range. Repeat with a failed request and confirm export stays disabled.

## Compare adjacent periods on a Time series panel

1. In **Data**, choose **Compare period** and select the previous equal period. A 10:00–11:00 range compares with 09:00–10:00. The offset is the elapsed duration, even across a daylight-saving change. For shift boundaries choose an absolute range. A sliding range follows the dashboard refresh policy.
2. Read the solid current trace and dashed previous trace on the same axis. Hover to see the original timestamp, including UTC offset, of a previous sample. The legend acts on both traces. Its statistics and A/B cursors apply to the current period. Loading, incomplete, failed and empty comparisons have separate messages. A live update applies only to the current period.
3. Enable **Min/Max envelope** to see the current bucket extrema between first and last observed sample times. Select auto resolution and lengthen the window if all readings are raw. No shading means no usable bucket bounds. A panel with more than 6,000 intervals asks you to reduce the number of points or series.
4. Stacking pauses while comparison or shading is enabled. The previous trace skips raw samples with missing or non-GOOD quality. A bucket average may lack an individual quality flag. For an investigation, switch to raw data over a shorter period and verify quality.

### Regression check

Use a four-minute range containing four current values 10, 12, 18 and 20. Provide 1, 2, 4 and 3 at matching offsets in the prior four minutes. Verify two traces and the original hover times. Truncate only the prior response. The current trace should remain, accompanied by an incomplete comparison message. Turn off comparison and confirm no prior request on refresh. With current bucket extrema 8–13, 10–15, 16–21 and 18–23, check that the four shaded intervals use those individual bounds and that their axes include both extrema.

## Read a polar distribution

1. Bind numeric **Angle** and **Magnitude** sources. Set the angle unit to degrees or radians and set the origin and sweep to match the instrument. Labels on the plot are always in degrees. The first sector is centered on zero, so it includes small angles on either side.
2. Choose the pairing tolerance in milliseconds. Use zero for exact timestamps. Each sample can be used only once. The chart requires complete raw history and distinct timestamps for each input. When the response is truncated, shorten the range or increase Max points.
3. **Magnitude edges** accepts increasing nonnegative numbers separated by commas. Use a point for decimals. An entry of `0, 5, 10` creates bands below 5, from 5 up to 10, and at least 10. Each threshold belongs to the band starting there. Zero remains in the first band, even if the smallest edge is positive. Leave the field empty to use one band. Invalid input leaves the previous setting unchanged.
4. Choose Count or Percent. The denominator is the number of paired GOOD readings with a nonnegative magnitude. It measures the share of samples. Uneven sampling can make this different from the share of elapsed time. Hover for the band count and the sector's mean and peak magnitude. The notes identify unmatched readings and excluded pairs.

### Regression check

Choose four sectors with zero east and counterclockwise rotation. Enter edges `0, 5, 10`. Supply angles 0°, 90°, 180°, 270°, 359° and 0° paired with magnitudes 1, 5, 10, 9, 7 and −1. The last pair is excluded. The east sector contains 40% of the five valid pairs across two bands. North, west and south each contain 20%. Mark the angle history as truncated and confirm that the chart asks for complete raw readings.

## Verify coverage on State timeline and Interval Gantt

1. Use **State timeline** to follow each source. Choose **Interval Gantt** to group by source or by category, including mapped labels. Category rows retain source identity so events on two assets cannot hide each other. Above 40 category rows the chart switches back to source rows and suggests a narrower range.
2. A bar starts at a raw GOOD observation and extends to the next supported observation. Repeated values share a bar. The left edge is included and the right edge is excluded. An observation at the exact end belongs to the next window. A dot marks a single observation of unknown duration. The chart never holds a past state open just because the latest connection is healthy.
3. A dashed interval marks non-GOOD quality reported by the Historian. Hover to check the time and quality. Null, unsupported and unverified readings break a run. Empty space means there is no supported interval. Check recording, quality and sample cadence before reading it as downtime.
4. When the server supplies quality periods, the plot checks continuity against them. Without that coverage, sparse samples remain separate. With at least four samples the chart can use the observed cadence outside the returned quality range. It breaks gaps above three times the median spacing. This is a display rule. Confirm actual transition times with the source event log before using them in a report.
5. If history was aggregated or truncated, shorten the range or increase Max points. For a duplicate timestamp, check source precision in Historian.

### Regression check

Use three samples at 0, 60 and 120 seconds. Stop the displayed interval at 180 seconds. With a quality gap from 20 to 60 seconds, verify that no state bar crosses the gap. With no quality information, all three observations should be dots. Supply complete GOOD quality coverage and a change at 120 seconds. The earlier state should end there and the new state should be a dot. A sample exactly at 180 seconds belongs to the following range. Truncate the response and confirm that no estimated duration appears.

## Finding a data source from a warning

Choose **Validate** to check the current layout and data sources without saving the draft.
Each warning lists the panel, the source position in that panel and the field it reads.
Select a warning to open the matching source. Check the model name and field path before changing a recording policy.
A model can combine inputs from several sites. Its position in the equipment tree alone does not identify where a field originated.
When the catalog supplies a site for that field, the warning includes it.
