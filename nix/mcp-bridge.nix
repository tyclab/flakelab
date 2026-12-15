{
  lib,
  rustPlatform,
  pkg-config,
  makeBinaryWrapper,
  bash,
  coreutils,
  openssl,
  python3,
}:
rustPlatform.buildRustPackage {
  pname = "flakelab-mcp-bridge";
  version = "0.1.0";
  src = ../files/mcp-bridge;
  cargoLock.lockFile = ../files/mcp-bridge/Cargo.lock;
  nativeBuildInputs = [
    pkg-config
    makeBinaryWrapper
  ];
  buildInputs = [ openssl ];
  # A stdio client may strip PATH. Only this bridge needs a shell and the helper's coreutils.
  postFixup = ''
    wrapProgram "$out/bin/flakelab-mcp-bridge" --prefix PATH : ${
      lib.makeBinPath [
        bash
        coreutils
      ]
    }
  '';
  doInstallCheck = true;
  nativeInstallCheckInputs = [
    python3
    openssl
  ];
  installCheckPhase = ''
    python3 check.py "$out/bin/flakelab-mcp-bridge"
  '';
}
