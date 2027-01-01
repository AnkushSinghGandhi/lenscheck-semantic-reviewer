# Desktop verification for M5–M7

This record covers the Linux desktop package `5.7.0+ui13` on Ubuntu 22.04.5 LTS with
Python 3.10.12, headless Google Chrome 145.0.7632.116 and an Intel Core i7-1185G7.
The fixtures use temporary checkout, configuration, cache and browser profile directories.

## Regression checks

Run the suite from the repository root with Chrome and the test dependencies available.

```sh
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python3 -m pytest -ra --tb=short
```

The server tests cover checkout boundaries, retention, collection persistence, moving a checkout
and refusing to combine saved histories. The browser tests cover evidence links, Back navigation
in search and zoomed comparisons, relinking a note, coverage import in both reports, keyboard
navigation, narrow layouts and theme switching. The cross-repo fixture checks that a queue
destination with no match stays unresolved and matching tasks retain both locations.

## Additional package and browser checks

| Scenario | Procedure and observed result |
| --- | --- |
| Upgrade and rollback | Create a Django checkout with one HTTP endpoint and one model. Save its API using the extracted ui11 package. Move the checkout and the analysis cache out of reach. Launch the extracted ui13 package with the same temporary profile and open the saved API by its original ID. The graph rendered. The ui11 reader then returned the original graph unchanged. |
| Saved graph latency | In the running ui13 app, return to Saved APIs between opens. Measure from navigation to the first visible graph SVG with a positive height. Twenty trials gave a median of 26 ms and a p95 of 28 ms. No analysis, source, agent or Git reference requests were observed. These figures describe the small fixture and include a 20 ms polling interval. They exclude launcher startup. |
| Same-name checkouts | Map two separate checkouts named `shop` with the same route and a handler on different lines. Move both folders and the result cache. Search for `Order` and open each result. Each showed the correct checkout and line. Back restored the search and no job was submitted. |
| Agent approval | Compare saved APIs with multiple changes. Deselect one evidence ID. Send was disabled until a new preview arrived. A simulated agent received exactly the approved preview. The previous answer appeared only after opting in on a follow-up. No external provider was contacted. |

Desktop window size and controls are checked through launcher arguments. Window manager behavior
and a live provider account require separate environment-specific checks.
