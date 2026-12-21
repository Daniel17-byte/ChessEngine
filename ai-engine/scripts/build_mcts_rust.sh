#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
if ! command -v cargo >/dev/null 2>&1 && [ -x build/rust-local/cargo/bin/cargo ]; then
    export RUSTUP_HOME="$PWD/build/rust-local/rustup"
    export CARGO_HOME="$PWD/build/rust-local/cargo"
    export PATH="$CARGO_HOME/bin:$PATH"
fi
export CARGO_TARGET_DIR="$PWD/build/rust-mcts"
case "$(uname -s)" in
    Darwin) export RUSTFLAGS="${RUSTFLAGS:-} -C link-arg=-undefined -C link-arg=dynamic_lookup"; ext=dylib ;;
    Linux) ext=so ;;
    *) echo "Use a macOS or Linux build host" >&2; exit 1 ;;
esac
cargo build --locked --manifest-path rust/mcts/Cargo.toml --release
cp "$CARGO_TARGET_DIR/release/libmcts_rust.$ext" fastgame/mcts_rust.so.new
mv fastgame/mcts_rust.so.new fastgame/mcts_rust.so
