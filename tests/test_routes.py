import os
import sys
import tempfile

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app import create_app  # noqa: E402


@pytest.fixture()
def app(tmp_path):
    app = create_app(
        {
            "TESTING": True,
            "DATABASE": str(tmp_path / "test.sqlite3"),
            "SECRET_KEY": "test",
        }
    )
    yield app


@pytest.fixture()
def client(app):
    return app.test_client()


def two_tube_form(page_base="T1", t2_freq="510", tol="1.5"):
    """T1 400mm/500Hz/20mm, T2 400mm/510Hz/20mm, voices 1.0 and 1.02."""
    form = {
        "tube_code0": "T1", "tube_len0": "400", "tube_freq0": "500", "tube_cut0": "20",
        "tube_code1": "T2", "tube_len1": "400", "tube_freq1": t2_freq, "tube_cut1": "20",
        "voice_pos0": "S1", "voice_ratio0": "1.0", "voice_tol0": tol,
        "voice_pos1": "S2", "voice_ratio1": "1.02", "voice_tol1": tol,
        "base_tube": page_base,
        "voice_lock0": "none", "voice_lock1": "none",
    }
    return form


def post_solve(client, page, form):
    return client.post(f"/bench/{page}/solve", data=form, follow_redirects=False)


def test_solve_persists_and_shows_plan(client):
    r = post_solve(client, "A", two_tube_form())
    assert r.status_code == 303
    page = client.get("/bench/A").get_data(as_text=True)
    assert "当前建议" in page
    assert "截管方案" in page
    assert "S2" in page


def test_two_pages_hold_independent_tubes(client):
    post_solve(client, "A", two_tube_form(t2_freq="510"))
    form_b = two_tube_form(t2_freq="480")
    form_b["tube_code0"] = "U1"
    form_b["tube_code1"] = "U2"
    form_b["voice_pos0"] = "R1"
    form_b["voice_pos1"] = "R2"
    form_b["base_tube"] = "U1"
    post_solve(client, "B", form_b)
    a = client.get("/api/pages/A").get_json()["data"]
    b = client.get("/api/pages/B").get_json()["data"]
    assert [t["code"] for t in a["tubes"]] == ["T1", "T2"]
    assert [t["code"] for t in b["tubes"]] == ["U1", "U2"]
    assert a["latest"] and b["latest"]


def test_lock_action_requires_matching_measurement(client):
    # Lock T2 to S2 using the measured length/freq submitted with the form.
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    r = client.post("/bench/A/action", data=form, follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"]["S2"]["tube_code"] == "T2"
    assert data["locks"]["S2"]["locked_len"] == 400.0
    assert data["locks"]["S2"]["locked_freq"] == 510.0

    # Solve now: the lock pins T2 to S2 and it may not be cut.
    r = post_solve(client, "A", form)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is True
    s2 = next(a for a in data["latest"]["payload"]["assignments"] if a["position"] == "S2")
    assert s2["tube_code"] == "T2"
    assert s2["cut_mm"] == 0


def test_lock_same_voice_twice_rejected(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    form["voice_lock1"] = "T1"  # same voice, second tube
    r = client.post("/bench/A/action", data=form)
    assert r.status_code == 409
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"]["S2"]["tube_code"] == "T2"


def test_lock_same_tube_to_other_voice_rejected(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    form["voice_lock0"] = "T2"  # same tube, other voice
    form["action"] = "lock:0"
    r = client.post("/bench/A/action", data=form)
    assert r.status_code == 409


def test_unlock_then_replan(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    form["action"] = "unlock:1"
    r = client.post("/bench/A/action", data=form, follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"] == {}


def test_stale_lock_keeps_data_and_withdraws_advice(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    post_solve(client, "A", form)

    # Craftsman re-measures T2 afterwards: lock still says 400/510.
    form2 = two_tube_form(t2_freq="512")
    post_solve(client, "A", form2)
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is False
    assert data["latest"]["payload"]["assignments"] == []
    assert "不一致" in data["latest"]["message"]
    # measurements and lock both survived
    assert data["tubes"][1]["freq_hz"] == 512.0
    assert data["locks"]["S2"]["tube_code"] == "T2"
    html = client.get("/bench/A").get_data(as_text=True)
    assert "已撤下原截管建议" in html
    assert "截管方案" not in html


def test_removing_locked_tube_keeps_lock_and_withdraws_advice(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    post_solve(client, "A", form)

    # Now submit only T1; the lock's tube vanished from the latest tube list.
    form2 = two_tube_form()
    form2["tube_code1"] = ""
    form2["tube_len1"] = ""
    form2["tube_freq1"] = ""
    form2["tube_cut1"] = ""
    form2["voice_ratio1"] = ""
    form2["voice_tol1"] = ""
    form2["voice_pos1"] = ""
    post_solve(client, "A", form2)
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is False
    assert data["latest"]["payload"]["assignments"] == []
    assert data["locks"]["S2"]["tube_code"] == "T2"
    assert len(data["tubes"]) == 1


def test_infeasible_solve_clears_assignments_but_keeps_data(client):
    post_solve(client, "A", two_tube_form())
    ok_data = client.get("/api/pages/A").get_json()["data"]
    assert ok_data["latest"]["ok"] is True
    # Make S2 unattainable: target 500*2.0, only 20 mm cut allowed.
    form = two_tube_form()
    form["voice_ratio1"] = "2.0"
    post_solve(client, "A", form)
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is False
    assert data["latest"]["payload"]["assignments"] == []
    assert len(data["tubes"]) == 2
    assert data["tubes"][0]["freq_hz"] == 500.0
    assert data["tubes"][1]["freq_hz"] == 510.0


def test_base_change_replans(client):
    form = two_tube_form()

    # Make T2 a plausible base: give it its own plausible voice ratios.
    # Base T1 -> targets 500 / 550.  Base T2 -> targets 510 / 561.
    form["tube_len0"] = "400"; form["tube_freq0"] = "500"; form["tube_cut0"] = "30"
    form["tube_len1"] = "420"; form["tube_freq1"] = "470"; form["tube_cut1"] = "40"
    form["voice_ratio1"] = "1.1"; form["voice_tol1"] = "1.5"
    post_solve(client, "A", {**form, "base_tube": "T1"})
    data_a = client.get("/api/pages/A").get_json()["data"]
    assert data_a["base_tube"] == "T1"
    assert data_a["latest"]["ok"]

    post_solve(client, "A", {**form, "base_tube": "T2"})
    data_b = client.get("/api/pages/A").get_json()["data"]
    assert data_b["base_tube"] == "T2"
    assert data_b["latest"]["ok"]
    assert data_b["latest"]["payload"]["assignments"] != data_a["latest"]["payload"]["assignments"]
    # The base tube is recognised as the uncut, ratio-1 assignment.
    base_row = next(
        a for a in data_b["latest"]["payload"]["assignments"]
        if a["tube_code"] == "T2"
    )
    assert base_row["cut_mm"] == 0 and base_row["voice_ratio"] == 1.0


def test_preview_does_not_persist(client):
    post_solve(client, "A", two_tube_form())
    form = two_tube_form()
    form["voice_ratio1"] = "1.05"
    r = client.post("/bench/A/preview", data=form)
    assert r.status_code == 200
    body = r.get_json()
    assert body["ok"] is True
    # stored state untouched
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["voices"][1]["ratio"] == 1.02


def test_preview_respects_booked_locks_when_tolerance_changes(client):
    # T2 sounds 512 Hz; S2 targets 510 Hz, so it needs a 2 Hz tolerance.
    form = two_tube_form(t2_freq="512", tol="3")
    post_solve(client, "A", form)
    assert _lock(client, form, 1, "T2").status_code == 303
    # Tightening S2 below the 2 Hz gap makes the uncut, locked T2 infeasible;
    # the preview must report that too, not silently ignore the lock.
    tight = two_tube_form(t2_freq="512", tol="0.1")
    body = client.post("/bench/A/preview", data=tight).get_json()
    assert body["ok"] is False
    assert "锁定管 T2" in (body.get("message") or body.get("error") or "")
    # Preview never writes: the archived good suggestion remains on record.
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is True


def test_preview_flags_stale_lock_when_locked_voice_renamed(client):
    post_solve(client, "A", two_tube_form())
    assert _lock(client, two_tube_form(), 1, "T2").status_code == 303
    form = two_tube_form()
    form["voice_pos1"] = "R2"
    body = client.post("/bench/A/preview", data=form).get_json()
    assert body["ok"] is False
    assert "S2" in body["message"]


def test_reset_wipes_only_that_page(client):
    post_solve(client, "A", two_tube_form())
    form_b = two_tube_form()
    form_b["tube_code0"] = "U1"; form_b["tube_code1"] = "U2"
    form_b["base_tube"] = "U1"
    post_solve(client, "B", form_b)
    client.post("/bench/A/reset")
    a = client.get("/api/pages/A").get_json()["data"]
    b = client.get("/api/pages/B").get_json()["data"]
    assert a["tubes"] == [] and a["latest"] is None and a["locks"] == {}
    assert [t["code"] for t in b["tubes"]] == ["U1", "U2"]


def test_suggestions_page_lists_both(client):
    post_solve(client, "A", two_tube_form())
    html = client.get("/suggestions").get_data(as_text=True)
    assert "页 A" in html and "页 B" in html
    assert "尚无建议" in html  # page B has nothing yet


def test_more_than_eight_tubes_rejected(client):
    form = {}
    for i in range(9):
        form[f"tube_code{i}"] = f"T{i}"
        form[f"tube_len{i}"] = "400"
        form[f"tube_freq{i}"] = "500"
        form[f"tube_cut{i}"] = "10"
        form[f"voice_pos{i}"] = f"S{i}"
        form[f"voice_ratio{i}"] = "1.0" if i == 0 else "1.1"
        form[f"voice_tol{i}"] = "1.0"
    form["base_tube"] = "T0"
    r = client.post("/bench/A/solve", data=form)
    assert r.status_code == 400
    assert "1 至 8 根" in r.get_data(as_text=True)


def test_solve_requires_equal_voice_count(client):
    form = two_tube_form()
    form["voice_ratio1"] = ""
    form["voice_tol1"] = ""
    form["voice_pos1"] = ""
    r = client.post("/bench/A/solve", data=form)
    assert r.status_code == 400


def test_preview_without_data_returns_json(client):
    r = client.post("/bench/A/preview", data={"base_tube": "T1"})
    assert r.status_code == 404
    assert r.get_json()["error"] == "本页尚无实测数据"


def test_locked_row_keeps_lock_value_in_form(client):
    form = two_tube_form()
    form["voice_lock1"] = "T2"
    form["action"] = "lock:1"
    client.post("/bench/A/action", data=form)
    html = client.get("/bench/A").get_data(as_text=True)
    assert 'type="hidden" name="voice_lock1" value="T2"' in html
    # the disabled select that used to drop the value is gone
    assert '<select name="voice_lock1"' not in html


def test_validation_error_echoes_typed_values(client):
    form = two_tube_form()
    form["tube_freq1"] = "abc"  # bad number
    r = client.post("/bench/A/solve", data=form)
    assert r.status_code == 400
    html = r.get_data(as_text=True)
    assert 'value="abc"' in html
    assert "需为数字" in html


# ---------------------------------------------------------------- lock fixes

def _plan_by_position(data):
    return {a["position"]: a for a in data["latest"]["payload"]["assignments"]}


def _lock(client, form, index, tube):
    form = dict(form)
    form[f"voice_lock{index}"] = tube
    form["action"] = f"lock:{index}"
    return client.post("/bench/A/action", data=form, follow_redirects=False)


def three_tube_form():
    """Three tubes, three voices; tolerances wide enough that every tube fits
    its natural voice at cut 0."""
    form = {}
    for i, (code, freq) in enumerate([("T1", "500"), ("T2", "510"), ("T3", "520")]):
        form[f"tube_code{i}"] = code
        form[f"tube_len{i}"] = "400"
        form[f"tube_freq{i}"] = freq
        form[f"tube_cut{i}"] = "30"
    for i, (pos, ratio) in enumerate([("S1", "1.0"), ("S2", "1.02"), ("S3", "1.04")]):
        form[f"voice_pos{i}"] = pos
        form[f"voice_ratio{i}"] = ratio
        form[f"voice_tol{i}"] = "30"
        form[f"voice_lock{i}"] = "none"
    form["base_tube"] = "T1"
    return form


def test_zero_cut_lock_carries_over_previous_plan_and_marks_frozen(client):
    # The old plan assigns T2 -> S2 at cut 0 but the row reads "可截".
    post_solve(client, "A", two_tube_form())
    before = client.get("/api/pages/A").get_json()["data"]
    s2 = _plan_by_position(before)["S2"]
    assert s2["tube_code"] == "T2" and s2["cut_mm"] == 0 and s2["locked"] is False

    r = _lock(client, two_tube_form(), 1, "T2")
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is True
    plan = _plan_by_position(data)
    # Same plan, but the newly locked row is now frozen.
    assert plan["S2"]["tube_code"] == "T2"
    assert plan["S2"]["cut_mm"] == 0
    assert plan["S2"]["locked"] is True
    assert plan["S1"]["locked"] is False
    assert data["latest"]["total_cut"] == before["latest"]["total_cut"]
    assert data["latest"]["base_tube"] == "T1"
    assert "沿用原方案" in data["latest"]["message"]
    # The voice table keeps its assignments instead of losing them.
    voice_map = {v["position"]: v["tube_code"] for v in data["voices"]}
    assert voice_map == {"S1": "T1", "S2": "T2"}
    html = client.get("/bench/A").get_data(as_text=True)
    assert "冻结" in html and "可截" in html


def test_lock_keeps_voice_assignments_in_ledger(client):
    post_solve(client, "A", two_tube_form())
    assert _lock(client, two_tube_form(), 1, "T2").status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert [v["tube_code"] for v in data["voices"]] == ["T1", "T2"]


def test_lock_recomputes_when_old_plan_cannot_be_carried_over(client):
    post_solve(client, "A", three_tube_form())
    # Lock T3 onto S2 while the archived plan had T3 on S3: no carry-over.
    r = _lock(client, three_tube_form(), 1, "T3")
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is True
    plan = _plan_by_position(data)
    assert plan["S2"]["tube_code"] == "T3" and plan["S2"]["locked"] is True
    assert plan["S2"]["cut_mm"] == 0
    voice_map = {v["position"]: v["tube_code"] for v in data["voices"]}
    assert voice_map["S2"] == "T3"
    assert len(set(voice_map.values())) == 3


def test_lock_then_genuinely_infeasible_withdraws_advice_and_assignments(client):
    post_solve(client, "A", three_tube_form())
    assert _lock(client, three_tube_form(), 1, "T3").status_code == 303
    # Tighten S2 tolerance: T3 at 520 Hz cannot reach target 510 uncut.
    form = three_tube_form()
    form["voice_tol1"] = "1"
    assert post_solve(client, "A", form).status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is False
    assert data["latest"]["payload"]["assignments"] == []
    assert all(v["tube_code"] is None for v in data["voices"])
    # Measurements and the lock itself are retained.
    assert data["locks"]["S2"]["tube_code"] == "T3"
    assert [t["code"] for t in data["tubes"]] == ["T1", "T2", "T3"]
    html = client.get("/bench/A").get_data(as_text=True)
    assert "已撤下原截管建议" in html and "截管方案" not in html
    sugg = client.get("/suggestions").get_data(as_text=True)
    assert "未能配齐" in sugg and 'class="plan' not in sugg


def test_lock_books_even_when_group_is_incomplete_and_withdraws_advice(client):
    post_solve(client, "A", three_tube_form())
    form = three_tube_form()
    for key in ("tube_code2", "tube_len2", "tube_freq2", "tube_cut2"):
        form[key] = ""  # two tubes, three voices: not solve-ready yet
    r = _lock(client, form, 1, "T2")
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert [t["code"] for t in data["tubes"]] == ["T1", "T2"]
    assert [v["position"] for v in data["voices"]] == ["S1", "S2", "S3"]
    assert data["locks"]["S2"]["tube_code"] == "T2"
    assert data["latest"]["ok"] is False
    assert data["latest"]["payload"]["assignments"] == []
    assert all(v["tube_code"] is None for v in data["voices"])
    # Completing the group and re-planning produces a fresh valid plan.
    full = three_tube_form()
    full["voice_lock1"] = "T2"
    post_solve(client, "A", full)
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["latest"]["ok"] is True
    assert _plan_by_position(data)["S2"]["tube_code"] == "T2"


def test_losing_lock_race_changes_nothing_and_echoes_submitted_form(client):
    post_solve(client, "A", two_tube_form())
    # Window 1 wins S2 -> T2.
    assert _lock(client, two_tube_form(), 1, "T2").status_code == 303
    # Window 2 loses: same voice, other tube, plus a tampered measurement.
    loser = two_tube_form()
    loser["voice_lock1"] = "T1"
    loser["action"] = "lock:1"
    loser["tube_freq1"] = "513"
    r = client.post("/bench/A/action", data=loser)
    assert r.status_code == 409
    html = r.get_data(as_text=True)
    assert 'name="tube_freq1" value="513"' in html  # typed values echoed back
    data = client.get("/api/pages/A").get_json()["data"]
    # Ledger, lock and suggestion all stay at the winner's state.
    assert data["locks"]["S2"]["tube_code"] == "T2"
    assert next(t for t in data["tubes"] if t["code"] == "T2")["freq_hz"] == 510.0
    assert [v["tube_code"] for v in data["voices"]] == ["T1", "T2"]
    assert data["latest"]["ok"] is True


def test_same_tube_race_books_one_lock_and_keeps_ledger_clean(client):
    post_solve(client, "A", two_tube_form())
    # First window locks T2 onto S2; the second tries T2 onto S1 and loses.
    assert _lock(client, two_tube_form(), 1, "T2").status_code == 303
    r = _lock(client, two_tube_form(), 0, "T2")
    assert r.status_code == 409
    data = client.get("/api/pages/A").get_json()["data"]
    assert list(data["locks"]) == ["S2"]
    assert data["locks"]["S2"]["tube_code"] == "T2"
    assert [t["code"] for t in data["tubes"]] == ["T1", "T2"]


def test_concurrent_lock_requests_leave_exactly_one_lock(app):
    import threading

    client = app.test_client()
    form = three_tube_form()
    post_solve(client, "A", form)
    barrier = threading.Barrier(2)
    outcomes = []

    def contend(tube):
        with app.test_client() as c:
            data = three_tube_form()
            data["voice_lock1"] = tube
            data["action"] = "lock:1"
            barrier.wait()
            outcomes.append(c.post("/bench/A/action", data=data).status_code)

    # Both T2 and T3 are feasible on S2; only the conflict decides the winner.
    t1 = threading.Thread(target=contend, args=("T2",))
    t2 = threading.Thread(target=contend, args=("T3",))
    t1.start(); t2.start(); t1.join(); t2.join()
    assert sorted(outcomes) == [303, 409]
    data = client.get("/api/pages/A").get_json()["data"]
    assert list(data["locks"]) == ["S2"]
    assert len(data["tubes"]) == 3
    assert data["latest"]["ok"] is True


def test_unlock_replans_and_keeps_views_consistent(client):
    post_solve(client, "A", two_tube_form())
    assert _lock(client, two_tube_form(), 1, "T2").status_code == 303
    form = two_tube_form()
    form["action"] = "unlock:1"
    r = client.post("/bench/A/action", data=form, follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"] == {}
    assert data["latest"]["ok"] is True
    plan = _plan_by_position(data)
    assert all(row["locked"] is False for row in plan.values())
    voice_map = {v["position"]: v["tube_code"] for v in data["voices"]}
    for row in plan.values():
        assert voice_map[row["position"]] == row["tube_code"]
    html = client.get("/bench/A").get_data(as_text=True)
    assert "冻结" not in html


def test_unlock_works_with_malformed_entry_form(client):
    post_solve(client, "A", two_tube_form())
    assert _lock(client, two_tube_form(), 1, "T2").status_code == 303
    # The craftsman leaves the tube table in an unparseable half-filled state;
    # unlocking must still succeed as a recovery action.
    bad = two_tube_form()
    bad["tube_freq1"] = ""  # row present but incomplete -> parse error on lock/solve
    bad["action"] = "unlock:1"
    r = client.post("/bench/A/action", data=bad, follow_redirects=False)
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"] == {}


def test_infeasible_lock_on_complete_page_is_rejected_before_booking(client):
    post_solve(client, "A", three_tube_form())
    # S2 target is 510 Hz; T3 sounds 520 and a locked tube cannot be cut.
    form = three_tube_form()
    form["voice_tol1"] = "1"
    r = _lock(client, form, 1, "T3")
    assert r.status_code == 400
    html = r.get_data(as_text=True)
    assert "锁定失败" in html and "锁定管 T3" in html
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"] == {}  # nothing booked
    # Previous good suggestion is untouched by the rejected submit.
    assert data["latest"]["ok"] is True
    assert [v["tube_code"] for v in data["voices"]]


def test_incomplete_group_skips_feasibility_gate_and_still_locks(client):
    post_solve(client, "A", three_tube_form())
    form = three_tube_form()
    for key in ("tube_code2", "tube_len2", "tube_freq2", "tube_cut2"):
        form[key] = ""  # two tubes, three voices: not solve-ready
    # Even a pair that would look impossible on the full page is allowed here.
    r = _lock(client, form, 1, "T2")
    assert r.status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    assert data["locks"]["S2"]["tube_code"] == "T2"


def test_suggestions_and_api_match_ledger_after_carry_over(client):
    post_solve(client, "A", two_tube_form())
    assert _lock(client, two_tube_form(), 1, "T2").status_code == 303
    data = client.get("/api/pages/A").get_json()["data"]
    html = client.get("/suggestions").get_data(as_text=True)
    for row in data["latest"]["payload"]["assignments"]:
        assert row["tube_code"] in html
    assert str(data["latest"]["total_cut"]) in html
    # Base tube, locks and plan all agree across the API and the bench page.
    bench = client.get("/bench/A").get_data(as_text=True)
    assert data["base_tube"] == data["latest"]["base_tube"] == "T1"
    assert f'value="T1" selected' in bench
    assert data["locks"]["S2"]["tube_code"] == "T2"
