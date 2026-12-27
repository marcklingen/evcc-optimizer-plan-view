FROM rust:1.100-alpine AS build

RUN apk add --no-cache musl-dev binutils
WORKDIR /src
COPY Cargo.toml Cargo.lock ./
COPY src ./src
# Alpine Rust targets musl, so the release binary is statically linked.
RUN cargo build --release --locked \
 && strip target/release/evcc-optimizer-plan-view

FROM scratch

LABEL org.opencontainers.image.title="evcc-optimizer-plan-view" \
      org.opencontainers.image.description="Archive evcc optimizer plans and compare them with what actually happened" \
      org.opencontainers.image.licenses="MIT"

WORKDIR /srv
COPY --from=build /src/target/release/evcc-optimizer-plan-view /srv/evcc-optimizer-plan-view
COPY VERSION /srv/VERSION
COPY README.md /srv/README.md
COPY static /srv/static
# Default configuration; mount your own config.yaml at /config/config.yaml to override.
COPY config.yaml /config/config.yaml

ENV CONFIG_FILE=/config/config.yaml \
    TZ=Europe/Berlin

VOLUME ["/data/optimizer-archive"]
EXPOSE 7085

CMD ["/srv/evcc-optimizer-plan-view"]
