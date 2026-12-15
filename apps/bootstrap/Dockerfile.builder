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
RUN cargo test --locked --all-targets \
    && cargo build --locked --release --target x86_64-unknown-linux-musl \
    && cargo build --locked --release --target x86_64-pc-windows-gnu

FROM scratch AS artifacts
COPY --from=build /src/target/x86_64-unknown-linux-musl/release/factorixctl /factorixctl-linux-amd64
COPY --from=build /src/target/x86_64-pc-windows-gnu/release/factorixctl.exe /Setup-Windows.exe
