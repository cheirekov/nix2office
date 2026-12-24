# Official statically linked release binaries; the version follows the upstream pins.
{
  pkgs,
  pins ? { },
}:
let
  release = import ../lib/upstream-release.nix {
    name = "easytier";
    inherit pins;
  };
in
pkgs.stdenv.mkDerivation {
  pname = "easytier";
  inherit (release) version;
  src = pkgs.fetchurl { inherit (release) url hash; };
  sourceRoot = "easytier-linux-x86_64";
  nativeBuildInputs = [ pkgs.unzip ];
  dontBuild = true;
  # The binaries are static and ship without section headers.
  dontPatchELF = true;
  dontStrip = true;
  installPhase = ''
    runHook preInstall
    install -Dm755 -t "$out/bin" easytier-core easytier-cli
    runHook postInstall
  '';
  doInstallCheck = true;
  installCheckPhase = ''
    "$out/bin/easytier-core" --version | grep -F "${release.version}"
  '';
  meta = {
    description = "Decentralized mesh VPN";
    homepage = "https://github.com/EasyTier/EasyTier";
    license = pkgs.lib.licenses.lgpl3Only;
    mainProgram = "easytier-core";
    platforms = [ "x86_64-linux" ];
    sourceProvenance = [ pkgs.lib.sourceTypes.binaryNativeCode ];
  };
}
