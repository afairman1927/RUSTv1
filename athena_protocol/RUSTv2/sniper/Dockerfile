# ============================================================================
# Athena Sniper — Rust execution engine
# Multi-stage build: compile in a full Rust image, run from a slim runtime.
# ============================================================================

# ---- Build stage -----------------------------------------------------------
FROM rust:1-slim-bookworm AS builder

WORKDIR /build

# Install build deps needed by ibapi / TLS crates
RUN apt-get update && apt-get install -y --no-install-recommends \
    pkg-config \
    libssl-dev \
    && rm -rf /var/lib/apt/lists/*

# Cache dependency compilation separately from source changes
COPY Cargo.toml Cargo.lock ./
RUN mkdir src && echo "fn main() {}" > src/main.rs \
    && cargo build --release \
    && rm -rf src

COPY src ./src
# Touch main.rs so cargo doesn't skip the real build due to cached mtimes
RUN touch src/main.rs && cargo build --release

# ---- Runtime stage ----------------------------------------------------------
FROM debian:bookworm-slim AS runtime

RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates \
    && rm -rf /var/lib/apt/lists/* \
    && useradd -m -u 10001 athena

WORKDIR /app
COPY --from=builder /build/target/release/athena_sniper /app/athena_sniper

USER athena

# UDP signal bus from the brain
EXPOSE 25005/udp

ENTRYPOINT ["/app/athena_sniper"]
