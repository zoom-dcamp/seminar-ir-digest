# Dcamp Playground 배포용 이미지.
# 1단계(builder): 파이썬 패키지를 /opt/venv 에 설치
# 2단계(runtime): 설치된 패키지와 앱 코드만 복사해 가볍게 실행
#
# 빌드 시점 환경변수는 쓰지 않는다. 설정값(구글 OAuth 등)은 컨테이너가 시작할 때
# 환경변수로 넣는다. 이름은 README '배포 (Dcamp Playground)' 참고.

# ---------------------------------------------------------------- 1단계: 패키지 설치
FROM python:3.12-slim AS builder

ENV PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
RUN python -m venv /opt/venv
COPY requirements.txt .
RUN /opt/venv/bin/pip install -r requirements.txt

# ---------------------------------------------------------------- 2단계: 실행 이미지
FROM python:3.12-slim

# curl: 배포 플랫폼이 컨테이너 안에서 `curl http://localhost:$PORT/` 로 살아 있는지 확인하는 데 쓴다.
RUN apt-get update \
    && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*

ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=3000

WORKDIR /app
COPY --from=builder /opt/venv /opt/venv
COPY . .

# 앱이 out/·settings.json 등을 쓰므로 /app 을 일반 사용자 소유로 두고 root 가 아닌 사용자로 실행
RUN useradd --create-home --uid 1000 app \
    && chown -R app:app /app
USER app

EXPOSE 3000

# 실행 중인지 확인: / 에 GET → 200
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD curl -fsS "http://127.0.0.1:${PORT}/" > /dev/null || exit 1

# PORT 환경변수(없으면 3000)에서, 컨테이너 밖에서도 닿도록 0.0.0.0 에 바인딩해 듣는다.
CMD ["sh", "-c", "exec streamlit run app.py --server.port \"${PORT:-3000}\" --server.address 0.0.0.0"]
