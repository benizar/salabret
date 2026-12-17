FROM rust:bookworm AS build
RUN apt-get update && apt-get install -y --no-install-recommends libwebkit2gtk-4.1-dev librsvg2-bin && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY desktop/ .
COPY res/brand/generated/salabret-128.png /src/icons/icon.png
RUN cargo build --release -j 4
FROM scratch
COPY --from=build /src/target/release/salabret-window /salabret-window
COPY --from=build /src/Cargo.lock /Cargo.lock
