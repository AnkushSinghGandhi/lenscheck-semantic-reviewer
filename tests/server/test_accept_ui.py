"""The page offers Accept on each violating route (Invariants) and lists accepted findings with Revoke (Settings)."""
import os

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def test_invariants_and_settings_offer_accept_and_revoke():
    with open(os.path.join(HERE, "lenscheck", "web", "dashboard.html"), encoding="utf-8") as f:
        page = f.read()
    for s in ('id="invDetail"', 'id="invMsg"', 'id="polAccepted"', '"Accept"', '"Revoke"', 'type:"date"',
              "Why is this acceptable?", "counts again", "accepted", "function savePolicy(next,btn,msgEl)"):
        assert s in page, s
