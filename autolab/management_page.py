"""Server-rendered management console for the loopback results view."""

from html import escape
from pathlib import Path
from urllib.parse import quote

# The design-interface review page ships only with its data files; a build without them omits the page.
INTERFACES_AVAILABLE = (Path(__file__).resolve().parent / "data" / "interfaces.product.json").is_file()
# The public interface table is always served: at /manage/interfaces when the review page is absent.
PUBLIC_INTERFACES = "/manage/contracts" if INTERFACES_AVAILABLE else "/manage/interfaces"
INTERFACES_LINK = (('<a href="/manage/interfaces">인터페이스</a>' if INTERFACES_AVAILABLE else "")
                   + f'<a href="{PUBLIC_INTERFACES}">{"공개 인터페이스 표" if INTERFACES_AVAILABLE else "인터페이스"}</a>')


STATES = {
    "verified": ("검증됨", "good"), "serving": ("응답 중", "good"),
    "readable": ("읽기 가능", "good"), "recorded": ("기록 있음", "good"),
    "installed": ("설치됨", "neutral"), "unchecked": ("연결 미확인", "neutral"),
    "waiting": ("기록 대기", "neutral"), "missing": ("아직 없음", "neutral"),
    "unavailable": ("읽기 실패", "bad"), "mismatch": ("조립 불일치", "bad"),
    "probe_verified": ("점검 검증됨", "good"), "probe_failed": ("점검 실패", "bad"),
    "not_applicable": ("해당 없음", "neutral"),
}

SOURCES = {
    "asci": "autolab.service", "worker": "autolab.cpu_worker",
    "evidence": "autolab.local_runs", "mori": "autolab.mori",
    "eco": "autolab_physical.eco", "rhub": "autolab_physical.rhub",
    "operator-mcp": "autolab.operator", "eco-mcp": "autolab.integration",
}

STYLE = """
:root{color-scheme:light;--ink:#172a31;--muted:#52676c;--line:#d3dfe0;--accent:#086552}
*{box-sizing:border-box}
body{margin:0;background:#f4f7f6;color:var(--ink);font:15px/1.55 system-ui,sans-serif}
a{color:#075a4b;text-underline-offset:3px}
a:focus,a:focus-visible,summary:focus,summary:focus-visible,button:focus,button:focus-visible,input:focus,input:focus-visible,[tabindex]:focus{outline:3px solid #0b57d0;outline-offset:2px;border-radius:.25rem}
main,nav{max-width:82rem;margin:auto;padding:0 1.5rem}
header{border-bottom:1px solid var(--line);background:white}
nav{min-height:3.6rem;display:flex;align-items:center;gap:1.4rem;flex-wrap:wrap}
nav strong{margin-right:auto;color:#223840}
h1{font-size:clamp(1.9rem,3vw,2.8rem);margin:0;line-height:1.15;letter-spacing:-.06em}
h2{font-size:1.13rem;margin:0 0 .72rem}h3{font-size:1rem;margin:0}
p{margin:.4rem 0;color:var(--muted)}
.hero{padding:2rem 0 1.2rem;display:flex;justify-content:space-between;gap:1rem;align-items:end;flex-wrap:wrap}
.refresh{background:#e0efe9;border:1px solid #bed9ce;padding:.45rem .7rem;border-radius:.45rem;text-decoration:none}
.layout{display:grid;grid-template-columns:minmax(0,4fr) minmax(15rem,2fr);gap:1rem;align-items:start}
.architecture{grid-column:1;grid-row:1}.recent{grid-column:2;grid-row:1}
.panel{background:#fff;border:1px solid var(--line);border-radius:.75rem;padding:1rem;margin-bottom:1rem}
.flows{display:grid;gap:.85rem}.flow{display:grid;grid-template-columns:repeat(auto-fit,minmax(5.1rem,1fr));gap:.8rem;align-items:stretch}
.flow a{position:relative;display:grid;align-content:center;justify-items:start;gap:.2rem;min-height:4.1rem;padding:.45rem .6rem;text-decoration:none;border:1px solid var(--line);border-radius:.45rem;background:#f7faf9}
.flow a+a:before{content:"→";position:absolute;left:-.75rem;top:1.15rem;color:var(--muted)}
.flow a:focus,.flow a:hover{border-color:var(--accent);background:#e0efe9}
.badge{white-space:nowrap;font-size:.78rem;border-radius:.4rem;padding:.10rem .42rem;font-weight:650}
.good{color:#0d513e;background:#d9eee3}.neutral{background:#eaf0ef;color:#465b5a}.bad{background:#fee1d8;color:#8a2d18}
code{font-size:.82rem;overflow-wrap:anywhere;color:#2d4d52}
dl{display:grid;grid-template-columns:auto minmax(0,1fr);gap:.48rem .8rem;margin:0}dt{color:var(--muted)}dd{margin:0;overflow-wrap:anywhere}
.cards{display:grid;grid-template-columns:repeat(auto-fit,minmax(14rem,1fr));gap:.7rem}
.card{border:1px solid var(--line);padding:.75rem;border-radius:.5rem}
.card-top{display:flex;justify-content:space-between;gap:.35rem}
.connections{list-style:none;padding:0;margin:0;display:grid;gap:.37rem}
.connections li{display:flex;align-items:center;gap:.55rem;flex-wrap:wrap}
.connections small{color:var(--muted)}
details{margin:.7rem 0}summary{cursor:pointer;color:#075a4b}
.actions{display:flex;gap:1rem;flex-wrap:wrap;margin-top:.75rem}
.actions a,.refresh{display:inline-flex;align-items:center;min-height:44px}
table{border-collapse:collapse;text-align:left;width:100%}td,th{border-bottom:1px solid var(--line);padding:.45rem .35rem}
footer{color:var(--muted);padding:.2rem 0 1.6rem;font-size:.83rem}
.recent-runs{list-style:none;padding:0;margin:.4rem 0 0;display:grid;gap:.35rem}
.recent-runs a{display:flex;justify-content:space-between;gap:.5rem;flex-wrap:wrap;align-items:center;min-height:44px;
padding:.35rem .6rem;border:1px solid var(--line);border-radius:.45rem;text-decoration:none}
.recent-runs small{color:var(--muted)}
@media(max-width:50rem){.layout{grid-template-columns:1fr}.architecture,.recent{grid-column:auto;grid-row:auto}main,nav{padding:0 .9rem}
td{display:grid;grid-template-columns:6.5em minmax(0,1fr);overflow-wrap:anywhere}
td:before{content:attr(data-label);color:var(--muted)}
thead{position:absolute;clip-path:inset(50%)}tr{display:block;margin-bottom:.5rem}}
@media(max-width:34rem){.hero{align-items:center;padding:1rem 0}.flow{grid-template-columns:1fr 1fr;gap:.5rem}
.flow a+a:before{content:none}.card-top{flex-wrap:wrap}}
"""


def text(value):
    return escape(str(value)) if value is not None else "—"


def badge(state):
    label, variant = STATES[state]
    return f'<span class="badge {variant}">{label}</span>'


RUN_LABELS = {"pending": "대기", "partial": "부분 수거", "collected": "수거 완료",
              "task_timeout": "시간 초과", "not_judged": "미판정"}


def label(value):
    return text(RUN_LABELS.get(value, value))


def rows(values):
    return "<dl>" + "".join(f"<dt>{key}</dt><dd>{value}</dd>" for key, value in values) + "</dl>"


def render_record(audit):
    statuses = {"verified": "무결성 확인", "pending": "확인 대기", "legacy": "이전 기록 형식",
                "failed": "무결성 오류"}
    run_id = audit.get("run_id")
    fields = rows((("연구", text(audit.get("study"))), ("슬롯", text(audit.get("slot"))),
                   ("실행 ID", f'<code>{text(run_id)}</code>'),
                   ("조립 해시", f'<code>{text(audit.get("composition_digest"))}</code>'),
                   ("증거 해시", f'<code>{text(audit.get("evidence_digest"))}</code>'),
                   ("판정 ID", f'<code>{text(audit.get("verdict_id"))}</code>')))
    state = statuses.get(audit.get("integrity"), "조회 실패")
    reason = text(audit.get("reason") or audit.get("error") or "")
    raw = (f' · <a href="/replay/autolab/audit?run={quote(run_id)}">검증 JSON</a>' if run_id else "")
    return f"""<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AutoLab · 실험 기록 검증</title><style>{STYLE}</style>
<header><nav><strong>AutoLab</strong><a href="/manage">시스템 관리</a><a href="/manage/inventory">코드·도구·지원 현황</a>{INTERFACES_LINK}</nav></header>
<main><div class="hero"><h1>실험 기록 검증</h1></div>
<section class="panel"><h2>{state}</h2><p>{reason}</p>{fields}</section>
<footer><a href="/manage#latest">최근 실행 목록</a>{raw}</footer></main></html>"""


PROBE = {"verified": ("검증됨", "good"), "unavailable": ("읽기 실패", "bad"), "unchecked": ("미확인", "neutral"),
         "not_applicable": ("해당 없음", "neutral")}
PROBLEMS = {"basic_edition": "기본판 실행 · 로봇 MCP 비활성", "extension_missing": "AutoLab-P 미설치", "stale": "120초 초과", "no_record": "기록 없음", "interrupted": "점검 중단", "timeout": "시간 초과",
            "exited": "프로세스 종료", "protocol": "응답 형식 오류", "handshake": "초기화 실패",
            "call_error": "고정 호출 오류", "binding_mismatch": "run·로봇 불일치",
            "incomplete_cycle": "주기 미완결(개별 관측만 있음)", "log_unreadable": "호출 기록 읽기 실패"}
CYCLE = {"verified": ("주기 검증됨", "good"), "failed": ("주기 실패", "bad"), "incomplete": ("주기 미완결", "bad"),
         "unchecked": ("미확인", "neutral"), "unavailable": ("기록 읽기 실패", "bad")}


def probe_panel(probe, recording):
    if probe is None:
        return "<p>피지컬 확장이 없어 MCP 서버를 점검하지 않습니다.</p>"
    rows_html = "".join(
        f'<tr><td data-label="서버"><code>{text(check["name"])}</code></td>'
        f'<td data-label="상태"><span class="badge {PROBE[check["state"]][1]}">{PROBE[check["state"]][0]}</span></td>'
        f'<td data-label="개별 관측">{text(PROBE[check["observed"]][0] if check["observed"] else None)}</td>'
        f'<td data-label="등록 도구">{text(check["tools"])}</td><td data-label="고정 호출"><code>{text(check["checked_tool"])}</code></td>'
        f'<td data-label="사유">{text(PROBLEMS.get(check["problem"], check["problem"]))}</td></tr>'
        for check in probe["checks"])
    warn = {"unwritable": '<p><span class="badge bad">호출 기록 불가</span></p>',
            "unreadable": '<p><span class="badge bad">호출 기록 읽기 실패</span> 실험 원장과는 별개입니다.</p>'}.get(recording, "")
    cycle_label, cycle_variant = CYCLE[probe["cycle_state"]]
    return (f'{warn}<p><span class="badge {cycle_variant}" id="probe-cycle">{cycle_label}</span> '
            f'run <code>{text(probe["run_id"])}</code> · 점검 {text(probe["checked_at"])} UTC · '
            f'등록 도구 수는 성공 수가 아닙니다. '
            f'<code>autolab mcp-probe --work-dir DIR --run-id RUN</code></p>'
            f'<table><thead><tr><th>서버</th><th>상태</th><th>개별 관측</th><th>등록 도구</th><th>고정 호출</th><th>사유</th></tr></thead>'
            f'<tbody>{rows_html}</tbody></table>')


LEASE = {"active": ("보유 중", "good"), "completed": ("완료", "good"), "cancelled": ("취소", "neutral"),
         "timeout": ("시간 초과", "bad"), "expired": ("리스 만료", "bad")}


GRANT = {"active": ("유효", "good"), "expired": ("만료", "neutral"), "revoked": ("철회", "neutral")}


def access_panel(access):
    access = access or {"policy": "open", "grants": []}
    if access["policy"] == "open":
        return ('<p><span class="badge neutral" id="access-policy">호출자 검사 없음 · 로컬 데모</span> '
                '이 작업 디렉터리는 MCP 호출자를 검사하지 않습니다. '
                '<code>autolab grant init --work-dir DIR</code>로 적용합니다.</p>')
    if access["policy"] == "unreadable":
        return '<p><span class="badge bad" id="access-policy">권한 기록 읽기 실패</span> 실험 원장과는 별개입니다.</p>'
    rows = "".join(
        f'<tr><td data-label="호출자">{text(g["caller"])} <small><code>{text(g["grant_id"])}</code></small></td>'
        f'<td data-label="상태"><span class="badge {GRANT[g["state"]][1]}">{GRANT[g["state"]][0]}</span></td>'
        f'<td data-label="도구">{text(", ".join(g["tools"]))}</td><td data-label="연구">{text(", ".join(g["studies"]))}</td>'
        f'<td data-label="실행">{text(", ".join(g["runs"]))}</td><td data-label="로봇">{text(", ".join(g["robots"]))}</td></tr>'
        for g in access["grants"])
    return ('<p><span class="badge good" id="access-policy">호출자 검사 적용</span> 모든 MCP 호출은 '
            '<code>AUTOLAB_CALLER_TOKEN</code>의 권한 범위 안에서만 실행됩니다. 토큰은 해시로만 저장합니다.</p>'
            '<table><thead><tr><th>호출자</th><th>상태</th><th>도구</th><th>연구</th><th>실행</th><th>로봇</th></tr></thead>'
            f'<tbody>{rows or "<tr><td colspan=6>발급된 권한이 없습니다.</td></tr>"}</tbody></table>')


def lane_panel(lane):
    if lane is None:
        return ('<p>모의 GPU 레인을 아직 쓰지 않았습니다. 실제 GPU는 연결되어 있지 않습니다. '
                '<code>autolab lane status --work-dir DIR</code></p>')
    if lane.get("unreadable"):
        return '<p><span class="badge bad">레인 기록 읽기 실패</span> 실험 원장과는 별개입니다.</p>'
    slots = "".join(
        f'<tr><td data-label="슬롯"><code>{text(slot["slot_id"])}</code> <span class="badge neutral">mock</span></td>'
        f'<td data-label="현재 fence">{text(slot["fence"])}</td>'
        f'<td data-label="보유">{text(slot["holder"]["run_id"] + " · 시도 " + str(slot["holder"]["attempt"])) if slot["holder"] else "비어 있음"}</td></tr>'
        for slot in lane["slots"])
    leases = "".join(
        f'<tr><td data-label="실행"><code>{text(lease["run_id"])}</code></td><td data-label="시도">{text(lease["attempt"])}</td>'
        f'<td data-label="슬롯 · fence"><code>{text(lease["slot_id"])}</code> · {text(lease["fence"])}</td>'
        f'<td data-label="상태"><span class="badge {LEASE[lease["state"]][1]}">{LEASE[lease["state"]][0]}</span>'
        f'{" <small>(다음 쓰기에서 확정)</small>" if lease.get("settled") is False else ""}</td>'
        f'<td data-label="사유">{text(lease["reason"])}</td></tr>' for lease in lane["recent_leases"])
    refusals = "".join(f'<li><code>{text(row["action"])}</code> {text(row["reason"])} · run <code>{text(row["run_id"])}</code></li>'
                       for row in lane["recent_refusals"])
    return (f'<p><span class="badge neutral" id="lane-mode">모의(mock) · 실제 GPU 아님</span> 어댑터 '
            f'<code>{text(lane["adapter"])}</code>. 승인 범위 안에서만 리스를 주고, 슬롯마다 fence가 오릅니다.</p>'
            f'<table><thead><tr><th>슬롯</th><th>현재 fence</th><th>보유</th></tr></thead><tbody>{slots}</tbody></table>'
            f'<h3 style="margin-top:1rem">최근 시도</h3><table><thead><tr><th>실행</th><th>시도</th><th>슬롯 · fence</th>'
            f'<th>상태</th><th>사유</th></tr></thead><tbody>{leases}</tbody></table>'
            + (f'<h3 style="margin-top:1rem">최근 거부</h3><ul>{refusals}</ul>' if refusals else ""))


def connection_evidence(edge):
    """Probe evidence for an MCP connection, linked to the probe panel, with registrations and calls apart."""
    if "usage" not in edge:
        return ""
    usage = edge["usage"]
    if usage["calls"] is None:
        counts = (f'<small class="usage">등록 도구 {usage["registered"]}개 · 호출 수 미확인 '
                  f'<span class="badge bad">호출 기록 읽기 실패</span></small>')
    else:
        counts = (f'<small class="usage">등록 도구 {usage["registered"]}개 · 호출 운영 {usage["calls"].get("operation", 0)}회 · '
                  f'점검 {usage["calls"].get("probe", 0)}회</small>')
    evidence = edge.get("evidence")
    if not evidence:
        return counts + '<small>같은 실행의 최근 점검 없음</small>'
    return (counts + f'<a class="evidence" href="{evidence["anchor"]}">점검 근거 {text(evidence["checked_at"])} UTC · '
            f'<code>{text(", ".join(evidence["checks"]))}</code></a>')


def render(snapshot):
    modules = {item["id"]: item for item in snapshot["modules"]}

    def flow(ids):
        return '<div class="flow">' + "".join(
            f'<a href="#{key}"><strong>{text(modules[key]["name"])}</strong>{badge(modules[key]["state"])}</a>'
            for key in ids
        ) + "</div>"

    cards = "".join(
        f'<article class="card" id="{key}"><div class="card-top"><h3>{text(item["name"])}</h3>'
        f'{badge(item["state"])}</div><p>{text(item["description"])}</p>'
        f'<code>{SOURCES[key]}</code><p>버전 {text(item["version"])}</p></article>'
        for key, item in modules.items()
    )
    links = "".join(
        f'<li><strong>{text(modules[edge["from"]]["name"])} → {text(modules[edge["to"]]["name"])}</strong>'
        f'<small>{text(edge["contract"])}</small>{badge(edge["state"])}{connection_evidence(edge)}</li>'
        for edge in snapshot["connections"]
    )
    run = snapshot["latest_run"]
    run_detail = "<p>아직 실행 기록이 없습니다.</p><p>터미널에서 <code>autolab demo --work-dir .autolab-demo</code>를 실행하면 결과가 표시됩니다.</p>"
    if run:
        report = run["verdict"] or {}
        summary = rows((("연구 · 슬롯", f'{text(run["study"])} · {text(run["slot"])}'),
                        ("러너", label((run["runner"] or {}).get("reason"))),
                        ("수거", label(run["collection"])), ("공식 판정", label(report.get("official"))),
                        ("대화 수", text(snapshot["latest_room_messages"]))))
        ids = rows((("실행 ID", f'<code>{text(run["run_id"])}</code>'),
                    ("조립 해시", f'<code>{text(run["composition_digest"])}</code>')))
        problem = f'<p>{text(run["collection_problem"])}</p>' if run["collection_problem"] else ""
        run_detail = (f'{summary}{problem}<div class="actions"><a id="latest-run-audit" '
                      f'href="/record?run={quote(run["run_id"])}">기록 검증 보기</a></div>'
                      f'<details><summary>실행 ID 및 조립 해시</summary>{ids}</details>')
    recent_items = "".join(
        f'<li><a class="record-link" href="/record?run={quote(item["run_id"])}">'
        f'<strong>{text(item["study"])} · {text(item["slot"])}</strong>'
        f'<small>{label(item["collection"])} · 판정 {label(item["official"])}</small></a></li>'
        for item in snapshot.get("recent_runs", []))
    recent = snapshot.get("recent_runs", [])
    if len(recent) >= 2:
        run_detail += (f'<div class="actions"><a id="compare-latest" href="/compare?a={quote(recent[1]["run_id"])}'
                       f'&amp;b={quote(recent[0]["run_id"])}">최근 두 실행 비교</a></div>')
    if recent_items:
        run_detail += (f'<h3 style="margin-top:1rem">최근 실행 {len(snapshot["recent_runs"])}건 · 개별 기록</h3>'
                       f'<ul class="recent-runs">{recent_items}</ul>')
    pin_rows = "".join(f'<tr><td data-label="역할">{text(pin["role"])}</td>'
                       f'<td data-label="고정 버전"><code>{text(pin["ref"])}</code></td>'
                       f'<td data-label="인터페이스">{text(pin["interface"])}</td>'
                       f'<td data-label="파일 SHA-256"><code>{text(pin["sha256"])}</code></td></tr>'
                       for pin in snapshot["pins"])
    pins = ("<table><thead><tr><th>역할</th><th>버전 고정</th><th>인터페이스</th><th>파일 SHA-256</th></tr></thead>"
            f"<tbody>{pin_rows}</tbody></table>" if pin_rows else "<p>실행 후 고정 버전을 표시합니다.</p>")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>AutoLab · 시스템 관리</title><style>{STYLE}</style></head>
<body><header><nav><strong>AutoLab</strong><a href="/manage" aria-current="page">시스템 관리</a><a href="/manage/inventory">코드·도구·지원 현황</a>{INTERFACES_LINK}</nav></header>
<main>
<div class="hero"><div><h1>시스템 관리</h1><p>버전 {text(snapshot["version"])} · 확인 시각 {text(snapshot["checked_at"])}</p></div>
<a class="refresh" href="/manage">새로 확인</a></div>
<div class="layout">
<section class="panel recent" aria-labelledby="latest"><h2 id="latest">최근 실행</h2>{run_detail}</section>
<section class="panel architecture" aria-labelledby="architecture"><h2 id="architecture">모듈 아키텍처</h2>
<div class="flows"><div><p>자율실험 운영계</p>{flow(("operator-mcp", "asci", "worker", "evidence", "mori"))}</div>
<div><p>피지컬 에이전트 프레임워크</p>{flow(("eco-mcp", "eco", "rhub"))}</div></div>
<h2 style="margin-top:1rem">연결과 검증 근거</h2><ul class="connections">{links}</ul></section>
</div>
<section class="panel" id="mcp-probe"><h2>MCP 연결 점검</h2>{probe_panel(snapshot.get("mcp_probe"), snapshot.get("mcp_recording"))}</section>
<section class="panel" id="access"><h2>MCP 호출자 권한</h2>{access_panel(snapshot.get("access"))}</section>
<section class="panel" id="mock-lane"><h2>GPU 레인 (모의)</h2>{lane_panel(snapshot.get("mock_lane"))}</section>
<section class="panel"><h2>설치 모듈</h2><div class="cards">{cards}</div></section>
<section class="panel"><h2>최근 실행에 고정된 부품</h2>{pins}</section>
<footer>읽기 전용 · MCP 연결은 같은 실행의 최근 점검(120초 이내)이 있을 때만 점검 결과로 표시하며, 등록 도구 수와 호출 횟수는 따로 셉니다. · <a href="/manage/status">상태 JSON</a></footer>
</main></body></html>"""


SUPPORT = {"implemented": ("구현됨", "good"), "partial": ("부분 구현", "neutral"), "unsupported": ("미지원", "bad")}


def support_badge(state):
    label, variant = SUPPORT.get(state, ("알 수 없음", "bad"))
    return f'<span class="badge {variant}">{label}</span>'


JUMP_STYLE = """
.jump{display:flex;flex-wrap:wrap;gap:.5rem;padding:0;margin:0 0 1rem;min-height:0;max-width:none}
.jump a{display:inline-flex;align-items:center;min-height:44px;padding:0 .9rem;border:1px solid var(--line);
border-radius:.45rem;background:#fff;text-decoration:none}
.jump a:focus,.jump a:hover{border-color:var(--accent);background:#e0efe9}
section[id]{scroll-margin-top:1rem}
@media(max-width:34rem){.jump a{flex:1 1 auto;justify-content:center}}
"""


RECORDING = {"unwritable": "<span class='badge bad'>호출 기록 불가</span> ",
             "unreadable": "<span class='badge bad'>호출 기록 읽기 실패</span> "}
USAGE = {"never_called": ("미호출", "neutral"), "recent_success": ("최근 성공", "good"),
         "recent_error": ("최근 오류", "bad"), "log_unavailable": ("기록 읽기 실패", "bad")}


def usage_badge(usage):
    label, variant = USAGE[usage["state"]]
    count = "—" if usage["calls"] is None else f'{usage["calls"]}회'
    return f'<span class="badge {variant}">{label}</span> 등록 · {count}'


def point(item):
    if not item:
        return "—"
    origin = "probe" if item.get("origin") == "probe" else "운영"
    code = f' · <code>{text(item["code"])}</code>' if item.get("code") else ""
    return f'{text(item["at"])} · {origin}{code}'


def render_inventory(inventory):
    code = inventory["code"]
    package_sections = []
    for package in code["packages"]:
        body = "".join(
            f'<tr><td data-label="모듈"><code>{text(m["module"])}</code></td>'
            f'<td data-label="설명">{text(m["summary"])}</td><td data-label="줄">{text(m["lines"])}</td>'
            f'<td data-label="경계 교차">{text(", ".join(m["crosses_boundary"]) or "—")}</td>'
            f'<td data-label="SHA-256"><details><summary>보기</summary><code>{text(m["sha256"])}</code></details></td></tr>'
            for m in package["modules"])
        data = ", ".join(package["data_files"]) or "—"
        package_sections.append(
            f'<section class="panel" id="pkg-{text(package["package"])}"><h2>{text(package["product"])} · '
            f'<code>{text(package["package"])}</code></h2><p>{text(package["role"])}</p>'
            f'<table><thead><tr><th>모듈</th><th>설명</th><th>줄</th><th>경계 교차</th><th>SHA-256</th></tr></thead>'
            f'<tbody>{body}</tbody></table><p>데이터 파일: <code>{text(data)}</code></p></section>')
    boundary = code["boundary"]
    violations = boundary["violations"]
    boundary_state = ('<span class="badge good">경계 위반 없음</span>' if not violations else
                      '<span class="badge bad">경계 위반 ' + text(len(violations)) + '건</span>')
    servers = []
    for server in inventory["mcp"]["servers"]:
        title = (text(server.get("label", server["server"])) + f' <code>{text(server["server"])}</code>'
                 + (f' · 로봇 <code>{text(server["robot"])}</code>' if server.get("robot") else ""))
        body = "".join(
            f'<tr><td data-label="도구"><code>{text(t["name"])}</code></td><td data-label="종류">{text(t["kind"])}</td>'
            f'<td data-label="설명">{text(t["description"])}</td>'
            f'<td data-label="입력">{text(", ".join(k + ":" + v for k, v in t["inputs"].items()) or "—")}</td>'
            f'<td data-label="필수">{text(", ".join(t["required"]) or "—")}</td>'
            f'<td data-label="호출 상태">{usage_badge(t["usage"])}</td>'
            f'<td data-label="최근 성공">{point(t["usage"]["last_ok"])}</td>'
            f'<td data-label="최근 오류">{point(t["usage"]["last_error"])}</td></tr>' for t in server["tools"])
        errors = server.get("transport_errors") or {"count": 0, "last": None}
        transport_note = (f' · 전송 오류 {errors["count"]}건 (최근 {point(errors["last"])})' if errors["count"]
                          else " · 전송 오류 0건")
        servers.append(f'<section class="panel"><h3>{title} <small>도구 {len(server["tools"])}개</small></h3>'
                       f'<p><code>{text(server["command"])}</code> · {text(server["binding"])}{transport_note}</p>'
                       f'<table><thead><tr><th>도구</th><th>종류</th><th>설명</th><th>입력</th><th>필수</th>'
                       f'<th>호출 상태</th><th>최근 성공</th><th>최근 오류</th></tr></thead>'
                       f'<tbody>{body}</tbody></table></section>')
    support = inventory["support"]
    counts = (" · ".join(f'{support_badge(state)} {support["counts"].get(state, 0)}' for state in SUPPORT)
              if support["items"] else "")
    public = support.get("kind") == "public"
    support_rows = "".join(
        f'<tr id="{text(item["id"])}"><td data-label="ID"><strong>{text(item["id"])}</strong></td>'
        f'<td data-label="항목">{text(item["title"])}</td><td data-label="상태">{support_badge(item["state"])}</td>'
        f'<td data-label="범위·남은 일">{text(item["note"] or "—")}'
        + ('<br><span class="badge bad">코드 참조 없음: ' + text(", ".join(item["code_missing"])) + '</span>' if item["code_missing"] else "")
        + ('<br><span class="badge bad">시험 참조 없음: ' + text(", ".join(item["tests_missing"])) + '</span>' if item.get("tests_missing") else "")
        + "".join(f' <a href="{PUBLIC_INTERFACES}#{quote(key)}">{text(key)}</a>' for key in item.get("interfaces", []))
        + f'</td><td data-label="근거"><details><summary>코드 {len(item["code"])} · 시험 {len(item["tests"])}</summary>'
        + "".join(f'<div><code>{text(ref)}</code></div>' for ref in item["code"] + item["tests"])
        + '</details></td></tr>' for item in support["items"])
    if public:
        support_basis = (f'<p>{text(support["basis"])} <a href="{PUBLIC_INTERFACES}">인터페이스 표</a> · 범위표 SHA-256 '
                         f'<code>{text(support["sha256"])}</code></p>')
    elif support["bundled"]:
        support_basis = f'<p>{text(support["basis"])} 판정 {text(support["assessed_by"])} · {text(support["assessed_at"])}</p>'
    else:
        support_basis = "<p>이 배포판에는 지원 현황표가 포함되어 있지 않습니다.</p>"
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>AutoLab · 코드·도구·지원 현황</title><style>{STYLE}{JUMP_STYLE}</style></head>
<body><header><nav><strong>AutoLab</strong><a href="/manage">시스템 관리</a><a href="/manage/inventory" aria-current="page">코드·도구·지원 현황</a>{INTERFACES_LINK}</nav></header>
<main>
<div class="hero"><div><h1>코드·도구·지원 현황</h1><p>버전 {text(inventory["version"])} · 생성 {text(inventory["generated_at"])} · 설치된 코드에서 생성</p></div>
<a class="refresh" href="/manage/inventory.json">인벤토리 JSON</a></div>
<nav class="jump" aria-label="이 화면의 구역"><a href="#code">코드 구조</a><a href="#mcp">MCP 도구 · 스킬</a><a href="#support">구현·미지원</a></nav>
<section class="panel" id="support"><h2>구현·미지원 구분</h2><p>{counts}</p>
{support_basis}
<table><thead><tr><th>ID</th><th>항목</th><th>상태</th><th>범위·남은 일</th><th>근거</th></tr></thead><tbody>{support_rows}</tbody></table></section>
<section class="panel" id="mcp"><h2>운영 MCP · 로봇 MCP 도구 전체</h2>
<p>{RECORDING.get(inventory["mcp"].get("recording"), "")}서버가 실제로 제공하는 도구 표에서 생성했습니다. 호출 상태는 로컬 기록(mcp-calls.sqlite)의 마지막 호출 순번으로 판정하며, 인자와 응답은 저장하지 않습니다. 스킬: <code>{text(", ".join(inventory["mcp"]["skills"]))}</code>. {text(inventory["mcp"]["unsupported_skills_note"])}</p></section>
{"".join(servers)}
<section class="panel" id="code"><h2>코드 구조</h2><p>{boundary_state} {text(boundary["rule"])}</p></section>
{"".join(package_sections)}
<footer>읽기 전용 · 이 화면은 서버를 시작하거나 기록을 바꾸지 않습니다.</footer>
</main></body></html>"""


CHANGED = {True: '<span class="badge bad">변경</span>', False: '<span class="badge good">같음</span>'}


def render_compare(result):
    nav = ('<header><nav><strong>AutoLab</strong><a href="/manage">시스템 관리</a>'
           '<a href="/manage/inventory">코드·도구·지원 현황</a>' + INTERFACES_LINK + '</nav></header>')
    if "error" in result:
        body = f'<section class="panel"><h2>비교할 수 없습니다</h2><p>{text(result["error"])}</p></section>'
    else:
        def ids(side):
            run = result[side]
            return rows((("실행", f'<a href="/record?run={quote(run["run_id"])}"><code>{text(run["run_id"])}</code></a>'),
                         ("연구 · 슬롯", f'{text(run["study"])} · {text(run["slot"])}'),
                         ("프로필", f'<code>{text(run["recipe_id"])}</code>'),
                         ("조립 해시", f'<code>{text(run["composition_digest"])}</code>'),
                         ("증거 해시", f'<code>{text(run["evidence_digest"])}</code>'),
                         ("판정 ID", f'<code>{text(run["verdict_id"])}</code>'),
                         ("공식 판정", label(run["official"]))))

        def value(item):
            if item is None:
                return "없음"
            if isinstance(item, dict):
                return f'<code>{text(item["ref"])}</code> · if {text(item["interface_version"])}<br><code>{text(item["sha256"])}</code>'
            return f'<code>{text(item)}</code>'

        def table(items, key):
            return ("<table><thead><tr><th>항목</th><th>A</th><th>B</th><th>변경</th></tr></thead><tbody>" + "".join(
                f'<tr><td data-label="항목">{text(item[key])}</td><td data-label="A">{value(item["a"])}</td>'
                f'<td data-label="B">{value(item["b"])}</td><td data-label="변경">'
                f'{CHANGED[item["changed"]]}</td></tr>'
                for item in items) + "</tbody></table>")

        same = "같은 조립" if result["same_composition"] else "다른 조립"
        body = (f'<section class="panel"><h2>{same}</h2><div class="cards"><div class="card"><h3>A</h3>{ids("a")}</div>'
                f'<div class="card"><h3>B</h3>{ids("b")}</div></div></section>'
                f'<section class="panel"><h2>고정 모듈</h2>{table(result["modules"], "role")}</section>'
                f'<section class="panel"><h2>과제 파일</h2>{table(result["case"], "name")}</section>')
    return f"""<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>AutoLab · 실행 비교</title><style>{STYLE}</style>{nav}
<main><div class="hero"><h1>실행 비교</h1></div>{body}
<footer><a href="/manage#latest">최근 실행 목록</a></footer></main></html>"""
