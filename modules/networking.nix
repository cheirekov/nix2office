{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.nix2office;
  smbEnabled = cfg.role != "thin";
  server = smbEnabled && cfg.sharing.mode == "both";
  sharePath = "/home/${cfg.user.name}/${cfg.sharing.folder}";
  easytierGui = cfg.vpn.easytierGui && cfg.role != "thin";
  easytierPackage = import ../packages/easytier.nix {
    inherit pkgs;
    pins = cfg.apps.upstreamPins;
  };
  easytierArguments = [
    "--network-name"
    cfg.vpn.easytierNetwork
    "--dev-name"
    "easytier0"
    "--listeners"
    "tcp://0.0.0.0:11010"
    "udp://0.0.0.0:11010"
    # The GUI and easytier-cli manage the service through this local portal.
    "--rpc-portal"
    "127.0.0.1:15888"
    # Do not serve or relay networks that cannot prove they share this secret.
    "--private-mode"
    "true"
  ]
  ++ (
    if cfg.vpn.easytierIpv4 == "" then
      [ "--dhcp" ]
    else
      [
        "--ipv4"
        cfg.vpn.easytierIpv4
      ]
  )
  ++ lib.concatMap (peer: [
    "--peers"
    peer
  ]) cfg.vpn.easytierPeers;
  wireguardProfile = cfg.vpn.wireguard && cfg.vpn.wireguardPublicKey != "";
  # One NetworkManager ipv4/ipv6 section of the wg-office profile.
  wireguardFamily =
    isV6:
    let
      ours = value: lib.hasInfix ":" value == isV6;
      addresses = lib.filter ours cfg.vpn.wireguardAddresses;
      isAddress = value: lib.hasInfix ":" value || builtins.match "[0-9.]+" value != null;
      servers = lib.filter (value: isAddress value && ours value) cfg.vpn.wireguardDns;
      # Search domains go to IPv4, or to IPv6 when the interface has no IPv4 address.
      domains = lib.optionals (
        isV6 != lib.any (value: !lib.hasInfix ":" value) cfg.vpn.wireguardAddresses
      ) (lib.filter (value: !isAddress value) cfg.vpn.wireguardDns);
      list = values: lib.concatMapStrings (value: "${value};") values;
    in
    if addresses == [ ] then
      { method = "disabled"; }
    else
      {
        method = "manual";
      }
      // lib.listToAttrs (lib.imap1 (i: value: lib.nameValuePair "address${toString i}" value) addresses)
      // lib.optionalAttrs (servers != [ ]) {
        dns = list servers;
        # Like wg-quick, the DNS of the profile replaces the local one while connected.
        dns-priority = -50;
      }
      // lib.optionalAttrs (domains != [ ]) { dns-search = list domains; };
in
{
  options.nix2office.sharing = {
    mode = lib.mkOption {
      type = lib.types.enum [
        "client"
        "both"
      ];
      default = "client";
      description = "SMB client only, or client plus an authenticated server share. Applies to office and hybrid roles.";
    };
    workgroup = lib.mkOption {
      type = lib.types.strMatching "[A-Za-z0-9][A-Za-z0-9_-]{0,14}";
      default = "WORKGROUP";
      description = "Windows workgroup, not an Active Directory domain.";
    };
    folder = lib.mkOption {
      type = lib.types.strMatching "[A-Za-z0-9][A-Za-z0-9_-]{0,63}";
      default = "Shared";
      description = "Dedicated shared folder inside the desktop user's home.";
    };
    network = lib.mkOption {
      type = lib.types.strMatching "[0-9.]+/[0-9]+";
      default = "0.0.0.0/0";
      description = "IPv4 source CIDR allowed to reach the SMB server; 0.0.0.0/0 allows every IPv4 source.";
    };
    readOnly = lib.mkOption {
      type = lib.types.bool;
      default = false;
      description = "Make the named SMB share read-only.";
    };
  };
  config = lib.mkMerge [
    {
      # WireGuard is native to NetworkManager. Overlay VPNs run their own daemons.
      environment.systemPackages =
        lib.optional cfg.vpn.wireguard pkgs.wireguard-tools
        ++ lib.optional cfg.vpn.tailscale pkgs.trayscale
        ++ lib.optional cfg.vpn.easytier easytierPackage
        ++ lib.optional easytierGui (
          import ../packages/easytier-gui.nix {
            inherit pkgs;
            pins = cfg.apps.upstreamPins;
          }
        );
      # The GUI starts its window through pkexec. XFCE enables the wrapper by default;
      # this keeps the dependency explicit.
      security.polkit = lib.mkIf easytierGui {
        enable = true;
        enablePkexecWrapper = true;
      };
      networking.firewall = lib.mkIf (cfg.vpn.easytier || easytierGui) {
        allowedTCPPorts = [ 11010 ];
        allowedUDPPorts = [ 11010 ];
      };
      services.tailscale = lib.mkIf cfg.vpn.tailscale {
        enable = true;
        useRoutingFeatures = "client";
        extraSetFlags = [ "--operator=${cfg.user.name}" ];
        openFirewall = true;
      };
      services.zerotierone = lib.mkIf cfg.vpn.zerotier {
        enable = true;
        joinNetworks = cfg.vpn.zerotierNetworks;
      };
      # Do not let NetworkManager compete with the overlay VPN daemons.
      networking.networkmanager.unmanaged =
        lib.optional cfg.vpn.tailscale "interface-name:tailscale0"
        ++ lib.optional cfg.vpn.zerotier "interface-name:zt*"
        ++ lib.optional cfg.vpn.easytier "interface-name:easytier0";
      assertions = [
        {
          assertion =
            cfg.sharing.network == "0.0.0.0/0" || (import ../lib/valid-ipv4-cidr.nix lib) cfg.sharing.network;
          message = "SMB access requires an IPv4 CIDR (/1 through /32), or 0.0.0.0/0 for every IPv4 source.";
        }
        {
          assertion =
            !(builtins.elem (lib.toLower cfg.sharing.folder) [
              "global"
              "homes"
              "printers"
            ]);
          message = "Choose a dedicated SMB folder name, not a reserved Samba section.";
        }
        {
          assertion = cfg.vpn.zerotier || cfg.vpn.zerotierNetworks == [ ];
          message = "ZeroTier network IDs require nix2office.vpn.zerotier = true.";
        }
        {
          assertion = !wireguardProfile || cfg.vpn.wireguardEnvironmentFile != null;
          message = "The WireGuard profile needs its key environment file.";
        }
        {
          assertion =
            !cfg.vpn.tailscaleAuthKey || (cfg.vpn.tailscale && cfg.vpn.tailscaleAuthKeyFile != null);
          message = "A Tailscale auth key needs nix2office.vpn.tailscale and the key file.";
        }
        {
          assertion =
            !cfg.vpn.easytier || (cfg.vpn.easytierNetwork != "" && cfg.vpn.easytierSecretFile != null);
          message = "EasyTier needs nix2office.vpn.easytierNetwork and a network secret.";
        }
      ];
    }
    (lib.mkIf (wireguardProfile && cfg.vpn.wireguardSopsFile != null) {
      sops.secrets.wireguard-env = {
        sopsFile = cfg.vpn.wireguardSopsFile;
        key = "env";
        restartUnits = [ "NetworkManager-ensure-profiles.service" ];
      };
      nix2office.vpn.wireguardEnvironmentFile = lib.mkDefault config.sops.secrets.wireguard-env.path;
    })
    (lib.mkIf (wireguardProfile && cfg.vpn.wireguardEnvironmentFile != null) {
      systemd.services.NetworkManager-ensure-profiles.after = [ "sops-install-secrets.service" ];
      networking.networkmanager.ensureProfiles = {
        environmentFiles = [ cfg.vpn.wireguardEnvironmentFile ];
        profiles.wg-office = {
          connection = {
            id = "wg-office";
            type = "wireguard";
            interface-name = "wg-office";
            autoconnect = cfg.vpn.wireguardAutoconnect;
          };
          # The keys stay as variables in the Nix store; envsubst fills them at runtime.
          wireguard = {
            private-key = "$WG_PRIVATE_KEY";
          }
          // lib.optionalAttrs (cfg.vpn.wireguardMtu != 0) { mtu = cfg.vpn.wireguardMtu; };
          "wireguard-peer.${cfg.vpn.wireguardPublicKey}" = {
            endpoint = cfg.vpn.wireguardEndpoint;
            allowed-ips = lib.concatMapStrings (value: "${value};") cfg.vpn.wireguardAllowedIps;
          }
          // lib.optionalAttrs (cfg.vpn.wireguardKeepalive != 0) {
            persistent-keepalive = cfg.vpn.wireguardKeepalive;
          }
          // lib.optionalAttrs cfg.vpn.wireguardPresharedKey {
            preshared-key = "$WG_PRESHARED_KEY";
            preshared-key-flags = 0;
          };
          ipv4 = wireguardFamily false;
          ipv6 = wireguardFamily true;
        };
      };
    })
    (lib.mkIf (cfg.vpn.tailscale && cfg.vpn.tailscaleAuthKey && cfg.vpn.tailscaleSopsFile != null) {
      sops.secrets.tailscale-auth-key = {
        sopsFile = cfg.vpn.tailscaleSopsFile;
        key = "auth-key";
        restartUnits = [ "tailscaled-autoconnect.service" ];
      };
      nix2office.vpn.tailscaleAuthKeyFile = lib.mkDefault config.sops.secrets.tailscale-auth-key.path;
    })
    (lib.mkIf (cfg.vpn.tailscale && cfg.vpn.tailscaleAuthKey && cfg.vpn.tailscaleAuthKeyFile != null) {
      services.tailscale = {
        authKeyFile = cfg.vpn.tailscaleAuthKeyFile;
        # tailscaled-set already stores an operator; `tailscale up` must repeat it.
        extraUpFlags = [ "--operator=${cfg.user.name}" ];
      };
    })
    (lib.mkIf (cfg.vpn.easytier && cfg.vpn.easytierSopsFile != null) {
      sops.secrets.easytier-network-secret = {
        sopsFile = cfg.vpn.easytierSopsFile;
        key = "secret";
        restartUnits = [ "easytier.service" ];
      };
      nix2office.vpn.easytierSecretFile = lib.mkDefault config.sops.secrets.easytier-network-secret.path;
    })
    (lib.mkIf (cfg.vpn.easytier && cfg.vpn.easytierSecretFile != null) {
      # The management portal has no authentication and prints the network
      # secret, so only root may connect to it.
      networking.nftables.enable = true;
      networking.nftables.tables.easytier-portal = {
        family = "inet";
        content = ''
          chain output {
            type filter hook output priority filter; policy accept;
            ip daddr 127.0.0.0/8 tcp dport 15888 meta skuid != 0 reject with tcp reset
          }
        '';
      };
      systemd.services.easytier = {
        description = "EasyTier mesh VPN";
        wantedBy = [ "multi-user.target" ];
        after = [
          "network.target"
          "sops-install-secrets.service"
        ];
        path = [ pkgs.iproute2 ];
        serviceConfig = {
          LoadCredential = "secret:${cfg.vpn.easytierSecretFile}";
          Restart = "on-failure";
          RestartSec = 10;
          StateDirectory = "easytier";
          WorkingDirectory = "/var/lib/easytier";
          CapabilityBoundingSet = [
            "CAP_NET_ADMIN"
            "CAP_NET_RAW"
            "CAP_NET_BIND_SERVICE"
          ];
          NoNewPrivileges = true;
          PrivateTmp = true;
          ProtectHome = true;
          ProtectSystem = "strict";
        };
        # The secret reaches the daemon through its environment, never the command line.
        script = ''
          ET_NETWORK_SECRET="$(< "$CREDENTIALS_DIRECTORY/secret")"
          export ET_NETWORK_SECRET
          exec ${easytierPackage}/bin/easytier-core ${lib.escapeShellArgs easytierArguments}
        '';
      };
    })
    (lib.mkIf (smbEnabled && !server) {
      environment.etc."samba/smb.conf".text = ''
        [global]
        workgroup = ${cfg.sharing.workgroup}
        client min protocol = SMB2
      '';
    })
    (lib.mkIf server {
      services.samba = {
        enable = true;
        openFirewall = false;
        nmbd.enable = true;
        winbindd.enable = false;
        settings = {
          global = {
            workgroup = cfg.sharing.workgroup;
            security = "user";
            "map to guest" = "Never";
            "server min protocol" = "SMB2";
            "client min protocol" = "SMB2";
            "smb ports" = "445";
            "load printers" = "no";
            "disable spoolss" = "yes";
          };
          ${cfg.sharing.folder} = {
            path = sharePath;
            "valid users" = cfg.user.name;
            "guest ok" = "no";
            "read only" = if cfg.sharing.readOnly then "yes" else "no";
            "create mask" = "0600";
            "directory mask" = "0700";
          };
        };
      };
      # Samba binds once interfaces are up; do not delay boot on full online (WiFi).
      systemd.services.samba-nmbd.after = lib.mkForce [ "network.target" ];
      systemd.services.samba-nmbd.wants = lib.mkForce [ "network.target" ];
      systemd.services.samba-smbd.after = lib.mkForce [
        "network.target"
        "samba-nmbd.service"
      ];
      systemd.services.samba-smbd.wants = lib.mkForce [ "network.target" ];
      systemd.services.wsdd = {
        description = "Web Services Dynamic Discovery (WSD) host for Samba";
        after = [ "network-online.target" ];
        wants = [ "network-online.target" ];
        wantedBy = [ "multi-user.target" ];
        serviceConfig = {
          Type = "simple";
          ExecStart = "${pkgs.wsdd}/bin/wsdd --ipv4only --shortlog --workgroup ${cfg.sharing.workgroup}";
          DynamicUser = true;
          AmbientCapabilities = "CAP_NET_BIND_SERVICE";
          CapabilityBoundingSet = "CAP_NET_BIND_SERVICE";
          NoNewPrivileges = true;
          Restart = "on-failure";
          RestartSec = 10;
        };
      };
      networking.firewall.extraInputRules = ''
        ip saddr ${cfg.sharing.network} tcp dport 445 accept
        ip saddr ${cfg.sharing.network} tcp dport 139 accept
        ip saddr ${cfg.sharing.network} udp dport 137 accept
        ip saddr ${cfg.sharing.network} udp dport 138 accept
        ip saddr ${cfg.sharing.network} udp dport 3702 accept
        ip saddr ${cfg.sharing.network} tcp dport 5357 accept
      '';
      systemd.tmpfiles.rules = [ "d ${sharePath} 0700 ${cfg.user.name} users -" ];
    })
  ];
}
