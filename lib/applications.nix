{
  pkgs,
  apps,
  vaapi ? false,
}:
let
  # Brave's nixpkgs wrapper still passes the legacy AcceleratedVideoDecodeLinuxGL
  # feature; Chromium 151+ uses VaapiVideoDecoder.
  vaapiFlags = "--enable-features=VaapiVideoDecoder";
  h264ify = pkgs.runCommand "nix2office-h264ify" { } ''
    mkdir -p "$out"
    cp ${
      pkgs.writeText "manifest.json" (
        builtins.toJSON {
          manifest_version = 3;
          name = "nix2office-h264";
          version = "1.0";
          content_scripts = [
            {
              matches = [
                "*://*.youtube.com/*"
                "*://*.youtube-nocookie.com/*"
                "*://*.youtu.be/*"
              ];
              js = [ "inject.js" ];
              run_at = "document_start";
              all_frames = true;
              world = "MAIN";
            }
          ];
        }
      )
    } "$out/manifest.json"
    cp ${pkgs.writeText "inject.js" (builtins.readFile ../packages/h264ify-inject.js)} "$out/inject.js"
  '';
  vaapiChromium =
    pkg:
    if vaapi then
      pkg.override { commandLineArgs = "${vaapiFlags} --load-extension=${h264ify}"; }
    else
      pkg;
  browsers = {
    firefox-esr = {
      name = "Firefox ESR";
      exec = "firefox-esr";
      icon = "firefox-esr";
      desktop = "firefox-esr.desktop";
      package = pkgs.firefox-esr;
    };
    chromium = {
      name = "Chromium";
      exec = "chromium";
      icon = "chromium";
      desktop = "chromium-browser.desktop";
      package = pkgs.chromium;
    };
    brave = {
      name = "Brave";
      exec = "brave";
      icon = "brave-browser";
      desktop = "brave-browser.desktop";
      package = vaapiChromium pkgs.brave;
    };
    google-chrome = {
      name = "Google Chrome";
      exec = "google-chrome-stable";
      icon = "google-chrome";
      desktop = "google-chrome.desktop";
      package = vaapiChromium pkgs.google-chrome;
    };
  };
in
{
  browser = browsers.${apps.browser};
  extraPackages =
    map (
      name:
      if name == "drivecraft" then
        import ../packages/drivecraft.nix {
          inherit pkgs;
          pins = apps.upstreamPins or { };
        }
      else
        pkgs.${(builtins.fromJSON (builtins.readFile ../scripts/nix2office/catalog.json)).${name}.package}
    ) (apps.extra or [ ])
    ++ map (import ./catalog-packages.nix { inherit pkgs; }) (apps.packages or [ ]);
  officePackages =
    if apps.office == "libreoffice" then
      [ (import ../packages/libreoffice-bg.nix { inherit pkgs; }) ]
    else
      pkgs.lib.optional (apps.office == "onlyoffice") pkgs.onlyoffice-desktopeditors;
  artcraftPackages = pkgs.lib.optionals (apps.artcraft or false) (
    builtins.attrValues (
      import ../packages/artcraft.nix {
        inherit pkgs;
        pins = apps.upstreamPins or { };
      }
    )
  );
  pdfPackages =
    pkgs.lib.optional (builtins.elem apps.pdfEditor [
      "pdfarranger"
      "both"
    ]) pkgs.pdfarranger
    ++ pkgs.lib.optional (builtins.elem apps.pdfEditor [
      "xournalpp"
      "both"
    ]) pkgs.xournalpp;
}
