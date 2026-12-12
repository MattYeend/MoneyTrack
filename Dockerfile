# syntax=docker/dockerfile:1
# Pin the base image by digest with: python scripts/pin_image_digests.py

# Stage 1: build wheels. Dependencies come from the hash-locked file, so a tampered or
# substituted package fails the build.
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7 AS build
WORKDIR /build
COPY requirements.lock ./
RUN pip wheel --no-cache-dir --require-hashes --wheel-dir /wheels -r requirements.lock
COPY pyproject.toml ./
COPY src ./src
RUN pip wheel --no-cache-dir --no-deps --wheel-dir /wheels .

# Stage 2: minimal runtime image
FROM python:3.13-slim@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
LABEL org.opencontainers.image.title="moneytrack" \
      org.opencontainers.image.description="Personal finance and price tracker"
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1
RUN groupadd --system --gid 10001 app \
 && useradd --system --uid 10001 --gid app --no-create-home \
    --shell /usr/sbin/nologin app
COPY --from=build /wheels /wheels
RUN pip install --no-index --find-links=/wheels "moneytrack[api]" \
 && rm -rf /wheels
USER app
WORKDIR /data
ENTRYPOINT ["moneytrack"]
CMD ["--help"]