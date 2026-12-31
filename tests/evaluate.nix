# Evaluate integrations without building every browser or activating a machine.
{
  root,
  flake ? builtins.getFlake root,
}:
let
  f = flake;
  lib = f.inputs.nixpkgs.lib;
  hybridMachine = builtins.toFile "hybrid-upstream-pins.toml" (
    builtins.replaceStrings
      [ "[apps]\n" ]
      [
        ''
          [apps]
          upstream_pins = { drivecraft = { version = "0.30.0", hash = "sha256-QPcY8CI4gCCRdVnRr+Au1VKAe+ECGDMZQieIXwLGoh8=" } }
        ''
      ]
      (builtins.readFile ../examples/machine.toml)
  );
  agentProfile =
    name: address:
    builtins.toFile "nixagent.json" (
      builtins.toJSON {
        v = 1;
        inherit name;
        network = {
          name = "service";
          inherit address;
          hub = "10.199.0.1:7443";
          local = "127.0.0.1:17443";
          peers = [ "tcp://hub.example.org:11020" ];
        };
      }
    );
  agentSecrets = builtins.toFile "nixagent.yaml" "sops: {}";
  # The same evaluation as require_agent_support, which has no lib.
  agentMode =
    mode:
    (f.lib.machineModule (builtins.toFile "agent.toml" "[agent]\nmode = \"${mode}\"\n") {
      lib = { };
    }).nix2office.agent.mode;
  cases = {
    firefox = {
      role = "office";
      browser = "firefox-esr";
      office = "libreoffice";
      pdf = "pdfarranger";
      boot = "bios";
      bg = "phonetic";
      services = true;
      gpuDriver = "i915";
    };
    chromium = {
      role = "office";
      browser = "chromium";
      office = "onlyoffice";
      pdf = "xournalpp";
      boot = "uefi";
      bg = "bds";
      services = false;
    };
    brave = {
      role = "office";
      browser = "brave";
      office = "libreoffice";
      pdf = "both";
      boot = "bios";
      bg = "bds";
      services = false;
      gpuDriver = "amdgpu";
    };
    chrome = {
      role = "office";
      browser = "google-chrome";
      office = "none";
      pdf = "none";
      boot = "uefi";
      bg = "phonetic";
      services = false;
      gpuDriver = "nouveau";
    };
    hybrid = {
      role = "hybrid";
      browser = "firefox-esr";
      office = "libreoffice";
      pdf = "pdfarranger";
      boot = "bios";
      bg = "phonetic";
      services = false;
      thinProfiles = [
        {
          name = "win";
          host = "192.0.2.10";
          user = "accountant";
          remoteApps = [
            "Accounting"
            "C:\\Program Files\\ExpectaClient.exe"
          ];
        }
      ];
    };
    thin = {
      role = "thin";
      browser = "firefox-esr";
      office = "libreoffice";
      pdf = "pdfarranger";
      boot = "bios";
      bg = "phonetic";
      services = false;
      thinProfiles = [
        {
          name = "win";
          host = "192.0.2.10";
          user = "kiosk";
        }
      ];
    };
    thinPortal = {
      role = "thin";
      browser = "firefox-esr";
      office = "none";
      pdf = "none";
      boot = "bios";
      bg = "phonetic";
      services = false;
      thinStartup = "menu";
      thinPortals = [
        {
          name = "cloud";
          url = "https://workspace.example.test/start?a=1&b=2";
        }
      ];
    };
  };
  evaluate =
    name: variant:
    let
      role = variant.role or "office";
      thin = role == "thin";
      office = role != "thin";
      hybrid = role == "hybrid";
      hasRdp = (variant.thinProfiles or [ ]) != [ ];
      c =
        (lib.nixosSystem {
          system = "x86_64-linux";
          modules = [
            f.nixosModules.office
            f.nixosModules.disk
            (f.lib.machineModule (if hybrid then hybridMachine else ../examples/machine.toml))
            ({ lib, ... }: {
              users.allowNoPasswordLogin = true; # Locked accounts in evaluation only.
              nix2office = {
                role = lib.mkForce role;
                hardware.memoryMiB = lib.mkForce (if hybrid then 4096 else 1800);
                hardware.threads = lib.mkForce 8;
                thinClient = {
                  credentials = lib.mkForce (variant.thinCredentials or "interactive");
                  profiles = lib.mkForce (variant.thinProfiles or [ ]);
                  portals = lib.mkForce (variant.thinPortals or [ ]);
                  startup = lib.mkForce (variant.thinStartup or "auto");
                };
                adminNetwork = lib.mkForce (if variant.services then "0.0.0.0/0" else "192.0.2.0/24");
                adminAuthorizedKeys = lib.mkForce [ "ssh-ed25519 AAAA evaluation-only" ];
                hardware.gpuDriver = lib.mkForce (variant.gpuDriver or "unknown");
                fonts.microsoftCore = lib.mkForce variant.services;
                remoteSupport = {
                  mode = lib.mkForce (
                    if variant.services then
                      "consent"
                    else if name == "chrome" then
                      "unattended"
                    else
                      "off"
                  );
                  idServer = lib.mkForce "rustdesk.example.org";
                  relayServer = lib.mkForce "rustdesk.example.org";
                  publicKey = lib.mkForce "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=";
                  ipWhitelist = lib.mkForce (if variant.services then [ "0.0.0.0/0" ] else [ ]);
                  directIpAccess = lib.mkForce variant.services;
                };
                tools.comma.enable = lib.mkForce variant.services;
                apps.extra = lib.mkForce (
                  lib.optional variant.services "remmina"
                  ++ lib.optional (builtins.elem name [
                    "brave"
                    "hybrid"
                    "thin"
                  ]) "drivecraft"
                );
                apps.packages = lib.mkForce [ "mousepad" ];
                devices.bluetooth = lib.mkForce variant.services;
                devices.unfreeFirmware = lib.mkForce variant.services;
                apps.artcraft = lib.mkForce variant.services;
                apps.browser = lib.mkForce variant.browser;
                apps.office = lib.mkForce variant.office;
                apps.pdfEditor = lib.mkForce variant.pdf;
                apps.nextcloud = lib.mkForce variant.services;
                bootMode = lib.mkForce variant.boot;
                keyboard.bulgarian = lib.mkForce variant.bg;
                sharing.network = lib.mkForce (if variant.services then "0.0.0.0/0" else "192.0.2.0/24");
                # Cover deployments converted from Office that still request an SMB server.
                sharing.mode = lib.mkForce (if variant.services || thin then "both" else "client");
                vpn.tailscale = lib.mkForce variant.services;
                vpn.wireguardPublicKey = lib.mkForce (
                  lib.optionalString variant.services "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA="
                );
                vpn.wireguardEndpoint = lib.mkForce "vpn.example.org:51820";
                vpn.wireguardAddresses = lib.mkForce [ "10.9.0.2/32" ];
                vpn.wireguardAllowedIps = lib.mkForce [ "10.9.0.0/24" ];
                vpn.wireguardDns = lib.mkForce [
                  "10.9.0.1"
                  "office.example"
                ];
                vpn.wireguardEnvironmentFile = lib.mkForce "/run/secrets/wireguard";
                vpn.tailscaleAuthKey = lib.mkForce variant.services;
                vpn.tailscaleAuthKeyFile = lib.mkForce "/run/secrets/tailscale";
                vpn.zerotier = lib.mkForce variant.services;
                vpn.zerotierNetworks = lib.mkForce (lib.optional variant.services "0123456789abcdef");
                vpn.easytier = lib.mkForce variant.services;
                vpn.easytierGui = lib.mkForce variant.services;
                vpn.easytierNetwork = lib.mkForce (lib.optionalString variant.services "office");
                vpn.easytierSecretFile = lib.mkForce "/run/secrets/easytier";
                # One machine has its own invitation, another uses a shared join code.
                agent = lib.mkIf (variant.services || name == "hybrid") {
                  mode = lib.mkForce "report";
                  connections = lib.mkForce variant.services;
                  profile = lib.mkForce (
                    if variant.services then agentProfile "pc1" "10.199.0.2" else agentProfile "" ""
                  );
                  sopsFile = lib.mkForce agentSecrets;
                };
              };
            })
          ];
        }).config;
      home = c.home-manager.users.maria;
      desktop =
        (import ../lib/applications.nix {
          pkgs = c._module.args.pkgs;
          apps = c.nix2office.apps;
        }).browser.desktop;
    in
    assert c.users.users.maria.description == "Мария Димитрова";
    assert !(builtins.hasAttr "office" c.users.users);
    assert home.nix2office.user.email == "maria@example.org";
    assert c.services.xserver.xkb.variant == (if variant.bg == "bds" then "," else ",phonetic");
    assert c.services.xserver.desktopManager.xfce.enable == office;
    assert c.services.xserver.windowManager.openbox.enable == thin;
    assert c.services.displayManager.autoLogin.enable == thin;
    assert !thin || c.services.displayManager.autoLogin.user == "maria";
    assert c.services.displayManager.defaultSession == (if office then "xfce" else "none+openbox");
    assert
      (builtins.elem "drivecraft" (map lib.getName c.environment.systemPackages)) == builtins.elem name [
        "brave"
        "hybrid"
      ];
    assert (builtins.elem "freerdp" (map lib.getName c.environment.systemPackages)) == hasRdp;
    assert
      !hybrid
      || (
        let
          drivecraft = lib.findFirst (p: lib.getName p == "drivecraft") null c.environment.systemPackages;
        in
        drivecraft.version == "0.30.0"
        && drivecraft.src.outputHash == "sha256-QPcY8CI4gCCRdVnRr+Au1VKAe+ECGDMZQieIXwLGoh8="
      );
    assert (builtins.elem "mousepad" (map lib.getName c.environment.systemPackages)) == office;
    assert c.programs.firefox.enable == (office && variant.browser == "firefox-esr");
    assert
      !c.programs.firefox.enable
      || (
        c.programs.firefox.preferences."dom.ipc.processCount" == (if hybrid then 6 else 2)
        && c.programs.firefox.preferences."browser.tabs.unloadOnLowMemory"
        &&
          c.programs.firefox.policies.ExtensionSettings."uBlock0@raymondhill.net".installation_mode
          == "force_installed"
      );
    assert name != "firefox" || c.programs.firefox.preferences."media.ffmpeg.vaapi.enabled";
    assert c.services.pcscd.enable == hasRdp;
    assert !thin || builtins.hasAttr "openbox/menu.xml" home.xdg.configFile;
    assert !thin || lib.hasInfix "-solid '#202d39'" home.xdg.configFile."openbox/autostart".text;
    assert !thin || builtins.elem "xterm" (map lib.getName c.environment.systemPackages);
    assert
      !thin || builtins.elem "network-manager-applet" (map lib.getName c.environment.systemPackages);
    assert !office || home.xdg.mimeApps.defaultApplications."x-scheme-handler/https" == [ desktop ];
    assert c.hardware.bluetooth.enable == variant.services;
    assert c.services.blueman.enable == variant.services;
    assert c.hardware.enableAllFirmware == variant.services;
    assert c.nixpkgs.config.allowUnfree;
    assert
      (builtins.elem "intel-vaapi-driver" (map lib.getName c.hardware.graphics.extraPackages))
      == ((variant.gpuDriver or "unknown") == "i915");
    assert
      (builtins.elem "mesa" (map lib.getName c.hardware.graphics.extraPackages))
      == (builtins.elem (variant.gpuDriver or "unknown") [
        "amdgpu"
        "radeon"
      ]);
    assert
      (builtins.elem "libva-vdpau-driver" (map lib.getName c.hardware.graphics.extraPackages))
      == ((variant.gpuDriver or "unknown") == "nouveau");
    assert !office || builtins.elem "carlito" (map lib.getName c.fonts.packages);
    assert !office || builtins.elem "caladea" (map lib.getName c.fonts.packages);
    assert
      !office || (builtins.elem "corefonts" (map lib.getName c.fonts.packages)) == variant.services;
    assert
      !office
      || (builtins.elem "remmina" (map lib.getName c.environment.systemPackages)) == variant.services;
    assert
      !office
      ||
        (builtins.elem "nix2office-comma-small-db" (map lib.getName c.environment.systemPackages))
        == variant.services;
    assert
      !office
      || (builtins.hasAttr "rustdesk" c.systemd.services) == (variant.services || name == "chrome");
    assert !office || !(builtins.hasAttr "nix2office-rustdesk" home.systemd.user.services);
    assert
      !office
      || !(builtins.hasAttr "rustdesk" c.systemd.services)
      || c.systemd.services.rustdesk.serviceConfig.User == "root";
    assert c.services.openssh.enable;
    assert !c.services.openssh.openFirewall;
    assert !c.services.openssh.settings.PasswordAuthentication;
    assert !c.services.openssh.settings.KbdInteractiveAuthentication;
    assert c.services.openssh.settings.PermitRootLogin == "no";
    assert lib.hasInfix (
      "ip saddr " + c.nix2office.adminNetwork + " tcp dport 22 accept"
    ) c.networking.firewall.extraInputRules;
    assert (c.nix2office.sharing.network == "0.0.0.0/0") == variant.services;
    assert c.services.samba.enable == variant.services;
    assert (builtins.hasAttr "samba-nmbd" c.systemd.services) == variant.services;
    assert (builtins.hasAttr "wsdd" c.systemd.services) == variant.services;
    assert !thin || !(builtins.hasAttr "samba/smb.conf" c.environment.etc);
    assert
      lib.hasInfix (
        "ip saddr " + c.nix2office.sharing.network + " tcp dport 139 accept"
      ) c.networking.firewall.extraInputRules == variant.services;
    assert
      lib.hasInfix (
        "ip saddr " + c.nix2office.sharing.network + " udp dport 137 accept"
      ) c.networking.firewall.extraInputRules == variant.services;
    assert
      lib.hasInfix (
        "ip saddr " + c.nix2office.sharing.network + " udp dport 3702 accept"
      ) c.networking.firewall.extraInputRules == variant.services;
    assert
      lib.hasInfix (
        "ip saddr " + c.nix2office.sharing.network + " tcp dport 5357 accept"
      ) c.networking.firewall.extraInputRules == variant.services;
    assert
      lib.hasInfix "ip saddr 0.0.0.0/0 tcp dport 21118 accept" c.networking.firewall.extraInputRules
      == variant.services;
    assert c.services.tailscale.enable == variant.services;
    assert
      (builtins.hasAttr "wg-office" c.networking.networkmanager.ensureProfiles.profiles)
      == variant.services;
    assert
      !variant.services
      || (
        let
          wg = c.networking.networkmanager.ensureProfiles.profiles.wg-office;
        in
        wg.wireguard.private-key == "$WG_PRIVATE_KEY"
        && wg.connection.autoconnect == false
        && wg.ipv4.address1 == "10.9.0.2/32"
        && wg.ipv4.dns == "10.9.0.1;"
        && wg.ipv4.dns-search == "office.example;"
        && wg.ipv6.method == "disabled"
      );
    assert
      c.services.tailscale.authKeyFile == (if variant.services then "/run/secrets/tailscale" else null);
    assert !variant.services || builtins.elem "--operator=maria" c.services.tailscale.extraUpFlags;
    assert c.services.zerotierone.enable == variant.services;
    assert (builtins.hasAttr "easytier" c.systemd.services) == variant.services;
    assert !variant.services || lib.hasInfix "--private-mode true" c.systemd.services.easytier.script;
    assert (builtins.hasAttr "nixagent" c.systemd.services) == (variant.services || name == "hybrid");
    assert (builtins.hasAttr "nixagent-join" c.systemd.services) == (name == "hybrid");
    assert
      name != "hybrid"
      || (
        c.services.nixagent.joinFile == "/run/secrets/nixagent-join"
        && c.services.nixagent.tokenFile == null
        && c.services.nixagent.network.secretFile == null
        && c.sops.secrets.nixagent-join.key == "join"
        && c.sops.secrets.nixagent-join.restartUnits == [ "nixagent-join.service" ]
        && !(c.sops.secrets ? nixagent-invite)
      );
    assert c.services.nixagent.connections == variant.services;
    # The service network never shares anything with the user's own EasyTier.
    assert
      !variant.services
      || (
        c.services.nixagent.mode == "report"
        && lib.hasInfix "--no-tun true --no-listener" c.systemd.services.nixagent-network.script
        && !(lib.hasInfix "15888" c.systemd.services.nixagent-network.script)
      );
    assert lib.all (mode: agentMode mode == mode) [
      "off"
      "report"
      "stage"
      "apply"
    ];
    assert builtins.elem 11010 c.networking.firewall.allowedUDPPorts == variant.services;
    assert !(variant.services && !thin) || c.security.polkit.enablePkexecWrapper;
    assert
      builtins.elem "easytier-gui" (map lib.getName c.environment.systemPackages)
      == (variant.services && !thin);
    assert
      !office || (builtins.hasAttr "autostart/nextcloud.desktop" home.xdg.configFile) == variant.services;
    assert c.boot.loader.systemd-boot.enable == (variant.boot == "uefi");
    assert !hybrid || builtins.hasAttr "rdp-full-1" home.xdg.desktopEntries;
    assert !hybrid || builtins.hasAttr "rdp-app-win-1" home.xdg.desktopEntries;
    assert !hybrid || home.xdg.desktopEntries."rdp-app-win-1".name == "Accounting";
    assert !hybrid || home.xdg.desktopEntries."rdp-app-win-2".name == "ExpectaClient";
    assert !hybrid || builtins.hasAttr "rdp-shell-win-1" home.xdg.desktopEntries;
    assert
      !hybrid || home.xdg.desktopEntries."rdp-shell-win-1".name == "ExpectaClient (Alternate shell)";
    assert !hybrid || lib.hasInfix "--shell" home.xdg.desktopEntries."rdp-shell-win-1".exec;
    assert !thin || (builtins.hasAttr "rdp-full-1" home.xdg.desktopEntries) == hasRdp;
    assert
      !thin || lib.hasInfix "nix2office-kiosk-connections" home.xdg.configFile."openbox/autostart".text;
    assert
      !thin
      ||
        lib.hasInfix "nix2office-kiosk-connections --auto" home.xdg.configFile."openbox/autostart".text
        == (name != "thinPortal");
    assert
      name != "thinPortal" || lib.hasInfix ''label="cloud"'' home.xdg.configFile."openbox/menu.xml".text;
    assert name != "thinPortal" || !(builtins.hasAttr "rdp-personal" home.xdg.desktopEntries);
    assert
      !thin
      ||
        (builtins.elem "firefox" (map lib.getName c.environment.systemPackages)) == (name == "thinPortal");
    {
      drv = c.system.build.toplevel.drvPath;
      inherit desktop;
      boot = variant.boot;
      keyboard = variant.bg;
      inherit (variant) office;
    };
in
lib.mapAttrs evaluate cases
