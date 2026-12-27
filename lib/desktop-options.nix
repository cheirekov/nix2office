{ lib }:
let
  inherit (lib) mkOption types;
in
{
  user = {
    name = mkOption {
      type = types.strMatching "[a-z_][a-z0-9_.-]{0,30}";
      default = "office";
      description = "Unix login name; distinct from the person's displayed full name.";
    };
    fullName = mkOption {
      type = types.str;
      default = "Офис";
      description = "Displayed name, including Unicode, for example Мария Димитрова.";
    };
    email = mkOption {
      type = types.str;
      default = "";
      description = "Optional contact metadata, not an automatically configured account.";
    };
  };
  apps = {
    extra = mkOption {
      type = types.listOf (
        types.enum (
          builtins.attrNames (builtins.fromJSON (builtins.readFile ../scripts/nix2office/catalog.json))
        )
      );
      default = [ ];
      description = "Additional applications from the office catalog.";
    };
    packages = mkOption {
      type = types.listOf (
        types.strMatching "[A-Za-z0-9_][A-Za-z0-9_+-]*([.][A-Za-z0-9_][A-Za-z0-9_+-]*)*"
      );
      default = [ ];
      description = "Additional software selected by attribute path in the pinned nixpkgs.";
    };
    upstreamPins = mkOption {
      type = types.attrsOf (
        types.submodule {
          options = {
            version = mkOption { type = types.strMatching "(0|[1-9][0-9]{0,5})([.](0|[1-9][0-9]{0,5})){2}"; };
            hash = mkOption { type = types.strMatching "sha256-[A-Za-z0-9+/]{43}="; };
          };
        }
      );
      default = { };
      description = "Deployment-specific versions and SHA-256 hashes for managed upstream releases.";
      apply =
        pins:
        let
          packages = builtins.fromJSON (builtins.readFile ../scripts/nix2office/upstream-packages.json);
        in
        assert lib.assertMsg (builtins.all (name: builtins.hasAttr name packages) (
          builtins.attrNames pins
        )) "nix2office.apps.upstreamPins contains an unknown upstream package.";
        pins;
    };
    browser = mkOption {
      type = types.enum [
        "firefox-esr"
        "chromium"
        "brave"
        "google-chrome"
      ];
      default = "firefox-esr";
      description = "Managed default browser.";
    };
    office = mkOption {
      type = types.enum [
        "libreoffice"
        "onlyoffice"
        "none"
      ];
      default = "libreoffice";
      description = "Office suite. The Bulgarian tabbed profile applies to LibreOffice.";
    };
    pdfEditor = mkOption {
      type = types.enum [
        "none"
        "pdfarranger"
        "xournalpp"
        "both"
      ];
      default = "none";
      description = "Optional PDF page tools and/or annotation editor; Atril remains the reader.";
    };
    artcraft = lib.mkEnableOption "experimental WordCraft, GridCraft, DeckCraft and PdfCraft alongside the main office suite";
    nextcloud = mkOption {
      type = types.bool;
      default = true;
      description = "Install and autostart the Nextcloud sync client.";
    };
  };
  keyboard.bulgarian = mkOption {
    type = types.enum [
      "phonetic"
      "bds"
    ];
    default = "phonetic";
    description = "Bulgarian traditional phonetic or standard BDS, alongside English US.";
  };
  vpn = {
    wireguard = mkOption {
      type = types.bool;
      default = true;
      description = "Offer WireGuard tools; connection profiles are imported into NetworkManager.";
    };
    tailscale = mkOption {
      type = types.bool;
      default = false;
      description = "Enable Tailscale and its Trayscale desktop interface; sign-in remains interactive.";
    };
    tailscaleAuthKey = mkOption {
      type = types.bool;
      default = false;
      description = "Join with an auth key on first start instead of the interactive sign-in.";
    };
    tailscaleSopsFile = mkOption {
      type = types.nullOr types.path;
      default = null;
      description = "SOPS file holding the Tailscale auth key under the key auth-key.";
    };
    tailscaleAuthKeyFile = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Runtime path of the Tailscale auth key.";
    };
    zerotier = mkOption {
      type = types.bool;
      default = false;
      description = "Enable ZeroTier; network membership may require controller approval.";
    };
    zerotierNetworks = mkOption {
      type = types.listOf (types.strMatching "[0-9a-fA-F]{16}");
      default = [ ];
      description = "Public ZeroTier network IDs. Removing one does not automatically leave it.";
    };
    easytier = mkOption {
      type = types.bool;
      default = false;
      description = "Run EasyTier as a system service in the configured network.";
    };
    easytierGui = mkOption {
      type = types.bool;
      default = false;
      description = "Install the official EasyTier GUI. It asks for an administrator password on start.";
    };
    easytierNetwork = mkOption {
      type = types.str;
      default = "";
      description = "EasyTier network name used by the service.";
    };
    easytierPeers = mkOption {
      type = types.listOf types.str;
      default = [ ];
      description = "Peers the service connects to, e.g. tcp://vpn.example.com:11010.";
    };
    easytierIpv4 = mkOption {
      type = types.str;
      default = "";
      description = "Static IPv4 CIDR in the EasyTier network; empty uses DHCP.";
    };
    easytierSopsFile = mkOption {
      type = types.nullOr types.path;
      default = null;
      description = "SOPS file holding the network secret under the key secret.";
    };
    easytierSecretFile = mkOption {
      type = types.nullOr types.str;
      default = null;
      description = "Runtime path of the EasyTier network secret.";
    };
  };
}
