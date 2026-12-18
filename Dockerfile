# syntax=docker/dockerfile:1
# Pin the base image by digest with: python scripts/pin_image_digests.py

# Stage 1: build wheels. Dependencies come from the hash-locked file, so a tampered or
# substituted package fails the build.
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d AS build
WORKDIR /build
COPY requirements.lock ./
RUN pip wheel --no-cache-dir --require-hashes --wheel-dir /wheels -r requirements.lock
COPY pyproject.toml ./
COPY src ./src
RUN pip wheel --no-cache-dir --no-deps --wheel-dir /wheels .

# Stage 2: minimal runtime image
FROM python:3.15-slim@sha256:b70a7fb3e60ceaf202ec9643be7d05cfddd334840ec58c54cda64242d743e41d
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