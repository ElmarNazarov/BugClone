# BugClone constraint engine image: `docker build -t bugclone/engine:dev packages/engine-rs`.
# Used by the Python bridge when BUGCLONE_ENGINE_IMAGE is set (no network, read-only, no caps).
FROM rust:1.92-slim-trixie AS build
WORKDIR /src
COPY Cargo.toml Cargo.lock rustfmt.toml ./
COPY crates ./crates
COPY testdata ./testdata
RUN cargo build --release --locked -p bugclone-engine \
    && install -m 0755 target/release/bugclone-engine /bugclone-engine

FROM debian:13.2-slim
LABEL org.opencontainers.image.title="bugclone-engine" \
      org.opencontainers.image.version="0.9.0" \
      org.opencontainers.image.licenses="Apache-2.0"
COPY --from=build /bugclone-engine /usr/local/bin/bugclone-engine
USER 65532:65532
ENTRYPOINT ["/usr/local/bin/bugclone-engine"]
CMD ["serve"]
