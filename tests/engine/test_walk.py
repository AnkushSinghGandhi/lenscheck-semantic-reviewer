"""The shared walk on hand-written frames (Step 0): no language and no repo, only what the walk decides itself."""
from lenscheck.engine.ir import Fact, Frame, Target
from lenscheck.engine.walk import DRY_STREAK_K, FOLLOW_BUDGET, EndpointFacts, follow, score


class Fake:
    """A frontend serving frames from {name: (facts, callee names)}; remembers what the walk asked for."""

    def __init__(self, graph, fallback=None):
        self.graph, self.fallback, self.asked = graph, fallback or {}, []

    def frame(self, target, mode):
        self.asked.append((target.key, mode))
        facts, calls = self.graph[target.key]
        notes = {"assumed_defaults": [], "unfollowed_params": [], "fallback": self.fallback.get(target.key, [])}
        return Frame(list(facts), {}, notes, (Target(c, f"{c}.x") for c in calls))


def db(model, kind="read", line=1):
    return Fact("db", model, kind, "a.x", line)


def walk(graph, mode="base", fallback=None):
    fe, agg = Fake(graph, fallback), EndpointFacts()
    return fe, agg, follow(fe, [Target("h", "h.x")], mode, agg)


def asked(fe):
    return [k for k, _ in fe.asked]


def test_a_fact_found_through_a_call_says_so():
    fe, agg, stop = walk({"h": ([db("Order")], ["s"]),
                          "s": ([db("Item", "write"), Fact("external", "requests", "api.x", "s.x", 3)], [])})
    assert agg.db == [("Order", "read", "a.x", 1), ("Item", "write*", "a.x", 1)]
    assert agg.external == [("requests", "api.x (via call)", "s.x", 3)]
    assert stop == {"reason": "dried_out", "depth": 1, "first_fact": 0}


def test_a_branch_stops_once_it_dries_out():
    chain = {"h": ([db("Order")], ["n1"])}
    chain.update({f"n{i}": ([db("Order")], [f"n{i + 1}"]) for i in range(1, 9)})
    fe, _, stop = walk(chain)
    assert asked(fe) == ["h"] + [f"n{i}" for i in range(1, DRY_STREAK_K + 1)] and stop["reason"] == "dried_out"


def test_a_frame_with_no_facts_costs_no_depth():
    fe, agg, stop = walk({"h": ([db("Order")], ["p1"]), "p1": ([], ["p2"]), "p2": ([], ["x"]),
                          "x": ([db("Item", "write")], [])})
    assert ("Item", "write*", "a.x", 1) in agg.db and stop["depth"] == 1


def test_the_budget_stops_a_fan_out_and_says_the_walk_may_be_incomplete():
    calls = [f"c{i}" for i in range(FOLLOW_BUDGET + 5)]
    graph = {"h": ([], calls), **{c: ([db(c)], []) for c in calls}}
    fe, _, stop = walk(graph)
    assert len(fe.asked) == 1 + FOLLOW_BUDGET and stop["reason"] == "budget"


def test_a_sibling_branch_does_not_dry_out_another():
    # b's Order is new on b's own path even though a found it first, so b's chain still reaches Item
    graph = {"h": ([], ["a", "b"]), "a": ([db("Order")], []), "b": ([db("Order")], ["b1"]),
             "b1": ([db("Order")], ["b2"]), "b2": ([db("Order")], ["b3"]), "b3": ([db("Item", "write")], [])}
    _, agg, _ = walk(graph)
    assert ("Item", "write*", "a.x", 1) in agg.db


def test_two_walks_share_the_facts_and_the_first_location_wins():
    class Ep:
        pass
    fe, agg = Fake({"h": ([db("Order", line=1)], [])}), EndpointFacts()
    stops = [follow(fe, [Target("h", "h.x")], "base", agg)]
    fe.graph["h"] = ([db("Order", line=9), db("Item", "write", line=9)], [])
    stops.append(follow(fe, [Target("h", "h.x")], "extended", agg))
    ep = Ep()
    score(ep, agg, stops)
    assert fe.asked == [("h", "base"), ("h", "extended")]
    assert ep.e3_db_tables.items == ["Order:read @ a.x:1", "Item:write @ a.x:9"] and ep.follow_stop == "dried_out"


def test_a_stand_in_fact_is_kept_and_marked_when_reached_through_a_call():
    _, agg, _ = walk({"h": ([], ["s"]), "s": ([], [])}, fallback={"h": [db("Order")], "s": [db("Item")]})
    assert agg.db == [("Order", "read", "a.x", 1), ("Item", "read*", "a.x", 1)]
