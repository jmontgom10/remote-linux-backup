"""Format 2 adds a distinct provenance for the direct Windows executable."""

FORMAT = 2
APP_ID = 0x4C424B50  # LBKP distinguishes our files from unrelated SQLite databases.

# The generation pointer is local. Matching peer acknowledgements are a
# separate fact. A missing acknowledgement survives an otherwise clean exit.
FORMAT_ONE = """
CREATE TABLE generations (
 generation_id TEXT PRIMARY KEY,
 parent_id TEXT REFERENCES generations,
 kind TEXT NOT NULL CHECK(kind IN ('baseline','sync','migration','recovery')),
 state TEXT NOT NULL CHECK(state IN ('pending','committed','failed','abandoned')),
 config_digest BLOB NOT NULL CHECK(length(config_digest)=32),
 inventory_digest BLOB NOT NULL CHECK(length(inventory_digest)=32),
 manifest_digest BLOB CHECK(length(manifest_digest)=32),
 replica_required INTEGER NOT NULL CHECK(replica_required IN (0,1)),
 primary_ack INTEGER NOT NULL DEFAULT 0 CHECK(primary_ack IN (0,1)),
 redundant_ack INTEGER NOT NULL DEFAULT 0 CHECK(redundant_ack IN (0,1)),
 started_at INTEGER NOT NULL, committed_at INTEGER,
 CHECK((state='committed')=(committed_at IS NOT NULL AND manifest_digest IS NOT NULL))
) STRICT;
CREATE UNIQUE INDEX one_pending ON generations(state) WHERE state='pending';

CREATE TABLE catalog (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1),
 catalog_id TEXT NOT NULL UNIQUE, pair_id TEXT NOT NULL, pair_name TEXT NOT NULL,
 role TEXT NOT NULL CHECK(role IN ('primary','redundant')),
 source_host TEXT NOT NULL, source_user TEXT NOT NULL, source_root TEXT NOT NULL,
 storage_name TEXT NOT NULL, storage_uuid TEXT NOT NULL, pair_root TEXT NOT NULL,
 committed_generation TEXT REFERENCES generations, created_at INTEGER NOT NULL
) STRICT;

CREATE TABLE versions (
 version_id TEXT PRIMARY KEY, generation_id TEXT NOT NULL REFERENCES generations,
 size_bytes INTEGER NOT NULL CHECK(size_bytes>=0),
 sha256 BLOB NOT NULL CHECK(length(sha256)=32),
 source_created_ns INTEGER, source_modified_ns INTEGER, source_changed_ns INTEGER,
 provenance TEXT NOT NULL CHECK(provenance IN
 ('SOURCE_POWERSHELL','SOURCE_SFTP','MIGRATION_OBSERVED')),
 accepted_at INTEGER NOT NULL
) STRICT;
CREATE INDEX move_candidates ON versions(sha256,size_bytes);
CREATE TRIGGER freeze_version BEFORE UPDATE ON versions
 BEGIN SELECT RAISE(ABORT,'immutable version'); END;
CREATE TRIGGER retain_version BEFORE DELETE ON versions
 BEGIN SELECT RAISE(ABORT,'version retirement requires reviewed expiry'); END;

CREATE TABLE paths (
 path_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions,
 relative_path TEXT NOT NULL, path_key TEXT NOT NULL,
 location TEXT NOT NULL CHECK(location IN ('current','history')),
 generation_id TEXT NOT NULL REFERENCES generations,
 archive_generation TEXT REFERENCES generations, archived_at INTEGER, expires_at INTEGER,
 UNIQUE(path_id,version_id),
 CHECK((location='current' AND archive_generation IS NULL AND archived_at IS NULL AND expires_at IS NULL)
 OR (location='history' AND archive_generation IS NOT NULL AND archived_at IS NOT NULL
 AND expires_at IS NOT NULL AND expires_at>=archived_at))
) STRICT;
CREATE UNIQUE INDEX one_current ON paths(path_key) WHERE location='current';
CREATE UNIQUE INDEX one_archive ON paths(archive_generation,path_key) WHERE location='history';
CREATE INDEX expiry ON paths(expires_at);
CREATE INDEX placements ON paths(version_id);
CREATE TRIGGER pending_version BEFORE INSERT ON versions
 WHEN NOT EXISTS (SELECT 1 FROM generations WHERE generation_id=NEW.generation_id AND state='pending')
 BEGIN SELECT RAISE(ABORT,'version requires pending generation'); END;
CREATE TRIGGER pending_path BEFORE INSERT ON paths
 WHEN NOT EXISTS (SELECT 1 FROM generations WHERE generation_id=NEW.generation_id AND state='pending')
 BEGIN SELECT RAISE(ABORT,'path requires pending generation'); END;
CREATE TRIGGER change_path BEFORE UPDATE ON paths
 WHEN OLD.location='history' OR NEW.version_id!=OLD.version_id OR NEW.path_id!=OLD.path_id
 OR NOT EXISTS (SELECT 1 FROM generations WHERE generation_id=NEW.generation_id AND state='pending')
 BEGIN SELECT RAISE(ABORT,'invalid mapping change'); END;

CREATE TABLE observations (
 observation_id TEXT PRIMARY KEY, path_id TEXT NOT NULL, version_id TEXT NOT NULL,
 observed_sha256 BLOB CHECK(length(observed_sha256)=32),
 device_id INTEGER, inode INTEGER, size_bytes INTEGER, mtime_ns INTEGER, ctime_ns INTEGER,
 checked_at INTEGER NOT NULL,
 check_type TEXT NOT NULL CHECK(check_type IN ('baseline','sync','scrub','recovery','migration')),
 outcome TEXT NOT NULL CHECK(outcome IN ('match','mismatch','missing','read_error')),
 error TEXT, mapping_generation TEXT NOT NULL REFERENCES generations,
 FOREIGN KEY(path_id,version_id) REFERENCES paths(path_id,version_id)
) STRICT;
CREATE INDEX attempts ON observations(path_id,checked_at DESC);
CREATE INDEX coverage ON observations(path_id,checked_at DESC) WHERE outcome='match';
CREATE TRIGGER check_evidence BEFORE INSERT ON observations
 WHEN (NEW.outcome IN ('match','mismatch') AND (NEW.observed_sha256 IS NULL
 OR (NEW.outcome='match') != (NEW.observed_sha256=(SELECT sha256 FROM versions WHERE version_id=NEW.version_id))))
 BEGIN SELECT RAISE(ABORT,'invalid verification evidence'); END;

CREATE TABLE operations (
 operation_id TEXT PRIMARY KEY, generation_id TEXT NOT NULL REFERENCES generations,
 kind TEXT NOT NULL CHECK(kind IN ('copy','verify','move','archive','replicate','expire','repair')),
 old_version_id TEXT REFERENCES versions, new_version_id TEXT,
 source_path TEXT, target_path TEXT, staging_path TEXT,
 phase TEXT NOT NULL CHECK(phase IN ('pending','copying','verified','published','complete')),
 source_identity TEXT NOT NULL, expected_digest BLOB CHECK(length(expected_digest)=32),
 attempt_count INTEGER NOT NULL DEFAULT 0, last_error TEXT,
 created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL
) STRICT;
CREATE INDEX unfinished ON operations(generation_id,phase);

CREATE TABLE scrub_state (
 scope TEXT PRIMARY KEY CHECK(scope IN ('current','history')),
 sweep_id TEXT NOT NULL, cursor TEXT, started_at INTEGER NOT NULL,
 last_run_at INTEGER NOT NULL, last_completed_at INTEGER,
 files_checked INTEGER NOT NULL CHECK(files_checked>=0),
 bytes_checked INTEGER NOT NULL CHECK(bytes_checked>=0),
 bytes_deferred INTEGER NOT NULL CHECK(bytes_deferred>=0), last_error TEXT
) STRICT;

CREATE TABLE incidents (
 incident_id TEXT PRIMARY KEY, version_id TEXT NOT NULL, path_id TEXT NOT NULL,
 observation_id TEXT NOT NULL REFERENCES observations,
 kind TEXT NOT NULL, state TEXT NOT NULL CHECK(state IN ('open','quarantined','repaired','reviewed')),
 quarantine_path TEXT, recovery_source TEXT, detected_at INTEGER NOT NULL,
 resolved_at INTEGER, resolution TEXT,
 FOREIGN KEY(path_id,version_id) REFERENCES paths(path_id,version_id)
) STRICT;
CREATE INDEX unresolved ON incidents(state);
"""

DDL = FORMAT_ONE.replace("'SOURCE_POWERSHELL'", "'SOURCE_WINDOWS','SOURCE_POWERSHELL'")
