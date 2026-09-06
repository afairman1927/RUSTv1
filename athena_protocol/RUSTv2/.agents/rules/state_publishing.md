---
name: State Publishing & Logging
description: Rules for ensuring consistent and accurate logging and state publishing in daemon architectures.
---
# Dynamic Mode Logging
When logging states that can be toggled by a configuration flag (such as `ENABLE_TRADING` toggling between `LIVE` and `WATCH-MODE`), never hardcode the log string (e.g., `print("WATCH-MODE positions:")`). Instead, dynamically evaluate the flag to determine the correct label: `mode_str = "LIVE" if ENABLE_TRADING else "WATCH-MODE"`. This prevents Mode Conflicts where internal state correctly reads "LIVE" but console logs incorrectly print "WATCH-MODE".

# Explicit Boolean Emissions in Payloads
When building dictionary payloads (like JSON state or evidence packets) that downstream consumers expect to parse, always emit boolean fields explicitly (e.g., `evidence["degenerate"] = False`), rather than relying on dictionary omission/falling through when the condition is false. This ensures downstream dashboards and watchdogs don't throw warnings for missing keys.
