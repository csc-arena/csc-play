FROM gcc:14-bookworm AS engines
ARG CSC_ENGINE_REF=1547dc3671f7c6741d5bedcc6cd5b477fb91f9e9
ARG CSC_ARENA_REF=7fc3ad688a8ba90f8ea1164849a99698d8b99688
WORKDIR /src
RUN curl -fsSL "https://raw.githubusercontent.com/csc-arena/csc-engine/${CSC_ENGINE_REF}/engine.cpp" -o engine.cpp \
    && curl -fsSL "https://raw.githubusercontent.com/csc-arena/csc-arena/${CSC_ARENA_REF}/arena/greedy_engine.cpp" -o greedy_engine.cpp \
    && g++ -std=c++20 -O3 -DNDEBUG -static -s -o /csc-engine engine.cpp \
    && g++ -std=c++20 -O3 -DNDEBUG -static -s -o /greedy-engine greedy_engine.cpp

FROM python:3.11-slim
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt \
    && groupadd -g 10001 cscplay \
    && useradd -u 10001 -g cscplay --no-create-home cscplay \
    && install -d -o cscplay -g cscplay /csc-runtime/bin /data
WORKDIR /app
COPY csc_play/ csc_play/
COPY static/ static/
COPY --from=engines --chown=cscplay:cscplay --chmod=700 /csc-engine /csc-runtime/bin/csc-engine
COPY --from=engines --chown=cscplay:cscplay --chmod=700 /greedy-engine /csc-runtime/bin/greedy-engine
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PORT=8080 \
    CSC_PLAY_RUNTIME=/csc-runtime \
    CSC_PLAY_WORD_LIST=/data/csw24.txt \
    CSC_PLAY_DB=/tmp/csc-play.db
USER cscplay
EXPOSE 8080
HEALTHCHECK --interval=30s --timeout=5s --start-period=15s \
    CMD python -c "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"PORT\", \"8080\")}/api/health', timeout=3).close()"
CMD ["sh", "-c", "exec gunicorn --bind 0.0.0.0:${PORT:-8080} --workers 1 --threads 8 --timeout 120 csc_play.app:app"]
