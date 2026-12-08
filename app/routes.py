"""Flask routes for the wind-chime tuning demo.

Pages:
  /                       -> redirect to page A
  /bench/<page>           input form + latest suggestion for page A or B
  /bench/<page>/solve     POST: save latest measurements/voices, then solve
                          with the page's locks, archive the attempt
  /bench/<page>/action    POST: action lock:<i> / unlock:<i> / solve; one form
                          holds both rows, so locking always uses the
                          measurements just submitted
  /bench/<page>/reset     POST: wipe measurements, voices, locks, runs
  /suggestions            both pages side by side
"""

from flask import Blueprint, jsonify, redirect, render_template, request, url_for

from . import db as store
from .solver import MAX_TUBES, Solution, Tube, Voice, solve, validate_input

bp = Blueprint("main", __name__)

PAGES = ("A", "B")
PAGE_LABELS = {"A": "页 A · 工坊调音", "B": "页 B · 校音台"}
ROWS = MAX_TUBES


def _parse_float(raw, label):
    try:
        return float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 需为数字")


def _parse_int(raw, label):
    try:
        return int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label} 需为整数")


def _tubes_from_form(form, rows=ROWS):
    # The form only has MAX_TUBES rows in the UI, but a crafted request could
    # list more; reject instead of silently dropping extras.
    extra = [
        k for k in form.keys()
        if k.startswith("tube_code") and k[len("tube_code"):].isdigit()
        and int(k[len("tube_code"):]) >= ROWS
        and (form.get(k) or "").strip()
    ]
    if extra:
        raise ValueError(f"管数需为 1 至 {MAX_TUBES} 根")
    tubes = []
    for i in range(rows):
        code = (form.get(f"tube_code{i}") or "").strip()
        length = (form.get(f"tube_len{i}") or "").strip()
        freq = (form.get(f"tube_freq{i}") or "").strip()
        cut = (form.get(f"tube_cut{i}") or "").strip()
        if not (code or length or freq or cut):
            continue
        if not (code and length and freq and cut):
            raise ValueError(f"第 {i + 1} 行管：编号、实测长度、基频、可截毫米数都要填")
        tubes.append(
            {
                "code": code,
                "length_mm": _parse_float(length, f"管 {code} 实测长度"),
                "freq_hz": _parse_float(freq, f"管 {code} 基频"),
                "cut_max_mm": _parse_int(cut, f"管 {code} 可截毫米数"),
            }
        )
    return tubes


def _voices_from_form(form, rows=ROWS):
    extra = [
        k for k in form.keys()
        if k.startswith("voice_pos") and k[len("voice_pos"):].isdigit()
        and int(k[len("voice_pos"):]) >= ROWS
        and (form.get(k) or "").strip()
    ]
    if extra:
        raise ValueError(f"声部数需为 1 至 {MAX_TUBES} 个")
    voices = []
    for i in range(rows):
        pos = (form.get(f"voice_pos{i}") or "").strip()
        ratio = (form.get(f"voice_ratio{i}") or "").strip()
        tol = (form.get(f"voice_tol{i}") or "").strip()
        if not (pos or ratio or tol):
            continue
        if not (pos and ratio and tol):
            raise ValueError(f"第 {i + 1} 个声部：编号、频率比、容差都要填")
        voices.append(
            {
                "position": pos,
                "ratio": _parse_float(ratio, f"声部 {pos} 频率比"),
                "tol_hz": _parse_float(tol, f"声部 {pos} 容差"),
            }
        )
    return voices


def _tube_objects(tubes):
    return [Tube(t["code"], t["length_mm"], t["freq_hz"], int(t["cut_max_mm"])) for t in tubes]


def _voice_objects(voices):
    return [Voice(v["position"], float(v["ratio"]), float(v["tol_hz"])) for v in voices]


def _validate_rows(tubes, voices):
    """Check per-row sanity without requiring the page to be solve-ready.

    Used by the lock action, which must work while the craftsman is still
    filling in the rest of the page.
    """
    codes = [t["code"] for t in tubes]
    if len(set(codes)) != len(codes):
        raise ValueError("管编号重复")
    positions = [v["position"] for v in voices]
    if len(set(positions)) != len(positions):
        raise ValueError("声部编号重复")
    if len(tubes) < 1:
        raise ValueError("至少录入一根管")
    for t in tubes:
        if t["length_mm"] <= 0:
            raise ValueError(f"管 {t['code']} 的实测长度必须大于 0")
        if t["freq_hz"] <= 0:
            raise ValueError(f"管 {t['code']} 的基频必须大于 0")
        if t["cut_max_mm"] < 0:
            raise ValueError(f"管 {t['code']} 的可截毫米数不能为负")
        if t["cut_max_mm"] >= t["length_mm"]:
            raise ValueError(f"管 {t['code']} 的可截毫米数不能把管截到 0 或更短")
    for v in voices:
        if v["ratio"] <= 0:
            raise ValueError(f"声部 {v['position']} 的频率比必须大于 0")
        if v["tol_hz"] < 0:
            raise ValueError(f"声部 {v['position']} 的容差不能为负")


def _base_from_form(form, tubes):
    base = (form.get("base_tube") or "").strip()
    if not base and tubes:
        base = tubes[0]["code"]
    return base


def _form_defaults():
    return {
        "tubes": [
            {"code": f"T{i + 1}", "length_mm": "", "freq_hz": "", "cut_max_mm": ""}
            for i in range(ROWS)
        ],
        "voices": [
            {
                "position": f"S{i + 1}",
                "ratio": "",
                "tol_hz": "",
                "lock_tube": "none",
            }
            for i in range(ROWS)
        ],
        "base_tube": "T1",
    }


def _form_from_data(page_data):
    form = _form_defaults()
    for i, t in enumerate(page_data["tubes"][:ROWS]):
        form["tubes"][i] = {
            "code": t["code"],
            "length_mm": t["length_mm"],
            "freq_hz": t["freq_hz"],
            "cut_max_mm": t["cut_max_mm"],
        }
    for i, v in enumerate(page_data["voices"][:ROWS]):
        lk = page_data["locks"].get(v["position"])
        form["voices"][i] = {
            "position": v["position"],
            "ratio": v["ratio"],
            "tol_hz": v["tol_hz"],
            "lock_tube": lk["tube_code"] if lk else "none",
        }
    stored_base = page_data.get("base_tube") or (
        page_data["latest"].get("base_tube") if page_data.get("latest") else None
    )
    codes = {t["code"] for t in page_data["tubes"]}
    if stored_base not in codes:
        stored_base = page_data["tubes"][0]["code"] if page_data["tubes"] else None
    form["base_tube"] = stored_base or "T1"
    return form


def _raw_form_from_request(form):
    """Echo submitted values back into the entry table on a 400.

    Validation errors should not throw away what the craftsman typed; the DB
    still holds the last good measurements, but the inputs show this submit.
    """
    rows = []
    for i in range(ROWS):
        rows.append(
            {
                "code": (form.get(f"tube_code{i}") or "").strip(),
                "length_mm": (form.get(f"tube_len{i}") or "").strip(),
                "freq_hz": (form.get(f"tube_freq{i}") or "").strip(),
                "cut_max_mm": (form.get(f"tube_cut{i}") or "").strip(),
            }
        )
    voice_rows = []
    for i in range(ROWS):
        voice_rows.append(
            {
                "position": (form.get(f"voice_pos{i}") or "").strip(),
                "ratio": (form.get(f"voice_ratio{i}") or "").strip(),
                "tol_hz": (form.get(f"voice_tol{i}") or "").strip(),
                "lock_tube": (form.get(f"voice_lock{i}") or "none").strip(),
            }
        )
    return {
        "tubes": rows,
        "voices": voice_rows,
        "base_tube": (form.get("base_tube") or "").strip(),
    }


def _render_bench(page, error=None, status=200, form_override=None):
    page_data = store.load_page(page)
    form = form_override or _form_from_data(page_data)
    return (
        render_template(
            "bench.html",
            page=page,
            pages=PAGES,
            page_labels=PAGE_LABELS,
            form=form,
            page_data=page_data,
            rows=ROWS,
            error=error,
        ),
        status,
    )


def _lock_issues(page_data, voices, tubes):
    """Locks whose voice/tube no longer exists or whose recorded measurement
    no longer matches the latest measurement.

    Such a lock can no longer identify a physical tube, so the page reports
    infeasible, keeps the measurements and locks, and withdraws any previous
    cut advice.
    """
    positions = {v["position"] for v in voices}
    by_code = {t["code"]: t for t in tubes}
    issues = []
    valid = {}
    for pos, lk in page_data["locks"].items():
        code = lk["tube_code"]
        if pos not in positions:
            issues.append(f"锁定声部 {pos} 在最新声部表中不存在")
            continue
        tube = by_code.get(code)
        if tube is None:
            issues.append(f"锁定管 {code} 在最新管表中不存在")
            continue
        if abs(tube["length_mm"] - lk["locked_len"]) > 1e-6 or abs(
            tube["freq_hz"] - lk["locked_freq"]
        ) > 1e-6:
            issues.append(
                f"声部 {pos} 锁管 {code} 的锁定时数据 "
                f"{lk['locked_len']:g} mm / {lk['locked_freq']:.2f} Hz 与最新实测 "
                f"{tube['length_mm']:g} mm / {tube['freq_hz']:.2f} Hz 不一致"
            )
            continue
        valid[pos] = code
    return issues, valid


def _almost_equal(a, b, eps=1e-9):
    try:
        return abs(float(a) - float(b)) <= eps
    except (TypeError, ValueError):
        return False


def _build_snapshot(tubes, voices, base, locks):
    """The exact inputs a plan was solved against, archived with the run."""
    return {
        "base_tube": base,
        "tubes": [
            {
                "code": t["code"],
                "length_mm": t["length_mm"],
                "freq_hz": t["freq_hz"],
                "cut_max_mm": int(t["cut_max_mm"]),
            }
            for t in tubes
        ],
        "voices": [
            {"position": v["position"], "ratio": v["ratio"], "tol_hz": v["tol_hz"]}
            for v in voices
        ],
        "locks": dict(locks),
    }


def _inputs_match(snapshot, tubes, voices, base):
    """Do the current tube/voice/base inputs equal the archived snapshot?

    Locks are compared separately by the caller.  Floats use a tiny epsilon;
    cut allowances are whole millimetres and compare exactly.
    """
    if not isinstance(snapshot, dict) or snapshot.get("base_tube") != base:
        return False
    snap_tubes = snapshot.get("tubes") or []
    if len(snap_tubes) != len(tubes):
        return False
    for old, now in zip(snap_tubes, tubes):
        if old.get("code") != now["code"]:
            return False
        if not _almost_equal(old.get("length_mm"), now["length_mm"]):
            return False
        if not _almost_equal(old.get("freq_hz"), now["freq_hz"]):
            return False
        if int(old.get("cut_max_mm", -1)) != int(now["cut_max_mm"]):
            return False
    snap_voices = snapshot.get("voices") or []
    if len(snap_voices) != len(voices):
        return False
    for old, now in zip(snap_voices, voices):
        if old.get("position") != now["position"]:
            return False
        if not _almost_equal(old.get("ratio"), now["ratio"]):
            return False
        if not _almost_equal(old.get("tol_hz"), now["tol_hz"]):
            return False
    return True


def _carry_over_plan(previous, tubes, locks):
    """Reuse an archived plan under unchanged inputs and a new lock set.

    Only allowed when every current lock was already pinned by the old plan at
    cut 0 (the typical case: the old plan assigned that exact tube to that
    exact voice with a zero cut).  The assignments themselves are unchanged;
    only the `locked` markers are brought up to date.
    """
    if not previous or not previous.get("ok"):
        return None
    payload = previous.get("payload") or {}
    assignments = payload.get("assignments") or []
    if not assignments:
        return None
    by_pos = {a.get("position"): a for a in assignments}
    tube_codes = {t["code"] for t in tubes}
    for pos, code in locks.items():
        row = by_pos.get(pos)
        if row is None or row.get("tube_code") != code or int(row.get("cut_mm", -1)) != 0:
            return None
        if code not in tube_codes:
            return None
    locked_codes = set(locks.values())
    carried = [dict(a, locked=(a.get("tube_code") in locked_codes)) for a in assignments]
    return Solution(
        ok=True,
        total_cut=previous.get("total_cut"),
        base_tube=previous.get("base_tube"),
        assignments=carried,
        message=(payload.get("message") or previous.get("message") or "")
        + "；锁定更新，沿用原方案并标出新锁定",
    )


def _withdraw_suggestion(page, reason):
    """Clear voice assignments and archive an infeasible run with no plan."""
    sol = Solution(ok=False, message=reason)
    store.set_assignments(page, None)
    store.save_suggestion(page, sol)
    return sol


def _lock_feasibility_error(tubes, voices, base, locks):
    """Try the solver with the prospective lock set on a complete input.

    Returns a user-facing error string when the lock would make the page
    unsolvable, or None when solvable / the page is not solve-ready yet (an
    incomplete group may still be locked; the advice is simply withdrawn).
    """
    if not tubes or len(tubes) != len(voices) or base not in {t["code"] for t in tubes}:
        return None
    try:
        sol = solve(_tube_objects(tubes), _voice_objects(voices), locks, base)
    except ValueError as exc:
        return str(exc)
    if not sol.ok:
        return sol.message
    return None


def _reconcile_after_lock_change(page):
    """Bring suggestion and voice assignments in line with the booked ledger
    after a lock or unlock.

    Order of preference:
      1. Carry over the previous plan when the tube table, voice table and
         base tube are unchanged and every lock already matches that plan at
         cut 0 (covers the zero-cut lock that previously looked "cuttable").
      2. Otherwise, when the page forms a complete solve input, re-solve now
         and archive the new plan (or withdraw everything if unsolvable).
      3. Otherwise withdraw the stale advice; the craftsman may re-plan later.
    """
    page_data = store.load_page(page)
    tubes = page_data["tubes"]
    voices = page_data["voices"]
    base = page_data["base_tube"]
    issues, valid_locks = _lock_issues(page_data, voices, tubes)

    previous = page_data["latest"]
    snapshot = (previous or {}).get("payload", {}).get("snapshot") if previous else None
    if (
        not issues
        and snapshot is not None
        and _inputs_match(snapshot, tubes, voices, base)
    ):
        carried = _carry_over_plan(previous, tubes, valid_locks)
        if carried is not None:
            store.set_assignments(page, carried.assignments)
            store.save_suggestion(
                page, carried, _build_snapshot(tubes, voices, base, valid_locks)
            )
            return carried

    complete = (
        not issues
        and tubes
        and len(tubes) == len(voices)
        and base in {t["code"] for t in tubes}
    )
    if complete:
        try:
            sol = solve(
                _tube_objects(tubes), _voice_objects(voices), valid_locks, base
            )
        except ValueError as exc:
            sol = Solution(ok=False, message=str(exc))
        store.set_assignments(page, sol.assignments if sol.ok else None)
        store.save_suggestion(
            page,
            sol,
            _build_snapshot(tubes, voices, base, valid_locks) if sol.ok else None,
        )
        return sol

    if issues:
        reason = (
            "锁定与最新实测/声部表不一致，保留实测与锁定、撤下原截管建议："
            + "；".join(issues)
        )
    else:
        reason = (
            "管表、声部表未填齐（或基准管缺失），暂不重排；已撤下原截管建议与分配，"
            "填齐后可按最新实测与锁定重排"
        )
    return _withdraw_suggestion(page, reason)


def _save_and_solve(page, tubes, voices, base):
    """Persist latest measurements/voices, solve with stored locks."""
    db = store
    # Validate the measured data itself; entry mistakes are 400s, not solves.
    validate_input(_tube_objects(tubes), _voice_objects(voices), {}, base)

    page_data = db.load_page(page)
    issues, valid_locks = _lock_issues({"locks": page_data["locks"]}, voices, tubes)
    if issues:
        db.save_measurements(page, tubes, voices, base)
        sol = Solution(
            ok=False,
            message="锁定与最新实测/声部表不一致，保留实测与锁定、撤下原截管建议："
            + "；".join(issues),
        )
        db.set_assignments(page, None)
        db.save_suggestion(page, sol)
        return sol

    db.save_measurements(page, tubes, voices, base)
    try:
        sol = solve(_tube_objects(tubes), _voice_objects(voices), valid_locks, base)
    except ValueError as exc:
        sol = Solution(ok=False, message=str(exc))
    db.set_assignments(page, sol.assignments if sol.ok else None)
    db.save_suggestion(
        page,
        sol,
        _build_snapshot(tubes, voices, base, valid_locks) if sol.ok else None,
    )
    return sol


@bp.get("/")
def index():
    return redirect(url_for("main.bench", page="A"))


@bp.get("/bench/<page>")
def bench(page):
    if page not in PAGES:
        return "未知页面", 404
    return _render_bench(page)


@bp.post("/bench/<page>/solve")
def solve_page(page):
    if page not in PAGES:
        return "未知页面", 404
    try:
        tubes = _tubes_from_form(request.form)
        voices = _voices_from_form(request.form)
        base = _base_from_form(request.form, tubes)
        validate_input(_tube_objects(tubes), _voice_objects(voices), {}, base)
    except ValueError as exc:
        return _render_bench(page, str(exc), 400, _raw_form_from_request(request.form))
    if base not in {t["code"] for t in tubes}:
        return _render_bench(
            page,
            f"基准管 {base} 不在最新管表中，请重新选择基准管",
            400,
            _raw_form_from_request(request.form),
        )
    _save_and_solve(page, tubes, voices, base)
    return redirect(url_for("main.bench", page=page), code=303)


def _action_lock(page, tubes, voices, index, base):
    db = store
    raw_form = _raw_form_from_request(request.form)
    if index >= len(voices):
        return _render_bench(page, "锁定失败：该声部行为空", 400, raw_form)
    pos = voices[index]["position"]
    code = (request.form.get(f"voice_lock{index}") or "none").strip()
    if code == "none":
        return _render_bench(
            page, f"锁定失败：请为声部 {pos} 选择一根管", 400, raw_form
        )
    tube = next((t for t in tubes if t["code"] == code), None)
    if tube is None:
        return _render_bench(page, f"锁定失败：管 {code} 不在最新管表中", 400, raw_form)
    # Pre-check against the current ledger so a losing window gets its form
    # bounced without writing anything.  The UNIQUE constraints remain the
    # hard guarantee for two requests racing between check and insert.  The
    # rejected page echoes the submitted form (never the ledger) so the loser
    # keeps what they typed while the account stays untouched.
    page_data = db.load_page(page)
    if pos in page_data["locks"]:
        return _render_bench(page, f"锁定失败：声部 {pos} 已锁一根管", 409, raw_form)
    if any(lk["tube_code"] == code for lk in page_data["locks"].values()):
        return _render_bench(page, f"锁定失败：管 {code} 已锁在别的声部", 409, raw_form)
    # On a complete input, refuse a lock that makes the plan impossible
    # instead of booking a lock that can never be tuned.
    prospective = dict(_lock_issues(page_data, voices, tubes)[1])
    prospective[pos] = code
    feasibility = _lock_feasibility_error(tubes, voices, base, prospective)
    if feasibility:
        return _render_bench(page, f"锁定失败：{feasibility}", 400, raw_form)
    try:
        # Whole group in one transaction: on a lost race the rollback leaves
        # the tube table, voice table, base tube and archived advice untouched.
        db.save_measurements_with_lock(
            page, tubes, voices, base, pos, code,
            tube["length_mm"], tube["freq_hz"],
        )
    except ValueError as exc:
        return _render_bench(page, f"锁定失败：{exc}", 409, raw_form)
    _reconcile_after_lock_change(page)
    return redirect(url_for("main.bench", page=page), code=303)


def _action_unlock(page, voices, index):
    db = store
    if index >= len(voices):
        return redirect(url_for("main.bench", page=page))
    pos = voices[index]["position"]
    db.remove_lock(page, pos)
    _reconcile_after_lock_change(page)
    return redirect(url_for("main.bench", page=page), code=303)


@bp.post("/bench/<page>/action")
def action(page):
    if page not in PAGES:
        return "未知页面", 404
    action_raw = (request.form.get("action") or "").strip()

    # Unlock is a recovery action and must work even when the entry form is
    # half-filled or malformed: resolve the voice row from the ledger instead
    # of demanding a parseable tube table.
    if action_raw.startswith("unlock:"):
        try:
            idx = int(action_raw.split(":", 1)[1])
        except ValueError:
            return _render_bench(page, "解锁失败：未知的声部行", 400)
        ledger_voices = store.load_page(page)["voices"]
        return _action_unlock(page, ledger_voices, idx)

    try:
        tubes = _tubes_from_form(request.form)
        voices = _voices_from_form(request.form)
        base = _base_from_form(request.form, tubes)
    except ValueError as exc:
        return _render_bench(page, str(exc), 400, _raw_form_from_request(request.form))

    if action_raw.startswith("lock:"):
        try:
            idx = int(action_raw.split(":", 1)[1])
        except ValueError:
            return _render_bench(page, "锁定失败：未知的锁定行", 400)
        try:
            _validate_rows(tubes, voices)
        except ValueError as exc:
            return _render_bench(page, f"锁定失败：{exc}", 400)
        return _action_lock(page, tubes, voices, idx, base)
    # everything else behaves like solve
    return solve_page(page)


@bp.post("/bench/<page>/preview")
def preview(page):
    """Recompute a plan from the latest measurements + locks, no archive.

    Used for live "current suggestion" feedback.  Nothing is persisted; the
    form values are not yet the measurement of record.
    """
    if page not in PAGES:
        return "未知页面", 404
    page_data = store.load_page(page)
    if not page_data["tubes"]:
        return jsonify(ok=False, error="本页尚无实测数据"), 404
    try:
        tubes = _tubes_from_form(request.form)
        voices = _voices_from_form(request.form)
        base = _base_from_form(request.form, tubes)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    issues, valid = _lock_issues(page_data, voices, tubes)
    if issues:
        return jsonify(
            ok=False,
            message="锁定与最新实测不一致，保留实测与锁定、撤下截管建议：" + "；".join(issues),
        )
    try:
        # Validate and solve with the locks actually on the books: the form
        # only edits measurements/voices, so the lock set comes from the
        # ledger, not the submitted fields.
        validate_input(_tube_objects(tubes), _voice_objects(voices), valid, base)
        sol = solve(_tube_objects(tubes), _voice_objects(voices), valid, base)
    except ValueError as exc:
        return jsonify(ok=False, error=str(exc)), 400
    return jsonify(
        ok=sol.ok,
        message=sol.message,
        base_tube=sol.base_tube,
        total_cut=sol.total_cut,
        assignments=sol.assignments if sol.ok else [],
    )


@bp.post("/bench/<page>/reset")
def reset_page(page):
    if page not in PAGES:
        return "未知页面", 404
    store.reset_page(page)
    return redirect(url_for("main.bench", page=page), code=303)


@bp.get("/suggestions")
def suggestions():
    db = store
    return render_template(
        "suggestions.html",
        overview={p: db.load_page(p) for p in PAGES},
        pages=PAGES,
        page_labels=PAGE_LABELS,
    )


@bp.get("/api/pages/<page>")
def api_page(page):
    if page not in PAGES:
        return jsonify(ok=False, error="未知页面"), 404
    return jsonify(ok=True, data=store.load_page(page))


@bp.get("/healthz")
def healthz():
    return jsonify(ok=True)
