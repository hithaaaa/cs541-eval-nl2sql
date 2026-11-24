
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data/raw/store_1/store_1.sqlite"

# Open database in read-only mode
conn = sqlite3.connect(f"{DB_PATH.as_uri()}?mode=ro", uri=True)

tables = conn.execute(
    "SELECT name FROM sqlite_master WHERE type = ? "
    "AND name NOT LIKE 'sqlite_%' ORDER BY name",
    ("table",)
).fetchall()

print("=" * 60)
print("DATABASE: store_1")
print("=" * 60)

total_rows = 0

# Inspect all tables
for (table_name,) in tables:
    safe_name = table_name.replace('"', '""')

    row_count = conn.execute(
        f'SELECT COUNT(*) FROM "{safe_name}"'
    ).fetchone()[0]

    total_rows += row_count

    print(f"\nTABLE: {table_name}")
    print(f"Rows: {row_count}")

    # Columns and primary keys
    columns = conn.execute(
        f'PRAGMA table_info("{safe_name}")'
    ).fetchall()

    print("Columns:")
    for col in columns:
        column_name = col[1]
        data_type = col[2]
        is_primary_key = col[5]

        pk_label = " [PRIMARY KEY]" if is_primary_key else ""
        print(f"  - {column_name}: {data_type}{pk_label}")

    # Foreign keys
    foreign_keys = conn.execute(
        f'PRAGMA foreign_key_list("{safe_name}")'
    ).fetchall()

    if foreign_keys:
        print("Foreign Keys:")
        for fk in foreign_keys:
            referenced_table = fk[2]
            from_column = fk[3]
            to_column = fk[4]

            print(
                f"  - {from_column} -> "
                f"{referenced_table}.{to_column}"
            )

print("\n" + "=" * 60)
print("DATABASE SUMMARY")
print(f"Total tables: {len(tables)}")
print(f"Total rows across tables: {total_rows}")
print("=" * 60)

# --------------------------------------------------
# Investigate empty-result queries
# --------------------------------------------------

print("\n" + "=" * 60)
print("PLAYLIST INVESTIGATION")
print("=" * 60)

# List all playlists
print("\nAll playlists:")

playlists = conn.execute("""
    SELECT id, name
    FROM playlists
    ORDER BY id
""").fetchall()

for playlist in playlists:
    print(playlist)

# Count tracks in Movies and Music playlists
print("\nMovies/Music playlist track counts:")

counts = conn.execute("""
    SELECT
        p.id,
        p.name,
        COUNT(pt.track_id) AS track_count
    FROM playlists p
    LEFT JOIN playlist_tracks pt
        ON p.id = pt.playlist_id
    WHERE LOWER(p.name) IN ('movies', 'music')
    GROUP BY p.id, p.name
    ORDER BY p.id
""").fetchall()

for row in counts:
    print(row)

# Check tracks in Movies but not Music
print("\nTracks in Movies but not Music:")

movies_only = conn.execute("""
    SELECT DISTINCT pt.track_id
    FROM playlist_tracks pt
    JOIN playlists p
        ON pt.playlist_id = p.id
    WHERE LOWER(p.name) = 'movies'

    EXCEPT

    SELECT DISTINCT pt.track_id
    FROM playlist_tracks pt
    JOIN playlists p
        ON pt.playlist_id = p.id
    WHERE LOWER(p.name) = 'music'
""").fetchall()

print(f"Count: {len(movies_only)}")
print(f"Preview: {movies_only[:10]}")

# Check tracks appearing in both playlists
print("\nTracks in both Movies and Music:")

both_playlists = conn.execute("""
    SELECT DISTINCT pt.track_id
    FROM playlist_tracks pt
    JOIN playlists p
        ON pt.playlist_id = p.id
    WHERE LOWER(p.name) = 'movies'

    INTERSECT

    SELECT DISTINCT pt.track_id
    FROM playlist_tracks pt
    JOIN playlists p
        ON pt.playlist_id = p.id
    WHERE LOWER(p.name) = 'music'
""").fetchall()

print(f"Count: {len(both_playlists)}")
print(f"Preview: {both_playlists[:10]}")

conn.close()

print("\nInspection complete.")
