# Version 2 backup.toml contract

[Design index](README.md) · [Example TOML](backup.example.toml) · [Operational policies](operations.md)

**Phase 2** validates the full contract. See [runtime limits](phase-2.md)
before enabling any pairs. The settings loader reads one
private UTF-8 `backup.toml` from the checkout. The example deliberately
uses fictitious UUIDs, placeholder credentials and disabled pairs.

## Parsing and validation order

1. Parse TOML once. A top-level integer `schema_version = 2` must precede
   the first table. Unversioned installations retain legacy behavior.
   The standalone validator and planner require schema 2.
   Reject unsupported versions, duplicate tables or keys, unknown fields,
   wrong types and empty required strings. Integers exclude booleans.
2. Require `[remote]`, at least one `[[storage]]` and at least one
   `[[pair]]`. All other tables are optional and occur at most once.
   Omitted optional fields use the defaults below. Omission is distinct
   from a blank string or a string spelling a boolean.
3. Validate all names, paths, calendar expressions and cross-references,
   including disabled entries. A review may have zero enabled pairs. Refuse
   to start jobs without an enabled pair. A disabled pair cannot cause a
   network connection, directory creation or enrollment.
4. Before mutation, resolve live devices for enabled targets and explicit
   guard-only mounts. Validate the whole plan before touching the first
   pair. Report the table, field and pair or device name without disclosing
   credentials. Configuration changes require revalidation and explicit
   schedule application. An edit alone cannot activate a timer.

## Connection and scheduling

| Field | Type | Default or requirement |
| --- | --- | --- |
| `remote.host` | string | Required Windows host, no embedded user, scheme or command |
| `remote.user` | string | Required Windows account with read access |
| `remote.key` | string | Required Linux private key path, never inline key data |
| `remote.known_hosts` | string | Required host key database, strict checking always enabled |
| `remote.track_moves` | boolean | `true` enables remote move checks. Also determines the compatibility default below |
| `schedule.on_calendar` | string | `*-*-* *:00,30:00` for sync |
| `integrity.mode` | string | `incremental` only. Verify changed versions on every sync |
| `integrity.algorithm` | string | `sha256` only |
| `integrity.source_hash_method` | string | `windows`, `powershell` or `sftp`. Default `powershell` when tracking moves, otherwise `sftp` |
| `integrity.windows_helper` | string | Required only with `windows`. Absolute Windows path ending in `BackupHash.exe` |
| `integrity.hash_workers` | integer | Default 1, range 1–4. SFTP requires 1 and track_moves=false |
| `integrity.source_change_retries` | integer | Default 1, range 0–3 |
| `integrity.source_change_delay_seconds` | integer | Default 30, range 5–300 |
| `integrity.full_check_calendar` | string | Absent means manual full source reconciliation only |
| `scrub.enabled` | boolean | `true` makes the local scrub schedule eligible |
| `scrub.on_calendar` | string | `*-*-* 02:00:00` for local scrubs |
| `scrub.target_coverage_days` | integer | `30`, positive, per device |
| `scrub.maximum_duration_minutes` | integer | `90`, positive, total per invocation |
| `scrub.include_history` | boolean | `true` includes retained versions |

See [Phase 4](integrity.md) before selecting a custom integrity policy.
The transitional engine rejects options it cannot honor.
Key and known-hosts paths may use a leading `~/` for the service account.
Require readable regular files. Never interpolate a shell command or expand
environment variables from TOML. PowerShell mode uses a fixed script with
`Add-Type` and sends filenames separately as data. SFTP-only operation
requires extra reads and has less precise source change detection.

Use one nonempty, single-line systemd calendar per field, interpreted in
server local time. Reject control characters and unit substitutions and
validate with the target server's calendar parser. Schedules apply to all
enabled pairs. Sync, local scrubbing and source reconciliation have different
purposes and clocks. Disabling scrub cannot disable verification of new
content. Keep source reconciliation independent of a local scrub.

## Storage and pair arrays

| Field | Type | Default or requirement |
| --- | --- | --- |
| `storage.name` | string | Required unique storage identifier |
| `storage.mount` | string | Required absolute Linux mountpoint |
| `storage.uuid` | string | Required exact filesystem UUID, unique across storage entries |
| `storage.io_policy` | string | `auto`, `sequential` or `concurrent`. Defaults to `auto` |
| `storage.root` | string | Required dedicated absolute directory strictly below the mount |
| `storage.minimum_free_gib` | integer | `0`, nonnegative reserve in 2³⁰-byte units. The example sets 100 explicitly |
| `pair.name` | string | Required unique pair identifier |
| `pair.enabled` | boolean | Required explicit opt-in or opt-out |
| `pair.source` | string | Required absolute Windows drive path to a directory |
| `pair.destination` | string | Required absolute Linux pair directory strictly below one storage root |
| `pair.redundant` | string | Optional absolute Linux pair directory under a separate physical device. Omit for a single copy |

Names use lowercase ASCII letters, digits, hyphens or underscores and
begin with a letter or digit. Uniqueness is per array. Treat names as
stable identifiers. Renaming an enrolled pair or changing its source,
account, root or UUID requires reviewed rebinding, never automatic adoption.

Use single-quoted TOML strings for Windows paths, for example
`'D:\test-backup-data\photos'`. Do not include the internal SFTP prefix.
Reject drive-relative paths, UNC paths, parent traversal and embedded line
breaks. Linux storage and pair paths must be canonical absolute paths
without symlinks, traversal, hidden control directories or reserved
`current` and `history` components beneath a root. Keep mount and root
paths suitable for systemd unit directives. Reject ambiguous and nested
roots. Resolve containment by path components, never by string prefix.

All destination and redundant directories must be distinct and mutually
non-overlapping across the entire plan. A pair path names the container,
never its `current/` subdirectory. Create missing container directories only
after [live storage validation](operations.md#storage-and-hardware). Missing
or unrecognized mounts are errors. A second partition on the same drive
does not qualify as redundancy.

## Pipeline

The [Stage 5E library](pipeline.md) applies these settings. Only local reuse
affects the [read-only planner](planning.md). Custom pipeline, thermal or
device policies are refused by the transitional service writer.

| Field | Type | Default and limits |
| --- | --- | --- |
| `pipeline.max_transfer_mib_s` | integer | 8, range 1–8 across all transfers |
| `pipeline.transfer_workers` | integer | 1, range 1–4 |
| `pipeline.verification_workers` | integer | 1, range 1–2 |
| `pipeline.staging_files` | integer | 4, range 1–32 |
| `pipeline.staging_mib` | integer | 512, range 64–8192 |
| `pipeline.reuse_local_content` | boolean | true, allow verified local copies for duplicates |

| Thermal field | Default | Constraint |
| --- | --- | --- |
| `thermal.target_c` | 67 | 10–68, shifts the three lower bands |
| `thermal.resume_c` | 70 | Above target and below cooldown |
| `thermal.cooldown_c` | 73 | Below the fixed 75 °C trip |
| `thermal.resume_seconds` | 60 | Continuous cool interval shorter than timeout |
| `thermal.maximum_cooldown_minutes` | 15 | Maximum pause before job failure |

All thermal fields are positive integers. Temperature control requires
`monitor.raspberry_pi = true`. The byte limit also applies on other hosts.

## Protection and display policies

| Field | Type | Default or requirement |
| --- | --- | --- |
| `retention.days` | integer | `30`, positive, applies to both histories |
| `deletion.percent` | integer | `5`, from 0 through 100 |
| `deletion.minimum` | integer | `1`, nonnegative and no greater than maximum |
| `deletion.maximum` | integer | `100`, nonnegative |
| `redundancy.failure_policy` | string | `strict` only in this design baseline |
| `recovery.automatic_repair` | boolean | `false`. Explicit opt-in requires a trusted digest and healthy recovery source |
| `recovery.quarantine_corrupt_files` | boolean | `true`. If false, leave suspect files in place and require manual recovery |
| `monitor.raspberry_pi` | boolean | `false`. Enable only with working temperature and power sensors |
| `monitor.extra` | array of tables | Empty by default. Each additional guard-only device requires `mount` and `uuid` strings with the same validation as storage |
| `dashboard.storage_percent` | three integers | `[80, 90, 95]`, strictly increasing from 1 through 100 |
| `dashboard.hdd_warning_c` | integer | `50`, from 1 through 100°C |
| `dashboard.ssd_warning_c` | integer | `65`, from 1 through 100°C |

Specify all three deletion values together if overriding the defaults.
Setting all three to zero requires review of every deletion. Reject
automatic repair with quarantine disabled. Storage already enrolled through
`[[storage]]` must not also appear in `monitor.extra`. Dashboard thresholds
are advisory and cannot override hardware cutoffs or free-space reserves.
