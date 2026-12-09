# syntax=docker/dockerfile:1

# Stage 1: build wheels for the project and its dependencies
FROM python:3.12-slim AS build
WORKDIR /build
COPY pyproject.toml ./
COPY src ./src
RUN python -m pip install --no-cache-dir --upgrade pip \
 && pip wheel --no-cache-dir --wheel-dir /wheels .

# Stage 2: minimal runtime image
FROM python:3.12-slim
LABEL org.opencontainers.image.title="moneytrack" \
      org.opencontainers.image.description="Personal finance and price tracker"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home \
    --shell /usr/sbin/nologin app
COPY --from=build /wheels /wheels
RUN pip install --no-index --find-links=/wheels moneytrack \
 && rm -rf /wheels
USER app
WORKDIR /data
ENTRYPOINT ["moneytrack"]
CMD ["--help"]