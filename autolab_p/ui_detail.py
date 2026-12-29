"""Pure Studio detail view renderers (Experiment Detail, Physical Panel, Run Detail).

INPUT : (ViewData dict, lang, prop)
OUTPUT: (title, body_html, crumbs, active_tab)
PURITY: 100% pure data -> HTML functions (ZERO pipeline, ZERO agent, ZERO HTTP/disk/SQLite I/O)
MODULE_VERSION 1.0
"""

from urllib.parse import quote

from .ui_charts import arm_chart
from .ui_common import (
    AXES,
    DASH,
    STUDIO_VERSION,
    axes_dots,
    badge,
    card,
    chips,
    diff_details,
    duration,
    e,
    fmt_inline,
    folded,
    kpi,
    link,
    num,
    short,
    size_fmt,
    table,
    tr,
    with_lang,
)

MODULE_VERSION = "1.1"
_CAP_KEYS = (
    "reach_precision", "obstacle_clearance", "grasp_stability", "recovery_resilience", "safety_compliance",
)


def _sec_label(key, lang):
    lbl = tr(lang, f"sec_{key}")
    return key.replace("_", " ") if lbl == f"sec_{key}" else lbl


def _secondary_and_capabilities_panel(data, lang="en"):
    t = lambda k, **kw: tr(lang, k, **kw)
    sec_by_arm = data.get("secondary_by_arm") or {}
    if not sec_by_arm:
        return ""
    arms = list(sec_by_arm.keys())
    all_keys = sorted({k for m in sec_by_arm.values() for k in m})
    if not all_keys:
        return ""
    rows = [{"key": k, "label": _sec_label(k, lang), **{a: sec_by_arm[a].get(k) for a in arms}} for k in all_keys]
    cols = [(t("col_metric"), lambda r: f'<b>{e(r["label"])}</b>', "wrap")]
    for a in arms:
        cols.append((a, lambda r, arm=a: num(r.get(arm), 4, sign=(r["key"] == "generalization_gap")), "num"))
    tbl_h = table(rows, cols, t("empty_arms"))

    cap_keys = [k for k in _CAP_KEYS if k in all_keys]
    cap_html = ""
    if cap_keys:
        boxes = []
        for ck in cap_keys:
            arm_bars = []
            for a in arms:
                v = sec_by_arm[a].get(ck)
                if not isinstance(v, (int, float)):
                    continue
                pct = max(2.0, min(100.0, round(float(v) * 100.0, 1)))
                cls = "fill done" if v >= 0.85 else ("fill" if v >= 0.6 else "fill warn")
                svg = (
                    '<svg class="cap-svg" viewBox="0 0 100 7" aria-hidden="true">'
                    '<rect class="track" x="0" y="0" width="100" height="7" rx="3"/>'
                    f'<rect class="{cls}" x="0" y="0" width="{pct}" height="7" rx="3"/></svg>'
                )
                arm_bars.append(
                    f'<div class="cap-arm"><div class="cap-arm-lbl"><span>{e(a)}</span>'
                    f'<b>{v:.3f}</b></div>{svg}</div>'
                )
            boxes.append(
                f'<div class="cap-box"><div class="cap-head"><span>{e(_sec_label(ck, lang))}</span>'
                f'<code>{e(ck)}</code></div>{"".join(arm_bars)}</div>'
            )
        cap_html = f'<h3>{e(t("card_capabilities"))}</h3><div class="cap-grid">{"".join(boxes)}</div>'
    return card(t("card_secondary"), tbl_h + cap_html)


def _drilldown_panel(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    dd = data.get("drilldown") or {}
    total_eval = int(dd.get("total_evaluated", 0))
    failures = dd.get("failures") or []
    if not total_eval and not failures:
        return ""
    if not failures:
        ok_b = f'<span class="b ok">{e(t("drill_all_passed", n=total_eval))}</span>'
        return card(t("card_drilldown", n=0), f"<p>{ok_b}</p>")
    cols = [
        (t("col_slot"), lambda r: e(r.get("slot"))),
        (t("col_task_ep"), lambda r: f'<code>{e(r.get("id"))}</code>'),
        (t("col_split"), lambda r: badge(r.get("split") or "-", lang=lang)),
        (t("col_detail"), lambda r: e(r.get("detail") or "-"), "wrap"),
        (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 10, tail=True), lang, prop)),
    ]
    open_attr = " open" if len(failures) <= 12 else ""
    inner = (
        f'<details{open_attr}><summary>{e(t("drill_toggle", n=len(failures)))}</summary>'
        + table(failures, cols, t("empty_outputs")) + "</details>"
    )
    return card(t("card_drilldown", n=len(failures)), inner)


def _physical_panel(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    phys = data.get("physical") or {}
    runs = phys.get("runs") or []
    env_specs = data.get("env_specs") or {}
    envs = phys.get("environments") or {}
    bridges = data.get("bridges") or []
    if not (envs or bridges or any(r.get("safety") or r.get("episodes") or r.get("room_messages") for r in runs)):
        return ""
    env_cards = []
    for pin in sorted(envs):
        sp = env_specs.get(pin)
        if isinstance(sp, dict) and sp.get("safety"):
            saf = sp["safety"]
            meta = [
                ("mode", b(sp.get("mode"))), ("simulator", b((sp.get("simulator") or {}).get("engine"))),
                ("embodiment", e((sp.get("embodiment") or {}).get("kind"))),
                ("on_violation", b(saf.get("on_violation"))),
            ]
            if bridges:
                meta.append(("bridges", " ".join(badge(br, key="phys") for br in bridges)))
            env_cards.append(f'<div class="row"><span class="b phys">{e(pin)}</span> {chips(meta)}</div>')
        elif isinstance(sp, dict) and sp.get("error"):
            env_cards.append(
                f'<div class="row"><span class="b phys">{e(pin)}</span> '
                f'<span class="b bad">{e(sp["error"])}</span></div>'
            )
        else:
            env_cards.append(f'<div class="row"><span class="b phys">{e(pin)}</span> {short(envs[pin])}</div>')
    audit_rows = [r for r in runs if r.get("safety") or r.get("episodes") or r.get("room_messages") is not None]
    cols = [
        (t("col_slot"), lambda r: e(r.get("slot"))),
        (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True), lang, prop)),
        (t("col_intervention"), lambda r: b(r.get("intervention"))),
        (t("col_violations"), lambda r: e((r.get("safety") or {}).get("violation_count", 0)), "num"),
        (t("col_steps"), lambda r: e((r.get("safety") or {}).get("steps_checked", 0)), "num"),
        (t("col_episodes"), lambda r: e((r.get("episodes") or {}).get("count", 0)), "num"),
        (t("col_success"), lambda r: num((r.get("episodes") or {}).get("success_rate"), 3), "num"),
        (t("col_mean_reward"), lambda r: num((r.get("episodes") or {}).get("mean_reward"), 3), "num"),
    ]
    svgs = [r for r in runs if "trajectory.svg" in (r.get("artifacts") or [])][:6]
    gal = ""
    if svgs:
        gal_cards = []
        for r in svgs:
            rid = r["run_id"]
            gal_cards.append(
                f'<div class="traj-card"><div class="row"><b>{e(r.get("slot"))}</b> {b(r.get("intervention"))} '
                f'<span class="b ok">{e(t("sha_verified"))}</span> {link("run", rid, e(t("inspect")), lang, prop)}'
                f'</div><img class="traj-img" src="/run/{e(rid)}/artifact/trajectory.svg" alt="trajectory"></div>'
            )
        gal = '<div class="traj-grid">' + "".join(gal_cards) + "</div>"
    int_badges = " ".join(b(x) for x in (phys.get("interventions") or [])) or DASH
    summ = '<div class="row">' + chips([
        (t("col_intervention"), int_badges),
        (t("col_episodes"), e(phys.get("total_episodes", 0))),
        (t("col_violations"), e(phys.get("total_violations", 0))),
    ]) + "</div>"
    return card(
        t("card_phys_studio"),
        "".join(env_cards) + summ + table(audit_rows, cols, t("empty_phys")) + gal,
        cls="phys-panel",
    )


def render_exp(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    exp_id = data["exp_id"]
    status, compared = data["status"], data["compare"]
    traced, phys = data["trace"], data["physical"]
    rows = data["rows"]
    saved, ov = data.get("saved_overview"), data.get("overview") or {}
    agent_enabled = bool(data.get("agent_enabled"))
    crit, delta, arms = compared.get("criteria") or {}, compared.get("delta") or {}, compared.get("arms") or {}
    iv = delta.get("interval") if isinstance(delta.get("interval"), dict) else {}
    sa = next(iter(arms.values()), {}) if not crit.get("compare") else {}
    if saved:
        meta_b = f'<span class="b ok">{e(t("ov_author", author=saved.get("author") or "i-agent"))}</span>'
    else:
        meta_b = f'<span class="b info">{e(t("ov_auto"))}</span>'
    act_u = with_lang("/agent", lang, prop)
    if agent_enabled:
        ov_btn = (
            f'<form method="post" action="{e(act_u)}"><input type="hidden" name="lang" value="{e(lang)}">'
            f'<input type="hidden" name="action" value="author_overview">'
            f'<input type="hidden" name="exp_id" value="{e(exp_id)}">'
            f'<input type="hidden" name="return_to" value="exp">'
            f'<button class="btn primary" type="submit">{e(t("btn_author_ov"))}</button></form>'
        )
    else:
        ov_btn = f'<a class="btn primary" href="{e(with_lang("/agent", lang, prop))}">{e(t("btn_author_ov"))}</a>'
    ov_fields = (
        ("background", t("ov_bg")), ("comparison", t("ov_cmp")),
        ("findings", t("ov_find")), ("next_steps", t("ov_next")),
    )
    boxes = "".join(
        f'<div class="ov-box"><h3>{e(lbl)}</h3><p>{fmt_inline(ov.get(k) or "")}</p></div>'
        for k, lbl in ov_fields if ov.get(k)
    )
    ov_html = (
        f'<section class="card hero" id="overview"><div class="ov-head"><div><h2>{e(t("card_overview"))}</h2>'
        f'<div class="row">{meta_b}</div></div>{ov_btn}</div>'
        f'<p class="ov-summary">{fmt_inline(ov.get("summary") or "")}</p>'
        f'<div class="ov-grid">{boxes}</div>{diff_details((saved or {}).get("code_diff"), lang)}</section>'
    )
    if crit.get("compare"):
        ci_sub = (
            f'95% CI [{num(iv.get("low"))}, {num(iv.get("high"))}] · '
            f'n={e(delta.get("n"))} · {e(crit.get("metric"))}'
        )
        mkpi = kpi(t("compare_title", cmp=crit.get("compare")), num(delta.get("mean"), sign=True), ci_sub)
    else:
        mkpi = kpi(
            t("measure_title", metric=crit.get("metric") or ""),
            num(sa.get("mean")),
            f'n={e(len(sa.get("values") or {}))}',
        )
    pins = traced.get("specs") or {}
    eval_done = sum(1 for r in rows if r.get("stage") == "eval" and r.get("state") == "ended")
    probs_h = "".join(f'<div class="alert"><b>problem</b> {e(p)}</div>' for p in (compared.get("problems") or []))
    v_sub = f'{e(t("col_state"))} {b(status["state"])} · {e(t("col_tier"))} {b(compared.get("tier"))}'
    slot_val = f'{e(eval_done)}<span class="sub"> {e(t("evals_of", n=len(status["slots"])))}</span>'
    hero = (
        ov_html + probs_h + '<div class="grid">'
        + kpi(t("kpi_verdict"), b(compared.get("verdict")), v_sub)
        + mkpi
        + kpi(t("kpi_slots_runs"), slot_val, e(t("runs_recorded", n=len(rows))))
        + kpi(t("kpi_specs"), chips((k, e(v)) for k, v in pins.items() if v), f'plan {short(status["plan_digest"])}')
        + "</div>"
    )
    arm_int = {
        str(rr.get("slot") or "").split("/", 1)[0]: rr.get("intervention")
        for rr in (phys.get("runs") or []) if rr.get("intervention")
    }
    arm_cols = [
        (t("col_arm"), lambda r: f'<b>{e(r["arm"])}</b>'),
        (t("col_mean"), lambda r: num(r.get("mean")), "num"),
        (t("col_per_seed"), lambda r: chips((k, num(v)) for k, v in sorted((r.get("values") or {}).items())), "wrap"),
        (
            t("col_arm_safety"),
            lambda r: (
                chips((k, e(v)) for k, v in sorted((r.get("not_judged") or {}).items()))
                if r.get("not_judged") else b(arm_int.get(r["arm"], "verified"))
            ),
        ),
        (t("col_tiers"), lambda r: " ".join(b(ti) for ti in r.get("tiers") or [])),
    ]
    metric_s = str(crit.get("metric") or "metric")
    arms_rows = [{"arm": n, **a} for n, a in arms.items()]
    arms_c = card(
        t("card_arms", metric=metric_s),
        arm_chart(arms, metric_s) + table(arms_rows, arm_cols, t("empty_arms")),
    )
    run_cols = [
        (t("col_slot"), lambda r: e(r["slot"])),
        (t("col_run"), lambda r: link("run", r["run_id"], short(r["run_id"], 12, tail=True), lang, prop)),
        (t("col_stage_eval"), lambda r: e(r["stage"] + (f' · {r["evaluator"]}' if r.get("evaluator") else ""))),
        (t("col_state"), lambda r: b(r["state"], r.get("refusal"))),
        (t("col_label"), lambda r: b(r.get("label"))),
        (t("col_duration"), duration, "num"),
        (t("col_5axes"), axes_dots),
        (t("col_intervention"), lambda r: b(r.get("intervention"))),
        (
            t("col_node_dev"),
            lambda r: f'{e((r.get("binding") or {}).get("node"))} {short((r.get("binding") or {}).get("device"))}',
        ),
    ]
    parent = data.get("problem")
    ask_q = f"실험 {exp_id} 결과 분석해줘" if lang == "ko" else f"Analyze experiment {exp_id}"
    ask_href = with_lang(f"/agent?prompt={quote(ask_q, safe='')}", lang, prop)
    if parent:
        p_href = with_lang(f"/problem/{parent['problem_id']}", lang, prop)
        p_lbl = t("exp_parent_bar", title=parent["title"], idx=parent["exp_index"], total=parent["experiment_count"])
        pbar = (
            f'<div class="parent-bar"><span>{e(p_lbl)}</span><div class="row">'
            f'<a class="btn" href="{e(p_href)}">← {e(t("btn_open_problem"))}</a>'
            f'<a class="btn primary" href="{e(ask_href)}">{e(t("btn_ask_exp"))}</a></div></div>'
        )
        crumbs = (("problem", parent["problem_id"], parent["title"]), ("", "", f"#{parent['exp_index']} · {exp_id}"))
    else:
        pbar = f'<div class="row"><a class="btn primary" href="{e(ask_href)}">{e(t("btn_ask_exp"))}</a></div>'
        crumbs = (("", "", exp_id),)
    run_tbl = f'<div class="legend">{e(t("axes_legend"))}</div>' + table(rows, run_cols, t("empty_runs"))
    foot = (
        f'<footer>AutoLab Studio v{e(STUDIO_VERSION)} · MITNC-1.0 · '
        f'plan_digest <code>{e(status["plan_digest"])}</code></footer>'
    )
    body = (
        pbar + hero + arms_c
        + _secondary_and_capabilities_panel(data, lang)
        + _drilldown_panel(data, lang, prop)
        + _physical_panel(data, lang, prop)
        + card(t("card_run_matrix", n=len(rows)), run_tbl)
        + folded(t("fold_conclusion"), {"conclusion": traced["conclusion"], "reused": traced["reused"]})
        + foot
    )
    return t("title_exp", id=exp_id), body, crumbs, "experiments"


def render_run(data, lang="en", prop=False):
    t = lambda k, **kw: tr(lang, k, **kw)
    b = lambda v, ti=None, key=None: badge(v, ti, key, lang)
    run_id, run, phys_run = data["run_id"], data["run"], data.get("physical") or {}
    bn, env = run.get("binding") or {}, run.get("environment") or {}
    metrics = run.get("metrics") if isinstance(run.get("metrics"), dict) else {}
    first = metrics.get("primary") if isinstance(metrics.get("primary"), dict) else {}
    axis_cards = '<div class="grid-5">' + "".join(
        f'<div class="axis-card"><div class="label">{e(t(f"axis_{a}"))}</div>{b(run.get(a))}</div>' for a in AXES
    ) + "</div>"
    if data.get("log_error"):
        log_h = f'<p class="muted">log unavailable: {e(data["log_error"])}</p>'
    else:
        lg = data.get("log") or {}
        log_pre = (
            f'<pre>{e(lg["log_tail"])}</pre>'
            if lg.get("log_tail") else f'<p class="muted">{e(t("empty_log"))}</p>'
        )
        log_h = (
            f'<div class="row">{b(lg.get("source"))} <span class="sub">{size_fmt(lg.get("size"))} · '
            f'<a href="/api/run/{e(run_id)}/log">JSON</a></span></div>{log_pre}'
        )
    if data.get("artifacts_error"):
        art_card = card(t("card_artifacts_err"), f'<p class="muted">{e(data["artifacts_error"])}</p>')
    else:
        files = data.get("artifact_files") or []
        previews = data.get("artifact_previews") or []
        art_cols = [
            (t("col_path"), lambda f: f'<code>{e(f["path"])}</code>'),
            (t("col_size"), lambda f: size_fmt(f.get("size")), "num"),
            (t("col_sha256"), lambda f: short(f.get("sha256"), 16)),
            (t("col_status"), lambda f: f'<span class="b ok">{e(t("verified_short"))}</span>'),
            (
                t("col_api"),
                lambda f: f'<a href="/api/run/{e(run_id)}/artifact?path={e(quote(f["path"], safe=""))}">JSON</a>',
            ),
        ]
        art_h = table(files, art_cols, t("empty_outputs"))
        for item in previews:
            p = item["path"]
            if item.get("is_svg"):
                art_h += (
                    f'<div class="traj-card"><div class="row"><code>{e(p)}</code> '
                    f'<span class="b ok">{e(t("sha_verified"))}</span></div>'
                    f'<img class="traj-img" src="/run/{e(run_id)}/artifact/{e(p)}" alt="{e(p)}"></div>'
                )
            elif item.get("error"):
                art_h += f'<div class="alert">{e(p)}: {e(item["error"])}</div>'
            else:
                inner = (
                    f'<p class="muted">{e(t("binary_art"))}</p>'
                    if item.get("is_binary") else f'<pre>{e(item.get("text") or "")}</pre>'
                )
                art_sum = e(t("preview_art", path=p, size=size_fmt(item.get("size"))))
                art_h += f"<details><summary>{art_sum}</summary>{inner}</details>"
        art_card = card(t("card_artifacts", n=len(files)), art_h)
    traj = phys_run.get("trajectory") or {}
    meta = [
        (t("col_experiment"), link("exp", run.get("exp_id"), lang=lang, prop=prop)),
        (t("col_slot"), e(f"{run.get('slot')} · {run.get('stage')}")),
        (t("prov_env"), badge(traj.get("env_pin"), key="phys") if traj.get("env_pin") else DASH),
        (t("col_node_dev"), e(f"{bn.get('node', '-')} / {bn.get('device', '-')}")),
        (t("prov_bridges"), " ".join(badge(br, key="phys") for br in (env.get("bridges") or [])) or DASH),
        (t("prov_evidence_digest"), short(run.get("evidence_digest"), 20)),
        (t("prov_job_digest"), short(run.get("job_digest"), 20)),
    ]
    alert = f'<div class="alert"><b>refusal</b> {e(run.get("refusal"))}</div>' if run.get("refusal") else ""
    v_cnt = (phys_run.get("safety") or {}).get("violation_count", 0)
    kv_cols = [(t("col_field"), lambda r: e(r[0])), (t("col_value"), lambda r: r[1], "wrap")]
    st_sub = f'{e(t("run_label_pfx"))} {b(run.get("label"))} · {e(t("run_tier_pfx"))} {b(run.get("tier"))}'
    body = (
        alert + '<div class="grid">'
        + kpi(t("kpi_state"), b(run.get("state")), st_sub)
        + kpi(t("kpi_duration"), duration(run), f'{e(t("run_exit_pfx"))} {e(run.get("exit_code"))}')
        + kpi(t("kpi_primary"), num(first.get("value")), f'{e(first.get("name") or "-")} · n={e(metrics.get("n"))}')
        + kpi(t("kpi_intervention"), b(run.get("intervention")), f"{e(t('col_violations'))} {e(v_cnt)}")
        + "</div>" + card(t("card_five_axes"), axis_cards)
        + card(t("card_provenance"), table(meta, kv_cols, kind="kv"))
        + card(t("card_logs"), log_h) + art_card
        + folded(t("fold_trace"), run) + f'<footer>run_id <code>{e(run_id)}</code></footer>'
    )
    crumbs = (("exp", run.get("exp_id"), run.get("exp_id")), ("", "", "run …" + str(run_id)[-12:]))
    return t("title_run", slot=run.get("slot")), body, crumbs, "experiments"
