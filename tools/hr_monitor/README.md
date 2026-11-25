# Heart rate monitor

A single web page that shows everything a WHOOP (or any Bluetooth heart-rate strap) broadcasts, live, and saves it as CSV. It uses Web Bluetooth, like the mat viewer, so there is nothing to install.

## Use it

1. In the WHOOP app, turn on **Broadcast Heart Rate** (Device Settings). The strap can't be found with it off.
2. Open `index.html` in Chrome or Edge on desktop. Safari and Firefox don't have Web Bluetooth.
3. Press **Start** and pick your strap. A WHOOP shows up as `WHOOP <serial>`, and other people's straps nearby show up too, so check the serial. To list only yours, open `index.html?name=WHOOP%205C00012342` (bookmark it).
4. **Stop** disconnects. **Start** again carries on in the same session; the stopped stretch is shaded. **Clear** (click twice) starts a new session.
5. **Mark** (or the M key) adds a timestamped marker, with the note typed next to it ("lay down", "rolled left").
6. **Save CSV** downloads the session. The page warns before closing with unsaved data.

`index.html?sim` runs a simulated strap, for trying the page without one.

The phone app can stay connected; the broadcast works alongside it. Keep the page open and the laptop awake during a recording; if the link drops, the page reconnects every 2 s and shades the gap.

## What it shows

- **Heart rate**: the strap's own value, one per second (orange), plus 60000 / beat interval for each beat (blue dots). On a WHOOP the orange line is heavily smoothed: it never moved more than 1 bpm per second in a 2-minute test.
- **Beat-to-beat intervals** (RR), with a strip showing which stretches of time are covered by beats. WHOOP only sends them while its optical signal is clean: in the first test, 40% of the time, with gaps of up to 31 s. A beat is rejected (red ring) if it's outside 300–2000 ms or more than 30% away from the strap's heart rate.
- **Beat coverage** and **RMSSD** (a standard HRV measure) over the last 60 s. RMSSD only counts pairs of consecutive, accepted beats and needs 10 of them; it's computed here, not by WHOOP.
- **Time between updates**, to spot dropouts.
- **Battery**, device info (model, firmware), markers, and the raw bytes of the last 40 updates.

Respiration isn't broadcast by WHOOP, so it isn't here.

## CSV

Comment lines (`#`) at the top give the session start (UTC) and the strap's details. Then one row per event, in time order:

| column | |
|---|---|
| `unix_ms` | arrival time on this computer, ms since 1970 |
| `t_s` | seconds since the session started (same clock) |
| `type` | `hr` (one update), `mark`, `battery`, `link` (connected / stopped / link lost) |
| `hr_bpm` | the strap's heart rate |
| `rr_ms` | beat intervals in this update, `;`-separated |
| `rr_rejected` | `1` per rejected interval, `;`-separated |
| `flags`, `contact` | Heart Rate Measurement flags; sensor contact if the strap reports it (WHOOP doesn't) |
| `value` | battery %, or energy expended if a strap sends it |
| `note` | marker text, or the link event |
| `raw_hex` | the update's bytes |

Times are when the update reached the laptop. Beat times on the chart are estimates: the last interval in an update is taken to end when it arrived. To line this file up with mat data, record the mat on the same computer and use `unix_ms`.
