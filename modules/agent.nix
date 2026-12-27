# The nixagent service. It belongs to the public module, so that maintenance
# keeps it even when the private flake is generated again.
nixagent:
{ config, lib, ... }:
let
  cfg = config.nix2office.agent;
  enabled = cfg.mode != "off";
  hasNetwork = enabled && cfg.profile != null && lib.importJSON cfg.profile ? network;
in
{
  imports = [ nixagent.nixosModules.default ];
  options.nix2office.agent = {
    mode = lib.mkOption {
      type = lib.types.enum [
        "off"
        "report"
        "stage"
        "apply"
      ];
      default = "off";
      description = "What the administrator may do through nixagent. The machine enforces it.";
    };
    profile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "Public nixagent.json from nixagentctl pack.";
    };
    sopsFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "SOPS file with the invitation and the service network secret.";
    };
  };
  config = lib.mkIf enabled {
    assertions = [
      {
        assertion = cfg.profile != null && cfg.sopsFile != null;
        message = "nix2office.agent needs nixagent.json and nixagent.yaml from nixagentctl pack.";
      }
    ];
    sops.secrets = {
      nixagent-invite = {
        inherit (cfg) sopsFile;
        key = "invite";
      };
    }
    // lib.optionalAttrs hasNetwork {
      nixagent-network = {
        inherit (cfg) sopsFile;
        key = "network-secret";
        restartUnits = [ "nixagent-network.service" ];
      };
    };
    services.nixagent = {
      enable = true;
      inherit (cfg) mode profile;
      origin = "nix2office";
      tokenFile = config.sops.secrets.nixagent-invite.path;
      network.secretFile = lib.mkIf hasNetwork config.sops.secrets.nixagent-network.path;
    };
  };
}
