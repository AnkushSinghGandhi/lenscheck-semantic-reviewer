"""LOCAL_VS_HOSTED.md (linked from the README) and docs/tutorial.html (the site) are two copies of one tutorial. Their
commands, step titles, comparison rows and screenshots must match: an edit to one copy fails here until the other
follows."""
import html
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]
MD = (ROOT / "guides" / "LOCAL_VS_HOSTED.md").read_text(encoding="utf-8")
HTML = (ROOT / "docs" / "tutorial.html").read_text(encoding="utf-8")


def _text(s):
    """Markdown or HTML → plain words, so `**x**`, <b>x</b> and a link's text compare equal."""
    s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"\s+", " ", html.unescape(s).replace("**", "").replace("`", "")).strip()


def test_same_commands_in_the_same_order():
    md = [_text(b) for b in re.findall(r"```[a-z]*\n(.*?)```", MD, re.S)]
    page = [_text(b) for b in re.findall(r"<pre[^>]*>(.*?)</pre>", HTML, re.S)]
    assert md and md == page


def test_same_steps_comparison_rows_and_screenshots():
    page = _text(HTML)
    steps = re.findall(r"^\*\*\d+\. (.+?)\*\*", MD, re.M)
    table = next(b for b in MD.split("\n\n") if b.startswith("| |"))
    rows = [line.split("|")[1] for line in table.splitlines()[2:]]
    missing = [_text(x) for x in steps + rows if _text(x) not in page]
    assert steps and rows and not missing, missing
    shots = lambda s: sorted(set(re.findall(r"images/readme/[\w-]+\.png", s)))   # noqa: E731
    assert shots(MD) == shots(HTML)
