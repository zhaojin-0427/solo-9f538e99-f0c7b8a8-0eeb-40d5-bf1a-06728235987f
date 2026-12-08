import itertools
import math
import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from app.solver import (  # noqa: E402
    Tube,
    Voice,
    matching_cuts,
    solve,
    tuned_freq,
    validate_input,
)


def T(code, length, freq, cut):
    return Tube(code, length, freq, cut)


def V(pos, ratio, tol):
    return Voice(pos, ratio, tol)


def brute_force(tubes, voices, locks, base_tube):
    """Reference solver: enumerate every tube permutation and cut vector."""
    tube_by = {t.code: t for t in tubes}
    base_voice = next(v for v in voices if abs(v.ratio - 1.0) <= 1e-9)
    locked = set(locks.values())
    if base_tube in locked and locks.get(base_voice.position) != base_tube:
        return None
    base_freq = tube_by[base_tube].freq
    targets = {v.position: base_freq * v.ratio for v in voices}
    best = None
    for perm in itertools.permutations(tubes):
        assign = {v.position: t for v, t in zip(voices, perm)}
        base_hit = next(v for v in voices if assign[v.position].code == base_tube)
        if base_hit.position != base_voice.position:
            continue
        total = 0
        ok = True
        for v in voices:
            t = assign[v.position]
            if t.code in locks and locks.get(v.position) != t.code:
                ok = False
                break
            if t.code == base_tube:
                cuts = [0] if abs(t.freq - targets[v.position]) <= v.tol + 1e-9 else []
            elif t.code in locked:
                cuts = [0] if abs(t.freq - targets[v.position]) <= v.tol + 1e-9 else []
            else:
                cuts = [
                    c for c in range(0, t.cut_max + 1)
                    if abs(tuned_freq(t, c) - targets[v.position]) <= v.tol + 1e-9
                ]
            if not cuts:
                ok = False
                break
            total += min(cuts)
        if ok and (best is None or total < best):
            best = total
    return best


def test_physics_inverse_square():
    t = T("x", 400.0, 500.0, 10)
    assert tuned_freq(t, 0) == 500.0
    assert math.isclose(tuned_freq(t, 20), 500.0 * (400 / 380) ** 2)
    want = 400 * math.sqrt(500 / 520)
    cut = round(400 - want)
    assert abs(tuned_freq(t, cut) - 520) < 520 * 0.01


def test_min_total_cut_uses_cheapest_in_tolerance_cut():
    tubes = [T("T1", 400.0, 500.0, 20), T("T2", 401.0, 499.5, 20)]
    voices = [V("S1", 1.0, 1.0), V("S2", 1.02, 1.0)]
    sol = solve(tubes, voices, {}, "T1")
    assert sol.ok
    # T2: target 510, needs length 401*sqrt(499.5/510)=396.85 -> cut 4 (397 mm,
    # 509.77 Hz) is the cheapest inside ±1 Hz.
    assert sol.total_cut == 4
    by_pos = {a["position"]: a for a in sol.assignments}
    assert by_pos["S1"]["tube_code"] == "T1"
    assert by_pos["S1"]["cut_mm"] == 0
    assert by_pos["S2"]["tube_code"] == "T2"
    assert by_pos["S2"]["cut_mm"] == 4


def test_minimum_is_global_not_first_feasible():
    tubes = [T("A", 300.0, 400.0, 30), T("B", 302.0, 398.0, 30)]
    voices = [V("S1", 1.0, 0.5), V("S2", 1.05, 0.5)]
    sol = solve(tubes, voices, {}, "A")
    assert sol.ok
    # A must sit on S1 (base, uncut). B needs 420 Hz -> length 294 -> cut 8.
    # A cannot reach 420 in tolerance with only 30 mm either (would need 8,
    # but A is the base and stays put), so total is B's 8 mm.
    assert sol.total_cut == 8
    by_pos = {a["position"]: a for a in sol.assignments}
    assert by_pos["S2"]["tube_code"] == "B"
    assert by_pos["S2"]["cut_mm"] == 8


def test_base_change_changes_targets_and_plan():
    tubes = [T("T1", 400.0, 500.0, 20), T("T2", 420.0, 470.0, 40)]
    voices = [V("S1", 1.0, 1.0), V("S2", 1.1, 1.0)]
    sol_a = solve(tubes, voices, {}, "T1")
    sol_b = solve(tubes, voices, {}, "T2")
    assert sol_a.ok and sol_b.ok
    assert sol_a.base_tube == "T1"
    assert sol_b.base_tube == "T2"
    # T1 base: target 550; T2 needs length 420*sqrt(470/550)=388.2 -> cut 32.
    assert sol_a.total_cut == 32
    # T2 base: target 517; T1 needs length 400*sqrt(500/517)=393.4 -> cut 7.
    assert sol_b.total_cut == 7
    b = {a["position"]: a for a in sol_b.assignments}
    assert b["S1"]["tube_code"] == "T2"
    assert b["S1"]["cut_mm"] == 0
    assert b["S2"]["tube_code"] == "T1"
    # Changing the base changes every target frequency.
    a = {x["position"]: x for x in sol_a.assignments}
    assert a["S2"]["target_hz"] != b["S2"]["target_hz"]


def test_base_tube_never_cut_and_always_on_base_voice():
    tubes = [T("T1", 400.0, 500.0, 20), T("T2", 405.0, 495.0, 20)]
    voices = [V("S1", 1.0, 1.0), V("S2", 1.01, 1.0)]
    sol = solve(tubes, voices, {}, "T2")
    assert sol.ok
    base = next(a for a in sol.assignments if a["tube_code"] == "T2")
    assert base["cut_mm"] == 0
    assert base["voice_ratio"] == 1.0
    # T1 must not be assigned to the base voice as well.
    assert sum(1 for a in sol.assignments if a["voice_ratio"] == 1.0) == 1


def test_lock_freezes_tube_and_keeps_it_on_its_voice():
    tubes = [T("T1", 400.0, 500.0, 20), T("T2", 400.0, 510.0, 20)]
    voices = [V("S1", 1.0, 1.5), V("S2", 1.02, 1.5)]
    sol = solve(tubes, voices, {"S2": "T2"}, "T1")
    assert sol.ok
    by_pos = {a["position"]: a for a in sol.assignments}
    assert by_pos["S2"]["tube_code"] == "T2"
    assert by_pos["S2"]["cut_mm"] == 0
    assert by_pos["S2"]["locked"] is True
    assert by_pos["S1"]["tube_code"] == "T1"


def test_locked_tube_out_of_tolerance_is_infeasible_no_advice():
    tubes = [T("T1", 400.0, 500.0, 20), T("T2", 400.0, 560.0, 20)]
    voices = [V("S1", 1.0, 1.0), V("S2", 1.02, 1.0)]
    sol = solve(tubes, voices, {"S2": "T2"}, "T1")
    assert not sol.ok
    assert sol.assignments == []
    assert "锁定管 T2" in sol.message


def test_same_tube_locked_to_two_voices_rejected():
    tubes = [T("T1", 400.0, 500.0, 20), T("T2", 400.0, 510.0, 20)]
    voices = [V("S1", 1.0, 1.0), V("S2", 1.02, 1.0)]
    try:
        validate_input(tubes, voices, {"S1": "T2", "S2": "T2"}, "T1")
    except ValueError as exc:
        assert "同一根管" in str(exc)
    else:
        raise AssertionError("same tube locked twice must be rejected")


def test_locked_base_cannot_move():
    tubes = [T("T1", 400.0, 500.0, 20), T("T2", 400.0, 505.0, 20)]
    voices = [V("S1", 1.0, 1.0), V("S2", 1.01, 1.0)]
    # T1 locked onto S2, then selected as base: impossible.
    sol = solve(tubes, voices, {"S2": "T1"}, "T1")
    assert not sol.ok
    assert "不能作为基准" in sol.message


def test_no_solution_reports_nothing_and_no_cuts():
    tubes = [T("T1", 100.0, 500.0, 1), T("T2", 100.0, 500.0, 1)]
    voices = [V("S1", 1.0, 0.5), V("S2", 2.0, 0.5)]
    sol = solve(tubes, voices, {}, "T1")
    assert not sol.ok
    assert sol.total_cut is None
    assert sol.assignments == []
    assert sol.message


def test_matching_cuts_targets():
    t = T("x", 500.0, 440.0, 12)
    assert matching_cuts(t, 470.0, 0.01) == []  # needs ~16 mm, capped at 12
    t2 = T("y", 500.0, 440.0, 20)
    cuts = matching_cuts(t2, 470.0, 1.0)
    assert cuts and min(cuts) == 16
    assert all(abs(tuned_freq(t2, c) - 470.0) <= 1.0 + 1e-9 for c in cuts)


def test_input_validation_rejects_bad_data():
    cases = [
        ([T("T1", 400.0, 500.0, 400)], [V("S1", 1.0, 1.0)], {}, "T1"),
        ([T("T1", 400.0, -5.0, 3)], [V("S1", 1.0, 1.0)], {}, "T1"),
        ([T("T1", 400.0, 500.0, 3)], [V("S1", 1.0, 1.0), V("S2", 1.0, 1.0)], {}, "T1"),
        ([T("T1", 400.0, 500.0, 3)], [V("S1", 1.0, 1.0)], {}, "NOPE"),
        ([T("T1", 400.0, 500.0, 3)], [V("S1", 1.0, 1.0), V("S2", 1.1, 1.0)], {}, "T1"),
    ]
    for tubes, voices, locks, base in cases:
        try:
            validate_input(tubes, voices, locks, base)
        except ValueError:
            continue
        raise AssertionError(f"should reject: {tubes} {voices} {base}")


def test_dfs_matches_brute_force_on_random_cases():
    rng = random.Random(2026)
    checked = 0
    for _ in range(200):
        n = rng.randint(1, 4)
        tubes = [
            T(f"T{i}", rng.randint(150, 500), rng.randint(200, 900), rng.randint(0, 20))
            for i in range(n)
        ]
        base = tubes[0].code
        voices = [V(f"S{i}", 1.0, rng.choice([0.2, 0.5, 1.0, 2.0])) for i in range(n)]
        for i in range(1, n):
            voices[i] = V(f"S{i}", round(rng.uniform(1.0, 1.4), 3), rng.choice([0.2, 0.5, 1.0, 2.0]))
        sol = solve(tubes, voices, {}, base)
        expected = brute_force(tubes, voices, {}, base)
        assert sol.ok == (expected is not None), (tubes, voices, sol, expected)
        if sol.ok:
            assert sol.total_cut == expected, (tubes, voices, sol.total_cut, expected)
        checked += 1
    assert checked == 200
