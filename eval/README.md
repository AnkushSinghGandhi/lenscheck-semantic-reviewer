# Lenscheck eval — how right are the claims?

Measures the precision of Lenscheck's claims on real repos. Three steps:

1. **Sample** a reproducible, stratified set of claims (with the code behind them):
   `python3 eval/sample.py path/to/repo [more ...] [--n 50] [--seed 1] [--out DIR]`
   Writes `sample.jsonl` and a self-contained `label.html` (default `~/lenscheck-eval/<date>`).
2. **Label** in a browser: open `label.html`, mark each claim True / False / Unsure, add a note when false.
   Labels save in `localStorage`; **Download labels** gives `labels.json`.
3. **Score** into precision per claim type plus false alarms:
   `python3 eval/score.py sample.jsonl labels.json [--json score.json] [--md score.md]`
   Markdown prints to stdout; `--json` / `--md` also write reports.

**Privacy:** the sample and labels contain your code — keep them outside public repos and
out of public chats or issues.
