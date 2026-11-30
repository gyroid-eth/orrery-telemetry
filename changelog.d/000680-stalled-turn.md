### Show a child whose last turn did not finish as stalled

A bound conversation whose last turn ended at the output limit or with an API
error is now shown as `stalled` instead of `wait`, with the reason in the
card's title. Normal completion, approval and question states are unchanged.
The check reuses the existing Mail activity timestamp, so a report after the
turn suppresses the marker.
