"""Server-rendered public interface table: install unit, call direction, input/output, ledger owner, evidence."""

from urllib.parse import quote

from .management_page import INTERFACES_LINK, JUMP_STYLE, PUBLIC_INTERFACES, STYLE, text

REF = {"found": ("확인", "good"), "missing": ("없음", "bad"), "extension_missing": ("확장 미설치", "neutral"),
       "not_shipped": ("소스 배포본에 포함", "neutral")}
STORE = {"missing": ("아직 없음", "neutral"), "readable": ("읽기 가능", "good"), "unavailable": ("읽기 실패", "bad")}
CYCLE = {"verified": ("주기 검증됨", "good"), "failed": ("주기 실패", "bad"), "incomplete": ("주기 미완결", "bad"),
         "unchecked": ("미확인", "neutral"), "unavailable": ("기록 읽기 실패", "bad"),
         "not_applicable": ("해당 없음", "neutral")}

PAGE_STYLE = """
.contracts td{vertical-align:top}.contracts small{display:block;color:var(--muted)}
.refs div{margin:.15rem 0}.refs .badge{margin-right:.3rem}
.contracts tr:target{background:#e0efe9}
"""


def chip(table, state):
    label, variant = table.get(state, (state, "neutral"))
    return f'<span class="badge {variant}">{text(label)}</span>'


def refs(states):
    return "".join(f'<div>{chip(REF, state)}<code>{text(ref)}</code></div>' for ref, state in states.items())


def tests_summary(states):
    values = set(states.values())
    if "missing" in values:
        return chip(REF, "missing")
    return chip(REF, "found") if values == {"found"} else chip(REF, "not_shipped")


def observed(value):
    if value is None:
        return '<small>실행 중 관측 항목 없음 · 코드와 시험으로 확인</small>'
    if value["kind"] == "view":
        return chip({"serving": ("응답 중 (이 화면)", "good")}, "serving")
    if value["kind"] == "store":
        return f'<code>{text(value["store"])}</code> {chip(STORE, value["state"])}'
    if value["kind"] == "probe":
        when = f' · {text(value["checked_at"])} UTC' if value["checked_at"] else ""
        return f'{chip(CYCLE, value["state"])}<small>최근 점검{when}</small><a href="/manage#mcp-probe">점검 결과</a>'
    registered = "".join(
        f'<div><code>{text(name)}</code> {"등록 " + str(count) if count else chip({"none": ("미등록", "neutral")}, "none")}</div>'
        for name, count in value["registered"].items())
    calls = value["calls"]
    if calls is None:
        return (f'{registered}<small>호출 수 미확인</small>'
                f'{chip({"unreadable": ("호출 기록 읽기 실패", "bad")}, "unreadable")}')
    return (f'{registered}<small>호출 운영 {calls.get("operation", 0)}회 · 점검 {calls.get("probe", 0)}회 '
            f'(등록은 호출이 아님)</small>')


def render_contracts(result):
    units = result["units"]
    body = "".join(
        f'<tr id="{text(row["id"])}"><td data-label="ID"><strong>{text(row["id"])}</strong><small>{text(row["title"])}</small></td>'
        f'<td data-label="설치 단위">{text(units.get(row["unit"], row["unit"]))}</td>'
        f'<td data-label="호출 방향">{text(row["from"])} → {text(row["to"])}</td>'
        f'<td data-label="입력 · 출력">{text(row["input"])}<small>→ {text(row["output"])}</small></td>'
        f'<td data-label="원장 · 소유">'
        + (f'<code>{text(row["ledger"]["store"])}</code><small><code>{text(row["ledger"]["owner"])}</code></small>'
           if row["ledger"]["store"] else '<small>기록하지 않음 (읽기 또는 전달)</small>')
        + f'</td><td data-label="코드 · 시험" class="refs">{refs(row["code_state"])}'
        f'<details><summary>시험 {len(row["test_state"])}개 · {tests_summary(row["test_state"])}</summary>'
        f'{refs(row["test_state"])}</details></td>'
        f'<td data-label="이 작업 디렉터리의 관측">{observed(row["observed"])}</td></tr>'
        for row in result["rows"])
    jump = "".join(f'<a href="#{quote(row["id"])}">{text(row["id"])}</a>' for row in result["rows"])
    shipped = ("" if result["tests_shipped"] else
               " 이 설치에는 시험 파일이 없습니다. 시험은 소스 배포본의 <code>tests/</code>에 있습니다.")
    return f"""<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>AutoLab · 인터페이스</title><style>{STYLE}{JUMP_STYLE}{PAGE_STYLE}</style></head>
<body><header><nav><strong>AutoLab</strong><a href="/manage">시스템 관리</a><a href="/manage/inventory">코드·도구·지원 현황</a>{INTERFACES_LINK}</nav></header>
<main>
<div class="hero"><div><h1>인터페이스</h1><p>생성 {text(result["generated_at"])} · 표 SHA-256 <code>{text(result["sha256"])}</code></p></div>
<a class="refresh" href="{PUBLIC_INTERFACES}.json">인터페이스 JSON</a></div>
<nav class="jump" aria-label="인터페이스">{jump}</nav>
<section class="panel" id="table"><h2>설치 단위 · 호출 방향 · 원장 · 근거</h2>
<p>{text(result["basis"])}{shipped} 지원 범위는 <a href="/manage/inventory#support">코드·도구·지원 현황</a>에 있습니다.</p>
<table class="contracts"><thead><tr><th>ID</th><th>설치 단위</th><th>호출 방향</th><th>입력 · 출력</th><th>원장 · 소유</th>
<th>코드 · 시험</th><th>이 작업 디렉터리의 관측</th></tr></thead><tbody>{body}</tbody></table></section>
<footer>읽기 전용 · 이 화면은 서버를 시작하거나 기록을 바꾸지 않습니다.</footer>
</main></body></html>"""
