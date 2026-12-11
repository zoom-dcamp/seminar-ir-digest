"""컨테이너 안 자동 발송 스케줄러 (Dcamp Playground 배포용).

Streamlit 앱과 같은 컨테이너에서 함께 돌며(start.sh), 1분마다 시계를 보다가
앱 '⑤ 보내기'에서 정한 요일 09:00(KST)이 되면 `run_weekly.py --scheduled`를 실행한다.
GitHub Actions 예약 실행은 몇 시간씩 늦어 12시간 허용 창을 넘기면 그 주 메일이 빠질 수 있어서,
24시간 떠 있는 컨테이너가 정시에 보내도록 한 것이다.

- 발송 계정: 환경변수 GOOGLE_REFRESH_TOKEN (팀 계정 ist@dcamp.kr 토큰) + 클라이언트 ID·비밀번호
  (웹 로그인용 OAUTH_CLIENT_ID·OAUTH_CLIENT_SECRET 을 그대로 쓰며, GOOGLE_CLIENT_ID·SECRET 이 있으면 그것을 우선).
  토큰이나 클라이언트 값이 없으면 스케줄러는 '꺼짐'으로 대기만 하고 아무것도 보내지 않는다.
- 중복 방지: 같은 회차는 이 프로세스에서 한 번만 시도하고, run_weekly.py 가 시트 '발송기록'의
  '자동' 줄을 보고 이미 보낸 회차는 건너뛴다. 컨테이너가 다시 떠도 발송기록 덕분에 두 번 가지 않는다.
- 컨테이너가 09:00에 꺼져 있다가 12시간 안에 다시 뜨면 그때 보낸다(run_weekly.py 의 허용 창과 같음).
- AUTO_SEND=off 로 두면 스케줄러를 끈다(예: 테스트 배포).

로그는 표준 출력(플랫폼 로그)으로 남긴다. 이메일 주소는 남기지 않는다.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

import recipients as rc
from recipients import KST

ROOT = Path(__file__).parent
STATUS_FILE = ROOT / "logs" / "scheduler_status.json"  # 앱 '④ 받는 사람' 탭에 상태를 보여 주기 위한 파일
STALE_AFTER = timedelta(minutes=5)   # 이보다 오래 갱신이 없으면 '멈춤'으로 표시
CHECK_EVERY = 60                      # 초. 시계를 보는 간격
RELOAD_SCHEDULE = timedelta(minutes=30)  # 시트 '자동 발송' 탭(요일)을 다시 읽는 간격


def log(msg: str) -> None:
    print(f"[scheduler {datetime.now(KST):%m-%d %H:%M:%S}] {msg}", flush=True)


def write_status(**kw) -> None:
    """상태 파일 갱신(있던 값에 덮어씀). 실패해도 발송에는 영향 없음."""
    try:
        STATUS_FILE.parent.mkdir(exist_ok=True)
        cur = read_status() or {}
        cur.update(kw)
        cur["updated_at"] = datetime.now(KST).strftime("%Y-%m-%d %H:%M:%S")
        tmp = STATUS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(cur, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(STATUS_FILE)
    except Exception:
        pass


def read_status() -> dict | None:
    try:
        return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return None


def status_summary(st: dict | None, now: datetime) -> tuple[str, str]:
    """앱에 보여 줄 (아이콘, 한 줄 설명). 로그를 볼 수 없는 운영자를 위해."""
    if not st:
        return "⚪", "상태 정보 없음 — 컨테이너 배포(Dcamp Playground)에서 최신 코드로 떠 있으면 1분 안에 나타납니다"
    try:
        upd = datetime.strptime(st.get("updated_at", ""), "%Y-%m-%d %H:%M:%S").replace(tzinfo=KST)
    except ValueError:
        upd = None
    when = f"마지막 확인 {upd:%m/%d %H:%M:%S}" if upd else "확인 시각 없음"
    state = st.get("state")
    if state == "off":
        return "🔴", f"꺼짐 — {st.get('reason', '')} ({when})"
    if upd and now - upd > STALE_AFTER:
        return "🟠", f"멈춘 것 같음 — {when}. 컨테이너를 다시 배포하면 살아납니다"
    parts = [f"켜짐 ({when})"]
    if st.get("next_slot"):
        parts.append(f"다음 회차 {st['next_slot']}")
    if st.get("last_run"):
        r = st["last_run"]
        parts.append(f"최근 실행 {r.get('slot')} 회차 → {'정상' if r.get('code') == 0 else '오류(코드 ' + str(r.get('code')) + ')'}")
    if st.get("last_warning"):
        parts.append(f"경고: {st['last_warning']}")
    return "🟢", " · ".join(parts)


def sheet_id() -> str:
    """받는 사람 시트 ID (config.json). run_weekly.sheet_id 와 같은 규칙이되, 수집기 전체를 불러오지 않도록 따로 둔다."""
    try:
        return json.loads((ROOT / "config.json").read_text(encoding="utf-8")).get("recipients_sheet_id", "")
    except Exception:
        return ""


def token_ready() -> bool:
    """GOOGLE_REFRESH_TOKEN 과 클라이언트 ID·비밀번호(GOOGLE_* 또는 OAUTH_*)가 모두 있는가."""
    from google_auth import env_client
    return bool(os.environ.get("GOOGLE_REFRESH_TOKEN", "").strip()) and all(env_client())


def read_schedule() -> dict:
    """시트에서 요일을 읽는다. 실패하면 기본값(월요일 09:00)."""
    sid = sheet_id()
    if not sid:
        return dict(rc.DEFAULT_SCHEDULE)
    from google_auth import load_creds
    return rc.load_schedule(load_creds(), sid)


def should_run(sched: dict, now: datetime, attempted: datetime | None) -> datetime | None:
    """지금 실행할 회차가 있으면 그 회차 시각, 없으면 None.
    회차 시각이 지났고, 12시간(rc.CATCH_UP) 안이며, 이 프로세스에서 아직 시도하지 않은 회차만."""
    slot = rc.schedule_slot(sched, now)
    if slot <= now <= slot + rc.CATCH_UP and slot != attempted:
        return slot
    return None


def run_weekly() -> int:
    r = subprocess.run([sys.executable, str(ROOT / "run_weekly.py"), "--scheduled"], cwd=ROOT)
    return r.returncode


def main() -> None:
    if os.environ.get("AUTO_SEND", "").strip().lower() in ("off", "0", "false", "no"):
        log("AUTO_SEND=off → 자동 발송 꺼짐. 대기만 한다")
        write_status(state="off", reason="환경변수 AUTO_SEND=off")
        while True:
            time.sleep(3600)
    if not token_ready():
        log("발송 토큰 환경변수(GOOGLE_REFRESH_TOKEN, 그리고 OAUTH_CLIENT_ID·OAUTH_CLIENT_SECRET 또는 "
            "GOOGLE_CLIENT_ID·GOOGLE_CLIENT_SECRET)가 없어 자동 발송을 하지 않는다. 플랫폼 환경변수에 넣고 다시 배포하면 켜진다")
        write_status(state="off", reason="발송 토큰 환경변수(GOOGLE_REFRESH_TOKEN 등)가 없음. 플랫폼 환경변수에 넣고 다시 배포")
        while True:
            time.sleep(3600)

    sched: dict | None = None
    sched_at: datetime | None = None
    attempted: datetime | None = None
    log("시작. 1분마다 발송 시각을 확인한다")
    write_status(state="on", reason="", last_warning="", next_slot="", last_run=None)
    while True:
        try:
            now = datetime.now(KST)
            warning = ""
            if sched is None or sched_at is None or now - sched_at > RELOAD_SCHEDULE:
                try:
                    new = read_schedule()
                    if new != sched:
                        log(f"자동 발송 설정: 매주 {rc.WDK[new['day']]}요일 {new['hour']:02d}:00 "
                            f"(다음 회차 {rc.next_slot(new, now) if rc.schedule_slot(new, now) + rc.CATCH_UP < now else rc.schedule_slot(new, now):%m/%d %H:%M})")
                    sched = new
                except Exception as e:  # 시트·토큰 문제 → 이전 값 또는 기본값으로 계속
                    log(f"[경고] 발송 설정을 읽지 못했다({type(e).__name__}: {str(e)[:150]}). "
                        f"{'이전 설정' if sched else '기본값(월요일 09:00)'}으로 계속")
                    warning = f"발송 설정(시트)을 읽지 못함: {type(e).__name__}. 토큰이 잘못됐을 수 있음"
                    sched = sched or dict(rc.DEFAULT_SCHEDULE)
                sched_at = now
            cur = rc.schedule_slot(sched, now)
            nxt = cur if cur + rc.CATCH_UP >= now and cur != attempted else rc.next_slot(sched, now)
            write_status(state="on", schedule=f"매주 {rc.WDK[sched['day']]}요일 {sched['hour']:02d}:00",
                         next_slot=f"{nxt:%m/%d}({rc.WDK[nxt.weekday()]}) {nxt:%H:%M}",
                         **({"last_warning": warning} if warning or sched_at == now else {}))
            slot = should_run(sched, now, attempted)
            if slot:
                attempted = slot
                log(f"발송 회차 {slot:%m/%d %H:%M} → run_weekly.py --scheduled 실행")
                write_status(last_run={"slot": f"{slot:%m/%d %H:%M}", "started": f"{now:%m/%d %H:%M}", "code": None})
                code = run_weekly()
                log(f"run_weekly.py 종료 (코드 {code}){'' if code == 0 else ' — 위 로그의 [오류]·[실패]·[중단] 확인'}")
                write_status(last_run={"slot": f"{slot:%m/%d %H:%M}", "started": f"{now:%m/%d %H:%M}", "code": code})
        except Exception as e:  # 어떤 일이 있어도 루프는 멈추지 않는다
            log(f"[경고] 스케줄러 오류: {type(e).__name__}: {str(e)[:200]}")
            write_status(last_warning=f"스케줄러 오류: {type(e).__name__}")
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
