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
CHECK_EVERY = 60                      # 초. 시계를 보는 간격
RELOAD_SCHEDULE = timedelta(minutes=30)  # 시트 '자동 발송' 탭(요일)을 다시 읽는 간격


def log(msg: str) -> None:
    print(f"[scheduler {datetime.now(KST):%m-%d %H:%M:%S}] {msg}", flush=True)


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
        while True:
            time.sleep(3600)
    if not token_ready():
        log("발송 토큰 환경변수(GOOGLE_REFRESH_TOKEN, 그리고 OAUTH_CLIENT_ID·OAUTH_CLIENT_SECRET 또는 "
            "GOOGLE_CLIENT_ID·GOOGLE_CLIENT_SECRET)가 없어 자동 발송을 하지 않는다. 플랫폼 환경변수에 넣고 다시 배포하면 켜진다")
        while True:
            time.sleep(3600)

    sched: dict | None = None
    sched_at: datetime | None = None
    attempted: datetime | None = None
    log("시작. 1분마다 발송 시각을 확인한다")
    while True:
        try:
            now = datetime.now(KST)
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
                    sched = sched or dict(rc.DEFAULT_SCHEDULE)
                sched_at = now
            slot = should_run(sched, now, attempted)
            if slot:
                attempted = slot
                log(f"발송 회차 {slot:%m/%d %H:%M} → run_weekly.py --scheduled 실행")
                code = run_weekly()
                log(f"run_weekly.py 종료 (코드 {code}){'' if code == 0 else ' — 위 로그의 [오류]·[실패]·[중단] 확인'}")
        except Exception as e:  # 어떤 일이 있어도 루프는 멈추지 않는다
            log(f"[경고] 스케줄러 오류: {type(e).__name__}: {str(e)[:200]}")
        time.sleep(CHECK_EVERY)


if __name__ == "__main__":
    main()
