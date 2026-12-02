{ pkgs }:

pkgs.stdenv.mkDerivation (finalAttrs: {
  pname = "drivecraft";
  version = "0.15.0";
  src = pkgs.fetchurl {
    url = "https://github.com/fballiano/drivecraft/releases/download/v${finalAttrs.version}/DriveCraft-${finalAttrs.version}-linux-x64.tar.gz";
    hash = "sha256-kzjsg7ZTQJPiYikijsVqMtYeBsiHilqEsXPsw6Hv+Ro=";
  };

  nativeBuildInputs = [ pkgs.autoPatchelfHook ];
  buildInputs = [ pkgs.stdenv.cc.cc.lib ];
  # Rust windowing and desktop integration load these libraries dynamically.
  runtimeDependencies = with pkgs; [
    dbus.lib
    fontconfig.lib
    libGL
    libx11
    libxcb
    libxcursor
    libxi
    libxkbcommon
    vulkan-loader
    wayland
  ];

  dontBuild = true;
  installPhase = ''
    runHook preInstall
    install -Dm755 drivecraft "$out/libexec/drivecraft/drivecraft"
    # Upstream discovers its bundled rclone beside the running executable.
    install -Dm755 rclone "$out/libexec/drivecraft/rclone"
    mkdir -p "$out/bin" "$out/share/licenses"
    ln -s ../libexec/drivecraft/drivecraft "$out/bin/drivecraft"
    cp -r share/. "$out/share/"
    cp -r licenses "$out/share/licenses/drivecraft"
    runHook postInstall
  '';

  meta = {
    description = "Desktop file synchronization client with a bundled rclone";
    homepage = "https://github.com/fballiano/drivecraft";
    license = with pkgs.lib.licenses; [
      mit
      asl20
    ];
    mainProgram = "drivecraft";
    platforms = [ "x86_64-linux" ];
    sourceProvenance = [ pkgs.lib.sourceTypes.binaryNativeCode ];
  };
})
