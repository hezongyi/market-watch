# Reuse an installed locked dependency layer; application is reinstalled below.
FROM market-watch-api:mt4-open-final-20261207
USER root
WORKDIR /app
RUN rm -rf /app/backend /app/migrations
COPY pyproject.toml requirements.lock ./
COPY backend ./backend
COPY migrations ./migrations
COPY alembic.ini ./
COPY scripts/volume_backfill.py ./scripts/volume_backfill.py
COPY scripts/oanda_live_sessions.py ./scripts/oanda_live_sessions.py
ARG MW_BUILD_INFO={}
RUN MW_BUILD_INFO="$MW_BUILD_INFO" python backend/alerts/build_info.py backend/alerts/_build_info.json \
    && pip install --no-deps --no-build-isolation .
USER app
