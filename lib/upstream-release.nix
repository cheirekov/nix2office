{
  name,
  pins ? { },
  packages ? builtins.fromJSON (builtins.readFile ../scripts/nix2office/upstream-packages.json),
}:
let
  package = packages.${name};
  pin = pins.${name} or package;
  release = if builtins.compareVersions pin.version package.version > 0 then pin else package;
  asset = builtins.replaceStrings [ "{version}" ] [ release.version ] package.asset;
in
{
  inherit (release) version hash;
  url = "https://github.com/${package.repository}/releases/download/v${release.version}/${asset}";
}
