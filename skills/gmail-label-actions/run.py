#!/usr/bin/env python3
"""gmail-label-actions — 8-라벨 Gmail 액션 라우터 (예제·템플릿).

라벨이 붙은 메일을 그 라벨이 뜻하는 **Google Workspace 후속작업까지 완결** 하고,
메일은 스레드(대화) 전체 + 첨부를 저장 디렉토리에 캡처한다.

라벨 집합 = {일정,할일,회신} 멱집합(2³) + 저장. 모든 메일이 정확히 한 라벨에 귀속:

  1 저장            → (액션 없음)              + 캡처 → "9 완료"
  2 일정            → Calendar 이벤트          + 캡처 → "9 완료"
  3 일정+할일       → Calendar + Task          + 캡처 → "9 완료"
  6 할일            → Task                     + 캡처 → "9 완료"
  4 일정+회신       → Calendar + 초안          + 캡처 → (라벨 유지)
  5 일정+할일+회신  → Calendar + Task + 초안   + 캡처 → (라벨 유지)
  7 할일+회신       → Task + 초안              + 캡처 → (라벨 유지)
  8 회신            → 초안                     + 캡처 → (라벨 유지)

설계 분담 (2nd-brain 분리 원칙):
  - 이 라우터 = **캡처(판단0) + 좁은 구조화 추출 + GWS 액션 완결**. 추출(일시·할일·
    회신 초안)은 `claude --print` 헤드리스 1회 호출(JSON/STATUS 계약, 툴 비활성) —
    "에이전트 판단" 이 아니라 결정형에 가까운 *바운디드 추출*. 무인 cron 안전.
  - PARA 분류·요약·`[[링크]]` 등 **열린 판단은 brainify(Claude Code 스킬)** 가 나중에.
    이 라우터는 knowledge/ 노트를 만들지 않는다.

멱등성:
  - 캡처: threadId + message_count (스레드별 `_thread.md` frontmatter). 동일하면 재기록 0,
    메시지 수 변동이면 폴더 덮어쓰기(폴더명=불변 스탬프).
  - GWS 액션: 스레드 폴더의 **`_actions.json` 사이드카** 에 생성된 ID 기록
    (calendar_event_id / google_task_id / gmail_draft_id). 캡처가 `_thread.md` 를
    덮어써도 사이드카는 보존 → 크래시-재개 시 이중 생성 0.

종결(commit point):
  - terminal(1·2·3·6): 모든 필수 액션 성공 후에만 라벨 "9 완료" 부착 + 원라벨 제거.
    필수 액션 실패(예: 일시 추출 실패) → 라벨 유지, 다음 사이클 재시도.
  - 회신(4·5·7·8): 초안 생성까지 완결, 라벨은 유지. **sent-poll 레인(Phase 2, 구현됨)**이
    실발송을 감지해 자동 "9 완료" 승급.

sent-poll 레인 (Phase 2 — 발신 반영. 캡처된 사안의 스레드 완전성이 목표):
  - `in:sent newer_than:<창>` 폴링 → 발신이 낀 스레드 중 (a) 캡처 폴더가 이미 있으면
    재캡처(멱등 — message_count 변동 시만 덮어쓰기, _actions.json 보존) → 캡처 후
    내 회신이 _thread.md 에 반영됨. (b) 회신형 라벨이 붙어 있고 마지막 메시지가 나(SELF)면
    → 회신 발송으로 보고 라벨 제거 + "9 완료" 부착(자동 종결).
  - 미캡처·무라벨 발신 스레드는 **보고만**(자동 캡처 ✗ — 선별 원칙. 편입은 발신 메일에
    라벨을 붙이거나 brainify 지시로). 한계: Gmail 발신만 봄 — KIRAMS 웹메일 발신은 범위 밖.

사용:
  GMAIL_ROUTER_ACCOUNT=you@gmail.com python3 run.py            # 전체 실행
  GMAIL_ROUTER_ACCOUNT=you@gmail.com python3 run.py --dry-run  # 라벨별 건수만(검색)
  ... python3 run.py --label "2 일정"                          # 특정 라벨만

환경변수:
  GMAIL_ROUTER_ACCOUNT  gog 계정 (필수 — 본인 Gmail 계정. 기본값 없음: 누출 방지)
  GMAIL_ROUTER_INBOX    캡처 저장 위치 (기본: ~/.openclaw/workspace/attachments)
  GMAIL_SENT_POLL       sent-poll 레인 스위치 (기본 on, "off" 로 비활성)
  GMAIL_SENT_WINDOW     sent 검색 창 (기본 "2d" — cron 주기 대비 넉넉히)

전제:
  - gog CLI 설치 + 해당 계정 인증 (Gmail·Calendar·Tasks scope).
  - 추출(일시·할일·회신)에는 Claude Code CLI(`claude`) 설치·인증 필요.
    `claude` 없으면: 일정·회신은 skip(라벨 유지), 할일은 제목 fallback 으로만 생성.

라벨명("1 저장" … "9 완료")은 이 스킬의 **고정 규칙** — 사용자 수정 대상 아님.
Gmail 에 이 9개 라벨을 그대로 만들어 사용하세요. 자세한 적용·설치는 README.md.
"""
from __future__ import annotations
import base64
import datetime
import difflib
import html
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
from email.utils import getaddresses

# ── 설정 ────────────────────────────────────────────────────────────────
ACCOUNT = os.environ.get("GMAIL_ROUTER_ACCOUNT", "").strip()  # 필수 (기본값 없음)
# 본인 주소 집합 — 포워드 분류·참여자 self-제외용. ACCOUNT(Gmail) 외 다른 본인 주소(KIRAMS 등)는
# GMAIL_SELF_ADDRESSES 에 쉼표로 추가(예: "kimbi@kirams.re.kr,benkorea.ai@gmail.com"). 미설정 시 ACCOUNT 만.
# 머신 무관(스킬은 공유) — 본인 주소는 env 로 주입, 하드코딩 금지.
SELF = {ACCOUNT.lower()} | {a.strip().lower() for a in os.environ.get("GMAIL_SELF_ADDRESSES", "").split(",") if a.strip()}
INBOX = pathlib.Path(os.path.expanduser(
    os.environ.get("GMAIL_ROUTER_INBOX", "~/.openclaw/workspace/attachments")))
# INBOX = <vault>/sources/00_inbox 이므로 두 단계 위가 vault root — 단, 이 산수는 INBOX 가 vault
# 안에 중첩 마운트됐을 때만 맞다. 현재 openclaw-docker 구성은 /inbox 를 컨테이너 루트에 *독립*
# 마운트하므로(vault 전체는 별도로 /vault:ro) INBOX.parent.parent 가 '/' 가 되어 KNOWLEDGE 가
# 존재하지 않는 '/knowledge' 로 계산됐다 — _already_filed() 가 항상 조용히 False 를 반환해
# "이미 archive된 스레드 재캡처 무한루프 수리"(2026-09-16 커밋)가 이 컨테이너에서는 한 번도
# 작동한 적이 없었다(2026-09-23 실측: /knowledge 없음·/vault/knowledge 는 정상 존재, 재캡처 3건 확인).
# /vault 가 존재하면 그쪽을 우선한다 — 새 마운트·env 추가 없이 기존 read-only 마운트를 그대로 쓴다.
_derived_root = INBOX.parent.parent
VAULT_ROOT = pathlib.Path("/vault") if (pathlib.Path("/vault") / "knowledge").exists() else _derived_root
KNOWLEDGE = VAULT_ROOT / "knowledge"
DONE_LABEL = "9 완료"          # 터미널 표식 (고정 규칙)
GTASK_LIST_NAMES = ("Brainify", "메일 후속")  # 우선순위 — 기존 list 재사용
MAX = 8                         # 라벨당 1회 드레인 상한 (멱등 — 잔여분 다음 사이클)
SENT_POLL = os.environ.get("GMAIL_SENT_POLL", "on").strip().lower() != "off"
SENT_WINDOW = os.environ.get("GMAIL_SENT_WINDOW", "2d").strip() or "2d"
SENT_MAX = 25                   # sent-poll 1회 검색 상한 (창 2d 기준 여유)
STAGING = pathlib.Path("/tmp/gmail-label-actions")
CLAUDE_MODEL = "claude-opus-4-7"

# 라벨 디스패치 테이블: (라벨명, 필수 액션 집합, terminal?). 고정 규칙.
#   액션은 항상 [task, schedule, reply] 순으로 실행(reply 가 마지막 → 선행 실패 시 고아 초안 0).
LABELS: list[tuple[str, tuple[str, ...], bool]] = [
    ("1 저장",           (),                            True),
    ("2 일정",           ("schedule",),                 True),
    ("3 일정+할일",      ("task", "schedule"),          True),
    ("6 할일",           ("task",),                     True),
    ("4 일정+회신",      ("schedule", "reply"),         False),
    ("5 일정+할일+회신", ("task", "schedule", "reply"), False),
    ("7 할일+회신",      ("task", "reply"),             False),
    ("8 회신",           ("reply",),                    False),
]
_ACTION_ORDER = ("task", "schedule", "reply")
_STATE: dict = {}               # gtasks_list_id 캐시 등 런타임 상태


# ── gog 래퍼 ───────────────────────────────────────────────────────────────
def gog_json(*args: str, timeout: int = 30, results_only: bool = True):
    """`gog ... --account ACCOUNT -j [--results-only]`. JSON 파싱, [] 빈출력, None 실패.
    results_only=False: 봉투(envelope) 보존 — `thread get --download` 시 thread+downloaded 둘 다 필요."""
    cmd = ["gog", *args, "--account", ACCOUNT, "-j"]
    if results_only:
        cmd.append("--results-only")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None
    if r.returncode != 0:
        return None
    out = r.stdout.strip()
    if not out:
        return []
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return None


def gog_call(*args: str, timeout: int = 30) -> tuple[bool, str]:
    """변경(mutating) 명령용. (ok, msg). gog 가 exit0 으로 googleapi 에러 흘리는 케이스 방어."""
    cmd = ["gog", *args, "--account", ACCOUNT]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return (False, "timeout")
    out = (r.stdout or "").strip()
    err = (r.stderr or "").strip()
    if r.returncode != 0:
        return (False, (err or out).strip())
    combined = f"{out}\n{err}".strip()
    if "googleapi: Error" in combined:
        return (False, combined)
    return (True, out)


# ── claude --print 바운디드 추출 (헤드리스·툴 비활성) ─────────────────────────
def claude_print(prompt: str, timeout: int = 180) -> str | None:
    """`claude --print` 1회 호출. stdout 텍스트 또는 None(미설치·실패·timeout).
    툴 전부 비활성 — 순수 텍스트→텍스트 추출 함수로만 사용."""
    cmd = ["claude", "--print", "--permission-mode", "bypassPermissions",
           "--model", CLAUDE_MODEL,
           "--disallowedTools", "Bash,Read,Edit,Write,Glob,Grep,Agent,WebFetch,WebSearch"]
    try:
        r = subprocess.run(cmd, input=prompt, capture_output=True, text=True, timeout=timeout)
    except (subprocess.TimeoutExpired, FileNotFoundError):
        return None
    if r.returncode != 0:
        return None
    return (r.stdout or "").strip()


def _strip_fence(out: str) -> str:
    """선행 ```json 펜스 제거."""
    if out.startswith("```"):
        nl = out.find("\n")
        out = out[nl + 1:] if nl >= 0 else out[3:]
        if out.rstrip().endswith("```"):
            out = out.rstrip()[:-3]
    return out.strip()


def _loose_json(out: str):
    """엄격 파싱 실패 시 첫 { … 마지막 } 구간 재시도. 실패 None."""
    out = _strip_fence(out)
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        try:
            return json.loads(out[out.index("{"): out.rindex("}") + 1])
        except (ValueError, json.JSONDecodeError):
            return None


# ── 스레드 본문 파싱 (결정형) ───────────────────────────────────────────────
def _b64url(data: str) -> str:
    try:
        return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")
    except Exception:
        return ""


def _headers(payload: dict) -> dict:
    """payload.headers → {from,to,subject,date,reply-to} (소문자 키)."""
    h = {x.get("name", "").lower(): x.get("value", "") for x in payload.get("headers", [])}
    return {k: h.get(k, "") for k in ("from", "to", "cc", "subject", "date", "reply-to")}


def _find_text(payload: dict) -> str:
    """본문 추출: text/plain 우선, 없으면 text/html(raw). MIME 트리 재귀."""
    def walk(p: dict, want: str):
        if p.get("mimeType") == want and p.get("body", {}).get("data"):
            return _b64url(p["body"]["data"])
        for c in p.get("parts", []) or []:
            r = walk(c, want)
            if r:
                return r
        return None
    return walk(payload, "text/plain") or walk(payload, "text/html") or ""


_CONTACT_CACHE: dict = {}        # email(lower) → {"name","contact_id"} | None (런당 캐시)


def _resolve_contact(email: str) -> dict | None:
    """이메일 → Google Contact {name, contact_id(resource)} | None. `gog contacts search` 실측 구조:
    --results-only 시 flat [{email,name,phone,resource}]. 정확 일치 우선, 없으면 첫 결과, 무결과=None."""
    key = email.lower()
    if key in _CONTACT_CACHE:
        return _CONTACT_CACHE[key]
    res = gog_json("contacts", "search", email, timeout=20)
    hit = None
    if isinstance(res, list) and res:
        exact = next((c for c in res if (c.get("email", "") or "").lower() == key), None)
        c = exact or res[0]
        hit = {"name": c.get("name", ""), "contact_id": c.get("resource")}
    _CONTACT_CACHE[key] = hit
    return hit


# ── 미등록 발신자 자동 Contact 등록 (라벨링이 게이트 — Dr. Ben 이 라벨한 스레드만) ──────
# 기본 OFF (dormant). GMAIL_ROUTER_AUTOCONTACT=1 일 때만 활성.
AUTOCONTACT = os.environ.get("GMAIL_ROUTER_AUTOCONTACT", "").lower() in ("1", "true", "yes")
_ROLE_SKIP = re.compile(r"(no-?reply|do-?not-?reply|mailer-daemon|postmaster|notification|newsletter|bounce|webmaster|info|admin)@", re.I)
_HONOR = re.compile(r"\s*(의학위원|의학이사|총무이사|위원장|부회장|회장|교수|위원|이사|박사|선생|대표|원장|소장|부장|팀장|대리|과장|차장|국장)?님?\s*$")


def _clean_name(raw: str) -> str:
    """헤더 표시명 → 매칭용 이름. 따옴표·괄호·끝 호칭 제거 ('강준원 의학위원님'→'강준원')."""
    n = re.sub(r"[\"']", "", raw or "")
    n = re.sub(r"\s*\([^)]*\)", "", n).strip()
    prev = None
    while prev != n and n:
        prev = n
        n = _HONOR.sub("", n).strip()
    return n or re.sub(r"[\"']", "", (raw or "")).strip()


def _namesake_conflict(name: str, email: str) -> bool:
    """같은 이름 Contact 가 있는데 이메일이 다르면 True — 동명이인/기존인물 새이메일 모호 → 보류."""
    if not name:
        return False
    res = gog_json("contacts", "search", name, timeout=20)
    if not isinstance(res, list):
        return False
    el = email.lower()
    for c in res:
        if _clean_name(c.get("name", "")) == name and (c.get("email", "") or "").lower() not in ("", el):
            return True
    return False


def _create_contact(name: str, email: str, dry_run: bool) -> dict | None:
    """Contact 생성. dry_run 이면 생성 안 하고 의도만. 반환 {contact_id} | None."""
    if dry_run:
        return None
    res = gog_json("contacts", "create", "--given", name, "--email", email, timeout=20, results_only=True)
    rid = None
    if isinstance(res, dict):
        rid = res.get("resource") or res.get("resourceName")
    elif isinstance(res, list) and res:
        rid = res[0].get("resource") or res[0].get("resourceName")
    return {"contact_id": rid} if rid else None


_FORWARD_MARKERS = re.compile(
    r"-{3,}\s*Original Message\s*-{3,}"   # MailPlug/Outlook 스타일 (KIRAMS 웹메일)
    r"|-{2,}\s*Forwarded message"          # Gmail 포워드
    r"|---------- Forwarded"
    r"|전달된\s*메시지",                     # 한글
    re.I)


def _classify_mail(thread: dict) -> str:
    """메일 3-클래스 — 포워드는 봉투 From/To/Cc 가 실제 상대가 아니라(본문 인용 헤더에 진짜 인물) 정책이 다름.
      native        : 포워드 아님 → 봉투 = 실제 인맥 (현행).
      self-forward  : 내가 포워드(봉투 From ∈ SELF + 포워드마커) → 봉투=나(제외), 실제 상대는 본문에.
      other-forward : 남이 나에게 포워드+코멘트(포워드마커, From ∉ SELF) → 봉투=전달자(1순위 인맥), 인용 인물은 참조.
    분류는 결정형(self-addr 체크 + 본문 포워드마커 스캔). 본문 인물 추출은 brainify(LLM)."""
    msgs = thread.get("messages", [])
    if not msgs:
        return "native"
    H = _headers(msgs[-1].get("payload", {}))
    from_addrs = [(e or "").lower() for _, e in getaddresses([H.get("from", "")]) if e]
    body = "\n".join((_find_text(m.get("payload", {})) or m.get("snippet", "")) for m in msgs)
    if not _FORWARD_MARKERS.search(body):
        return "native"
    return "self-forward" if any(e in SELF for e in from_addrs) else "other-forward"


def resolve_participants(thread: dict, autocontact: bool | None = None, dry_run: bool = False) -> list[dict]:
    """스레드 전 메시지 From/To/Cc → 고유 참여자 [{name,email,contact_id,...}]. 본인(ACCOUNT)·빈값 제외.
    Google Contacts 로 contact_id 해석(무매칭=null). autocontact 시 미등록자 자동 Contact 생성
    (단 동명이인=보류, 역할/노이즈 주소=skip). 신원 해석만 — 인맥 노트·링크는 brainify."""
    if autocontact is None:
        autocontact = AUTOCONTACT
    pairs: list = []
    for m in thread.get("messages", []):
        H = _headers(m.get("payload", {}))
        for field in ("from", "to", "cc"):
            pairs.extend(getaddresses([H.get(field, "")]))
    out, seen = [], set()
    for disp, email in pairs:
        e = (email or "").strip().lower()
        if not e or e in SELF or e in seen:
            continue
        seen.add(e)
        c = _resolve_contact(e)
        entry = {
            "name": (disp.strip() or (c or {}).get("name", "") or e.split("@")[0]),
            "email": e,
            "contact_id": (c or {}).get("contact_id"),
        }
        if c is None and autocontact:                       # 미등록 → 생성/보류 판단
            cname = _clean_name(disp) or entry["name"]
            if _ROLE_SKIP.search(e):
                entry["autocontact"] = "skip(role/noise)"
            elif _namesake_conflict(cname, e):
                entry["autocontact"] = "hold(동명이인)"
            elif dry_run:
                entry["autocontact"] = f"would_create({cname})"
            else:
                made = _create_contact(cname, e, dry_run)
                if made and made.get("contact_id"):
                    entry["contact_id"] = made["contact_id"]
                    entry["autocontact"] = "created"
                else:
                    entry["autocontact"] = "create_failed"
        out.append(entry)
    return out


# 메일 본문에 적힌 **첨부 암호**를 가린다 (2026-11-20, vault CLAUDE.md §암호화 첨부).
# 암호화 첨부는 풀지 않고 원본만 보관하는데, 암호가 본문에 평문으로 남으면 파일과 열쇠가 같은 폴더에
# 놓여 그 원칙이 무력해진다. 과검출을 피하려고 값의 모양을 좁힌다 — 키워드 뒤 가까이에 있는,
# 숫자·특수문자가 섞인 ASCII 토큰만. "비밀번호 변경 안내"·"생년월일 6자리" 같은 문장은 남는다.
# brainify.py 의 _PW_RE 와 **같은 규칙**이어야 한다(그쪽은 commit 시점의 2차 방어).
_PW_RE = re.compile(
    r"((?:비밀\s*번호|비번|암호|패스워드|열람\s*번호|pass\s*word|passwd|\bpw\b)"
    r"(?:<[^>]{0,120}>|&nbsp;|[\s:：=\-–>\"'“”‘’\[\]()]|는|은|이|가|를|로|입니다|is|was){1,12}?)"
    r"((?=[A-Za-z0-9!@#$%^&*_+~?-]*[0-9!@#$%^&*_+~?])[A-Za-z0-9!@#$%^&*_+~?-]{4,32})(?![A-Za-z0-9가-힣])",
    re.I)


def _redact_passwords(text: str) -> str:
    try:
        return _PW_RE.sub(lambda m: m.group(1) + "[암호 가림]", text)
    except Exception:
        return text          # 가림 실패가 캡처를 막지 않는다


def build_thread_md(thread: dict, tid: str) -> str:
    """스레드 전 메시지 → 마크다운. 프론트매터(멱등성 키 + participants 신원) + 헤더 + 본문(시간순)."""
    msgs = sorted(thread.get("messages", []), key=lambda m: int(m.get("internalDate", "0") or 0))
    last_ts = max((int(m.get("internalDate", "0") or 0) for m in msgs), default=0)
    last_iso = datetime.datetime.fromtimestamp(last_ts / 1000).strftime("%Y-%m-%d %H:%M") if last_ts else ""
    top = _headers(msgs[-1].get("payload", {})) if msgs else {"from": "", "to": "", "subject": "", "date": ""}
    parts = resolve_participants(thread)
    cls = _classify_mail(thread)
    _PNOTE = {
        "self-forward": "포워드(내 전달) — 봉투 참여자=나라 제외됨. 실제 상대는 본문 인용 헤더에 있음 → brainify(LLM) 추출.",
        "other-forward": "포워드+코멘트(타인 전달) — 봉투=전달자(1순위 인맥). 인용 속 인물은 'via 전달자' 참조만(autocontact ✗) → brainify 처리.",
    }
    plines = "".join("  - " + json.dumps(p, ensure_ascii=False) + "\n" for p in parts)
    fm = (
        "---\n"
        f"gmail_thread_id: {tid}\n"
        f"message_count: {len(msgs)}\n"
        f"mail_class: {cls}\n"
        + (f"participants_note: {json.dumps(_PNOTE[cls], ensure_ascii=False)}\n" if cls in _PNOTE else "")
        + f"last_internal_date: \"{last_iso}\"\n"
        f"subject: {json.dumps(top['subject'], ensure_ascii=False)}\n"
        f"from: {json.dumps(top['from'], ensure_ascii=False)}\n"
        + (f"participants:\n{plines}" if parts else "participants: []\n")
        + "---\n\n"
    )
    blocks = []
    for m in msgs:
        h = _headers(m.get("payload", {}))
        body = _redact_passwords((_find_text(m.get("payload", {})) or m.get("snippet", "")).strip())
        blocks.append(
            f"### {h['date']}\n"
            f"**From:** {h['from']}  \n**To:** {h['to']}  \n**Subject:** {h['subject']}\n\n"
            f"{body}"
        )
    return fm + "\n\n---\n\n".join(blocks)


def thread_headers(thread: dict) -> dict:
    """스레드 최신 메시지 헤더 — 액션 추출용 (subject/from/reply-to)."""
    msgs = thread.get("messages", [])
    if not msgs:
        return {"from": "", "to": "", "subject": "", "date": "", "reply-to": ""}
    last = max(msgs, key=lambda m: int(m.get("internalDate", "0") or 0))
    return _headers(last.get("payload", {}))


def latest_msg_id(thread: dict) -> str:
    """스레드 최신 메시지의 *messageId* (회신 초안의 --reply-to-message-id 용 —
    threadId 가 아님: gog 는 message ID 를 요구, threadId 넘기면 404)."""
    msgs = thread.get("messages", [])
    if not msgs:
        return ""
    return max(msgs, key=lambda m: int(m.get("internalDate", "0") or 0)).get("id", "")


def _slug(s: str, maxlen: int = 50) -> str:
    s = re.sub(r"\s+", "-", (s or "").strip())
    s = re.sub(r'[\\/:*?"<>|]', "", s)
    return s.strip("-. ")[:maxlen] or "no-subject"


def thread_folder_name(thread: dict, tid: str) -> str:
    """스레드 → 결정형 폴더명 'YYYY-MM-DD_발신_제목'. staging 용 — brainify 가 정식 명명."""
    msgs = thread.get("messages", [])
    if not msgs:
        return tid
    last = max(msgs, key=lambda m: int(m.get("internalDate", "0") or 0))
    H = _headers(last.get("payload", {}))
    try:
        date = datetime.datetime.fromtimestamp(int(last.get("internalDate", "0") or 0) / 1000).strftime("%Y-%m-%d")
    except Exception:
        date = "0000-00-00"
    frm = H["from"]
    m = re.search(r"<([^>]+)>", frm)
    sender = (frm.split("<")[0].strip() or (m.group(1) if m else frm)) if frm else "unknown"
    return f"{date}_{_slug(sender, 24)}_{_slug(H['subject'])}"


# ── 캡처 헬퍼 ──────────────────────────────────────────────────────────────
def _label_query(label: str) -> str:
    """Gmail `q` 의 label: 형식. `+` 포함 라벨은 공백→하이픈 unquoted(`label:3-일정+할일`),
    그 외는 인용형(`label:"1 저장"`). (gog q 파서 실측 규칙)"""
    if "+" in label:
        return "label:" + label.replace(" ", "-")
    return f'label:"{label}"'


def search_threads(label: str):
    """라벨로 검색 → (고유 thread_id 목록, 디버그용 첫 항목). 실패 시 (None, None)."""
    res = gog_json("gmail", "search", _label_query(label), "--max", str(MAX))
    if res is None:
        return None, None
    items = res if isinstance(res, list) else (res.get("messages") or res.get("items") or [])
    tids: list[str] = []
    for m in items:
        if isinstance(m, dict):
            tid = m.get("threadId") or m.get("id")
            if tid and tid not in tids:
                tids.append(tid)
    return tids, (items[0] if items else None)


def extract_attachments(result, out_dir: pathlib.Path) -> list[tuple[pathlib.Path, str]]:
    """`thread get --download` 반환 → (실제경로, 저장이름) 목록."""
    objs = []
    if isinstance(result, list):
        objs = result
    elif isinstance(result, dict):
        d = result.get("downloaded")
        objs = d if isinstance(d, list) else (d.get("files") or [] if isinstance(d, dict) else [])
    out: list[tuple[pathlib.Path, str]] = []
    for a in objs:
        if isinstance(a, dict) and a.get("path"):
            p = pathlib.Path(a["path"])
            out.append((p, a.get("filename") or p.name))
    if not out and out_dir.exists():
        for c in out_dir.iterdir():
            if c.is_file() and not c.name.startswith("."):
                out.append((c, c.name))
    return out


def unique_dest(dst: pathlib.Path) -> pathlib.Path:
    if not dst.exists():
        return dst
    i = 1
    while (cand := dst.with_name(f"{dst.stem}_{i}{dst.suffix}")).exists():
        i += 1
    return cand


def _read_front(path: pathlib.Path) -> dict:
    out: dict = {}
    try:
        txt = path.read_text(encoding="utf-8")
    except Exception:
        return out
    if not txt.startswith("---"):
        return out
    end = txt.find("\n---", 3)
    if end == -1:
        return out
    for line in txt[3:end].splitlines():
        if ":" in line:
            k, _, v = line.partition(":")
            out[k.strip()] = v.strip()
    return out


def find_existing_capture(tid: str) -> tuple:
    """INBOX 에서 이 threadId 기존 캡처 폴더 탐색. 반환 (폴더|None, message_count|None)."""
    if not INBOX.exists():
        return (None, None)
    for d in sorted(INBOX.iterdir()):
        if d.is_dir() and _read_front(d / "_thread.md").get("gmail_thread_id") == tid:
            mc = _read_front(d / "_thread.md").get("message_count", "")
            return (d, int(mc) if mc.isdigit() else None)
    return (None, None)


def _already_filed(tid: str) -> bool:
    """이 threadId 가 knowledge/ 어딘가(04_archive 포함)에 이미 편입돼 있는가 — vault-wide, 읽기전용.

    find_existing_capture() 는 INBOX 안만 본다. 그래서 이미 archive 된 스레드에 라벨이
    (액션 실패로) 안 떨어진 채 남아있으면, 매 사이클 "기존 캡처 없음"으로 오판해 INBOX 에
    새 폴더를 또 만들고, brain-drain 이 내용 중복으로 지우고, 다음 사이클에 또 만드는
    무한루프가 된다(2026-09-16 실측: Nonprostatic 미니심포지엄 스레드가 `2 일정` 라벨
    미해제로 30분마다 재생성됨 — 9/8에 이미 04_archive 로 편입 완료된 건이었다).
    """
    if not tid or not KNOWLEDGE.exists():
        return False
    try:
        r = subprocess.run(["grep", "-rl", tid, str(KNOWLEDGE)],
                           capture_output=True, text=True, timeout=30)
        return bool(r.stdout.strip())
    except Exception:
        return False


ALREADY_FILED = "이미 편입됨(archive)"   # process_thread 의 msg 접두 — 호출자가 분기하는 표식


def _filed_folder(tid: str) -> pathlib.Path | None:
    """편입 완료된 캡처 폴더(sources/<para>/<name>/ 의 _thread.md 가 이 threadId) — 읽기전용 탐색.
    INBOX 밖이라 쓰기는 보장되지 않는다(컨테이너는 /vault:ro) — _write_action 이 실패를 삼킨다."""
    src = VAULT_ROOT / "sources"
    if not tid or not src.exists():
        return None
    try:
        r = subprocess.run(["grep", "-rl", "--include=_thread.md", f"gmail_thread_id: {tid}", str(src)],
                           capture_output=True, text=True, timeout=30)
        for line in r.stdout.splitlines():
            p = pathlib.Path(line.strip())
            if p.is_file() and INBOX not in p.parents:
                return p.parent
    except Exception:
        pass
    return None


# ── 액션 멱등 사이드카 (_actions.json — 캡처와 독립, 덮어쓰기에 안전) ──────────
def _read_actions(folder: pathlib.Path) -> dict:
    try:
        return json.loads((folder / "_actions.json").read_text(encoding="utf-8"))
    except Exception:
        return {}


def _write_action(folder: pathlib.Path, key: str, value: str) -> None:
    d = _read_actions(folder)
    d[key] = value
    try:
        (folder / "_actions.json").write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        # 편입 완료 폴더(/vault:ro)에서는 사이드카를 못 쓴다. 터미널 라벨은 액션 성공 직후 라벨이
        # 바뀌어 재시도가 없으므로 멱등 마커 부재가 중복을 만들지 않는다 — 경고만 남긴다.
        print(f"  ⚠️ _actions.json 기록 실패({folder.name}): {e}")


# ── 잡첨부 필터 (inline 이미지·TNEF 봉투 제거 — 2026-06-07) ────────────────────
# 캡처는 첨부를 무차별 저장했으나, 서명 로고 등 inline 이미지와 Outlook TNEF 봉투
# (winmail.dat — 내부 PDF 가 별도 추출되면 중복)는 지식 가치 0 노이즈. 거른다.
_INLINE_NAME_RE = re.compile(r"(?i)^image\d+\.(png|gif|jpe?g|bmp)$")
_TNEF_MAGIC = b"\x78\x9f\x3e\x22"


def _attachment_meta(thread: dict) -> tuple[set, set]:
    """thread payload parts 재귀 순회 → (inline_image_filenames, tnef_filenames).
    inline = image/* + (Content-Disposition: inline 또는 Content-ID 존재).
    tnef   = application/ms-tnef 또는 winmail.dat."""
    inline: set = set()
    tnef: set = set()

    def walk(p: dict):
        mime = (p.get("mimeType") or "").lower()
        fn = p.get("filename") or ""
        hdrs = {x.get("name", "").lower(): x.get("value", "") for x in p.get("headers", [])}
        disp = hdrs.get("content-disposition", "").lower()
        cid = hdrs.get("content-id") or hdrs.get("x-attachment-id")
        if fn:
            if mime.startswith("image/") and ("inline" in disp or cid):
                inline.add(fn)
            if mime == "application/ms-tnef" or fn.lower() == "winmail.dat":
                tnef.add(fn)
        for c in p.get("parts", []) or []:
            walk(c)

    for m in thread.get("messages", []):
        walk(m.get("payload", {}))
    return inline, tnef


def _is_tnef_file(path: pathlib.Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(4) == _TNEF_MAGIC
    except Exception:
        return False


def process_thread(tid: str) -> tuple[bool, str, list[str], pathlib.Path | None, dict]:
    """스레드를 INBOX 폴더에 캡처: _thread.md(본문) + 첨부 원본(잡첨부 제외).
    멱등(threadId+message_count): 동일=재기록 skip / 변동=폴더 덮어쓰기 / 없음=신규.
    잡첨부 필터: inline 이미지=완전 삭제, TNEF 봉투=내부 실첨부 추출됐을 때만 삭제.
    반환 (ok, msg, 저장목록, 폴더, thread). thread 는 액션 추출에 재사용."""
    staging = STAGING / tid
    staging.mkdir(parents=True, exist_ok=True)
    result = gog_json("gmail", "thread", "get", tid, "--full",
                      "--download", "--out-dir", str(staging), timeout=60, results_only=False)
    if result is None:
        return (False, "thread get 실패", [], None, {})
    thread = result.get("thread", {}) if isinstance(result, dict) else {}
    cur_mc = len(thread.get("messages", []))
    existing, prev_mc = find_existing_capture(tid)

    # INBOX 엔 없지만 knowledge/ 에 이미 편입돼 있으면(라벨만 안 떨어진 상태) — 재캡처하지 않는다.
    # ok=True 로 돌려주고 msg 를 ALREADY_FILED 로 표시 — 호출자(drain_label/drain_sent)가 캡처
    # 없이 액션·라벨 종결만 수행한다. 예전엔 ok=False 라 호출자가 라벨 교체 전에 빠져나가
    # 같은 스레드가 매 사이클 "건너뜀"으로 영구 반복됐다(2026-10-17 실측 9건, 브레인화는 모두 완료).
    if existing is None and _already_filed(tid):
        filed = _filed_folder(tid)
        files = [p.name for p in filed.iterdir() if p.is_file()] if filed else []
        return (True, f"{ALREADY_FILED} — 재캡처 skip", files, filed, thread)

    if existing is not None and prev_mc is not None and prev_mc == cur_mc:
        files = [p.name for p in existing.iterdir() if p.is_file()]
        return (True, "멱등 skip (동일)", files, existing, thread)

    if existing is not None:
        for c in existing.iterdir():
            if c.is_file() and c.name != "_actions.json":   # 액션 마커는 보존
                c.unlink()
        dest_dir = existing
    else:
        dest_dir = INBOX / thread_folder_name(thread, tid)
    dest_dir.mkdir(parents=True, exist_ok=True)

    saved: list[str] = []
    (dest_dir / "_thread.md").write_text(build_thread_md(thread, tid), encoding="utf-8")
    saved.append("_thread.md")

    inline_names, tnef_names = _attachment_meta(thread)
    cand = [(src, name) for src, name in extract_attachments(result, staging) if src.exists()]

    def _is_inline(name: str) -> bool:
        return name in inline_names or bool(_INLINE_NAME_RE.match(name))

    def _is_tnef(src: pathlib.Path, name: str) -> bool:
        return name in tnef_names or name.lower() == "winmail.dat" or _is_tnef_file(src)

    # 실첨부(=inline·tnef 아닌 것)가 하나라도 있으면 TNEF 봉투는 중복이므로 삭제 가능
    has_real = any(not _is_inline(n) and not _is_tnef(s, n) for s, n in cand)
    dropped: list[str] = []
    for src, name in cand:
        if _is_inline(name):                       # inline 이미지 = 완전 삭제
            dropped.append(name); continue
        if _is_tnef(src, name) and has_real:        # TNEF 봉투 = 내부 추출됐을 때만 삭제
            dropped.append(name); continue
        dst = unique_dest(dest_dir / name)
        shutil.copy2(src, dst)
        saved.append(dst.name)

    base = "갱신(덮어쓰기)" if existing is not None else "ok"
    msg = base + (f" · 잡첨부 {len(dropped)}건 제거" if dropped else "")
    return (True, msg, saved, dest_dir, thread)


# ── 추출 (claude --print) ───────────────────────────────────────────────────
_HTML_SKIP_RE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"[ \t]+")
_BLANKLINES_RE = re.compile(r"\n{3,}")


def _strip_html_noise(text: str) -> str:
    """HTML 원문(_thread.md 가 text/plain 없을 때 raw HTML 그대로 저장)에서 태그·
    인라인 style 잡음을 걷어낸다. 2026-09-04 실측: 항공권/호텔 예약확인 메일처럼
    표 하나마다 인라인 style 이 수백 byte 씩 붙는 HTML 은, 원문을 그대로 앞에서부터
    자르면(_thread_text 의 문자수 캡) 실제 여정 정보(구간2·체크아웃 등)에 닿기도
    전에 예산이 바닥나 모델이 날짜를 잘못 짚거나 아예 못 찾는다. 태그를 먼저 벗겨
    같은 문자 예산으로 훨씬 많은 실제 내용이 들어가게 한다."""
    if "<" not in text or ">" not in text:
        return text                          # 이미 plain text — 손댈 이유 없음
    text = _HTML_SKIP_RE.sub(" ", text)
    text = _HTML_TAG_RE.sub(" ", text)
    text = html.unescape(text)
    text = _WS_RE.sub(" ", text)
    text = _BLANKLINES_RE.sub("\n\n", text)
    return text.strip()


def _thread_text(folder: pathlib.Path) -> str:
    try:
        raw = (folder / "_thread.md").read_text(encoding="utf-8")
        return _strip_html_noise(raw)[:6000]
    except Exception:
        return ""


def extract_schedule(folder: pathlib.Path, H: dict, now: datetime.datetime) -> dict | None:
    """메일에서 캘린더 이벤트 1개 추출(Opus). 명확한 시작 일시 없으면 None.

    ★ 예약/구매확인 메일 함정 (2026-09-04 실측): 항공권·호텔 예약확인 메일 하나에
    '예약일자(발송/구매 시각)'와 '실제 탑승·체크인 일시(여정)' 두 종류 날짜가 함께
    나온다. 이 둘을 구분하라는 지시가 없으면 모델이 예약일자를 이벤트 시작으로
    잘못 뽑는다(예: 9/4 예약 접수한 10/29 출발 항공편이 캘린더에 9/4로 등록됨).
    아래 프롬프트가 이를 명시적으로 갈라 지시한다."""
    prompt = (
        f"오늘 날짜: {now.date().isoformat()} (KST, +09:00)\n\n"
        "다음 메일에서 캘린더 이벤트 1개를 추출하라. 명확한 시작 일시가 있어야 함.\n"
        "- 이 메일이 예약확인/구매영수증(항공권·기차·호텔·공연 등)이면, 이벤트 시작일시는 "
        "반드시 **실제 이용 일시**(탑승·출발·체크인·공연 시각)를 써야 한다 — 메일에 함께 적힌 "
        "'예약일자'·'구매일자'·'발송일'(=메일이 발송/구매된 시점, 대개 오늘 날짜와 가까움)은 "
        "이벤트 시작일시로 쓰지 말 것. 두 날짜가 다르면 이용 일시가 항상 우선.\n"
        "- 왕복/복수 구간(예: 왕복 항공권)이면 **가장 이른 구간**(출발일 기준 최초) 하나만 "
        "추출하고, summary 끝에 '(왕복/복수구간 — 나머지 구간 별도 확인 필요)'를 덧붙여라 — "
        "이 함수는 이벤트를 1개만 반환하므로 나머지 구간은 자동 등록되지 않는다.\n"
        "- 시작·종료 모두 시간 포함이면 RFC3339 (예: '2026-05-15T14:00:00+09:00').\n"
        "- 시작만 있고 종료 없음 → 종료 = 시작 + 1시간.\n"
        "- 시간 없이 날짜만 → all_day=true, start/end='YYYY-MM-DD'.\n"
        "- all_day 인 경우 end 는 EXCLUSIVE(체크아웃 등 마지막 날 다음날)다 — 예: "
        "10/29 체크인·10/31 체크아웃(2박)이면 start='2026-10-29', end='2026-10-31'"
        "(end='2026-11-01' 아님 — 흔한 오프바이원 실수).\n"
        "- 명확한 일시 없거나 모호하면 {\"event\": null}.\n"
        "- summary 는 한국어 한 줄. location 은 본문에 명시된 경우만.\n"
        "응답은 JSON 객체 한 줄만. 코드블록·해설 금지.\n"
        '예: {"summary":"학회 이사회","start":"2026-05-15T14:00:00+09:00",'
        '"end":"2026-05-15T16:00:00+09:00","location":"서울대병원","all_day":false}\n\n'
        f"[제목] {H.get('subject','')}\n[발신] {H.get('from','')}\n\n[메일]\n{_thread_text(folder)}\n"
    )
    out = claude_print(prompt, timeout=120)
    if not out:
        return None
    p = _loose_json(out)
    if not isinstance(p, dict) or p.get("event") is None and "start" not in p:
        return None
    start = p.get("start")
    if not isinstance(start, str) or not start.strip():
        return None
    return {"summary": (p.get("summary") or H.get("subject") or "(제목 없음)").strip(),
            "start": start.strip(), "end": (p.get("end") or start).strip(),
            "location": (p.get("location") or "").strip(), "all_day": bool(p.get("all_day"))}


def extract_task(folder: pathlib.Path, H: dict, now: datetime.datetime) -> dict:
    """할 일 1개 추출(Opus). 추출 실패해도 제목 fallback 으로 항상 dict 반환
    (`6 할일` = 이미 'task' 로 분류된 입력이라 비대칭 — 항상 1건 생성)."""
    fallback = {"title": (H.get("subject") or "메일 후속").strip()[:120], "due": None}
    prompt = (
        f"오늘 날짜: {now.date().isoformat()} (KST)\n\n"
        "다음 메일에서 사용자(계정 주인)가 해야 할 일(action) 1개를 추출하라.\n"
        "- title: 한국어 한 줄 동사형 (예: '학회 등록비 송금').\n"
        "- due: 마감이 명확하면 'YYYY-MM-DD', 없으면 null.\n"
        "응답은 JSON 한 줄만. 코드블록·해설 금지.\n"
        '예: {"title":"의학위원회 회의자료 검토","due":"2026-05-20"}\n\n'
        f"[제목] {H.get('subject','')}\n[발신] {H.get('from','')}\n\n[메일]\n{_thread_text(folder)}\n"
    )
    out = claude_print(prompt, timeout=120)
    p = _loose_json(out) if out else None
    if isinstance(p, dict) and (p.get("title") or "").strip():
        due = p.get("due")
        return {"title": p["title"].strip()[:120],
                "due": due.strip() if isinstance(due, str) and due.strip() else None}
    return fallback


def draft_reply(folder: pathlib.Path, H: dict) -> tuple[str, bool] | None:
    """회신 초안 본문 추출(Opus). 반환 (body, review_needed) 또는 None(실패).
    STATUS: ok|review 첫 줄 프로토콜 — 본문엔 미포함, 누락 시 보수적 review."""
    prompt = (
        "다음 Gmail 메일에 대한 한국어 회신 초안을 작성하라.\n"
        "사용자(계정 주인)가 보낼 회신이며 정중한 존댓말. 무인 자동 초안 — 사용자가 검토 후 직접 발송한다.\n"
        "사실관계를 임의 단정하지 말 것.\n\n"
        "출력 형식(엄격):\n"
        "- 첫 줄에 정확히 `STATUS: ok` 또는 `STATUS: review`.\n"
        "  · ok = 의도·정보 명확, 그대로 보낼 만함.  · review = 불분명/가정 과다 → 본문은 확인 요청 형태.\n"
        "- 둘째 줄부터 회신 본문만 (인사·서명 가능, 코드블록·메타설명 금지).\n\n"
        f"[원본 from: {H.get('from','')}]\n[subject: {H.get('subject','')}]\n\n[원본 본문]\n{_thread_text(folder)}\n"
    )
    out = claude_print(prompt, timeout=180)
    if not out:
        return None
    out = _strip_fence(out)
    review = True
    lines = out.split("\n", 1)
    if lines and lines[0].strip().upper().startswith("STATUS:"):
        review = lines[0].split(":", 1)[1].strip().lower() != "ok"
        out = lines[1].strip() if len(lines) > 1 else ""
    return (out.strip(), review) if out.strip() else None


# ── GWS 액션 (gog) ──────────────────────────────────────────────────────────
def ensure_task_list() -> str | None:
    """Tasks list id 보장(캐시 → 기존 이름 매칭 → 'Brainify' 신규). 실패 None."""
    if _STATE.get("gtasks_list_id"):
        return _STATE["gtasks_list_id"]
    lists = gog_json("tasks", "lists", "list")
    if lists is None:
        return None
    for L in (lists.get("items", []) if isinstance(lists, dict) else lists) or []:
        if isinstance(L, dict) and L.get("title") in GTASK_LIST_NAMES:
            _STATE["gtasks_list_id"] = L.get("id")
            return _STATE["gtasks_list_id"]
    out = gog_json("tasks", "lists", "create", GTASK_LIST_NAMES[0])
    if isinstance(out, dict) and out.get("id"):
        _STATE["gtasks_list_id"] = out["id"]
        return out["id"]
    return None


def create_task(title: str, notes: str, due: str | None) -> str | None:
    list_id = ensure_task_list()
    if not list_id:
        return None
    args = ["tasks", "add", list_id, "--title", title, "--notes", notes]
    if due:
        args += ["--due", due]
    out = gog_json(*args)
    return out["id"] if isinstance(out, dict) and out.get("id") else None


# ── 캘린더 중복 검사 (2026-09-04 신설) ──────────────────────────────────────
# 서로 다른 Gmail 스레드(최초 초청메일 + 이후 확정메일 등)가 같은 실제 일정을
# 가리키는 경우, run_actions() 의 _actions.json 멱등성(스레드 범위)은 이를 못 잡는다
# — vault 전체 dedup 은 brainify 몫이라 문서화돼 있었지만 캘린더는 그 범위 밖에 있었다.
# 여기서 "같은 날짜에 제목이 비슷한 기존 이벤트"를 찾아, 확실하면 자동 병합(새로
# 만들지 않고 기존 이벤트에 설명만 덧붙임), 애매하면 새로 만들되 이벤트 설명에
# 경고 한 줄을 남겨 Dr. Ben 이 캘린더를 열어볼 때 바로 보이게 한다. 무인 실행(cron)
# 에서도 안전 — 물어보지 않고 결정하되, 애매한 판단은 삭제·비가역이 아니라
# "설명에 한 줄 추가"로만 남긴다.
CAL_MERGE_THRESHOLD = 0.72   # 이 이상 유사 → 자동 병합(새 이벤트 생성 안 함)
CAL_FLAG_THRESHOLD = 0.40    # 이 이상(병합 미만) → 새로 만들되 설명에 경고 추가

_TITLE_NOISE_RE = re.compile(
    r"[\[\(【][^\]\)】]*[\]\)】]|안내|공지|알림|재공지|\(수정[^)]*\)|요청|말씀드립니다"
)


def _norm_title(s: str) -> str:
    """제목 비교용 정규화 — 대괄호 태그·흔한 잡음 단어 제거, 공백 접기, casefold."""
    s = _TITLE_NOISE_RE.sub(" ", s or "")
    s = re.sub(r"\s+", " ", s).strip()
    return s.casefold()


def find_similar_event(ev: dict) -> tuple[dict, float] | None:
    """같은 날짜(전날~다음날, all-day 시차 보정)에서 제목이 가장 비슷한 기존 이벤트.
    반환 (event_dict, similarity) 또는 후보가 아예 없으면 None. 실패(gog 오류)도 None —
    중복검사 실패로 일정 생성 자체를 막지 않는다(가용성 우선)."""
    day = ev["start"][:10]
    try:
        lo = (datetime.date.fromisoformat(day) - datetime.timedelta(days=1)).isoformat()
        hi = (datetime.date.fromisoformat(day) + datetime.timedelta(days=2)).isoformat()
    except (ValueError, TypeError):
        return None
    cands = gog_json("calendar", "events", "primary", "--from", lo, "--to", hi, "--max", "50")
    if not isinstance(cands, list) or not cands:
        return None
    target = _norm_title(ev.get("summary") or "")
    if not target:
        return None
    best, best_ratio = None, 0.0
    for c in cands:
        if not isinstance(c, dict) or c.get("status") == "cancelled":
            continue
        cand_title = _norm_title(c.get("summary") or "")
        if not cand_title:
            continue
        ratio = difflib.SequenceMatcher(None, target, cand_title).ratio()
        if ratio > best_ratio:
            best, best_ratio = c, ratio
    if best is None or best_ratio < CAL_FLAG_THRESHOLD:
        return None
    return (best, best_ratio)


def _merge_into_existing(existing: dict, ev: dict, tid: str) -> str | None:
    """기존 이벤트 설명에 이번 Gmail 스레드 링크를 덧붙인다(새 이벤트 생성 안 함).
    성공 시 기존 이벤트 id 반환, 실패 시 None(호출자가 새로 생성하는 쪽으로 폴백)."""
    eid = existing.get("id")
    if not eid:
        return None
    old_desc = existing.get("description") or ""
    add = f"Gmail thread(병합됨): https://mail.google.com/mail/u/0/#all/{tid}"
    if add in old_desc:          # 이미 같은 스레드가 병합돼 있으면 재추가 안 함(멱등)
        return eid
    new_desc = f"{old_desc}\n\n{add}" if old_desc else add
    ok, _ = gog_call("calendar", "update", "primary", eid, "--description", new_desc)
    return eid if ok else None


def create_calendar_event(ev: dict, tid: str) -> tuple[str | None, str]:
    """primary 캘린더에 이벤트 생성 → (event_id, status). all-day 종료는 +1(Google
    EXCLUSIVE 보정). status ∈ {"created","merged","flagged","error"} — 호출자가
    보고 문구를 status 로 구분한다."""
    similar = find_similar_event(ev)
    if similar is not None:
        cand, ratio = similar
        if ratio >= CAL_MERGE_THRESHOLD:
            eid = _merge_into_existing(cand, ev, tid)
            if eid:
                return (eid, "merged")
            # 병합 실패(update 오류 등) — 새로 만드는 쪽으로 폴백, 아래에서 flagged 처리되게 둔다.

    start, end = ev["start"], (ev.get("end") or ev["start"])
    if ev.get("all_day"):
        try:
            end = (datetime.date.fromisoformat(end[:10]) + datetime.timedelta(days=1)).isoformat()
        except (ValueError, TypeError):
            pass
    desc = f"Gmail thread: https://mail.google.com/mail/u/0/#all/{tid}"
    status = "created"
    if similar is not None:
        cand, ratio = similar
        desc = (f"⚠️ 유사 일정 있을 수 있음(유사도 {ratio:.2f}) — 확인: "
                 f"\"{cand.get('summary','')}\" {cand.get('start',{}).get('dateTime') or cand.get('start',{}).get('date','')} "
                 f"{cand.get('htmlLink','')}\n\n{desc}")
        status = "flagged"
    args = ["calendar", "create", "primary", "--summary", ev.get("summary") or "(제목 없음)",
            "--from", start, "--to", end, "--description", desc]
    if ev.get("location"):
        args += ["--location", ev["location"]]
    if ev.get("all_day"):
        args.append("--all-day")
    out = gog_json(*args)
    eid = out["id"] if isinstance(out, dict) and out.get("id") else None
    return (eid, status if eid else "error")


def create_draft(reply_msg_id: str, reply_to: str, subject: str, body: str) -> str | None:
    """Gmail 임시보관함에 회신 초안 생성 → draftId (스레드 in-reply).
    reply_msg_id = 회신 대상 *messageId* (threadId 아님 — gog 가 message ID 요구)."""
    re_subject = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    fd, body_file = tempfile.mkstemp(prefix=".gla-reply.", suffix=".txt")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body)
        out = gog_json("gmail", "drafts", "create", "--to", reply_to,
                       "--subject", re_subject, "--body-file", body_file,
                       "--reply-to-message-id", reply_msg_id)
    finally:
        try:
            os.unlink(body_file)
        except OSError:
            pass
    if not isinstance(out, dict):
        return None
    return out.get("draftId") or (out.get("message") or {}).get("id") or out.get("id") or None


# ── 라벨별 액션 디스패치 ─────────────────────────────────────────────────────
def run_actions(actions: tuple[str, ...], folder: pathlib.Path, thread: dict,
                tid: str, now: datetime.datetime) -> tuple[bool, list[str], bool]:
    """필수 액션을 [task, schedule, reply] 순으로 실행 (멱등 — _actions.json 마커).
    반환 (all_ok, 메시지목록, reply_pending). 선행 실패 시 reply 전 bail(고아 초안 0)."""
    H = thread_headers(thread)
    done = _read_actions(folder)
    notes: list[str] = []
    reply_pending = False

    for act in _ACTION_ORDER:
        if act not in actions:
            continue

        if act == "task":
            if done.get("google_task_id"):
                notes.append("task=멱등skip")
                continue
            te = extract_task(folder, H, now)
            tid_task = create_task(te["title"], f"Gmail: {tid}", te.get("due"))
            if not tid_task:
                return (False, notes + ["task 생성 실패"], reply_pending)
            _write_action(folder, "google_task_id", tid_task)
            notes.append(f"task✓({te['title'][:20]})")

        elif act == "schedule":
            if done.get("calendar_event_id"):
                notes.append("일정=멱등skip")
                continue
            ev = extract_schedule(folder, H, now)
            if not ev:                       # 일시 추출 실패 → 필수인데 실패 → bail
                return (False, notes + ["일시 추출 실패(라벨 유지·재시도)"], reply_pending)
            eid, cal_status = create_calendar_event(ev, tid)
            if not eid:
                return (False, notes + ["calendar 생성 실패"], reply_pending)
            _write_action(folder, "calendar_event_id", eid)
            cal_tag = {"created": "일정✓", "merged": "일정=병합(기존이벤트)",
                      "flagged": "일정✓(유사일정있음⚠)"}.get(cal_status, "일정✓")
            notes.append(f"{cal_tag}({ev['summary'][:20]})")

        elif act == "reply":
            if done.get("gmail_draft_id"):
                notes.append("초안=멱등skip")
                reply_pending = True
                continue
            res = draft_reply(folder, H)
            if not res:
                return (False, notes + ["회신 초안 생성 실패"], reply_pending)
            body, review = res
            rmid = latest_msg_id(thread) or tid
            did = create_draft(rmid, H.get("reply-to") or H.get("from", ""), H.get("subject", ""), body)
            if not did:
                return (False, notes + ["drafts create 실패"], reply_pending)
            _write_action(folder, "gmail_draft_id", did)
            _write_action(folder, "reply_status", "review" if review else "draft")
            notes.append("초안✓" + ("[검토필요]" if review else ""))
            reply_pending = True

    return (True, notes, reply_pending)


# ── main ──────────────────────────────────────────────────────────────────
def drain_label(label: str, actions: tuple[str, ...], terminal: bool,
                now: datetime.datetime, dry: bool) -> tuple[int, int, int]:
    """한 라벨 드레인 → (ok, skip, pending)."""
    tids, _ = search_threads(label)
    if tids is None:
        print(f"  ✋ '{label}' 검색 실패 (인증·네트워크·라벨명).")
        return (0, 0, 0)
    if dry:
        print(f"  · '{label}'  대상 {len(tids)}건  액션={actions or '없음'}  {'terminal' if terminal else '회신(유지)'}")
        return (0, 0, 0)
    if not tids:
        return (0, 0, 0)

    n_ok = n_skip = n_pend = 0
    for tid in tids:
        ok, msg, saved, folder, thread = process_thread(tid)

        if ok and msg.startswith(ALREADY_FILED):
            # 브레인화는 끝난 스레드 — 캡처 없이 종결만. 회신형은 라벨을 유지하고(발송 감지는
            # sent-poll 담당) 액션도 돌리지 않는다: 편입 폴더가 ro 면 초안 마커를 못 남겨 30분마다
            # 초안이 중복 생성되기 때문. 터미널형은 액션(있으면) 후 즉시 '9 완료' 교체 → 재시도 없음.
            if not terminal:
                n_skip += 1
                print(f"  ↷ [{label}] {tid} {msg} — 회신 대기(발송 시 sent-poll 이 종결)")
                continue
            anotes: list[str] = []
            if actions and folder is not None:
                aok, anotes, _p = run_actions(actions, folder, thread, tid, now)
                if not aok:
                    n_skip += 1
                    print(f"  ⚠️ [{label}] {tid} {msg} — 액션 미완, 라벨 유지  [{' '.join(anotes)}]")
                    continue
            elif actions:
                anotes = ["액션 미실행(편입 폴더 미발견)"]
            rok, rerr = gog_call("gmail", "labels", "modify", tid, "--add", DONE_LABEL, "--remove", label)
            if not rok:
                n_skip += 1
                print(f"  ⚠️ [{label}] {tid} {msg} — 라벨변경 실패: {rerr}")
                continue
            n_ok += 1
            suffix = f"  [{' '.join(anotes)}]" if anotes else ""
            print(f"  ✅ [{label}] {tid} {msg} → '{DONE_LABEL}'{suffix}")
            continue

        if not ok or folder is None:
            n_skip += 1
            print(f"  ↷ [{label}] {tid} 캡처 실패 — {msg} (라벨 유지)")
            continue

        aok, anotes, pending = run_actions(actions, folder, thread, tid, now)
        suffix = f"  [{' '.join(anotes)}]" if anotes else ""
        if not aok:
            n_skip += 1
            print(f"  ⚠️ [{label}] {tid} 액션 미완 — 라벨 유지{suffix}")
            continue

        if terminal:
            rok, rerr = gog_call("gmail", "labels", "modify", tid, "--add", DONE_LABEL, "--remove", label)
            if not rok:
                n_skip += 1
                print(f"  ⚠️ [{label}] {tid} 라벨변경 실패: {rerr}{suffix}")
                continue
            n_ok += 1
            print(f"  ✅ [{label}] {tid} {msg} → '{DONE_LABEL}'  ({', '.join(saved)}){suffix}")
        else:
            n_pend += 1 if pending else 0
            n_ok += 1
            print(f"  ✍️ [{label}] {tid} {msg} (라벨 유지·초안 검토대기)  ({', '.join(saved)}){suffix}")
    return (n_ok, n_skip, n_pend)


def _latest_from_self(thread: dict) -> bool:
    """스레드 마지막 메시지 발신자가 본인(SELF)인가 — 회신 발송 감지의 근거."""
    msgs = sorted(thread.get("messages", []), key=lambda m: int(m.get("internalDate", "0") or 0))
    if not msgs:
        return False
    frm = _headers(msgs[-1].get("payload", {})).get("from", "")
    return any(a and a.lower() in SELF for _, a in getaddresses([frm]))


def drain_sent(dry: bool) -> tuple[int, int, int]:
    """sent-poll 레인 (Phase 2): 발신 반영 재캡처 + 회신형 라벨 자동 종결.
    → (재캡처 n, 종결승급 n, 미캡처 보고 n). 목표 = '캡처된 사안의 스레드 완전성'
    (모든 발신 보관이 아님 — 미캡처·무라벨 발신은 보고만, 선별은 사람)."""
    res = gog_json("gmail", "search", f"in:sent newer_than:{SENT_WINDOW}", "--max", str(SENT_MAX))
    if not isinstance(res, list):
        print("  ✋ sent 검색 실패 (인증·네트워크).")
        return (0, 0, 0)
    tids: list[str] = []
    snip: dict[str, str] = {}
    for m in res:
        tid = m.get("threadId") or m.get("id")
        if tid and tid not in tids:
            tids.append(tid)
            snip[tid] = str(m.get("snippet") or m.get("subject") or "").strip()[:60]
    if dry:
        print(f"  · sent-poll  발신 스레드 {len(tids)}건 (창 {SENT_WINDOW})")
        return (0, 0, 0)
    if not tids:
        return (0, 0, 0)

    reply_tids: dict[str, str] = {}          # tid → 붙어 있는 회신형 라벨명
    for label, _a, terminal in LABELS:
        if terminal:
            continue
        ltids, _ = search_threads(label)
        for t in ltids or []:
            reply_tids.setdefault(t, label)

    n_re = n_done = n_seen = 0
    for tid in tids:
        existing, _prev_mc = find_existing_capture(tid)
        if existing is None and tid not in reply_tids:
            n_seen += 1
            print(f"  👀 [sent] 미캡처 발신 스레드(보고만): {tid}  {snip.get(tid, '')}")
            continue
        ok, msg, _saved, _folder, thread = process_thread(tid)
        if not ok:
            print(f"  ↷ [sent] {tid} 재캡처 실패 — {msg}")
            continue
        if "skip" not in msg:
            n_re += 1
            print(f"  🔁 [sent] {tid} 발신 반영 재캡처 — {msg}")
        label = reply_tids.get(tid)
        if label and _latest_from_self(thread):
            rok, rerr = gog_call("gmail", "labels", "modify", tid, "--add", DONE_LABEL, "--remove", label)
            if rok:
                n_done += 1
                print(f"  ✅ [sent] {tid} 회신 발송 감지 → '{label}' 종결('{DONE_LABEL}')")
            else:
                print(f"  ⚠️ [sent] {tid} 종결 라벨변경 실패: {rerr}")
    return (n_re, n_done, n_seen)


def main() -> None:
    if not ACCOUNT:
        print("✋ 환경변수 GMAIL_ROUTER_ACCOUNT 가 비어 있습니다.\n"
              "   예: GMAIL_ROUTER_ACCOUNT=you@gmail.com python3 run.py")
        sys.exit(2)

    dry = "--dry-run" in sys.argv
    only = None
    if "--label" in sys.argv:
        i = sys.argv.index("--label")
        only = sys.argv[i + 1] if i + 1 < len(sys.argv) else None

    now = datetime.datetime.now()
    print(f"▶ gmail-label-actions  계정={ACCOUNT}")
    print(f"  저장 대상: {INBOX}")
    STAGING.mkdir(parents=True, exist_ok=True)

    tot_ok = tot_skip = tot_pend = 0
    for label, actions, terminal in LABELS:
        if only and label != only:
            continue
        ok, skip, pend = drain_label(label, actions, terminal, now, dry)
        tot_ok += ok
        tot_skip += skip
        tot_pend += pend

    s_re = s_done = s_seen = 0
    if SENT_POLL and (only is None or only == "sent"):
        print("  — sent-poll (발신 반영, Phase 2) —")
        s_re, s_done, s_seen = drain_sent(dry)

    if not dry:
        tail = f" / 초안 검토대기 {tot_pend}" if tot_pend else ""
        sent_tail = ""
        if s_re or s_done or s_seen:
            sent_tail = f" / sent: 재캡처 {s_re}·종결 {s_done}·보고 {s_seen}"
        print(f"🎉 완료: 처리 {tot_ok} / 건너뜀 {tot_skip}{tail}{sent_tail}")


if __name__ == "__main__":
    main()
