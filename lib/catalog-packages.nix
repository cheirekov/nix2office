{ pkgs }:
let
  inherit (pkgs) lib;
  managed = builtins.fromJSON (builtins.readFile ../scripts/nix2office/managed-apps.json);
in
attr:
let
  path = lib.splitString "." attr;
  pkg = lib.attrByPath path null pkgs;
  route = lib.findFirst (
    pattern:
    builtins.match pattern (lib.last path) != null || builtins.match pattern (lib.getName pkg) != null
  ) null (builtins.attrNames managed);
  fail = message: throw "apps.packages: ${attr}: ${message}";
in
if !(lib.isDerivation pkg) then
  fail "package is unavailable in the selected nixpkgs revision"
else if route != null then
  fail "use the managed setting «${managed.${route}}»"
else
  # Forcing the output path enforces the active nixpkgs platform and license policy.
  builtins.seq pkg.outPath pkg
