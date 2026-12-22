FROM rust:1.85-bookworm@sha256:e51d0265072d2d9d5d320f6a44dde6b9ef13653b035098febd68cce8fa7c0bc4 AS toolchain
RUN apt-get update && apt-get install -y --no-install-recommends \
      musl-tools gcc-mingw-w64-x86-64 pkg-config \
    && rm -rf /var/lib/apt/lists/* \
    && rustup target add x86_64-unknown-linux-musl x86_64-pc-windows-gnu
WORKDIR /src

FROM toolchain AS dependencies
COPY Cargo.toml Cargo.lock ./
COPY .cargo/ .cargo/
RUN mkdir src && touch src/main.rs && cargo fetch --locked && rm -r src

FROM dependencies AS build
COPY src/ src/
COPY ui/ ui/
COPY tests/ tests/
# Leave CPU headroom for the running demos. Cache dependencies only and
# rebuild both target binaries from this checkout, including embedded roots.
ARG CARGO_BUILD_JOBS=4
RUN --mount=type=cache,id=factorix-bootstrap-rust185-v1,target=/src/target,sharing=locked \
    cargo clean --offline --locked -p factorixctl \
    && cargo clean --offline --locked -p factorixctl --release --target x86_64-unknown-linux-musl --target x86_64-pc-windows-gnu \
    && cargo test --offline --locked --all-targets \
    && cargo build --offline --locked --release --target x86_64-unknown-linux-musl \
    && cargo build --offline --locked --release --target x86_64-pc-windows-gnu \
    && mkdir /artifacts \
    && cp target/x86_64-unknown-linux-musl/release/factorixctl /artifacts/factorixctl-linux-amd64 \
    && cp target/x86_64-pc-windows-gnu/release/factorixctl.exe /artifacts/Setup-Windows.exe \
    && cargo clean --offline --locked -p factorixctl \
    && cargo clean --offline --locked -p factorixctl --release --target x86_64-unknown-linux-musl --target x86_64-pc-windows-gnu

FROM scratch AS artifacts
COPY --from=build /artifacts/ /
