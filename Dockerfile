FROM gcc:14-bookworm AS engines
ARG CSC_ENGINE_REF=1547dc3671f7c6741d5bedcc6cd5b477fb91f9e9
ARG CSC_ARENA_REF=7fc3ad688a8ba90f8ea1164849a99698d8b99688
ARG QUACKLE_REF=c2f6538287d078bf131d6e8dbe367e81ba2e6094
ARG AKURU_REF=fc078bdbe7f0c96be98a5eb3b994a934b7eb1e19
WORKDIR /src
RUN curl -fsSL "https://raw.githubusercontent.com/csc-arena/csc-engine/${CSC_ENGINE_REF}/engine.cpp" -o engine.cpp \
    && curl -fsSL "https://raw.githubusercontent.com/csc-arena/csc-arena/${CSC_ARENA_REF}/arena/greedy_engine.cpp" -o greedy_engine.cpp \
    && g++ -std=c++20 -O3 -DNDEBUG -static -s -o /csc-engine engine.cpp \
    && g++ -std=c++20 -O3 -DNDEBUG -static -s -o /greedy-engine greedy_engine.cpp

RUN mkdir -p /src/quackle /src/akuru /src/qbuild \
    && curl -fsSL "https://github.com/quackle/quackle/archive/${QUACKLE_REF}.tar.gz" \
        | tar -xz --strip-components=1 -C /src/quackle \
    && curl -fsSL "https://github.com/raditha-codev/akuru/archive/${AKURU_REF}.tar.gz" \
        | tar -xz --strip-components=1 -C /src/akuru \
    && printf '%s\n' \
        alphabetparameters.cpp bag.cpp board.cpp boardparameters.cpp bogowinplayer.cpp \
        catchall.cpp clock.cpp computerplayer.cpp computerplayercollection.cpp cputopology.cpp \
        datamanager.cpp endgame.cpp endgameplayer.cpp enumerator.cpp evaluator.cpp \
        fixedstring.cpp game.cpp gameparameters.cpp generator.cpp lexiconparameters.cpp \
        move.cpp player.cpp playerlist.cpp preendgame.cpp rack.cpp reporter.cpp \
        resolvent.cpp sim.cpp strategyparameters.cpp \
        | xargs -P "$(nproc)" -I{} g++ -std=c++20 -O3 -DNDEBUG -I/src/quackle -c /src/quackle/{} -o /src/qbuild/{}.o \
    && ar rcs /src/qbuild/libquackle.a /src/qbuild/*.o \
    && g++ -std=c++20 -O3 -DNDEBUG -static -s \
        -I/src/quackle -I/src/quackle/test -I/src/akuru/src \
        /src/akuru/src/cli.cpp /src/akuru/src/bot.cpp /src/quackle/test/trademarkedboards.cpp \
        /src/qbuild/libquackle.a -pthread -o /akuru-engine \
    && mkdir -p /akuru-data/alphabets /akuru-data/strategy \
    && cp /src/quackle/data/alphabets/english.quackle_alphabet /akuru-data/alphabets/ \
    && cp -r /src/quackle/data/strategy/csw /src/quackle/data/strategy/default /src/quackle/data/strategy/default_english /akuru-data/strategy/

FROM python:3.11-slim
COPY requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt \
    && groupadd -g 10001 cscplay \
    && useradd -u 10001 -g cscplay --no-create-home cscplay \
    && install -d -o cscplay -g cscplay /csc-runtime/bin /csc-runtime/akuru-data /data
WORKDIR /app
COPY csc_play/ csc_play/
COPY static/ static/
COPY --from=engines --chown=cscplay:cscplay --chmod=700 /csc-engine /csc-runtime/bin/csc-engine
COPY --from=engines --chown=cscplay:cscplay --chmod=700 /greedy-engine /csc-runtime/bin/greedy-engine
COPY --from=engines --chown=cscplay:cscplay --chmod=700 /akuru-engine /csc-runtime/bin/akuru-engine
COPY --from=engines --chown=cscplay:cscplay /akuru-data /csc-runtime/akuru-data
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
