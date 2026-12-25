# BugClone constraint engine image: `docker build -t bugclone/engine:dev packages/engine-rs`.
# Used by the Python bridge when BUGCLONE_ENGINE_IMAGE is set (no network, read-only, no caps).
FROM rust:1.92-slim-trixie AS build
WORKDIR /src
COPY Cargo.toml Cargo.lock rustfmt.toml ./
COPY crates ./crates
COPY testdata ./testdata
RUN cargo build --release --locked -p bugclone-engine \
    && install -m 0755 target/release/bugclone-engine /bugclone-engine

FROM debian:13.8-slim@sha256:faa19aad47c2bab02ff384beff2e98af8a452d6a089015a639b502e123d48979
LABEL org.opencontainers.image.title="bugclone-engine" \
      org.opencontainers.image.version="1.0.0" \
      org.opencontainers.image.licenses="Apache-2.0"
# Pending Debian security updates (NFR-26 image scan gate).
RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get -y upgrade --no-install-recommends \
    && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*
COPY --from=build /bugclone-engine /usr/local/bin/bugclone-engine
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/bugclone-engine"]
CMD ["serve"]
