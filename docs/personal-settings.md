# Personal settings and recovery: proposed next step

Scheduled as M6 in the [project roadmap](roadmap-bg.md). Not implemented by M0/M1.

Nix and Home Manager reproduce the declared baseline. They do not restore
personal data, browser sessions or application accounts. The current assistant
does **not** create backups or scheduled jobs; this document defines a future
approach, separate from the experimental machine's no-backup workflow.

## Decide who owns each setting

| Data/settings | Owner and behavior today | Future recovery |
| --- | --- | --- |
| Packages, user/login policy, language, selected browser, MIME associations, supplied desktop shortcuts, declared XFCE settings | Nix/Home Manager reapply them at activation; GUI changes may be reset | Rebuild the pinned private flake; do not restore over managed files/symlinks |
| LibreOffice toolbar/profile | Initial Tabbed layout is seeded only when absent; later personal changes survive | Optionally restore the mutable LibreOffice profile with the app closed |
| Browser bookmarks/profile, dictionaries, personal XFCE preferences outside managed properties | Mutable user state | Explicit opt-in backup; browser profiles can contain cookies/tokens |
| Documents and other personal files | User data | Independently selected backup paths and retention |
| Nextcloud data and account state | Sync client and keyring | Sync is not versioned independent backup; avoid backing up caches or duplicating an entire remote account unintentionally |
| SOPS identities, runtime VPN identities/profiles, desktop keyring | Secrets with separate recovery requirements | Encrypted storage, restricted access, deliberate handling of credentials; never a public Git repository |

## Options to review when M6 starts

Start with manual **Save settings** and **Restore settings** for Office and
Hybrid. Create a dated, encrypted `.age` archive from an explicit list of
supported settings. Publish the completed file to a user-selected folder.
Nextcloud and DriveCraft can transfer the archive through an existing account.
A local folder or USB drive can also hold it. Declare the scope, destination
and public encryption key. Keep the recovery key accessible independently of
the old machine.

Pilot scope: browser bookmarks, a LibreOffice personal dictionary or template,
and a personal RDP connection without credentials on Hybrid. Consider
selected XFCE properties after checking Home Manager ownership. For broader
browser recovery, use supported browser tools such as Firefox Backup or Sync
where appropriate. Handle saved logins through the browser's own protected
workflow.

For version history and retention, consider an independent encrypted restic
repository with its own destination and recovery credentials. For the archive
and restic options, exclude caches, the Nix store, transient sockets, mounted
remote shares and Home Manager symlinks. Consider a schedule after a successful
restore test. The M4 update interface could offer a one-off user-level save
before an update.

Restore to a staging directory first. On a replacement machine: provision its
own host secrets, rebuild the same pinned baseline, sign out and close the
relevant apps, then selectively copy mutable data as the correct user. Check
ownership if the login or UID changed. Restoring XFCE channel XML wholesale can
conflict with Home Manager; prefer importing only undeclared properties with
xfconfd stopped. Managed properties still return to their declared values at
the next activation. Never overwrite system passwords or VPN device identity
incidentally while restoring preferences.

A first recovery check should restore one bookmark, one LibreOffice dictionary
or template and, on Hybrid, one personal RDP connection into a disposable
profile. Use the archive and independently available recovery key with the old
profile unavailable. Verify ownership and that the declared settings still
apply.
