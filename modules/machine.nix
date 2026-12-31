file:
{ lib, ... }:
let
  m = builtins.fromTOML (builtins.readFile file);
  apps = m.apps or { };
  vpn = m.vpn or { };
  admin = m.admin or { };
  hardware = m.hardware or { };
  sharing = m.sharing or { };
  performance = m.performance or { };
  thin_client = m.thin_client or { };
  agent = m.agent or { };
  allowed = {
    root = [
      "version"
      "hostname"
      "disk"
      "boot_mode"
      "profile"
      "boot_splash"
      "role"
      "performance"
      "user"
      "apps"
      "keyboard"
      "sharing"
      "vpn"
      "admin"
      "agent"
      "hardware"
      "devices"
      "fonts"
      "remote_support"
      "tools"
      "thin_client"
    ];
    user = [
      "name"
      "full_name"
      "email"
    ];
    performance = [ "cpu_governor" ];
    agent = [
      "mode"
      "connections"
    ];
    remote_support = [
      "mode"
      "id_server"
      "relay_server"
      "public_key"
      "ip_whitelist"
      "direct_ip_access"
    ];
    tools = [ "comma" ];
    thin_client = [
      "credentials"
      "allow_other_account"
      "allow_personal_connections"
      "redirect"
      "kep_provider"
      "usb_storage"
      "fullscreen"
      "unicode_keyboard"
      "gfx"
      "profiles"
      "portals"
      "aws_workspaces"
      "native_clients"
      "startup"
      "startup_profile"
    ];
    fonts = [
      "microsoft_core"
      "office_fallbacks"
    ];
    devices = [
      "bluetooth"
      "unfree_firmware"
    ];
    apps = [
      "browser"
      "office"
      "pdf_editor"
      "nextcloud"
      "artcraft"
      "extra"
      "packages"
      "upstream_pins"
    ];
    keyboard = [ "bulgarian" ];
    sharing = [
      "mode"
      "workgroup"
      "folder"
      "network"
      "read_only"
    ];
    vpn = [
      "wireguard"
      "wireguard_addresses"
      "wireguard_dns"
      "wireguard_mtu"
      "wireguard_public_key"
      "wireguard_endpoint"
      "wireguard_allowed_ips"
      "wireguard_keepalive"
      "wireguard_autoconnect"
      "wireguard_preshared_key"
      "tailscale"
      "tailscale_auth_key"
      "zerotier"
      "zerotier_networks"
      "easytier"
      "easytier_gui"
      "easytier_network"
      "easytier_peers"
      "easytier_ipv4"
    ];
    admin = [
      "network"
      "ssh_public_key"
    ];
    hardware = [
      "cpu"
      "cpu_vendor"
      "cpu_family"
      "cpu_model"
      "cpu_max_mhz"
      "frequency_drivers"
      "frequency_governors"
      "frequency_current_governors"
      "memory_mib"
      "threads"
      "boot_mode"
      "initrd_modules"
      "pci_ids"
      "usb_ids"
      "bluetooth_detected"
    ];
  };
  sections = {
    root = m;
    devices = m.devices or { };
    fonts = m.fonts or { };
    remote_support = m.remote_support or { };
    tools = m.tools or { };
    thin_client = m.thin_client or { };
    user = m.user;
    keyboard = m.keyboard or { };
    inherit
      apps
      vpn
      admin
      hardware
      sharing
      performance
      agent
      ;
  };
in
{
  assertions =
    lib.mapAttrsToList (name: value: {
      assertion = lib.subtractLists allowed.${name} (builtins.attrNames value) == [ ];
      message = "Unknown machine.toml field in ${name}. Passwords and private keys never belong in this file.";
    }) sections
    ++ [
      {
        assertion = m.version == 1;
        message = "Unsupported machine.toml version.";
      }
      {
        assertion =
          (m.role or "office") != "thin"
          || (thin_client.kep_provider or "") == ""
          || builtins.elem "smartcard" (thin_client.redirect or [ "smartcard" ]);
        message = "thin_client.kep_provider requires smartcard in thin_client.redirect.";
      }
      {
        assertion = builtins.elem (m.profile or "light") [
          "light"
          "standard"
        ];
        message = "Unknown machine.toml profile.";
      }
      {
        assertion = lib.all (
          x:
          builtins.elem x [
            "i915"
            "xe"
            "amdgpu"
            "radeon"
            "nouveau"
          ]
        ) (hardware.initrd_modules or [ ]);
        message = "Unsupported early graphics driver in machine.toml.";
      }
      {
        assertion =
          (performance.cpu_governor or "auto") == "auto"
          || (hardware.frequency_governors or [ ]) == [ ]
          || builtins.elem performance.cpu_governor hardware.frequency_governors;
        message = "The requested CPU governor was unavailable in the target snapshot; re-probe before changing it.";
      }
    ];
  networking.hostName = m.hostname;
  nix2office = {
    remoteSupport = {
      mode = (m.remote_support or { }).mode or "off";
      idServer = (m.remote_support or { }).id_server or "";
      relayServer = (m.remote_support or { }).relay_server or "";
      publicKey = (m.remote_support or { }).public_key or "";
      ipWhitelist = (m.remote_support or { }).ip_whitelist or [ ];
      directIpAccess = (m.remote_support or { }).direct_ip_access or false;
    };
    tools.comma.enable = (m.tools or { }).comma or false;
    fonts.microsoftCore = (m.fonts or { }).microsoft_core or true;
    fonts.officeFallbacks = (m.fonts or { }).office_fallbacks or true;
    diskDevice = m.disk;
    bootMode = m.boot_mode;
    bootSplash.enable = m.boot_splash or true;
    role = m.role or "office";
    user = {
      name = m.user.name;
      fullName = m.user.full_name;
      email = m.user.email or "";
    };
    keyboard.bulgarian = (m.keyboard or { }).bulgarian or "phonetic";
    apps = {
      browser = apps.browser or "firefox-esr";
      office = apps.office or "libreoffice";
      pdfEditor =
        apps.pdf_editor or (if (m.profile or "light") == "light" then "pdfarranger" else "both");
      nextcloud = apps.nextcloud or true;
      artcraft = apps.artcraft or false;
      extra = apps.extra or [ ];
      packages = apps.packages or [ ];
      upstreamPins = apps.upstream_pins or { };
    };
    sharing = {
      mode = sharing.mode or "client";
      workgroup = sharing.workgroup or "WORKGROUP";
      folder = sharing.folder or "Shared";
      network = sharing.network or "0.0.0.0/0";
      readOnly = sharing.read_only or false;
    };
    vpn = {
      wireguard = vpn.wireguard or true;
      wireguardAddresses = vpn.wireguard_addresses or [ ];
      wireguardDns = vpn.wireguard_dns or [ ];
      wireguardMtu = vpn.wireguard_mtu or 0;
      wireguardPublicKey = vpn.wireguard_public_key or "";
      wireguardEndpoint = vpn.wireguard_endpoint or "";
      wireguardAllowedIps = vpn.wireguard_allowed_ips or [ ];
      wireguardKeepalive = vpn.wireguard_keepalive or 0;
      wireguardAutoconnect = vpn.wireguard_autoconnect or false;
      wireguardPresharedKey = vpn.wireguard_preshared_key or false;
      wireguardSopsFile =
        if (vpn.wireguard_public_key or "") != "" then dirOf file + "/wireguard.yaml" else null;
      tailscale = vpn.tailscale or false;
      tailscaleAuthKey = vpn.tailscale_auth_key or false;
      tailscaleSopsFile =
        if vpn.tailscale_auth_key or false then dirOf file + "/tailscale.yaml" else null;
      zerotier = vpn.zerotier or false;
      zerotierNetworks = vpn.zerotier_networks or [ ];
      easytier = vpn.easytier or false;
      easytierGui = vpn.easytier_gui or false;
      easytierNetwork = vpn.easytier_network or "";
      easytierPeers = vpn.easytier_peers or [ ];
      easytierIpv4 = vpn.easytier_ipv4 or "";
      # The encrypted network secret lies beside machine.toml.
      easytierSopsFile = if vpn.easytier or false then dirOf file + "/easytier.yaml" else null;
    };
    # The capability check evaluates this without lib. The maintenance menu
    # writes both files beside machine.toml.
    agent = {
      mode = agent.mode or "off";
      connections = agent.connections or false;
      profile = if (agent.mode or "off") != "off" then dirOf file + "/nixagent.json" else null;
      sopsFile = if (agent.mode or "off") != "off" then dirOf file + "/nixagent.yaml" else null;
    };
    adminNetwork = admin.network or "0.0.0.0/0";
    adminAuthorizedKeys = lib.optional ((admin.ssh_public_key or "") != "") admin.ssh_public_key;
    hardware.cpuVendor = hardware.cpu_vendor or "unknown";
    hardware.gpuDriver =
      let
        gpu = hardware.initrd_modules or [ ];
      in
      if gpu == [ ] then "unknown" else lib.head gpu;
    hardware.memoryMiB = hardware.memory_mib or 0;
    hardware.threads = hardware.threads or 0;
    performance.cpuGovernor = performance.cpu_governor or "auto";
  };
  nix2office.thinClient = {
    allowOtherAccount = thin_client.allow_other_account or false;
    allowPersonalConnections = thin_client.allow_personal_connections or false;
    usbStorage = thin_client.usb_storage or false;
    credentials = thin_client.credentials or "interactive";
    fullscreen = thin_client.fullscreen or false;
    unicodeKeyboard = thin_client.unicode_keyboard or false;
    gfx = thin_client.gfx or "auto";
    redirect =
      thin_client.redirect or [
        "smartcard"
        "clipboard"
        "audio"
        "drives"
        "usb"
      ];
    portals = thin_client.portals or [ ];
    awsWorkSpaces = thin_client.aws_workspaces or false;
    nativeClients = thin_client.native_clients or [ ];
    startup = thin_client.startup or "auto";
    startupProfile = thin_client.startup_profile or "";
    profiles = map (p: {
      name = p.name;
      host = p.host;
      user = p.user;
      port = p.port or 3389;
      remoteApps = p.remote_apps or [ ];
    }) (thin_client.profiles or [ ]);
  };
  nix2office.devices = {
    bluetooth = (m.devices or { }).bluetooth or false;
    unfreeFirmware = (m.devices or { }).unfree_firmware or true;
  };
  boot.initrd.kernelModules = hardware.initrd_modules or [ ];
}
