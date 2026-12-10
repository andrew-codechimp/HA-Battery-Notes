# Storage, migrations, and repairs

[Back to the instruction index](../AGENTS.md)

Read when changing persisted history, save scheduling, config versions, repairs, or compatibility with Home Assistant device-registry APIs.

## Persistence, migrations, and HA compatibility

Configuration and battery history are separate. `store.py` uses HA `Store` with
the key `battery_notes.storage`; library files live in the HA configuration
directory under `.storage/battery_notes/`.

- History is keyed by source entity ID for entity notes, and device ID for device
  notes. It holds last-replaced, last-reported, and last-reported-level data.
- `hidden_entities` stores source registry IDs by subentry ID separately from
  history. Removal clears that ownership while preserving history. Config-entry
  migration from v4 to v5 adopts sources marked `INTEGRATION` hidden when
  `hide_battery` is on, using the source links saved in wrapper registry options.
  It saves ownership before advancing the config version. New entries do not
  adopt existing hiding; user-hidden sources are never claimed.
- Use storage/coordinator methods to change history. Preserve timezone-aware
  datetimes and handling of naive legacy values.
- Normal saves use `SAVE_DELAY`; high-frequency report data uses
  `REPORTED_SAVE_DELAY`. The earliest pending deadline wins so repeated updates
  cannot postpone a write indefinitely.
- Normal subentry removal preserves stored history (`remove_store_entries=False`).
  Do not add automatic history deletion as incidental cleanup. Repair flows have
  their own explicit removal/reassociation behavior.
- Store loading ignores unknown fields for compatibility with newer stored data.
  Its migration also repairs legacy datetime strings. Preserve those behaviors.
- Config version is currently **6**. `async_migrate_integration` consolidates v1/v2
  entries into v3 subentries; `async_migrate_entry` moves v3 advanced settings into
  their nested structure and splits the v5 `enable_replaced` preference into the
  sensor and button options. Storage versioning is separate, currently **1.4**.
- Config migrations must preserve entity ownership, subentry associations, unique
  IDs, and supported user registry settings. Keep ignored entries and unsupported
  future config versions in mind.
- The minimum supported HA version is 2026.12.0. Use its typed device-registry APIs
  directly and reuse `common.py` helpers for composite devices and related IDs.
  Exclude composite devices when attaching entities; child devices remain valid
  attachment targets but are skipped during library discovery.
- Composite-device repairs update the source ID and migrate device history while
  retaining note/entity identity. Do not overwrite history already at the target ID.
- Link missing-source and composite-device issues to the parent entry and the
  affected note subentry. Setup refreshes both issue types and keeps existing
  missing-source issues while the startup retry is pending. Core deletes linked
  issues when a note is removed. Battery Notes clears older issues without a
  subentry link.

## Related guidance

For setup and reload behavior, read [Repository and runtime architecture](architecture.md). For registry identity, read [Entity identity and lifecycle](entities.md).
