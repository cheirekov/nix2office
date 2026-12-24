# The official desktop client from the upstream Debian package.
{
  pkgs,
  pins ? { },
}:
let
  release = import ../lib/upstream-release.nix {
    name = "easytier-gui";
    inherit pins;
  };
in
pkgs.stdenv.mkDerivation {
  pname = "easytier-gui";
  inherit (release) version;
  src = pkgs.fetchurl { inherit (release) url hash; };
  nativeBuildInputs = with pkgs; [
    dpkg
    autoPatchelfHook
    wrapGAppsHook3
  ];
  buildInputs = with pkgs; [
    cairo
    dbus
    gdk-pixbuf
    glib
    glib-networking
    gtk3
    libsoup_3
    stdenv.cc.cc.lib
    webkitgtk_4_1
  ];
  # The tray library is loaded at runtime.
  runtimeDependencies = [ pkgs.libayatana-appindicator ];
  dontBuild = true;
  unpackPhase = ''
    runHook preUnpack
    dpkg-deb -x "$src" .
    runHook postUnpack
  '';
  installPhase = ''
    runHook preInstall
    mkdir -p "$out"
    cp -r usr/bin usr/share "$out/"
    runHook postInstall
  '';
  # pkexec clears the environment. EasyTier restarts itself from APPIMAGE, so
  # pointing it at the wrapper restores the GTK settings in the root process.
  preFixup = ''
    gappsWrapperArgs+=(--set APPIMAGE "$out/bin/easytier-gui")
  '';
  meta = {
    description = "Desktop client for the EasyTier mesh VPN";
    homepage = "https://github.com/EasyTier/EasyTier";
    license = pkgs.lib.licenses.lgpl3Only;
    mainProgram = "easytier-gui";
    platforms = [ "x86_64-linux" ];
    sourceProvenance = [ pkgs.lib.sourceTypes.binaryNativeCode ];
  };
}
