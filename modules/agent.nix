# The nixagent service. It belongs to the public module, so that maintenance
# keeps it even when the private flake is generated again.
nixagent:
{ config, lib, ... }:
let
  cfg = config.nix2office.agent;
  enabled = cfg.mode != "off";
  profile = if enabled && cfg.profile != null then lib.importJSON cfg.profile else { };
  hasNetwork = profile ? network;
  # The profile of nixagentctl join-code has an empty name, because several machines
  # share it. scripts/nix2office/agent.py checks that the secret is of the same kind.
  joins = (profile.name or null) == "";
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
    connections = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Let the administrator see the TCP connections of the machine on request.";
    };
    profile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "Public nixagent.json from nixagentctl join-code or pack.";
    };
    sopsFile = lib.mkOption {
      type = lib.types.nullOr lib.types.path;
      default = null;
      description = "SOPS file with the join code, or with the invitation and the service network secret.";
    };
  };
  config = lib.mkIf enabled {
    assertions = [
      {
        assertion = cfg.profile != null && cfg.sopsFile != null;
        message = "nix2office.agent needs nixagent.json and nixagent.yaml from nixagentctl join-code or pack.";
      }
    ];
    sops.secrets =
      if joins then
        {
          nixagent-join = {
            inherit (cfg) sopsFile;
            key = "join";
            # A machine that still waits reads the code only when it starts.
            restartUnits = [ "nixagent-join.service" ];
          };
        }
      else
        {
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
      inherit (cfg) mode profile connections;
      origin = "nix2office";
      joinFile = lib.mkIf joins config.sops.secrets.nixagent-join.path;
      tokenFile = lib.mkIf (!joins) config.sops.secrets.nixagent-invite.path;
      network.secretFile = lib.mkIf (hasNetwork && !joins) config.sops.secrets.nixagent-network.path;
    };
  };
}
