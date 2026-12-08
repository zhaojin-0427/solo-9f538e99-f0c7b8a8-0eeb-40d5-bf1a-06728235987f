"""Pure solving logic for the wind-chime tuning pages.

No Flask/SQLite imports here so the tricky part is unit-testable.

Physics
-------
A tube of measured (sounding) length L0 has measured base frequency f0.
Cutting it to length L (L <= L0) raises its frequency by the square of the
length ratio::

    f(L) = f0 * (L0 / L) ** 2

Cuts are whole millimetres: L = L0 - c, with integer c in [0, cut_max].

Goal
----
Each voice v has a target ratio r_v against the base tube (the base voice has
ratio exactly 1) and a tolerance tol_v in Hz.  A voice matches a tube when the
tube's tuned frequency lands within tol_v of the target.  Pick a distinct tube
for every voice, choose whole-mm cuts, so that every voice is in tolerance and
the total number of cut millimetres is minimal.

The base tube is the reference: it stays at its measured length (cut 0) and
supplies the Hz scale for every target.  The caller picks which tube is the
base (the UI offers a selector).  Because the base voice is the ratio-1 voice
and the base tube is fixed there, the solver always assigns the base tube to
that voice uncut.

Locks freeze a tube at its measured length and pin it to one voice; locked
tubes may neither be cut nor moved.  Stale locks (the entered measured length
or frequency no longer matches a tube) make the plan infeasible rather than
silently binding to another tube.

If no plan exists, Report Solution.ok False with no assignments; callers must
keep the measured data and locks and show no cut advice.
"""

from dataclasses import dataclass, field

MAX_TUBES = 8
MAX_STEPS = 200_000
_MAX_RATIO_SPAN = 8.0  # guard against absurd inputs blowing up the cut scan


@dataclass(frozen=True)
class Tube:
    code: str
    length: float
    freq: float
    cut_max: int


@dataclass(frozen=True)
class Voice:
    position: str
    ratio: float
    tol: float


@dataclass
class Solution:
    ok: bool
    total_cut: int | None = None
    base_tube: str | None = None
    assignments: list = field(default_factory=list)
    message: str = ""


def tuned_freq(tube: Tube, cut: int) -> float:
    """Estimated frequency after cutting `cut` whole millimetres."""
    return tube.freq * (tube.length / (tube.length - cut)) ** 2


def _within(freq: float, target: float, tol: float) -> bool:
    return abs(freq - target) <= tol + 1e-9


def matching_cuts(tube: Tube, target: float, tol: float):
    """Whole-mm cuts that put the tube within tolerance of `target` Hz."""
    return [
        c for c in range(0, max(0, int(tube.cut_max)) + 1)
        if _within(tuned_freq(tube, c), target, tol)
    ]


def min_cut_for_match(tube: Tube, target: float, tol: float) -> int | None:
    """Cheapest legal cut putting the tube in tolerance, or None."""
    cuts = matching_cuts(tube, target, tol)
    return min(cuts) if cuts else None


def validate_input(tubes, voices, locks, base_tube):
    """Validate raw inputs; raise ValueError with a user-facing message."""
    if not 1 <= len(tubes) <= MAX_TUBES:
        raise ValueError(f"管数需为 1 至 {MAX_TUBES} 根")
    if len(voices) != len(tubes):
        raise ValueError("声部数需与管数相同")
    codes = [t.code for t in tubes]
    if len(set(codes)) != len(codes):
        raise ValueError("管编号重复")
    if base_tube not in codes:
        raise ValueError("基准管必须是已录入的管")
    positions = [v.position for v in voices]
    if len(set(positions)) != len(positions):
        raise ValueError("声部编号重复")
    ones = [v for v in voices if abs(v.ratio - 1.0) <= 1e-9]
    if len(ones) != 1:
        raise ValueError("需恰好一个声部频率比为 1，作为基准声部")
    locked_positions = set()
    locked_tubes = set()
    for t in tubes:
        if not t.length or t.length <= 0:
            raise ValueError(f"管 {t.code} 的实测长度必须大于 0")
        if not t.freq or t.freq <= 0:
            raise ValueError(f"管 {t.code} 的基频必须大于 0")
        if isinstance(t.cut_max, bool) or int(t.cut_max) != t.cut_max:
            raise ValueError(f"管 {t.code} 的可截毫米数必须为整数")
        if t.cut_max < 0:
            raise ValueError(f"管 {t.code} 的可截毫米数不能为负")
        if t.cut_max >= t.length:
            raise ValueError(f"管 {t.code} 的可截毫米数不能把管截到 0 或更短")
    for v in voices:
        if v.ratio <= 0:
            raise ValueError(f"声部 {v.position} 的频率比必须大于 0")
        if v.ratio > _MAX_RATIO_SPAN:
            raise ValueError(f"声部 {v.position} 的频率比过大（上限 {_MAX_RATIO_SPAN:g}）")
        if v.tol < 0:
            raise ValueError(f"声部 {v.position} 的容差不能为负")
    for pos, code in locks.items():
        if pos not in positions:
            raise ValueError("锁定指向不存在的声部")
        if code not in codes:
            raise ValueError("锁定指向不存在的管")
        if pos in locked_positions:
            raise ValueError("每个声部只能锁一根管")
        if code in locked_tubes:
            raise ValueError("同一根管不能锁到两个声部")
        locked_positions.add(pos)
        locked_tubes.add(code)


def solve(tubes, voices, locks, base_tube, max_steps=MAX_STEPS) -> Solution:
    """Find the minimal-total-cut whole-mm tuning plan.

    tubes: list[Tube]
    voices: list[Voice]
    locks: dict voice_position -> tube_code
    base_tube: code of the selected reference tube
    """
    validate_input(tubes, voices, locks, base_tube)
    tube_by_code = {t.code: t for t in tubes}
    voice_by_pos = {v.position: v for v in voices}
    base_voice = next(v for v in voices if abs(v.ratio - 1.0) <= 1e-9)
    locked_codes = set(locks.values())

    base = tube_by_code[base_tube]
    if base_tube in locked_codes:
        # A locked tube cannot move; it may only be the base if it is locked
        # to the base voice.
        if locks.get(base_voice.position) != base_tube:
            return Solution(
                ok=False,
                message=f"基准管 {base_tube} 已锁在别的声部，不能作为基准",
            )
    elif base_voice.position in locks:
        return Solution(
            ok=False,
            message=f"基准声部 {base_voice.position} 已锁定另一根管，基准管不能改选为 {base_tube}",
        )

    base_freq = base.freq
    targets = {pos: base_freq * v.ratio for pos, v in voice_by_pos.items()}

    # Build per-voice options: (tube_code, cheapest_cut_in_tolerance).
    options = {}
    for v in voices:
        if v.position in locks:
            code = locks[v.position]
            tube = tube_by_code[code]
            # Frozen: cut 0 only.  (The base voice always matches itself.)
            if _within(tuned_freq(tube, 0), targets[v.position], v.tol):
                options[v.position] = [(code, 0)]
            else:
                return Solution(
                    ok=False,
                    message=(
                        f"锁定管 {code} 实测 {tube.freq:.2f} Hz 不在声部 "
                        f"{v.position}（目标 {targets[v.position]:.2f} ± {v.tol:g} Hz）容差内，"
                        "且锁定管不能截短"
                    ),
                )
        else:
            opts = []
            for t in tubes:
                if t.code in locked_codes:
                    continue
                cut = min_cut_for_match(t, targets[v.position], v.tol)
                if cut is not None:
                    opts.append((t.code, cut))
            if v.position == base_voice.position:
                # The reference stays uncut; it must occupy the base voice.
                if (base_tube, 0) not in opts:
                    return Solution(
                        ok=False,
                        message=f"基准管 {base_tube} 不在基准声部容差内（基准管不截短）",
                    )
                opts = [(base_tube, 0)]
            else:
                # The base tube is fixed on the base voice and stays uncut;
                # it can never be assigned elsewhere.
                opts = [(c, k) for c, k in opts if c != base_tube]
            if not opts:
                return Solution(
                    ok=False,
                    message=(
                        f"选定基准管 {base_tube} 后，声部 {v.position}"
                        f"（目标 {targets[v.position]:.2f} ± {v.tol:g} Hz）"
                        "无可用管（锁定管不能换位，其余管进不了容差）"
                    ),
                )
            options[v.position] = opts



    total, chosen = _min_total_assignment(options, max_steps)
    if chosen is None:
        return Solution(
            ok=False,
            message="各声部无法同时配到不同的管且都进入容差；未产生截管建议",
        )

    assignments = []
    for item in sorted(chosen, key=lambda a: a["position"]):
        pos = item["position"]
        code = item["tube_code"]
        cut = item["cut_mm"]
        tube = tube_by_code[code]
        v = voice_by_pos[pos]
        final = tuned_freq(tube, cut)
        assignments.append(
            {
                "position": pos,
                "voice_ratio": v.ratio,
                "tol_hz": v.tol,
                "target_hz": targets[pos],
                "tube_code": code,
                "measured_length": tube.length,
                "measured_freq": tube.freq,
                "cut_mm": cut,
                "final_length": tube.length - cut,
                "final_freq": final,
                "delta_hz": final - targets[pos],
                "locked": code in locked_codes,
            }
        )
    return Solution(
        ok=True,
        total_cut=total,
        base_tube=base_tube,
        assignments=assignments,
        message=f"基准管 {base_tube}，总截量 {total} mm",
    )


def _min_total_assignment(options, max_steps):
    """Minimum total cut assignment via DFS branch-and-bound.

    Per (voice, tube) pair only the cheapest in-tolerance cut is kept: any
    larger cut on the same pair only increases the total and cannot help
    distinctness.  With n <= 8 this is plenty fast.
    """
    positions = sorted(options, key=lambda p: (len(options[p]), p))
    best = [None, None]
    steps = 0

    def dfs(i, used, total, chosen):
        nonlocal steps
        steps += 1
        if steps > max_steps:
            return
        if best[0] is not None and total > best[0]:
            return
        if i == len(positions):
            if best[0] is None or total < best[0]:
                best[0] = total
                best[1] = [dict(c) for c in chosen]
            return
        pos = positions[i]
        for code, cut in options[pos]:
            if code in used:
                continue
            used.add(code)
            chosen.append({"position": pos, "tube_code": code, "cut_mm": cut})
            dfs(i + 1, used, total + cut, chosen)
            chosen.pop()
            used.remove(code)

    dfs(0, set(), 0, [])
    if best[1] is None:
        return None, None
    return best[0], best[1]
