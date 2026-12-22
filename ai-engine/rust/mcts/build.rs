use std::{env, path::PathBuf, process::Command};

fn main() {
    println!("cargo:rerun-if-changed=src/coreml.m");
    if env::var("CARGO_CFG_TARGET_OS").as_deref() != Ok("macos")
        || env::var_os("CARGO_FEATURE_BUFFER").is_none()
    {
        return;
    }
    let out = PathBuf::from(env::var_os("OUT_DIR").unwrap());
    let obj = out.join("coreml.o");
    assert!(Command::new("xcrun")
        .args(["clang", "-O3", "-fobjc-arc", "-c", "src/coreml.m", "-o"])
        .arg(&obj).status().unwrap().success());
    assert!(Command::new("ar").arg("rcs").arg(out.join("libchessml.a"))
        .arg(obj).status().unwrap().success());
    println!("cargo:rustc-link-search=native={}", out.display());
    println!("cargo:rustc-link-lib=static=chessml");
    println!("cargo:rustc-link-lib=framework=CoreML");
    println!("cargo:rustc-link-lib=framework=Foundation");
    println!("cargo:rustc-link-lib=objc");
}
